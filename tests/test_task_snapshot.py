"""Task packets must not bind old selected text to a later graph revision's provenance."""
import hashlib
import json
import sqlite3

import pytest

from cartograph import retrieve as R
from cartograph.config import Config, db_path
from cartograph.graph_queries import _revision
from cartograph.storage import Store


@pytest.fixture
def snapshot_graph(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *a, **k: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [])
    store = Store(db_path())
    root = tmp_path / "active"
    root.mkdir()
    source = root / "context.py"
    source.write_text("def context():\n    return 'original context implementation'\n")
    pid = store.upsert_project("active", str(root))
    fid = store.upsert_file(pid, str(source), ".py", hashlib.sha1(source.read_bytes()).hexdigest())
    store.add_chunks(fid, [source.read_text()], ["L1-2"])
    return store, source, fid


def test_source_replacement_after_selection_rejects_mixed_snapshot(snapshot_graph, monkeypatch):
    store, source, file_id = snapshot_graph
    original_context = R.context

    def replace_after_selection(*args, **kwargs):
        packet = original_context(*args, **kwargs)
        assert packet["chunks"]
        source.write_text("def context():\n    return 'current different implementation'\n")
        current_hash = hashlib.sha1(source.read_bytes()).hexdigest()
        with store.cursor() as db:
            db.execute("UPDATE files SET hash=? WHERE id=?", (current_hash, file_id))
            db.execute("UPDATE chunks SET chunk_text=? WHERE file_id=?", (source.read_text(), file_id))
        return packet

    monkeypatch.setattr(R, "context", replace_after_selection)
    with pytest.raises(ValueError, match="changed|retry|snapshot"):
        R.task_context("context implementation", store, Config(), project="active", max_tokens=5000)


def test_unrelated_graph_write_also_invalidates_task_snapshot(snapshot_graph, monkeypatch):
    store, _, _ = snapshot_graph
    original_context = R.context

    def mutate_after_selection(*args, **kwargs):
        packet = original_context(*args, **kwargs)
        store.upsert_project("concurrent addition", "/concurrent")
        return packet

    monkeypatch.setattr(R, "context", mutate_after_selection)
    with pytest.raises(ValueError, match="changed|retry|snapshot"):
        R.task_context("context implementation", store, Config(), project="active", max_tokens=5000)


def test_stable_snapshot_is_reported_and_data_remains_read_only(snapshot_graph):
    store, _, _ = snapshot_graph
    readonly = Store(store.path, read_only=True)
    with sqlite3.connect(store.path) as db:
        before = "\n".join(db.iterdump())
    revision = _revision(store.path)
    packet = R.task_context("context implementation", readonly, Config(), project="active", max_tokens=5000)
    assert packet["chunks"] and packet["corpus_revision"] == revision
    assert packet["corpus_revision"] == _revision(store.path)
    assert packet["estimated_tokens"] == R.tokens(json.dumps(packet))
    with sqlite3.connect(store.path) as db:
        assert "\n".join(db.iterdump()) == before
