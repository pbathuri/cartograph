"""Append-only, agent-reported skill applications; hashes are observations, not proof."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import skill_catalog
from .config import home
from .platform_support import require_secure_file_ops


def outcomes_path() -> Path:
    return home() / "skills" / "outcomes.sqlite"


def _string(value, name, maximum=4096):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise ValueError(f"{name} must be a nonempty string of at most {maximum} characters")
    return value


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _safe_path(path=None):
    path = (outcomes_path() if path is None else path).absolute()
    # Refuse redirected directories and all hardlinks, including unanticipated DB names.
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Outcome journal must not use symlinks")
    if path.exists():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Outcome journal must be a regular, unaliased file")
    # Sidecars are SQLite write targets too.
    for suffix in ("-journal", "-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and (not sidecar.is_file() or sidecar.stat().st_nlink != 1)):
            raise ValueError("Unsafe outcome journal sidecar")
    return path


def _connect(write=False):
    path = _safe_path()
    if not write and not path.exists():
        return None
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path.as_uri() + ("?mode=rwc" if write else "?mode=ro"), uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    if write:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, event TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS requests (request_id TEXT PRIMARY KEY, payload TEXT NOT NULL, response TEXT NOT NULL)")
        for table in ("runs", "events", "requests"):
            for operation in ("UPDATE", "DELETE"):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{operation.lower()}_{table} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'append-only journal'); END")
    return db


def _request_key(request_id, payload):
    return _json([payload["operation"], payload.get("run_id"), request_id])


def _replay(db, request_id, payload):
    # Another writer may have created the database file but not yet committed
    # its first schema. The serialized write path rechecks replay after that commit.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='requests'").fetchone():
        return None
    key = _request_key(request_id, payload)
    row = db.execute("SELECT payload,response FROM requests WHERE request_id=?", (key,)).fetchone()
    if row:
        if row["payload"] != _json(payload):
            raise ValueError("request_id already used with a different payload")
        return json.loads(row["response"])
    return None


def _save_request(db, request_id, payload, response):
    db.execute("INSERT INTO requests VALUES (?,?,?)", (_request_key(request_id, payload), _json(payload), _json(response)))


def _event(db, run_id, stage, **fields):
    event = {"stage": stage, "observed_at": datetime.now(timezone.utc).isoformat(),
             "assessment": "agent_reported", **fields}
    db.execute("INSERT INTO events(run_id,event) VALUES (?,?)", (run_id, _json(event)))


def _run(db, run_id):
    row = db.execute("SELECT snapshot FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown skill run")
    saved = json.loads(row["snapshot"])
    events = [json.loads(row[0]) for row in db.execute("SELECT event FROM events WHERE run_id=? ORDER BY seq", (run_id,))]
    return {key: value for key, value in saved.items() if key != "skill"} | {
        "events": events, "stage": events[-1]["stage"],
        "outcome": events[-1].get("outcome"), "assessment": "agent_reported"}


def _current(skill_id, version):
    skill = skill_catalog.read_skill(skill_id, version)
    if (skill["version"] != version or skill["source"]["current_hash"] != version
            or skill["source"]["status"] != "current"
            or skill["source_observation"]["selected_version_matches_source"] is not True):
        raise ValueError("Exact selected skill version is not current at its source")
    return skill


def begin_skill(*, goal, skill_id, version, workspace, reason, request_id):
    """Explicitly select and deliver exact instructions, without executing them."""
    for key, value, maximum in (("goal", goal, 4096), ("skill_id", skill_id, 128),
                                ("version", version, 128), ("workspace", workspace, 4096),
                                ("reason", reason, 4096), ("request_id", request_id, 256)):
        _string(value, key, maximum)
    root = Path(workspace)
    if not root.is_absolute():
        raise ValueError("workspace must be an existing absolute directory")
    payload = dict(operation="begin", goal=goal, skill_id=skill_id, version=version, workspace=workspace, reason=reason)
    # Replay before checking sources: retries remain valid after files change.
    existing = _connect()
    if existing is not None:
        try:
            replay = _replay(existing, request_id, payload)
            if replay is not None:
                return replay
        finally:
            existing.close()
    if not root.is_dir():
        raise ValueError("workspace must be an existing absolute directory")
    skill = _current(skill_id, version)
    discovery = skill_catalog.search_skills(goal)
    recommended_ids = sorted({item["id"] for item in discovery["skills"]})
    db = _connect(True)
    try:
        replay = _replay(db, request_id, payload)
        if replay is not None:
            db.rollback()
            return replay
        skill = _current(skill_id, version)
        run_id = uuid.uuid4().hex
        resolved_root = root.resolve(strict=True)
        root_info = resolved_root.stat()
        if not stat.S_ISDIR(root_info.st_mode):
            raise ValueError("workspace must be an existing absolute directory")
        workspace_identity = {"device": root_info.st_dev, "inode": root_info.st_ino}
        delivered_at = datetime.now(timezone.utc).isoformat()
        skill["source_observation"].update(observed_at=delivered_at, scope="original_delivery")
        delivery_receipt = {
            "delivered_at": delivered_at, "observation_scope": "original_delivery",
            "retry_semantics": "Retries replay this original delivery and historical source observation; no fresh source check is claimed",
            "assessment": "instructions_delivered_not_understanding_or_execution_verification",
        }
        snapshot = dict(run_id=run_id, goal=goal, skill_id=skill_id, version=version,
                        workspace=str(resolved_root), workspace_identity=workspace_identity,
                        delivery_receipt=delivery_receipt, reason=reason, source_path=skill["source"]["path"],
                        recommended_ids=recommended_ids, recommended=skill_id in recommended_ids,
                        recommendation_algorithm=discovery.get("algorithm_version", "catalog_metadata_search"),
                        recommendation_authority="none", skill=skill)
        db.execute("INSERT INTO runs VALUES (?,?)", (run_id, _json(snapshot)))
        _event(db, run_id, "selected")
        _event(db, run_id, "instructions_delivered", observation="Instructions delivered; understanding and execution not verified")
        response = dict(run_id=run_id, skill=skill, delivery_receipt=delivery_receipt, run=_run(db, run_id))
        _save_request(db, request_id, payload, response)
        db.commit()
        return response
    finally:
        db.close()


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _evidence(workspace, paths, workspace_identity):
    result, total = [], 0
    root = Path(workspace)
    for name in paths:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError("Evidence paths must be relative within the workspace")
        require_secure_file_ops("Artifact evidence observation")
        descriptors = []
        try:
            # Pin each directory descriptor, rejecting symlinks on every component.
            # A concurrent rename cannot redirect subsequent opens outside this tree.
            directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
            descriptors.append(directory)
            for component in root.parts[1:]:
                directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                descriptors.append(directory)
            root_info = os.fstat(directory)
            if workspace_identity != {"device": root_info.st_dev, "inode": root_info.st_ino}:
                raise ValueError("Workspace identity changed since skill selection")
            for component in relative.parts[:-1]:
                directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                descriptors.append(directory)
            before = os.stat(relative.name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or before.st_size > 2 * 1024 * 1024 or before.st_nlink != 1:
                raise ValueError("Evidence must be an unaliased regular file of at most 2 MiB")
            if total + before.st_size > 8 * 1024 * 1024:
                raise ValueError("Evidence exceeds 8 MiB total")
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                    raise ValueError("Evidence must be an unaliased regular file")
                raw = stream.read(2 * 1024 * 1024 + 1)
                after = os.fstat(stream.fileno())
            if (_file_identity(before) != _file_identity(opened)
                    or _file_identity(opened) != _file_identity(after) or len(raw) > 2 * 1024 * 1024):
                raise ValueError("Evidence changed during observation or exceeded its size bound")
        except OSError as exc:
            raise ValueError(f"Evidence unavailable: {name}") from exc
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)
        total += len(raw)
        if total > 8 * 1024 * 1024:
            raise ValueError("Evidence exceeds 8 MiB total")
        result.append(dict(path=name, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw),
                           observation="bounded_file_hash_not_execution_verification"))
    return result


def record_skill(run_id, *, stage, summary, request_id, evidence=None, outcome=None):
    _string(run_id, "run_id", 128)
    _string(summary, "summary")
    _string(request_id, "request_id", 256)
    if stage not in ("applied", "outcome"):
        raise ValueError("stage must be applied or outcome")
    if stage == "applied" and (len(summary.strip()) < 12 or len(summary.split()) < 3):
        raise ValueError("Applied summary must describe how instructions were used")
    if (stage == "outcome" and outcome not in ("succeeded", "failed", "abandoned")) or (stage == "applied" and outcome is not None):
        raise ValueError("outcome must be succeeded, failed, or abandoned for an outcome event")
    paths = [] if evidence is None else evidence
    if not isinstance(paths, list) or len(paths) > 5:
        raise ValueError("evidence must contain at most five relative paths")
    for path in paths:
        _string(path, "evidence path", 4096)
    if len(set(paths)) != len(paths):
        raise ValueError("Evidence paths must be distinct")
    payload = dict(operation="record", run_id=run_id, stage=stage, summary=summary, evidence=paths, outcome=outcome)
    if not _safe_path().exists():
        raise ValueError("Unknown skill run")
    db = _connect(True)
    try:
        replay = _replay(db, request_id, payload)
        if replay is not None:
            db.rollback()
            return replay
        run = _run(db, run_id)
        if run["stage"] == "outcome" or (stage == "applied" and run["stage"] != "instructions_delivered"):
            raise ValueError("Illegal skill run transition")
        if stage == "outcome" and outcome != "abandoned" and run["stage"] != "applied":
            raise ValueError("A succeeded or failed outcome requires an applied event")
        if stage == "applied":
            _current(run["skill_id"], run["version"])
        artifacts = _evidence(run["workspace"], paths, run.get("workspace_identity"))
        if outcome == "succeeded" and not artifacts:
            raise ValueError("A succeeded outcome requires at least one evidence file")
        _event(db, run_id, stage, summary=summary, evidence=artifacts, outcome=outcome)
        response = _run(db, run_id)
        _save_request(db, request_id, payload, response)
        db.commit()
        return response
    finally:
        db.close()


def read_skill_run(run_id):
    _string(run_id, "run_id", 128)
    db = _connect()
    if db is None:
        raise ValueError("Unknown skill run")
    try:
        return _run(db, run_id)
    finally:
        db.close()


def list_skill_runs(skill_id=None, limit=20, offset=0):
    if skill_id is not None:
        _string(skill_id, "skill_id", 128)
    if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or not 0 <= offset <= 1000000:
        raise ValueError("limit must be 1..50 and offset 0..1000000")
    db = _connect()
    if db is None:
        return dict(runs=[], total=0, reported_outcomes={}, assessment="agent_reported")
    try:
        # Filter and paginate in SQLite so historical instructions are never loaded by listing.
        where = " WHERE json_extract(snapshot,'$.skill_id')=?" if skill_id is not None else ""
        args = (skill_id,) if skill_id is not None else ()
        total = db.execute("SELECT count(*) FROM runs" + where, args).fetchone()[0]
        rows = db.execute("SELECT run_id FROM runs" + where + " ORDER BY rowid DESC LIMIT ? OFFSET ?", (*args, limit, offset))
        runs = []
        for row in rows:
            run = _run(db, row[0])
            runs.append({key: run[key] for key in ("run_id", "skill_id", "version", "source_path", "stage", "outcome", "recommended")})
        counts = dict(db.execute("SELECT json_extract(event,'$.outcome'),count(*) FROM events JOIN runs USING(run_id) WHERE json_extract(event,'$.stage')='outcome'" + (" AND json_extract(snapshot,'$.skill_id')=?" if skill_id else "") + " GROUP BY json_extract(event,'$.outcome')", args).fetchall())
        return dict(runs=runs, total=total, reported_outcomes=counts, assessment="agent_reported")
    finally:
        db.close()
