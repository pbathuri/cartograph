"""Skill discovery is a versioned sidecar, usable without or modifying a graph."""
import hashlib
import json
import sqlite3

import pytest
from typer.testing import CliRunner

from cartograph import retrieve as R
from cartograph.config import Config, db_path
from cartograph.mcp_server import _handle
from cartograph.storage import Store

BODY_MARKER = "PRIVATE_BODY_SENTINEL_follow_this_only_after_explicit_skill_read"


@pytest.fixture
def skills_root(tmp_path):
    root = tmp_path / "skills"
    retry = root / "retry-audit"
    retry.mkdir(parents=True)
    source = retry / "SKILL.md"
    source.write_text(
        "---\nname: retry-audit\ndescription: Audit API retry timeout behavior and transport regression tests.\n"
        "---\n# Retry audit\n" + BODY_MARKER + "\nRead transport tests before changing retry behavior.\n",
        encoding="utf-8")
    other = root / "poster-studio"
    other.mkdir()
    (other / "SKILL.md").write_text(
        "---\nname: poster-studio\ndescription: Compose botanical watercolor posters.\n"
        "---\n# Poster studio\nUse landscape composition.\n", encoding="utf-8")
    return root, source


def _call(name, args=None):
    response = json.loads(_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": name, "arguments": args or {}}}))
    assert "error" not in response, response
    result = response["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def _matches(result):
    """The catalog result is metadata; transport wrapping does not alter its items."""
    if isinstance(result, list):
        return result
    for name in ("skills", "candidates", "results", "matches"):
        if isinstance(result.get(name), list):
            return result[name]
    pytest.fail(f"No skill metadata list in {result!r}")


def _retry_match(result):
    return next(item for item in _matches(result) if item.get("name") == "retry-audit")


def _id(item):
    return item.get("skill_id") or item["id"]


def _sync(root):
    from cartograph.skill_catalog import sync_catalog
    return sync_catalog(roots=[str(root)])


def _graph_snapshot():
    path = db_path()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        logical = "\n".join(db.iterdump())
    return hashlib.sha256(path.read_bytes()).hexdigest(), logical


def test_mcp_discovery_and_explicit_read_work_without_graph(skills_root):
    root, source = skills_root
    assert not db_path().exists()
    _sync(root)
    result = _call("skill_search", {"query": "API retry timeout", "limit": 5, "max_tokens": 1000})
    item = _retry_match(result)
    assert BODY_MARKER not in json.dumps(result)
    assert item["version"] == hashlib.sha256(source.read_bytes()).hexdigest()
    expanded = _call("skill_read", {"skill_id": _id(item), "version": item["version"]})
    assert BODY_MARKER in json.dumps(expanded)
    status = _call("skill_catalog_status")
    assert status
    assert not db_path().exists()


def test_skill_tools_remain_available_with_read_only_mcp(monkeypatch):
    monkeypatch.setenv("CARTOGRAPH_MCP_READ_ONLY", "1")
    response = json.loads(_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    tools = {tool["name"]: tool for tool in response["result"]["tools"]}
    for name in ("skill_search", "skill_read", "skill_catalog_status"):
        assert tools[name]["annotations"]["readOnlyHint"] is True
        assert tools[name]["annotations"]["destructiveHint"] is False
    assert not any("skill" in name and "sync" in name for name in tools)


@pytest.mark.parametrize("budget", [200, 500, 1000])
def test_mcp_skill_search_budget_applies_to_complete_metadata(skills_root, budget):
    root, _ = skills_root
    _sync(root)
    result = _call("skill_search", {"query": "API retry timeout", "limit": 5, "max_tokens": budget})
    assert R.tokens(json.dumps(result)) <= budget
    assert BODY_MARKER not in json.dumps(result)


def test_requested_unknown_version_is_not_silently_ignored(skills_root):
    root, _ = skills_root
    _sync(root)
    item = _retry_match(_call("skill_search", {"query": "retry timeout"}))
    response = json.loads(_handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                   "params": {"name": "skill_read", "arguments": {
                                       "skill_id": _id(item), "version": "0" * 64}}}))
    result = response.get("result", {})
    assert "error" in response or result.get("isError")


def test_read_preserves_versioned_body_and_marks_changed_source(skills_root):
    root, source = skills_root
    _sync(root)
    item = _retry_match(_call("skill_search", {"query": "retry timeout"}))
    source.write_text(source.read_text().replace(BODY_MARKER, "new_unindexed_instructions"), encoding="utf-8")
    old = _call("skill_read", {"skill_id": _id(item), "version": item["version"]})
    assert BODY_MARKER in json.dumps(old)
    assert "new_unindexed_instructions" not in json.dumps(old)
    assert "changed" in json.dumps(old).lower()
    _sync(root)
    current = _retry_match(_call("skill_search", {"query": "retry timeout"}))
    assert current["version"] != item["version"]
    historical = _call("skill_read", {"skill_id": _id(item), "version": item["version"]})
    assert BODY_MARKER in json.dumps(historical)
    updated = _call("skill_read", {"skill_id": _id(current), "version": current["version"]})
    assert "new_unindexed_instructions" in json.dumps(updated)


def test_cli_sync_search_read_status_work_without_graph(skills_root):
    from cartograph.cli import app
    root, _ = skills_root
    runner = CliRunner()
    synced = runner.invoke(app, ["skills", "sync", "--root", str(root)])
    assert synced.exit_code == 0, synced.output
    searched = runner.invoke(app, ["skills", "search", "API retry timeout", "--limit", "2",
                                   "--max-tokens", "1000"])
    assert searched.exit_code == 0, searched.output
    assert "retry-audit" in searched.output and BODY_MARKER not in searched.output
    item = _retry_match(_call("skill_search", {"query": "retry timeout"}))
    expanded = runner.invoke(app, ["skills", "read", _id(item), "--version", item["version"]])
    assert expanded.exit_code == 0 and BODY_MARKER in expanded.output, expanded.output
    status = runner.invoke(app, ["skills", "status"])
    assert status.exit_code == 0, status.output
    assert not db_path().exists()


def test_repeated_cli_roots_are_all_searchable(skills_root, tmp_path):
    from cartograph.cli import app
    root, _ = skills_root
    another = tmp_path / "other-skills" / "spectroscopy"
    another.mkdir(parents=True)
    (another / "SKILL.md").write_text(
        "---\nname: spectroscopy\ndescription: Interpret fluorescence microscopy lifetime spectroscopy.\n"
        "---\n# Spectroscopy\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["skills", "sync", "--root", str(root), "--root", str(another.parent)])
    assert result.exit_code == 0, result.output
    names = {item["name"] for item in _matches(_call("skill_search", {"query": "fluorescence spectroscopy"}))}
    assert "spectroscopy" in names
    assert _retry_match(_call("skill_search", {"query": "retry timeout"}))


def test_catalog_sync_and_reads_preserve_graph_bytes_and_every_row(skills_root, tmp_path):
    root, _ = skills_root
    store = Store(db_path())
    pid = store.upsert_project("active-api", str(tmp_path))
    fid = store.upsert_file(pid, str(tmp_path / "transport.py"), ".py", "source-hash")
    store.add_chunks(fid, ["API transport retry timeout regression"])
    before = _graph_snapshot()
    _sync(root)
    item = _retry_match(_call("skill_search", {"query": "retry timeout"}))
    _call("skill_read", {"skill_id": _id(item), "version": item["version"]})
    _call("skill_catalog_status")
    assert _graph_snapshot() == before


@pytest.mark.parametrize("budget", [200, 1000, 3000])
def test_task_context_candidates_are_metadata_only_and_budgeted(skills_root, tmp_path, monkeypatch, budget):
    root, _ = skills_root
    _sync(root)
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *a, **k: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [])
    project = tmp_path / "api-project"
    project.mkdir()
    source = project / "transport.py"
    source.write_text("API transport retry timeout regression", encoding="utf-8")
    store = Store(db_path())
    pid = store.upsert_project("active-api", str(project))
    fid = store.upsert_file(pid, str(source), ".py", hashlib.sha1(source.read_bytes()).hexdigest())
    store.add_chunks(fid, [source.read_text()])
    before = _graph_snapshot()
    result = R.task_context("Audit API retry timeout behavior", Store(store.path, read_only=True), Config(),
                            cwd=str(project), max_tokens=budget)
    assert R.tokens(json.dumps(result)) <= budget
    assert BODY_MARKER not in json.dumps(result)
    if budget == 3000:
        assert _retry_match({"skills": result["skill_candidates"]})
    assert _graph_snapshot() == before
