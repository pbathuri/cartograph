"""Bounded read-only queries over explicitly published, versioned lineage assertions."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import sqlite3

from .graph_queries import _bounds, _offset, _packet, _revision, _selection, _text
from .lineage_store import lineage_path, lineage_revision, provenance_status
from .storage import Store

RELATIONS = ("PRODUCES_ARTIFACT", "CONSUMES_SCHEMA", "TESTS_SYMBOL")
MAX_PROVENANCE_BYTES = 8 * 1024 * 1024


def _open(path):
    connection = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _project(store, project):
    project = _text(project, "project")
    with Store(store.path, read_only=True).cursor() as db:
        if not db.execute("SELECT 1 FROM projects WHERE name=?", (project,)).fetchone():
            raise ValueError("Exact indexed project not found")
    return project


def _revisions(store):
    graph, lineage = _revision(store.path), lineage_revision(store)
    combined = hashlib.sha256(json.dumps([graph, lineage]).encode()).hexdigest()
    return graph, lineage, combined


def _record(store, row, *, full=False, remaining=MAX_PROVENANCE_BYTES):
    payload = json.loads(row["payload"])
    freshness = provenance_status(store, payload, max_bytes=remaining)
    payload.update(assertion_id=row["id"], assertion_key=row["assertion_key"], relation=row["relation"],
                   manifest_id=row["manifest_id"], manifest_revision=row["content_hash"],
                   historical=not bool(row["active"]), provenance_status=freshness)
    if not full:
        payload["evidence"] = [{key: value for key, value in evidence.items() if key != "quote"}
                               for evidence in payload["evidence"]]
        payload["expand_with"] = {"tool": "lineage_evidence", "assertion_id": row["id"],
                                   "project": payload["source"]["project"]}
    return payload, freshness.get("checked_bytes", 0)


_SELECT = ("SELECT a.*,v.manifest_id,v.content_hash,CASE WHEN h.version_id=v.id THEN 1 ELSE 0 END AS active "
           "FROM assertions a JOIN manifest_versions v ON v.id=a.version_id "
           "LEFT JOIN manifest_heads h ON h.manifest_id=v.manifest_id ")


def lineage_query(store: Store, project: str, *, relations=None, direction="both",
                  resource_project=None, resource_path=None, resource_scope="project", include_history=False,
                  limit=20, cursor=None, max_tokens=4000) -> dict:
    """Inventory declarations, not runtime dependencies, executed tests or completeness of extraction."""
    _bounds(limit, max_tokens)
    project = _project(store, project)
    if direction not in {"both", "incoming", "outgoing"}:
        raise ValueError("direction must be both, incoming or outgoing")
    if type(include_history) is not bool:
        raise ValueError("include_history must be boolean")
    if resource_scope not in {"project", "repository"}:
        raise ValueError("resource_scope must be project or repository")
    selected = _selection(relations, RELATIONS)
    if (resource_project is None) != (resource_path is None):
        raise ValueError("resource_project and resource_path must be supplied together")
    if resource_project is not None:
        resource_project = _project(store, resource_project)
        resource_path = _text(resource_path, "resource_path")
    graph_rev, lineage_rev, revision = _revisions(store)
    scope = dict(query="lineage_query", project=project, relations=list(selected), direction=direction,
                 resource_project=resource_project, resource_path=resource_path, resource_scope=resource_scope,
                 include_history=include_history)
    scope_hash = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    offset = _offset(cursor, scope_hash, revision)
    items, matched, consumed = [], 0, 0
    if lineage_rev != "absent":
        endpoint = {"both": "(a.source_project=? OR a.target_project=?)",
                    "incoming": "a.target_project=?", "outgoing": "a.source_project=?"}[direction]
        args = ([project, project] if direction == "both" else [project]) + list(selected)
        where = "WHERE " + endpoint + " AND a.relation IN (" + ",".join("?" for _ in selected) + ")"
        if not include_history:
            where += " AND h.version_id=v.id"
        if resource_project is not None:
            where += " AND a.target_project=? AND a.target_path=?"
            args += [resource_project, resource_path]
            where += " AND coalesce(json_extract(a.payload,'$.target.scope'),'project')=?"
            args += [resource_scope]
        with closing(_open(lineage_path(store))) as db:
            db.execute("BEGIN")
            matched = db.execute("SELECT count(*) FROM (" + _SELECT + where + ")", args).fetchone()[0]
            rows = db.execute(_SELECT + where + " ORDER BY a.id LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
            for row in rows:
                item, checked = _record(store, row, remaining=max(0, MAX_PROVENANCE_BYTES-consumed))
                consumed += checked
                items.append(item)
    if offset > matched:
        raise ValueError("Cursor exceeds lineage results")
    result = _packet(scope, revision, offset, matched, items, max_tokens, extra={
        "revision_kind": "graph_and_lineage_file_stat", "corpus_revision": graph_rev,
        "lineage_revision": lineage_rev, "lineage_state": "unpopulated" if lineage_rev == "absent" else "published",
        "assertion_semantics": "explicit_declarations_with_source_evidence_not_runtime_verification",
        "extraction_completeness": "unknown; only explicitly published assertions are inventoried",
        "provenance_read_budget": MAX_PROVENANCE_BYTES})
    if _revisions(store) != (graph_rev, lineage_rev, revision):
        raise ValueError("Graph or lineage changed during query; restart pagination")
    return result


def lineage_evidence(store: Store, assertion_id: int, *, project: str, max_tokens=4000) -> dict:
    """Read immutable source excerpts even for a superseded assertion revision."""
    _bounds(1, max_tokens)
    # Immutable evidence remains readable under its recorded endpoint names even
    # when a project registration is later renamed or removed. This is scope
    # validation, not authorization to read arbitrary paths or current projects.
    project = _text(project, "project")
    if type(assertion_id) is not int or not 1 <= assertion_id < 2**63:
        raise ValueError("assertion_id must be a positive integer")
    revisions = _revisions(store)
    if revisions[1] == "absent":
        raise ValueError("No lineage assertions published")
    with closing(_open(lineage_path(store))) as db:
        row = db.execute(_SELECT + "WHERE a.id=? AND (a.source_project=? OR a.target_project=?)",
                         (assertion_id, project, project)).fetchone()
        if row is None:
            raise ValueError("Assertion not found in exact project scope")
        result, _ = _record(store, row, full=True)
    originals = [len(item["quote"]) for item in result["evidence"]]
    result.update(corpus_revision=revisions[0], lineage_revision=revisions[1],
                  token_estimator="characters/4", estimated_tokens=0)
    while True:
        omitted = sum(originals)-sum(len(e["quote"]) for e in result["evidence"])
        result["receipt"] = {"scope": "recorded_assertion_evidence", "text_truncated": omitted > 0,
                             "omitted_chars": omitted, "complete_within_recorded_evidence": omitted == 0,
                             "runtime_verified": False}
        while result["estimated_tokens"] != (len(json.dumps(result))+3)//4:
            result["estimated_tokens"] = (len(json.dumps(result))+3)//4
        if result["estimated_tokens"] <= max_tokens:
            break
        longest = max(result["evidence"], key=lambda e: len(e["quote"]))
        if not longest["quote"]:
            raise ValueError("Budget cannot fit lineage evidence metadata; increase max_tokens")
        longest["quote"] = longest["quote"][:len(longest["quote"])//2]
    if _revisions(store) != revisions:
        raise ValueError("Graph or lineage changed during evidence read; retry")
    return result
