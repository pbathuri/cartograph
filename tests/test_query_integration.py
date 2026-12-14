"""CLI and MCP compose typed queries and expansion without changing the graph."""
import hashlib
import json
import sqlite3

import pytest
from typer.testing import CliRunner

from cartograph import retrieve as R
from cartograph.cli import app
from cartograph.config import db_path
from cartograph.mcp_server import _handle
from cartograph.storage import Store


@pytest.fixture
def query_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *a, **k: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [])
    store = Store(db_path())
    projects = {}
    for name in ("active", "neighbor", "archived"):
        root = tmp_path / name
        root.mkdir()
        projects[name] = store.upsert_project(name, str(root))
    items = []
    for name, filename in (("active", "transport.py"), ("active", "tests/test_transport.py"),
                           ("neighbor", "consumer.py"), ("archived", "historical.py")):
        path = tmp_path / name / filename
        path.parent.mkdir(exist_ok=True)
        body = "Context transport retry implementation and regression checks."
        path.write_text(body, encoding="utf-8")
        fingerprint = hashlib.sha1(path.read_bytes()).hexdigest()
        file_id = store.upsert_file(projects[name], str(path), ".py", fingerprint)
        store.add_chunks(file_id, [body, "Adjacent context explains timeout boundaries.", "Final edge case."],
                         ["L1", "L2", "L3"])
        with store.cursor() as db:
            chunk_id = db.execute("SELECT id FROM chunks WHERE file_id=? ORDER BY ordinal", (file_id,)).fetchone()[0]
        items.append({"project": name, "file_id": file_id, "chunk_id": chunk_id, "hash": fingerprint})
    with store.cursor() as db:
        db.execute("INSERT INTO entities(id,kind,name) VALUES(1,'package','pypi/context')")
        for item in items:
            db.execute("INSERT INTO mentions VALUES(1,?,'IMPORTS',1,?,0.9,'imports',1,2)",
                       (item["file_id"], item["chunk_id"]))
    store.add_edge(projects["active"], "PROJECT_SIMILAR", projects["neighbor"], '{"w":0.8}')
    store.add_edge(projects["archived"], "PROJECT_SHARES_ENTITY", projects["active"], '{"via":["pypi/context"]}')
    store.add_edge(projects["active"], "PROJECT_COACTIVE", projects["archived"], '{"w":0.4}')
    return store, projects, items


def _mcp(name, arguments=None, *, error=False):
    response = json.loads(_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": arguments or {}}}))
    assert "error" not in response, response
    result = response["result"]
    if error:
        assert result.get("isError") is True, result
        return result
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def _cli(args):
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _snapshot(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        dump = "\n".join(db.iterdump())
    return dump, hashlib.sha256(path.read_bytes()).hexdigest()


def test_schema_works_without_graph_over_mcp_and_cli():
    assert not db_path().exists()
    schema = _mcp("graph_schema", {"view": "discovery"})
    assert schema["registry"]["discovery"]["semantics"] == "discovery_not_dependency"
    cli = _cli(["query", "schema", "--view", "future"])
    assert cli["registry"]["future"]["available"] is False
    assert not db_path().exists()


def test_new_query_tools_are_read_only(monkeypatch):
    monkeypatch.setenv("CARTOGRAPH_MCP_READ_ONLY", "1")
    response = json.loads(_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    tools = {item["name"]: item for item in response["result"]["tools"]}
    for name in ("graph_schema", "project_connections", "entity_evidence", "expand_evidence"):
        assert tools[name]["annotations"]["readOnlyHint"] is True
        assert tools[name]["annotations"]["destructiveHint"] is False
    assert "required_evidence" in tools["task_context"]["inputSchema"]["properties"]


@pytest.mark.parametrize("direction,total", [("both", 3), ("incoming", 1), ("outgoing", 2)])
def test_mcp_connection_pages_are_exact(query_graph, direction, total):
    seen, cursor = [], None
    while True:
        args = {"project": "active", "direction": direction, "limit": 1, "max_tokens": 3000}
        if cursor:
            args["cursor"] = cursor
        page = _mcp("project_connections", args)
        assert page["matched_count"] == total
        assert page["returned_count"] == len(page["items"]) == 1
        seen.extend(item["edge_id"] for item in page["items"])
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) == total


def test_cli_connection_pagination_and_repeated_relation_filters(query_graph):
    args = ["query", "connections", "active", "--relation", "PROJECT_SIMILAR", "--relation", "PROJECT_COACTIVE",
            "--direction", "outgoing", "--limit", "1", "--max-tokens", "3000"]
    first = _cli(args)
    second = _cli(args + ["--cursor", first["next_cursor"]])
    assert first["matched_count"] == second["matched_count"] == 2
    assert first["items"][0]["edge_id"] != second["items"][0]["edge_id"]
    assert not second["has_more"]
    assert {first["items"][0]["relation"], second["items"][0]["relation"]} == {"PROJECT_SIMILAR", "PROJECT_COACTIVE"}


def test_entity_pages_and_evidence_expansion_compose_across_transports(query_graph):
    first = _mcp("entity_evidence", {"entity_kind": "package", "entity_name": "pypi/context", "limit": 1,
                                     "max_tokens": 3000})
    assert first["matched_count"] == 4 and first["matched_project_count"] == 3
    second = _cli(["query", "entity", "package", "pypi/context", "--limit", "1", "--cursor", first["next_cursor"],
                   "--max-tokens", "3000"])
    assert first["items"][0]["file_id"] != second["items"][0]["file_id"]
    record = second["items"][0]
    assert record["evidence_state"] == "recorded" and record["cite"]
    expansion = _mcp("expand_evidence", {"chunk_id": record["evidence_chunk"], "project": record["project_name"],
                                          "expected_file_hash": record["source_hash"], "before": 0, "after": 1})
    assert expansion["anchor_chunk_id"] == record["evidence_chunk"]
    assert expansion["receipt"]["requested_window_count"] == 2
    assert expansion["receipt"]["complete_within_requested_window"] is True
    assert expansion["source_freshness"]["state"] == "current"
    cli = _cli(["query", "expand", str(record["evidence_chunk"]), "--project", record["project_name"],
                "--expected-file-hash", record["source_hash"], "--before", "0", "--after", "1"])
    assert [c["chunk_id"] for c in cli["chunks"]] == [c["chunk_id"] for c in expansion["chunks"]]


def test_entity_filters_scope_project_and_relation(query_graph):
    page = _cli(["query", "entity", "package", "pypi/context", "--project", "active", "--relation", "IMPORTS",
                 "--max-tokens", "4000"])
    assert page["matched_count"] == 2 and page["matched_project_count"] == 1
    assert {item["project_name"] for item in page["items"]} == {"active"}
    empty = _mcp("entity_evidence", {"entity_kind": "package", "entity_name": "pypi/context", "relations": ["CITES"]})
    assert empty["matched_count"] == 0
    assert empty["completeness"] == "complete_within_query_scope"


def test_task_required_evidence_and_expansion_handles(query_graph):
    goal = "Find context transport implementation and its tests"
    packet = _mcp("task_context", {"goal": goal, "project": "active", "max_tokens": 6000,
                                    "required_evidence": ["implementation", "tests"]})
    assert packet["completeness"]["exhaustive"] is False
    assert packet["completeness"]["missing_candidate_types"] == []
    assert packet["chunks"]
    handle = packet["chunks"][0]["expand_with"]
    assert handle["tool"] == "expand_evidence"
    result = _mcp(handle["tool"], {key: value for key, value in handle.items() if key != "tool"})
    assert result["anchor_chunk_id"] == packet["chunks"][0]["chunk_id"]
    cli = _cli(["task-context", goal, "--project", "active", "--require", "implementation", "--require", "tests",
                "--max-tokens", "6000"])
    assert cli["completeness"]["exhaustive"] is False
    assert cli["completeness"]["missing_candidate_types"] == []
    assert R.tokens(json.dumps(cli)) <= 6000


@pytest.mark.parametrize("name,args", [
    ("graph_schema", {"view": "DROP TABLE projects"}),
    ("project_connections", {"project": "active' OR 1=1 --"}),
    ("project_connections", {"project": "active", "relations": ["PROJECT_SIMILAR; DROP TABLE projects"]}),
    ("project_connections", {"project": "active", "direction": "execute"}),
    ("project_connections", {"project": "active", "limit": True}),
    ("project_connections", {"project": "active", "cursor": "invalid_cursor"}),
    ("entity_evidence", {"entity_kind": "execute", "entity_name": "pypi/context"}),
    ("entity_evidence", {"entity_kind": "package", "entity_name": "pypi/context", "project": "missing"}),
    ("expand_evidence", {"chunk_id": "1; DROP TABLE projects", "project": "active"}),
    ("task_context", {"goal": "source", "project": "active", "required_evidence": ["execute"]}),
])
def test_invalid_or_hostile_mcp_arguments_never_execute_sql(query_graph, name, args):
    store, _, _ = query_graph
    before = _snapshot(store.path)
    _mcp(name, args, error=True)
    assert _snapshot(store.path) == before


def test_hostile_entity_text_is_an_exact_value_not_a_predicate(query_graph):
    page = _mcp("entity_evidence", {"entity_kind": "package", "entity_name": "x' OR 1=1 --"})
    assert page["matched_count"] == 0


def test_wrong_scope_cursor_and_stale_expansion_handle_fail(query_graph):
    first = _mcp("project_connections", {"project": "active", "direction": "both", "limit": 1})
    _mcp("project_connections", {"project": "active", "direction": "incoming", "cursor": first["next_cursor"]},
         error=True)
    _, _, items = query_graph
    _mcp("expand_evidence", {"chunk_id": items[0]["chunk_id"], "project": "active", "expected_file_hash": "old"},
         error=True)


@pytest.mark.parametrize("args", [
    ["query", "connections", "active", "--relation", "DROP TABLE projects"],
    ["query", "connections", "active", "--direction", "execute"],
    ["query", "entity", "execute", "pypi/context"],
    ["query", "expand", "1; DROP TABLE projects", "--project", "active"],
])
def test_invalid_cli_arguments_fail_cleanly_without_writes(query_graph, args):
    store, _, _ = query_graph
    before = _snapshot(store.path)
    result = CliRunner().invoke(app, args)
    assert result.exit_code != 0
    assert _snapshot(store.path) == before


def test_successful_query_chain_preserves_full_graph_bytes_and_contents(query_graph):
    store, _, _ = query_graph
    before = _snapshot(store.path)
    _cli(["query", "schema"])
    _mcp("project_connections", {"project": "active", "max_tokens": 4000})
    page = _mcp("entity_evidence", {"entity_kind": "package", "entity_name": "pypi/context", "max_tokens": 5000})
    row = page["items"][0]
    _cli(["query", "expand", str(row["evidence_chunk"]), "--project", row["project_name"],
          "--expected-file-hash", row["source_hash"]])
    _mcp("task_context", {"goal": "Context transport implementation tests", "project": "active", "max_tokens": 6000})
    assert _snapshot(store.path) == before
