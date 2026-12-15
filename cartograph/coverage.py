"""Read-only ID coverage of the index actually served, independent of build completion.

Legacy vector files contain no source hashes: complete ID coverage is deliberately
not a claim that the vectors represent current content or the configured model.
"""
from __future__ import annotations

import copy
import hashlib
from pathlib import Path

from .config import Config, index_dir
from .storage import Store

_FILES = ("chunk_ids.npy", "vectors.npy", "project_ids.npy")
_BATCH = 16_384
_CACHE: dict[tuple, dict] = {}


def _signature(path: Path) -> tuple:
    try:
        st = path.stat()
        return (str(path), st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        return (str(path), None)


def coverage_report(store: Store, cfg: Config, project_id: int | None = None) -> dict:
    """Compare current corpus IDs with saved serving-index IDs without modifying either.

    Missing counts include IDs assigned to the wrong project in the saved index.
    Global orphans have no current corpus ID. For a project, orphans are saved
    project rows that do not belong to the selected current corpus project.
    Fingerprints are file-stat observations, not persistent graph generations.
    """
    published = index_dir()
    building = published.with_name("index.building")
    paths = [store.path, store.path.with_name(store.path.name + "-wal")]
    paths += [d / name for d in (published, building) for name in (*_FILES, "progress.json")]
    signature = tuple(_signature(p) for p in paths)
    key = (signature, project_id, cfg.embed_model)
    if key in _CACHE:
        return copy.deepcopy(_CACHE[key])

    def complete(directory: Path) -> bool:
        return all((directory / name).is_file() for name in _FILES)
    selected = published if complete(published) else building if complete(building) else None
    artifact = ("building" if selected == building or (building / "progress.json").exists()
                else "complete" if selected else "none")
    report = {
        "state": "absent", "artifact_state": artifact,
        "served_index": "published" if selected == published else "building" if selected else None,
        "project_id": project_id, "corpus_chunks": 0, "index_rows": 0,
        "indexed_chunks": 0, "missing_chunks": None, "orphaned_index_rows": None,
        "mismatched_project_rows": None,
        "id_coverage_ratio": None, "content_freshness": "unverified",
        "model_compatibility": "unverified", "configured_model": cfg.embed_model,
        "revision": hashlib.sha256(repr(signature).encode()).hexdigest()[:20],
        "revision_kind": "file_stat_fingerprint", "consistent_observation": True,
    }
    # Do not inherit a writable caller's connection behavior (WAL setup/commit).
    readonly = Store(store.path, read_only=True, respect_exclusions=False)
    with readonly.cursor() as db:
        db.execute("BEGIN")
        base, args = (" FROM chunks ch LEFT JOIN files f ON f.id=ch.file_id", ()) if project_id is None else (
            " FROM chunks ch JOIN files f ON f.id=ch.file_id WHERE f.project_id=?", (project_id,))
        count_base = " FROM chunks ch" if project_id is None else base
        report["corpus_chunks"] = db.execute("SELECT count(*)" + count_base, args).fetchone()[0]
        try:
            if selected is None:
                if any((d / name).exists() for d in (published, building) for name in _FILES):
                    raise ValueError("incomplete index artifacts")
                report.update(missing_chunks=report["corpus_chunks"], orphaned_index_rows=0,
                              mismatched_project_rows=0,
                              id_coverage_ratio=0.0 if report["corpus_chunks"] else 1.0)
            else:
                import numpy as np

                ids = np.load(selected / "chunk_ids.npy", mmap_mode="r", allow_pickle=False)
                pids = np.load(selected / "project_ids.npy", mmap_mode="r", allow_pickle=False)
                vectors = np.load(selected / "vectors.npy", mmap_mode="r", allow_pickle=False)
                if (ids.ndim != 1 or ids.dtype.kind not in "iu" or pids.shape != ids.shape
                        or pids.dtype.kind not in "iu"):
                    raise ValueError("invalid index ID arrays")
                if vectors.ndim != 2 or vectors.shape[0] != len(ids) or vectors.shape[1] < 1:
                    raise ValueError("vector rows do not match index IDs")
                report["index_rows"] = len(ids)
                eligible = np.zeros(len(ids), dtype=bool) if selected == building else None
                indexed_rows = 0
                for start in range(0, len(ids), _BATCH):
                    end = min(len(ids), start + _BATCH)
                    # Include the previous row so duplicates across block boundaries fail.
                    block = ids[max(0, start - 1):end]
                    if len(block) > 1 and np.any(block[1:] <= block[:-1]):
                        raise ValueError("index IDs are not strictly increasing")
                    valid = np.ones(end - start, dtype=bool)
                    if eligible is not None:
                        v = vectors[start:end]
                        valid = np.isfinite(v).all(axis=1) & np.any(v != 0, axis=1)
                        eligible[start:end] = valid
                    if project_id is not None:
                        valid = valid & (pids[start:end] == project_id)
                    indexed_rows += int(valid.sum())
                matched = matched_ids = mismatched_projects = 0
                # Requested IDs need not be sorted for searchsorted. Avoid ordering
                # by rowid: it would force scanning the text-bearing chunks table
                # instead of SQLite's small covering (file_id, rowid) index.
                cursor = db.execute("SELECT ch.id, f.project_id" + base, args)
                while batch := cursor.fetchmany(_BATCH):
                    wanted = np.fromiter((row[0] for row in batch), dtype=np.int64, count=len(batch))
                    positions = np.searchsorted(ids, wanted)
                    inside = positions < len(ids)
                    pos, wanted = positions[inside], wanted[inside]
                    found = ids[pos] == wanted
                    if eligible is not None:
                        found &= eligible[pos]
                    actual_projects = np.fromiter(
                        (row[1] if row[1] is not None else -1 for row in batch),
                        dtype=np.int64, count=len(batch))[inside]
                    correct_project = pids[pos] == actual_projects
                    mismatched_projects += int((found & ~correct_project).sum())
                    matched += int((found & correct_project).sum())
                    matched_ids += int(found.sum())
                corpus = report["corpus_chunks"]
                missing = corpus - matched
                orphaned = indexed_rows - (matched_ids if project_id is None else matched)
                report.update(state="id_complete" if missing == 0 and orphaned == 0 else "partial",
                              indexed_chunks=matched, missing_chunks=missing, orphaned_index_rows=orphaned,
                              mismatched_project_rows=mismatched_projects,
                              id_coverage_ratio=matched / corpus if corpus else 1.0)
        except ImportError:
            report.update(state="unavailable", error="NumPy unavailable; semantic ID coverage was not checked")
        except (OSError, ValueError, TypeError, EOFError) as exc:
            report.update(state="invalid", error=f"Cannot validate serving index: {exc}")

    if tuple(_signature(p) for p in paths) != signature:
        report["consistent_observation"] = False
    elif len(_CACHE) < 32:
        _CACHE[key] = copy.deepcopy(report)
    else:
        _CACHE.clear()
        _CACHE[key] = copy.deepcopy(report)
    return report
