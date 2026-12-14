"""Append-only reviewer reports: hashes do not prove independent execution."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import home
from . import skill_outcomes as outcomes


def assessments_path():
    return home() / "skills" / "assessments.sqlite"


def _connect(write=False):
    path = assessments_path().absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Assessment journal must not use symlinks")
    for target in (path, *(Path(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm"))):
        if target.is_symlink() or (target.exists() and (not target.is_file() or target.stat().st_nlink != 1)):
            raise ValueError("Assessment journal must use regular, unaliased files")
    if not write and not path.exists():
        return None
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path.as_uri() + ("?mode=rwc" if write else "?mode=ro"), uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    if write:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS assessments (seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, record TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS requests (request_id TEXT PRIMARY KEY, payload TEXT NOT NULL, response TEXT NOT NULL)")
        for table in ("assessments", "requests"):
            for operation in ("UPDATE", "DELETE"):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{operation.lower()}_{table} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'append-only journal'); END")
    return db


def _workspace(run):
    root = Path(run["workspace"])
    try:
        info = root.stat()
        if (any(p.is_symlink() for p in (root, *root.parents))
                or not stat.S_ISDIR(info.st_mode)
                or run.get("workspace_identity") != {"device": info.st_dev, "inode": info.st_ino}):
            raise ValueError("Workspace identity changed since skill selection")
    except OSError as exc:
        raise ValueError("Original workspace unavailable") from exc


def assess_skill_run(*, run_id, verdict, reviewer, reason, criteria, evidence, request_id):
    """Record a manual report, without executing commands or changing ranking."""
    for name, value, maximum in (("run_id", run_id, 128), ("reviewer", reviewer, 256),
                                 ("reason", reason, 4096), ("request_id", request_id, 256)):
        outcomes._string(value, name, maximum)
    if verdict not in ("pass", "fail", "inconclusive"):
        raise ValueError("verdict must be pass, fail, or inconclusive")
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 20:
        raise ValueError("criteria must contain 1..20 items")
    names = set()
    for criterion in criteria:
        if not isinstance(criterion, dict) or set(criterion) != {"name", "result", "explanation"}:
            raise ValueError("Each criterion requires only name, result, explanation")
        outcomes._string(criterion["name"], "criterion name", 128)
        outcomes._string(criterion["explanation"], "criterion explanation", 4096)
        if criterion["result"] not in ("pass", "fail", "unknown") or criterion["name"] in names:
            raise ValueError("Criteria require distinct names and pass, fail, or unknown results")
        names.add(criterion["name"])
    if verdict == "pass" and any(c["result"] != "pass" for c in criteria):
        raise ValueError("A pass requires every criterion to pass")
    if not isinstance(evidence, list) or len(evidence) > 5:
        raise ValueError("evidence must contain at most five relative paths")
    for path in evidence:
        outcomes._string(path, "evidence path", 4096)
    if len(set(evidence)) != len(evidence):
        raise ValueError("Evidence paths must be distinct")
    payload = dict(operation="assess", run_id=run_id, verdict=verdict, reviewer=reviewer,
                   reason=reason, criteria=criteria, evidence=evidence)
    db = _connect(True)
    try:
        replay = outcomes._replay(db, request_id, payload)
        if replay is not None:
            db.rollback()
            return replay
        run = outcomes.read_skill_run(run_id)
        if run["stage"] != "outcome":
            raise ValueError("Assessment requires a terminal outcome")
        _workspace(run)
        outcome_event = run["events"][-1]
        original = outcome_event.get("evidence", [])
        observations = []
        for artifact in original:
            try:
                current = outcomes._evidence(run["workspace"], [artifact["path"]], run["workspace_identity"])[0]
                observations.append(dict(path=artifact["path"], recorded_sha256=artifact["sha256"],
                                         current=current, status="unchanged" if current["sha256"] == artifact["sha256"] else "changed"))
            except ValueError as exc:
                observations.append(dict(path=artifact["path"], recorded_sha256=artifact["sha256"],
                                         current=None, status="unavailable", error=str(exc)))
        current_evidence = outcomes._evidence(run["workspace"], evidence, run["workspace_identity"])
        _workspace(run)
        if verdict == "pass" and (not original or any(o["status"] != "unchanged" for o in observations)):
            raise ValueError("A pass requires unchanged original outcome artifacts")
        response = dict(assessment_id=uuid.uuid4().hex, run_id=run_id,
                        skill_id=run["skill_id"], version=run["version"],
                        workspace=run["workspace"], workspace_identity=run["workspace_identity"],
                        observed_at=datetime.now(timezone.utc).isoformat(), verdict=verdict,
                        reviewer=reviewer, reviewer_identity="caller_supplied_unverified",
                        independence="unverified", qualification="manual_reviewer_report",
                        assessment="reviewer_reported", execution_verified=False,
                        recommendation_authority="none", reason=reason, criteria=criteria,
                        original_outcome=outcome_event,
                        original_outcome_sha256=hashlib.sha256(outcomes._json(outcome_event).encode()).hexdigest(),
                        original_artifact_observations=observations, assessment_evidence=current_evidence,
                        retry_semantics="Retries replay the original report and historical observations")
        db.execute("INSERT INTO assessments(run_id,record) VALUES (?,?)", (run_id, outcomes._json(response)))
        outcomes._save_request(db, request_id, payload, response)
        db.commit()
        return response
    finally:
        db.close()


def read_skill_assessments(run_id, limit=20):
    outcomes._string(run_id, "run_id", 128)
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be 1..50")
    outcomes.read_skill_run(run_id)
    db = _connect()
    try:
        records, counts = [], {}
        if db is not None:
            records = [json.loads(row[0]) for row in db.execute(
                "SELECT record FROM assessments WHERE run_id=? ORDER BY seq DESC LIMIT ?", (run_id, limit))]
            counts = dict(db.execute("SELECT json_extract(record,'$.verdict'),count(*) FROM assessments WHERE run_id=? GROUP BY json_extract(record,'$.verdict')", (run_id,)).fetchall())
        return dict(run_id=run_id, assessments=records, total=sum(counts.values()),
                    reported_verdicts=counts, assessment="reviewer_reported", independence="unverified")
    finally:
        if db is not None:
            db.close()
