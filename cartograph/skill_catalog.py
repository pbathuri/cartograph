"""Versioned local skill metadata and instructions, independent of the graph/index.

Sync is the only writer. Search returns discovery metadata, never activates a
skill, and never loads scripts, references, network resources, or dependencies.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .config import home
from .skill_relevance import ALGORITHM_VERSION, rank_metadata

MAX_SKILL_BYTES = 1024 * 1024
AUTO_REFRESH_SECONDS = 900
AUTO_SCAN_SECONDS = 10
AUTO_MAX_ROOTS = 64
AUTO_MAX_DIRECTORIES = 50_000
AUTO_MAX_FILES = 10_000
AUTO_MAX_BYTES = 64 * 1024 * 1024
_HEX = re.compile(r"[a-f0-9]{64}\Z")


def catalog_path() -> Path:
    return home() / "skills" / "catalog.json"


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_regular(path: Path) -> bytes:
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_SKILL_BYTES:
        raise ValueError("Skill must be a regular file of at most 1 MiB")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("Skill is not a regular file")
        raw = stream.read(MAX_SKILL_BYTES + 1)
        after = os.fstat(stream.fileno())
    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if len(raw) > MAX_SKILL_BYTES or identity(before) != identity(opened) or identity(opened) != identity(after):
        raise ValueError("Skill exceeded its size bound or changed during observation")
    return raw


def _metadata(raw: bytes) -> dict:
    text = raw.decode("utf-8")
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md needs YAML frontmatter")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise ValueError("Unterminated YAML frontmatter")
    data = yaml.safe_load("\n".join(lines[1:end]))
    if not isinstance(data, dict):
        raise ValueError("Frontmatter must be a mapping")
    for key in ("name", "description"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ValueError(f"Frontmatter {key} must be a nonempty string")
    meta = {key: data[key] for key in ("name", "description")}
    nested = data.get("metadata") or {}
    if not isinstance(nested, dict):
        raise ValueError("metadata must be a mapping")
    declared = nested.get("version", data.get("version"))
    if declared is not None:
        if not isinstance(declared, (str, int, float)) or isinstance(declared, bool):
            raise ValueError("Declared version must be a string or number")
        meta["declared_version"] = str(declared)
    for key in ("compatibility", "allowed-tools"):
        if key in data:
            value = data[key]
            if not isinstance(value, str) and not (key == "allowed-tools" and isinstance(value, list)
                                                    and all(isinstance(item, str) for item in value)):
                raise ValueError(f"{key} has unsupported metadata type")
            meta[key] = value
    references = data.get("references", [])
    if not isinstance(references, list) or any(not isinstance(item, str) or "://" in item for item in references):
        raise ValueError("references must list local paths")
    meta["references"] = references
    return meta


def _load() -> dict:
    path = catalog_path()
    if not path.exists():
        return {"schema": 1, "sources": {}, "roots": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("sources"), dict):
            raise ValueError("Unsupported catalog schema")
        if not isinstance(data.get("roots"), dict):
            raise ValueError("Invalid catalog roots")
        for sid, source in data["sources"].items():
            if (not isinstance(source, dict) or not isinstance(source.get("path"), str)
                    or _hash(source["path"].encode()) != sid or source.get("status") not in
                    {"current", "missing", "unavailable"} or not isinstance(source.get("versions"), dict)
                    or not isinstance(source.get("roots"), list)):
                raise ValueError("Invalid catalog source")
            for version, record in source["versions"].items():
                if (not _HEX.fullmatch(version) or not isinstance(record, dict)
                        or not isinstance(record.get("text"), str) or not isinstance(record.get("observed_at"), str)
                        or _hash(record["text"].encode()) != version
                        or record.get("metadata") != _metadata(record["text"].encode())):
                    raise ValueError("Invalid or corrupted catalog history")
            if source.get("current_hash") is not None and source["current_hash"] not in source["versions"]:
                raise ValueError("Unknown current version")
            if source["status"] == "current" and not source.get("current_hash"):
                raise ValueError("Current source has no valid version")
        return data
    except (OSError, TypeError, KeyError, UnicodeError, yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ValueError(f"Skill catalog is invalid; preserved without overwrite: {exc}") from exc


def _scan(root: Path, *, deadline: float | None = None, budget: dict | None = None) -> tuple[set[str], list[str]]:
    found, errors, visited, pending = set(), [], set(), [root]
    while pending:
        if deadline is not None and time.monotonic() >= deadline:
            errors.append(f"{root}: skill scan time budget exhausted")
            break
        directory = pending.pop()
        try:
            info = directory.stat()
            identity = (info.st_dev, info.st_ino)
            if identity in visited:
                continue
            visited.add(identity)
            if budget is not None:
                budget["directories"] += 1
                if budget["directories"] > AUTO_MAX_DIRECTORIES:
                    raise ValueError("Global skill directory traversal limit reached")
            if len(visited) > 50_000:
                raise ValueError("Skill directory traversal limit reached")
            with os.scandir(directory) as entries:
                for entry in entries:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise ValueError("Skill scan time budget exhausted")
                    if len(found) >= 10_000:
                        raise ValueError("Skill file traversal limit reached")
                    if entry.is_symlink() and not Path(entry.path).exists():
                        errors.append(f"{entry.path}: unavailable symlink target")
                    if entry.is_dir(follow_symlinks=True):
                        if entry.name not in {".git", "node_modules", ".venv", "__pycache__"}:
                            pending.append(Path(entry.path))
                    elif entry.name == "SKILL.md":
                        if budget is not None:
                            budget["files"] += 1
                            if budget["files"] > AUTO_MAX_FILES:
                                raise ValueError("Global skill file traversal limit reached")
                        found.add(str(Path(entry.path).resolve()))
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(f"{directory}: {exc}")
    return found, sorted(errors)


def _summary(data: dict) -> dict:
    sources = data["sources"]
    counts = {state: sum(s["status"] == state for s in sources.values())
              for state in ("current", "missing", "unavailable")}
    names, hashes = {}, {}
    for sid, source in sources.items():
        version = source.get("current_hash")
        if version:
            names.setdefault(source["versions"][version]["metadata"]["name"].lower(), []).append(sid)
            hashes.setdefault(version, []).append(sid)
    return {"available": catalog_path().is_file(), "schema": 1, "path": str(catalog_path()),
            "sources": len(sources), "versions": sum(len(s["versions"]) for s in sources.values()), **counts,
            "name_conflicts": {n: sorted(ids) for n, ids in sorted(names.items())
                               if len({sources[sid]["current_hash"] for sid in ids}) > 1},
            "repeated_names": {n: sorted(ids) for n, ids in sorted(names.items()) if len(ids) > 1},
            "content_duplicates": {h: sorted(ids) for h, ids in sorted(hashes.items()) if len(ids) > 1},
            "roots": data["roots"]}


def _default_roots() -> list[str]:
    return [str(Path.home() / ".agents/skills"), str(Path.home() / ".codex/skills")]


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True  # Permission errors and unknown platforms fail closed.


def _safe_refresh_path(path: Path) -> None:
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Automatic skill refresh must not use redirected paths")
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("Automatic skill refresh requires regular, unaliased files")


@contextmanager
def _guard(path: Path):
    """Nonblocking process lock, released by the OS if a refresher exits or crashes."""
    _safe_refresh_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Unsafe skill refresh guard")
        try:
            if os.name == "nt":
                import msvcrt
                if not info.st_size:
                    os.write(fd, b"0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Skill catalog refresh already locked; no data changed") from exc
        yield
    finally:
        os.close(fd)


def _catalog_identity() -> list[int] | None:
    try:
        info = catalog_path().stat()
        return [info.st_ino, info.st_size, info.st_mtime_ns]
    except FileNotFoundError:
        return None


def refresh_status() -> dict:
    """Read the bounded last-attempt receipt; never refresh as a side effect."""
    path = catalog_path().with_name("refresh.json")
    if not path.exists():
        return {"state": "never", "local_only": True}
    try:
        _safe_refresh_path(path)
        if path.stat().st_size > 65536:
            raise ValueError("Oversized refresh receipt")
        result = json.loads(path.read_text())
        if (not isinstance(result, dict) or result.get("schema") != 1
                or result.get("state") not in {"refreshed", "partial", "failed", "busy"}
                or type(result.get("ok")) is not bool
                or type(result.get("attempted_epoch")) not in (int, float)
                or not math.isfinite(result["attempted_epoch"])):
            raise ValueError("Invalid refresh receipt")
        return result
    except (OSError, ValueError) as exc:
        return {"state": "failed", "ok": False, "local_only": True, "error": str(exc)[:500]}


def _save_refresh(result: dict) -> None:
    path = catalog_path().with_name("refresh.json")
    _safe_refresh_path(path)
    fd, temporary = tempfile.mkstemp(prefix="refresh-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(result, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def ensure_catalog_refresh(*, allow_write: bool = False, force: bool = False,
                           min_interval_seconds: float = AUTO_REFRESH_SECONDS) -> dict:
    """Refresh local instructions at writable lifecycle boundaries, never in read tools.

    The shared receipt debounces all processes. Scan/read errors remain partial or
    failed on repeated calls; the interval is not a claim that source bytes stayed
    current. Exact skill delivery still rechecks source hashes.
    """
    if (type(allow_write) is not bool or type(force) is not bool
            or type(min_interval_seconds) not in (int, float)
            or not math.isfinite(min_interval_seconds) or min_interval_seconds < 0):
        raise ValueError("Invalid automatic refresh options")
    if not allow_write:
        return {"state": "read_only", "ok": True, "local_only": True, "debounced": False}
    if os.environ.get("CARTOGRAPH_SKILL_AUTO_REFRESH", "1") == "0":
        return {"state": "disabled", "ok": True, "local_only": True, "debounced": False,
                "reason": "managed_catalog_opt_out"}
    result = {"schema": 1, "state": "failed", "ok": False, "local_only": True,
              "debounced": False, "attempted_at": datetime.now(timezone.utc).isoformat(),
              "attempted_epoch": time.time()}
    try:
        target = catalog_path()
        _safe_refresh_path(target)
        with _guard(target.with_name("refresh.guard")):
            try:
                data = _load()  # Never hide corruption behind a recent success receipt.
                roots = sorted(set(data["roots"]) | {str(Path(p).resolve()) for p in _default_roots() if Path(p).is_dir()})
                if len(roots) > AUTO_MAX_ROOTS:
                    raise ValueError("Automatic refresh root limit reached")
                fingerprint = _hash(json.dumps(roots).encode())
                previous = refresh_status()
                elapsed = time.time() - previous.get("attempted_epoch", 0)
                if (not force and 0 <= elapsed < min_interval_seconds
                        and previous.get("roots_fingerprint") == fingerprint
                        and previous.get("catalog_identity") == _catalog_identity()):
                    return {**previous, "state": "fresh" if previous.get("ok") else previous.get("state", "failed"),
                            "debounced": True}
                summary = sync_catalog(roots, max_seconds=AUTO_SCAN_SECONDS)
                result.update({key: summary[key] for key in
                               ("sources", "versions", "current", "missing", "unavailable", "changed", "sources_added", "versions_added")})
                result.update(state="partial" if summary["errors"] else "refreshed", ok=not summary["errors"],
                              errors=[str(error)[:500] for error in summary["errors"][:20]],
                              errors_omitted=max(0, len(summary["errors"]) - 20),
                              roots_fingerprint=fingerprint, roots_count=len(roots))
            except (OSError, ValueError, RuntimeError) as exc:
                result.update(error=str(exc)[:500], state="busy" if "locked" in str(exc) else "failed")
            result["catalog_identity"] = _catalog_identity()
            _save_refresh(result)
    except (OSError, ValueError, RuntimeError) as exc:
        result.update(error=str(exc)[:500], state="busy" if "locked" in str(exc) else "failed")
    return result


def sync_catalog(roots: list[str] | None = None, *, max_seconds: float | None = None) -> dict:
    """Append validated local versions atomically; unavailable inputs never erase history."""
    if roots is None:
        roots = _default_roots()
    if max_seconds is not None and (type(max_seconds) not in (int, float) or not math.isfinite(max_seconds) or max_seconds <= 0):
        raise ValueError("max_seconds must be positive")
    deadline = time.monotonic() + max_seconds if max_seconds is not None else None
    budget = {"directories": 0, "files": 0, "bytes": 0} if max_seconds is not None else None
    if not isinstance(roots, list) or any(not isinstance(root, str) or not root for root in roots):
        raise ValueError("roots must be a list of local directory paths")
    selected = sorted({str(Path(root).expanduser().resolve()) for root in roots})
    target = catalog_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_suffix(".lock")
    guard = _guard(target.with_suffix(".guard"))
    guard.__enter__()
    try:
        if lock.exists():
            try:
                pid = int(lock.read_text().strip())
            except (OSError, ValueError):
                pid = 0
            if pid <= 0 or _pid_alive(pid):
                raise ValueError("Skill catalog sync already locked; no data changed")
            lock.unlink()  # Dead owner, under the guard; old unknown locks fail closed.
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(str(os.getpid()))
    except BaseException:
        guard.__exit__(None, None, None)
        raise
    temporary = None
    try:
        data = _load()  # Validate existing history before scanning or replacing anything.
        before = json.dumps(data, sort_keys=True)
        new_sources = new_versions = 0
        errors = []
        observed = set()
        successful = set()
        now = datetime.now(timezone.utc).isoformat()
        for root in selected:
            found, scan_errors = _scan(Path(root), deadline=deadline, budget=budget)
            data["roots"][root] = {"status": "unavailable" if scan_errors else "current", "errors": scan_errors}
            errors.extend(scan_errors)
            seen = set()
            for canonical in sorted(found):
                if deadline is not None and time.monotonic() >= deadline:
                    error = f"{root}: skill read time budget exhausted"
                    scan_errors.append(error)
                    errors.append(error)
                    data["roots"][root]["status"] = "unavailable"
                    break
                if budget is not None and budget["bytes"] + MAX_SKILL_BYTES > AUTO_MAX_BYTES:
                    error = f"{root}: global skill byte budget exhausted"
                    scan_errors.append(error)
                    errors.append(error)
                    data["roots"][root]["status"] = "unavailable"
                    break
                sid = _hash(canonical.encode())
                seen.add(sid)
                observed.add(sid)
                source = data["sources"].get(sid)
                if source is None:
                    source = {"path": canonical, "current_hash": None, "versions": {}, "roots": [],
                              "status": "unavailable"}
                    data["sources"][sid] = source
                    new_sources += 1
                source["roots"] = sorted(set(source["roots"]) | {root})
                try:
                    # Reserve the maximum while reading; refund unused bytes only
                    # after a stable read, including malformed metadata sources.
                    if budget is not None:
                        budget["bytes"] += MAX_SKILL_BYTES
                    raw = _read_regular(Path(canonical))
                    if budget is not None:
                        budget["bytes"] -= MAX_SKILL_BYTES - len(raw)
                    metadata = _metadata(raw)
                    version = _hash(raw)
                    if version not in source["versions"]:
                        source["versions"][version] = {"text": raw.decode("utf-8"), "metadata": metadata,
                                                       "observed_at": now}
                        new_versions += 1
                    source.update(status="current", current_hash=version)
                    successful.add(sid)
                    source.pop("error", None)
                except (OSError, ValueError, UnicodeError, yaml.YAMLError, RecursionError) as exc:
                    if sid not in successful:
                        source.update(status="unavailable", error=str(exc))
                    errors.append(f"{canonical}: {exc}")
            for sid, source in data["sources"].items():
                if root in source["roots"] and sid not in observed:
                    source["status"] = "unavailable" if scan_errors else "missing"
        changed = before != json.dumps(data, sort_keys=True)
        if changed or not target.exists():
            fd, temporary = tempfile.mkstemp(prefix="catalog-", suffix=".tmp", dir=target.parent)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
                json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            temporary = None
        return {**_summary(data), "changed": changed, "sources_added": new_sources,
                "versions_added": new_versions, "errors": errors}
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
        try:
            lock.unlink(missing_ok=True)
        finally:
            guard.__exit__(None, None, None)


def catalog_status() -> dict:
    return {**_summary(_load()), "automatic_refresh": refresh_status()}


def search_skills(query: str, *, limit: int = 5, max_tokens: int = 1000) -> dict:
    """Recommend metadata matches or abstain; exact duplicates become aliases."""
    if not isinstance(query, str) or not 1 <= limit <= 20 or not 200 <= max_tokens <= 50_000:
        raise ValueError("query must be text, limit 1..20, max_tokens 200..50000")
    data = _load()
    names, grouped = {}, {}
    current = [s for s in data["sources"].values() if s["status"] == "current"]
    metadata = [s["versions"][s["current_hash"]]["metadata"] for s in current]
    ranking = dict(zip((s["path"] for s in current), rank_metadata(query, metadata)))
    # Weak incidental matches must not pad strong name/intent recommendations.
    minimum_score = max((score for score, _ in ranking.values()), default=0) * 0.5
    for sid, source in data["sources"].items():
        version = source.get("current_hash")
        if not version:
            continue
        meta = source["versions"][version]["metadata"]
        names.setdefault(meta["name"].lower(), set()).add(version)
        score, reasons = ranking.get(source["path"], (0, []))
        if not score or score < minimum_score:
            continue
        candidate = {"id": sid, "name": meta["name"], "description": meta["description"][:600],
                     "description_truncated": len(meta["description"]) > 600,
                     "version": version, "declared_version": meta.get("declared_version"),
                     "path": source["path"], "status": source["status"], "status_basis": "last_catalog_sync",
                     "source_check": "read_skill", "score": score, "reasons": reasons}
        grouped.setdefault(version, []).append(candidate)
    skills = []
    for version, aliases in grouped.items():
        aliases.sort(key=lambda item: (item["status"] != "current", item["path"], item["id"]))
        primary = dict(aliases[0])
        primary["aliases"] = [{key: item[key] for key in ("id", "path", "status", "status_basis")}
                              for item in aliases[1:]]
        primary["alias_count"] = len(aliases) - 1
        primary["name_conflict"] = len(names[primary["name"].lower()]) > 1
        primary["conflicting_version_count"] = len(names[primary["name"].lower()])
        skills.append(primary)
    from .skill_effectiveness import apply_evidence
    utility_state = apply_evidence(query, skills)
    skills.sort(key=lambda item: ("exact_name" not in item["reasons"], -item["score"],
                                  item["status"] != "current", item["name"], item["id"]))
    out = {"available": catalog_path().is_file(), "skills": skills[:limit], "selection": "none",
           "activation": "manual", "truncated": len(skills) > limit,
           "algorithm_version": ALGORITHM_VERSION, "decision": "no_suitable_skill", "reasons": [],
           "token_estimator": "characters/4", "estimated_tokens": 0}
    if utility_state not in ("no_evidence", "no_matching_evidence"):
        out["utility_state"] = utility_state
    while True:
        out["decision"] = ("recommended" if out["skills"] else
                           "candidates_omitted" if skills else "no_suitable_skill")
        out["reasons"] = (["metadata_evidence_requires_full_read"] if out["skills"] else
                          ["budget_excludes_candidates" if skills else "no_current_source_with_sufficient_evidence"])
        for _ in range(5):
            size = (len(json.dumps(out)) + 3) // 4
            if out["estimated_tokens"] == size:
                break
            out["estimated_tokens"] = size
        if (len(json.dumps(out)) + 3) // 4 <= max_tokens:
            return out
        out["truncated"] = True
        if out["skills"]:
            out["skills"].pop()
        else:
            raise ValueError("Budget too small for catalog metadata")


def read_skill(skill_id: str, version: str | None = None) -> dict:
    """Read immutable stored instructions and independently observe the source now."""
    data = _load()
    source = data["sources"].get(skill_id)
    if source is None:
        raise ValueError("Unknown skill ID")
    selected = version or source.get("current_hash")
    if selected not in source["versions"]:
        raise ValueError("Unknown or unavailable skill version")
    record = source["versions"][selected]
    observation = {"status": "unavailable", "current_hash": None, "observation": "bounded_local_read",
                   "selected_version_matches_source": None, "latest_saved_version_matches_source": None}
    try:
        current = _hash(_read_regular(Path(source["path"])))
        observation.update(status="current" if current == selected else "changed", current_hash=current,
                           selected_version_matches_source=current == selected,
                           latest_saved_version_matches_source=current == source.get("current_hash"))
    except FileNotFoundError:
        observation["status"] = "missing"
    except (OSError, ValueError) as exc:
        observation["error"] = str(exc)
    return {"id": skill_id, "version": selected, "text": record["text"], "metadata": record["metadata"],
            "source": {key: source[key] for key in ("path", "status", "current_hash")},
            "source_observation": observation, "activation": "manual",
            "history": [{"version": key, "declared_version": value["metadata"].get("declared_version"),
                         "observed_at": value["observed_at"]} for key, value in source["versions"].items()]}
