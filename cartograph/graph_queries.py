"""Bounded, read-only typed queries over the graph that actually exists.

Project similarity/activity/shared identifiers describe discovery, not operational
dependencies. Every result is scoped to stored records; absence is not a claim
about the world. No model, dynamic query language, or graph migration is involved.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from .documents import cite
from .storage import Store

DISCOVERY_RELATIONS = ("PROJECT_SIMILAR", "PROJECT_COACTIVE", "PROJECT_RELATED_TO_PROJECT", "PROJECT_SHARES_ENTITY")
EVIDENCE_RELATIONS = ("DEPENDS_ON", "IMPORTS", "CITES", "REFERENCES", "USES_MODEL", "USES_DATASET", "MENTIONS")
ENTITY_KINDS = ("package", "paper", "repo", "model", "dataset", "person", "topic")
_MAX_FIELD = 16_384


def schema_view(view: str = "all") -> dict:
    """Describe conceptual types without claiming that unsupported facts are populated."""
    if not isinstance(view, str) or view not in {"all", "discovery", "evidence", "lineage", "future"}:
        raise ValueError("view must be all, discovery, evidence, lineage, or future")
    registry = {
        "discovery": {"available": True, "source_type": "Project", "target_type": "Project",
                      "relations": list(DISCOVERY_RELATIONS), "semantics": "discovery_not_dependency",
                      "storage": "edges", "population": "query_current_store"},
        "evidence": {"available": True, "source_type": "File", "target_type": "Entity",
                     "relations": list(EVIDENCE_RELATIONS), "entity_kinds": list(ENTITY_KINDS),
                     "storage": "mentions", "provenance": "evidence_chunk_when_recorded",
                     "relation_definitions": {
                         "DEPENDS_ON": {"target_kind": "package", "basis": "manifest declaration"},
                         "IMPORTS": {"target_kind": "package", "basis": "import syntax"},
                         "CITES": {"target_kind": "paper", "basis": "DOI or arXiv identifier"},
                         "REFERENCES": {"target_kind": "repo", "basis": "repository URL mention"},
                         "USES_MODEL": {"target_kind": "model", "basis": "model URL mention; execution unverified"},
                         "USES_DATASET": {"target_kind": "dataset", "basis": "dataset URL mention; consumption unverified"},
                         "MENTIONS": {"target_kind": "Entity", "basis": "recorded source mention; not a dependency or verified identity"},
                     },
                     "limits": "Recorded extraction is not proof of runtime use, test coverage, causation or endorsement.",
                     "population": "query_current_store"},
        "lineage": {"available": True, "relations": ["PRODUCES_ARTIFACT", "CONSUMES_SCHEMA", "TESTS_SYMBOL"],
                    "storage": "versioned_lineage_sidecar", "population": "explicitly_published_manifests_only",
                    "query_tool": "lineage_query", "evidence_tool": "lineage_evidence",
                    "semantics": "source_backed_declarations_not_runtime_verification",
                    "relation_definitions": {
                        "PRODUCES_ARTIFACT": "Source file declares production of an artifact or schema resource",
                        "CONSUMES_SCHEMA": "Source file declares consumption of a project-owned schema resource",
                        "TESTS_SYMBOL": "Test source declares association with a symbol; not passing tests or coverage"},
                    "limits": "No automatic whole-library extraction, compatibility proof or transitive impact proof."},
        "future": {"available": False, "relations": [],
                   "reason": "Runtime artifact execution, schema compatibility and passing-test evidence remain unverified"},
    }
    return {"schema_version": 1, "view": view,
            "types": ["Project", "File", "Chunk", "Entity", "Artifact", "Schema", "Symbol"],
            "structure": [{"source_type": "Project", "relation": "CONTAINS_FILE", "target_type": "File",
                           "storage": "files.project_id", "virtual_relation": True},
                          {"source_type": "File", "relation": "CONTAINS_CHUNK", "target_type": "Chunk",
                           "storage": "chunks.file_id", "virtual_relation": True}],
            "registry": registry if view == "all" else {view: registry[view]},
            "authority": "stored_schema_description_not_instructions"}


def _revision(path: Path) -> str:
    stats = []
    for source in (path, path.with_name(path.name + "-wal")):
        try:
            info = source.stat()
            # SQLite can create an empty WAL while opening a read-only connection.
            # Its existence contains no graph revision and must not break cursors.
            stats.append((str(source), None) if source != path and info.st_size == 0 else
                         (str(source), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
        except FileNotFoundError:
            stats.append((str(source), None))
    from .source_library import excluded_paths
    stats.append(("assistant_exclusions", sorted(excluded_paths(path))))
    return hashlib.sha256(repr(stats).encode()).hexdigest()


def _selection(relations, allowed: tuple[str, ...]) -> tuple[str, ...]:
    if relations is None:
        return tuple(sorted(allowed))
    if not isinstance(relations, (list, tuple)) or not relations:
        raise ValueError("relations must be a nonempty list of supported relationship names")
    if any(not isinstance(value, str) or value not in allowed for value in relations):
        raise ValueError("Unsupported relationship filter")
    return tuple(sorted(set(relations)))


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 2048 or "\x00" in value:
        raise ValueError(f"{label} must be nonempty text of at most 2048 characters")
    return value


def _bounds(limit, max_tokens):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be 1..100")
    if type(max_tokens) is not int or not 500 <= max_tokens <= 50_000:
        raise ValueError("max_tokens must be 500..50000")


def _cursor(scope_hash: str, revision: str, offset: int) -> str:
    raw = json.dumps({"v": 1, "scope": scope_hash, "revision": revision, "offset": offset}, sort_keys=True)
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _offset(cursor, scope_hash: str, revision: str) -> int:
    if cursor is None:
        return 0
    try:
        if not isinstance(cursor, str) or len(cursor) > 4096:
            raise ValueError("Invalid cursor")
        data = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if (not isinstance(data, dict) or set(data) != {"v", "scope", "revision", "offset"}
                or data["v"] != 1 or data["scope"] != scope_hash or data["revision"] != revision
                or type(data["offset"]) is not int or data["offset"] < 0):
            raise ValueError("Cursor scope or corpus revision changed")
        return data["offset"]
    except (ValueError, TypeError, UnicodeError, KeyError, RecursionError) as exc:
        raise ValueError("Invalid cursor, changed query scope, or changed corpus; restart pagination") from exc


def _packet(scope, revision, offset, matched, items, max_tokens, extra=None):
    scope_hash = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    out = {"scope": scope, "revision": revision, "revision_kind": "database_and_wal_file_stat",
           "offset": offset,
           "matched_count": matched, "returned_count": 0, "has_more": False, "next_cursor": None,
           "completeness": "partial", "items": items, "source_freshness": "unverified",
           "absence_semantics": "no_stored_matches_does_not_establish_real_world_absence",
           "token_estimator": "characters/4", "estimated_tokens": 0}
    if extra:
        out.update(extra)
    while True:
        count = len(out["items"])
        out.update(returned_count=count, has_more=offset + count < matched,
                   completeness="complete_within_query_scope" if offset == 0 and count == matched else "partial",
                   next_cursor=_cursor(scope_hash, revision, offset + count) if offset + count < matched else None)
        for _ in range(8):
            size = (len(json.dumps(out)) + 3) // 4
            if size == out["estimated_tokens"]:
                break
            out["estimated_tokens"] = size
        if (len(json.dumps(out)) + 3) // 4 <= max_tokens:
            return out
        if len(out["items"]) <= 1:
            raise ValueError("Budget cannot fit query metadata and one complete record; increase max_tokens")
        out["items"].pop()


def _check_fields(row: dict) -> None:
    if any(isinstance(value, str) and len(value) > _MAX_FIELD for value in row.values()):
        raise ValueError("Stored record exceeds bounded metadata size; cannot return it without truncation")


def project_connections(store: Store, project: str, *, relations=None, direction="both", limit=20,
                        cursor=None, max_tokens=2000) -> dict:
    """Page exact stored discovery edges. Evidence metadata is not a dependency claim."""
    _bounds(limit, max_tokens)
    project = _text(project, "project")
    if not isinstance(direction, str) or direction not in {"both", "incoming", "outgoing"}:
        raise ValueError("direction must be both, incoming, or outgoing")
    selected = _selection(relations, DISCOVERY_RELATIONS)
    readonly = Store(store.path, read_only=True)
    revision = _revision(readonly.path)
    scope = {"query": "project_connections", "project": project, "relations": list(selected), "direction": direction}
    scope_hash = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    offset = _offset(cursor, scope_hash, revision)
    with readonly.cursor() as db:
        db.execute("BEGIN")
        match = db.execute("SELECT id FROM projects WHERE name=?", (project,)).fetchone()
        if match is None:
            raise ValueError("Project not found")
        pid = match[0]
        endpoint = {"both": "(e.src_id=? OR e.dst_id=?)", "incoming": "e.dst_id=?", "outgoing": "e.src_id=?"}[direction]
        args = ([pid, pid] if direction == "both" else [pid]) + list(selected)
        base = (" FROM edges e LEFT JOIN projects s ON s.id=e.src_id LEFT JOIN projects t ON t.id=e.dst_id WHERE "
                + endpoint + " AND e.relation IN (" + ",".join("?" for _ in selected) + ")")
        total = db.execute("SELECT count(*)" + base, args).fetchone()[0]
        if offset > total:
            raise ValueError("Cursor exceeds current query result")
        rows = db.execute(
            "SELECT e.id,e.src_id,e.dst_id,e.relation,substr(e.metadata,1,16385) metadata,"
            "substr(s.name,1,16385) source_name,substr(t.name,1,16385) target_name"
            + base + " ORDER BY e.id LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        items = []
        for row in rows:
            data = dict(row)
            _check_fields(data)
            items.append({"edge_id": data["id"], "source_project": {"id": data["src_id"], "name": data["source_name"]},
                          "target_project": {"id": data["dst_id"], "name": data["target_name"]},
                          "relation": data["relation"], "semantics": "discovery_not_dependency",
                          "endpoint_state": "resolved" if data["source_name"] is not None
                          and data["target_name"] is not None else "missing_project",
                          "metadata": data["metadata"], "provenance": "stored_edge_metadata_only"})
    if _revision(readonly.path) != revision:
        raise ValueError("Corpus changed during query; retry against a new snapshot")
    return _packet(scope, revision, offset, total, items, max_tokens)


def entity_evidence(store: Store, entity_kind: str, entity_name: str, *, project=None, relations=None,
                    limit=20, cursor=None, max_tokens=2000) -> dict:
    """Page per-file facts for an exact canonical entity, with recorded evidence when available."""
    _bounds(limit, max_tokens)
    if entity_kind not in ENTITY_KINDS:
        raise ValueError("Unsupported entity kind")
    entity_name = _text(entity_name, "entity_name")
    if project is not None:
        project = _text(project, "project")
    selected = _selection(relations, EVIDENCE_RELATIONS)
    readonly = Store(store.path, read_only=True)
    revision = _revision(readonly.path)
    scope = {"query": "entity_evidence", "entity_kind": entity_kind, "entity_name": entity_name,
             "project": project, "relations": list(selected)}
    scope_hash = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    offset = _offset(cursor, scope_hash, revision)
    with readonly.cursor() as db:
        db.execute("BEGIN")
        pid = None
        if project is not None:
            found = db.execute("SELECT id FROM projects WHERE name=?", (project,)).fetchone()
            if found is None:
                raise ValueError("Project not found")
            pid = found[0]
        base = (" FROM mentions m JOIN entities e ON e.id=m.entity_id LEFT JOIN files f ON f.id=m.file_id "
                "LEFT JOIN projects p ON p.id=f.project_id WHERE e.kind=? AND e.name=? AND m.relation IN ("
                + ",".join("?" for _ in selected) + ")" + (" AND p.id=?" if pid is not None else ""))
        args = [entity_kind, entity_name, *selected] + ([pid] if pid is not None else [])
        total, projects = db.execute("SELECT count(*),count(DISTINCT p.id)" + base, args).fetchone()
        if offset > total:
            raise ValueError("Cursor exceeds current query result")
        rows = db.execute(
            "SELECT m.entity_id,m.file_id,m.relation,m.count,m.evidence_chunk,m.confidence,"
            "substr(m.extractor,1,16385) extractor,m.first_seen,m.last_seen,p.id project_id,"
            "substr(p.name,1,16385) project_name,substr(f.path,1,16385) file_path,"
            "substr(f.hash,1,16385) source_hash" + base
            + " ORDER BY m.entity_id,m.file_id,m.relation LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        items = []
        has_locator = any(row[1] == "locator" for row in db.execute("PRAGMA table_info(chunks)"))
        for row in rows:
            item = dict(row)
            _check_fields(item)
            item.update(cite=None, locator=None, evidence_state="not_recorded", source_freshness="unverified",
                        source_hash_basis="stored_file_metadata",
                        source_record_state="recorded" if item["file_path"] is not None else "missing_file_or_path",
                        confidence_kind="stored_extractor_score_not_calibrated_probability")
            if item["evidence_chunk"] is not None:
                locator = "substr(locator,1,16385)" if has_locator else "NULL"
                evidence = db.execute("SELECT " + locator + " FROM chunks WHERE id=? AND file_id=?",
                                      (item["evidence_chunk"], item["file_id"])).fetchone()
                item["evidence_state"] = "recorded" if evidence is not None else "missing_or_mismatched"
                if evidence is not None:
                    item["locator"] = evidence[0]
                    _check_fields(item)
                    if item["file_path"] is not None:
                        item["cite"] = cite(item["file_path"], item["locator"])
            items.append(item)
    if _revision(readonly.path) != revision:
        raise ValueError("Corpus changed during query; retry against a new snapshot")
    return _packet(scope, revision, offset, total, items, max_tokens, {"matched_project_count": projects})
