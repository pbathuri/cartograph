"""Current source snapshots compose with task receipts without changing graph evidence."""
import hashlib
import json

import pytest
from typer.testing import CliRunner

from cartograph import retrieve as R
from cartograph.cli import app
from cartograph.config import Config, db_path
from cartograph.evidence import expand_evidence
from cartograph.mcp_server import _handle
from cartograph.source_snapshots import repair_sources, expand_snapshot, snapshot_path
from cartograph.storage import Store


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *a, **k: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [])
    root = tmp_path / "project"
    root.mkdir()
    path = root / "api.py"
    text = "def obsolete_keyword():\n    return 'old context'\n"
    path.write_text(text)
    store = Store(db_path())
    pid = store.upsert_project("project", str(root))
    fid = store.upsert_file(pid, str(path), ".py", hashlib.sha1(path.read_bytes()).hexdigest())
    store.add_chunks(fid, [text], ["L1-2"])
    with store.cursor() as db:
        cid = db.execute("SELECT id FROM chunks WHERE file_id=?", (fid,)).fetchone()[0]
    before = store.path.read_bytes()
    path.write_text("# repaired evidence\ndef freshnessneedle():\n    return 'current context'\n")
    return store, root, path, cid, before


def task(store, root, goal="Find freshnessneedle implementation", max_tokens=2400):
    return R.task_context(goal, store, Config(), cwd=str(root), max_tokens=max_tokens,
                          required_evidence=["implementation"])


def test_repaired_source_is_retrievable_and_original_handle_survives(source):
    store, root, path, cid, before = source
    repair_sources(store, project="project", apply=True)
    packet = task(store, root)
    current = next(ch for ch in packet["chunks"] if ch["text_origin"] == "source_snapshot")
    assert "freshnessneedle" in current["text"] and "obsolete_keyword" not in current["text"]
    assert "chunk_id" not in current
    assert current["source_freshness"]["state"] == "current"
    assert current["semantic_freshness"] == "not_indexed"
    assert packet["source_snapshot_revision"] and packet["corpus_revision"]
    assert packet["completeness"]["exhaustive"] is False
    assert packet["estimated_tokens"] == R.tokens(json.dumps(packet)) <= 2400
    handle = dict(current["expand_with"])
    assert handle.pop("tool") == "expand_source_snapshot"
    expanded = expand_snapshot(store, **handle)
    assert "freshnessneedle" in json.dumps(expanded)
    historical = expand_evidence(store, cid, project="project")
    assert "obsolete_keyword" in historical["chunks"][0]["text"]
    assert historical["source_freshness"]["state"] == "changed"
    assert store.path.read_bytes() == before


def test_removed_terms_do_not_return_superseded_indexed_text(source):
    store, root, _, _, _ = source
    repair_sources(store, project="project", apply=True)
    packet = task(store, root, "Find obsolete_keyword")
    assert not any("obsolete_keyword" in item["text"] for item in packet["chunks"])


def test_changed_again_or_missing_source_never_claims_current_snapshot(source):
    store, root, path, _, before = source
    repair_sources(store, project="project", apply=True)
    path.write_text("changed again")
    assert not any(ch.get("text_origin") == "source_snapshot" for ch in task(store, root)["chunks"])
    path.unlink()
    assert not any(ch.get("text_origin") == "source_snapshot" for ch in task(store, root)["chunks"])
    assert store.path.read_bytes() == before


def test_mcp_expands_distinct_snapshot_handle_without_writes(source):
    store, root, _, _, before = source
    repair_sources(store, project="project", apply=True)
    handle = dict(task(store, root)["chunks"][0]["expand_with"])
    name = handle.pop("tool")
    reply = json.loads(_handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": handle}}))
    assert not reply["result"].get("isError"), reply
    result = json.loads(reply["result"]["content"][0]["text"])
    assert result["source_freshness"]["state"] == "current"
    assert store.path.read_bytes() == before


def test_cli_dry_run_creates_no_sidecar_and_apply_is_explicit(source):
    store, _, _, _, before = source
    result = CliRunner().invoke(app, ["repair-sources", "--project", "project"])
    assert result.exit_code == 0, result.output
    assert not snapshot_path(store).exists()
    result = CliRunner().invoke(app, ["repair-sources", "--project", "project", "--apply"])
    assert result.exit_code == 0, result.output
    assert snapshot_path(store).exists()
    assert store.path.read_bytes() == before


def test_corrupt_sidecar_retains_historical_graph_with_warning(source):
    store, root, _, _, before = source
    snapshot_path(store).write_bytes(b"not sqlite")
    packet = task(store, root, "Find obsolete_keyword implementation")
    assert "unavailable" in packet["source_snapshot_status"]
    assert any("obsolete_keyword" in ch["text"] for ch in packet["chunks"])
    assert store.path.read_bytes() == before


def test_sidecar_revision_race_rejects_mixed_packet(source, monkeypatch):
    from cartograph import source_snapshots as S
    store, root, _, _, _ = source
    revisions = iter(["before", "after"])
    monkeypatch.setattr(S, "snapshot_revision", lambda _: next(revisions))
    with pytest.raises(ValueError, match="Source snapshots changed"):
        task(store, root)


def test_partial_snapshot_validation_is_disclosed(source, monkeypatch):
    from cartograph import source_snapshots as S
    store, root, _, _, _ = source
    monkeypatch.setattr(S, "snapshot_candidates", lambda *a, **k: {
        "items": [], "current_file_ids": [], "considered": 0,
        "partial": True, "reason": "read_budget"})
    packet = task(store, root, "Find obsolete_keyword implementation")
    assert packet["source_snapshot_partial"] is True
    assert packet["completeness"]["status"] == "partial"
