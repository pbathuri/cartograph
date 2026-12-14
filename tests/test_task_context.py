"""Task context is scoped, bounded, and read-only even when global matches dominate."""
import json
import sqlite3

import pytest

from cartograph import memory as M
from cartograph import retrieve as R
from cartograph.config import Config, db_path
from cartograph.mcp_server import _handle
from cartograph.storage import Store


@pytest.fixture
def scoped_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *args, **kwargs: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *args, **kwargs: [])
    root = tmp_path / "active-api"
    root.mkdir()
    nested = root / "src"
    nested.mkdir()
    external = tmp_path / "reference-library"
    external.mkdir()
    store = Store(db_path())
    local_id = store.upsert_project("active-api", str(root))
    external_id = store.upsert_project("reference-library", str(external))
    local_file = root / "transport.py"
    local_file.write_text("Transport retry uses a bounded timeout and preserves request identifiers.")
    fid = store.upsert_file(local_id, str(local_file), ".py", "local-hash")
    store.add_chunks(fid, [local_file.read_text()], ["L1-2"])
    external_file = external / "retry.md"
    external_file.write_text("External-only marker. transport retry timeout " * 30)
    eid = store.upsert_file(external_id, str(external_file), ".md", "external-hash")
    store.add_chunks(eid, [external_file.read_text()], ["L1-30"])
    M.remember(store, "Retry timeout must remain bounded in this API", "decision", project="active-api")
    M.remember(store, "External-only retry decision for the reference corpus", "decision",
               project="reference-library")
    with store.cursor() as db:
        ids = {row["project_id"]: row["id"] for row in db.execute(
            "SELECT c.id,f.project_id FROM chunks c JOIN files f ON f.id=c.file_id")}
        db.execute("INSERT INTO entities(kind,name) VALUES(?,?)", ("package", "pypi/retry-local"))
        ent = db.execute("SELECT id FROM entities WHERE name=?", ("pypi/retry-local",)).fetchone()[0]
        db.execute("INSERT INTO mentions(entity_id,file_id,relation,evidence_chunk,count) VALUES(?,?,?,?,?)",
                   (ent, fid, "DEPENDS_ON", ids[local_id], 1))
        db.execute("INSERT INTO entities(kind,name) VALUES(?,?)", ("package", "pypi/retry-external"))
        ent = db.execute("SELECT id FROM entities WHERE name=?", ("pypi/retry-external",)).fetchone()[0]
        db.execute("INSERT INTO mentions(entity_id,file_id,relation,evidence_chunk,count) VALUES(?,?,?,?,?)",
                   (ent, eid, "DEPENDS_ON", ids[external_id], 1))
    return root, nested, store, local_id, external_id, ids


def _call(name, args):
    raw = _handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": name, "arguments": args}})
    response = json.loads(raw)
    assert "error" not in response, response
    result = response["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def test_scoped_retrieve_never_returns_external_keyword_match(scoped_graph):
    _, _, store, local_id, _, _ = scoped_graph
    hits = R.retrieve("transport retry timeout", store, Config(), project_ids=[local_id]).chunks
    assert hits
    assert {h["project_id"] for h in hits} == {local_id}
    assert all(h["cite"] for h in hits)


def test_empty_project_filter_is_empty_not_global(scoped_graph):
    _, _, store, _, _, _ = scoped_graph
    assert R.retrieve("retry", store, Config(), project_ids=[]).chunks == []


def test_scope_filters_off_project_semantic_candidates(scoped_graph, monkeypatch):
    _, _, store, local_id, external_id, ids = scoped_graph
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [ids[external_id], ids[local_id]])
    hits = R.retrieve("transport", store, Config(), project_ids=[local_id]).chunks
    assert hits and {h["project_id"] for h in hits} == {local_id}


def test_cwd_scopes_chunks_memories_and_facts(scoped_graph):
    root, _, store, _, _, _ = scoped_graph
    result = R.context("retry", store, Config(), cwd=str(root), max_tokens=2500)
    assert result["chunks"] and result["memories"] and result["facts"]
    assert all(c["project"] == "active-api" for c in result["chunks"])
    assert all(m["project"] == "active-api" for m in result["memories"])
    assert "retry-external" not in json.dumps(result["facts"])


def test_local_memory_miss_does_not_fall_back_to_other_projects(scoped_graph):
    root, _, store, _, _, _ = scoped_graph
    result = R.context("external-only", store, Config(), cwd=str(root), mode="memory")
    assert result["memories"] == []


def test_global_scope_is_an_explicit_escape_hatch(scoped_graph):
    root, _, store, _, _, _ = scoped_graph
    result = R.context("external-only", store, Config(), cwd=str(root), scope="global", mode="chunks")
    assert any(c["project"] == "reference-library" for c in result["chunks"])


@pytest.mark.parametrize("selector", [{"project": "does-not-exist"}, {"cwd": "/unknown/project"}])
def test_strict_scope_rejects_unknown_project(scoped_graph, selector):
    _, _, store, _, _, _ = scoped_graph
    with pytest.raises(ValueError):
        R.context("retry", store, Config(), scope="project", **selector)
    with pytest.raises(ValueError):
        R.task_context("retry", store, Config(), **selector)


def test_explicit_unknown_project_does_not_silently_use_valid_cwd(scoped_graph):
    root, _, store, _, _, _ = scoped_graph
    with pytest.raises(ValueError):
        R.task_context("retry", store, Config(), project="does-not-exist", cwd=str(root))


@pytest.mark.parametrize("use_symlink", [False, True])
def test_task_context_resolves_nested_and_symlinked_cwd(scoped_graph, tmp_path, use_symlink):
    root, nested, store, _, _, _ = scoped_graph
    cwd = nested
    if use_symlink:
        link = tmp_path / "api-link"
        link.symlink_to(root, target_is_directory=True)
        cwd = link / "src"
    result = R.task_context("retry timeout", store, Config(), cwd=str(cwd))
    assert result["chunks"]
    assert all(c["project"] == "active-api" for c in result["chunks"])
    assert result["coverage"]["content_freshness"] == "unverified"


@pytest.mark.parametrize("budget", [200, 500, 2000])
def test_task_budget_covers_entire_serialized_packet(scoped_graph, budget):
    root, _, store, _, _, _ = scoped_graph
    goal = "retry timeout " + "研究結果😀" * 300
    result = R.task_context(goal, store, Config(), cwd=str(root), max_tokens=budget)
    actual = R.tokens(json.dumps(result, ensure_ascii=True))
    assert actual <= budget
    assert result["estimated_tokens"] == actual
    assert result["token_estimator"] == "characters/4"


def test_task_context_preserves_every_row_and_schema(scoped_graph):
    root, _, store, _, _, _ = scoped_graph
    ro = Store(store.path, read_only=True)
    with sqlite3.connect(store.path) as db:
        before = "\n".join(db.iterdump())
    result = R.task_context("retry timeout", ro, Config(), cwd=str(root))
    assert result["chunks"]
    assert result["coverage"]["state"] == "absent"
    with sqlite3.connect(store.path) as db:
        assert "\n".join(db.iterdump()) == before


def test_related_project_is_an_evidence_handle_not_injected_global_text(scoped_graph):
    root, _, store, local_id, external_id, _ = scoped_graph
    store.add_edge(local_id, "PROJECT_SHARES_ENTITY", external_id,
                   json.dumps({"via": ["package:pypi/retry"], "confidence": 0.9}))
    result = R.task_context("retry timeout", store, Config(), cwd=str(root), max_tokens=3000)
    links = result["related_projects"]
    assert any(link["project"] == "reference-library" for link in links)
    assert any("retry" in json.dumps(link) for link in links)
    assert all("expand_with" in link for link in links)
    assert all(c["project"] == "active-api" for c in result["chunks"])


def test_new_mcp_tools_are_read_only_and_require_goal():
    response = json.loads(_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    tools = {t["name"]: t for t in response["result"]["tools"]}
    assert "goal" in tools["task_context"]["inputSchema"]["required"]
    for name in ("task_context", "coverage_report"):
        assert tools[name]["annotations"]["readOnlyHint"]
        assert not tools[name]["annotations"]["destructiveHint"]


def test_mcp_task_context_honors_cwd(scoped_graph):
    root, _, _, _, _, _ = scoped_graph
    result = _call("task_context", {"goal": "retry timeout", "cwd": str(root), "max_tokens": 2000})
    assert result["chunks"]
    assert all(c["project"] == "active-api" for c in result["chunks"])


def test_mcp_coverage_is_read_only_with_no_index(scoped_graph):
    result = _call("coverage_report", {})
    assert result["state"] == "absent"
    assert result["missing_chunks"] == 2
