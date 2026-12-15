"""Bounded, metadata-only coverage audit. Never ingests, follows links or prunes."""

from __future__ import annotations

from collections import Counter
import os
from pathlib import Path
import time

from .config import load_config
from .documents import DOC_EXT
from .ingest import TEXT_EXT, TEXT_NAMES
from .storage import Store

EXCLUDED = {
    "Library",
    "Applications",
    "node_modules",
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "build",
    "dist",
    "target",
    "site-packages",
    "Caches",
    "Trash",
}
SECRET_NAMES = {".env", ".netrc", ".npmrc", "credentials", "id_rsa", "id_ed25519"}


def audit_files(
    store: Store, roots: list[Path] | None = None, *, max_files: int = 500000, max_seconds: float = 90
) -> dict:
    store = Store(store.path, read_only=True, respect_exclusions=False)
    from .source_library import excluded_paths
    blocked = excluded_paths(store.path)
    started = time.monotonic()
    inventory_complete = True
    cfg = load_config()
    configured = [Path(p).expanduser() for p in cfg.roots]
    shared = Path.home().parent / "Shared"
    roots = roots or [
        Path.home(),
        *([shared] if shared.is_dir() else []),
        *[p for p in configured if not str(p).startswith("/Volumes/")],
    ]
    roots = sorted(set(p.absolute() for p in roots), key=lambda p: (len(p.parts), str(p)))
    # Configured hidden roots remain explicit even when hidden directories under home are excluded.
    with store.cursor() as c:
        indexed = {}
        inventory_rows = c.execute(
            "SELECT f.path,f.size,f.mtime,EXISTS(SELECT 1 FROM chunks ch WHERE ch.file_id=f.id) text "
            "FROM files f ORDER BY f.id LIMIT ?", (max(0, max_files) + 1,)
        )
        for number, r in enumerate(inventory_rows):
            if number >= max_files or time.monotonic() - started > max_seconds:
                inventory_complete = False
                break
            indexed.setdefault(r["path"], []).append((r["size"], r["mtime"], bool(r["text"])))
        corpus = dict(
            files=c.execute("SELECT count(*) FROM files").fetchone()[0],
            chunks=c.execute("SELECT count(*) FROM chunks").fetchone()[0],
        )
    counts = Counter()
    exclusions = Counter()
    locations = {}
    issues = []
    samples = []
    seen = set()
    bounded = False

    def issue(path, error):
        counts["access_errors"] += 1
        if len(issues) < 100:
            issues.append({"path": str(path), "error": str(error)[:180]})

    for root in roots:
        if root.is_symlink():
            exclusions["symlink_roots"] += 1
            continue
        if not root.is_dir():
            issue(root, "Unavailable or not a directory")
            continue
        stack = [root]
        while stack:
            directory = stack.pop()
            if str(directory) in seen:
                continue
            seen.add(str(directory))
            try:
                with os.scandir(directory) as scan:
                    for entry in scan:
                        if counts["files_seen"] >= max_files or time.monotonic() - started > max_seconds:
                            bounded = True
                            break
                        path = Path(entry.path)
                        try:
                            if entry.is_symlink():
                                exclusions["symlinks_not_followed"] += 1
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                if (
                                    entry.name.startswith(".")
                                    or entry.name in EXCLUDED | set(cfg.ignore)
                                    or path.suffix.lower() in {".app", ".photoslibrary"}
                                ):
                                    exclusions["system_hidden_cache_or_bundle_directories"] += 1
                                else:
                                    stack.append(path)
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            counts["files_seen"] += 1
                            if (
                                entry.name.startswith(".")
                                or entry.name in SECRET_NAMES
                                or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}
                            ):
                                exclusions["hidden_or_credential_files"] += 1
                                continue
                            if str(path) in blocked:
                                exclusions["assistant_excluded_sources"] += 1
                                continue
                            info = entry.stat(follow_symlinks=False)
                            ext = path.suffix.lower()
                            if ext not in TEXT_EXT | DOC_EXT and entry.name.lower() not in TEXT_NAMES:
                                counts["unsupported_or_inventory_only"] += 1
                                continue
                            ceiling = (cfg.max_doc_mb if ext in DOC_EXT else cfg.max_file_mb) * 1_000_000
                            if info.st_size > ceiling:
                                counts["over_configured_size_limit"] += 1
                                continue
                            counts["eligible_files"] += 1
                            matches = indexed.get(str(path), [])
                            if not matches:
                                state = "not_in_graph" if inventory_complete else "inventory_lookup_incomplete"
                            elif not any(m[2] for m in matches):
                                state = "inventory_without_text"
                            elif not any(
                                m[2] and m[0] == info.st_size and m[1] is not None and abs(m[1] - info.st_mtime) < 1
                                for m in matches
                            ):
                                state = "text_present_metadata_changed_or_unknown"
                            else:
                                state = "text_present_metadata_matches"
                            counts[state] += 1
                            folder = str(root / path.relative_to(root).parts[0])
                            locations.setdefault(folder, Counter())[state] += 1
                            if state != "text_present_metadata_matches" and len(samples) < 200:
                                samples.append({"path": str(path), "state": state})
                        except OSError as exc:
                            issue(path, exc)
            except OSError as exc:
                issue(directory, exc)
            if bounded:
                break
        if bounded:
            break
    denominator = counts["eligible_files"]
    return {
        "scope": "accessible user-file metadata; not the entire filesystem",
        "state": "partial" if bounded or counts["access_errors"] or not inventory_complete else "complete_within_declared_scope",
        "roots": [str(p) for p in roots],
        "counts": dict(counts),
        "exclusions": dict(exclusions),
        "limits": {"max_files": max_files, "max_seconds": max_seconds, "reached": bounded},
        "inventory_lookup_complete": inventory_complete,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "corpus": corpus,
        "observed_inventory_ratio": (denominator - counts["not_in_graph"]) / denominator if denominator and inventory_complete else None,
        "locations": {k: dict(v) for k, v in locations.items()},
        "sample_gaps": samples,
        "issues": issues,
        "configured_roots": [{"path": str(p), "available": p.is_dir()} for p in configured],
        "source_freshness": "metadata_only_not_content_verified",
        "embedding_coverage": "not_measured_here; use carto coverage for separate ID reconciliation",
        "limitations": [
            "No source bytes opened; no cloud downloads, archive expansion or symlink traversal.",
            "Hidden/system/cache directories and credential-like files excluded.",
            "Configured size/extension eligibility does not prove successful extraction.",
            "Unseen/unavailable files are not classified as deleted; samples are bounded.",
        ],
    }
