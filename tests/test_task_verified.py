"""Regression for the user's actual implementation-and-tests task packet."""
import hashlib
import json

from cartograph import retrieve as R
from cartograph.config import Config, db_path
from cartograph.storage import Store


def test_task_contains_tests_and_marks_changed_source(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *a, **k: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [])
    root = tmp_path / "cartograph"
    root.mkdir()
    store = Store(db_path())
    pid = store.upsert_project("cartograph", str(root))
    for name, text in [
        ("retrieve.py", "context retrieval ranking implementation " * 30),
        ("tests/test_retrieve.py", "def test_context_retrieval_ranking():\n    assert True\n"),
        ("docs.md", "context retrieval ranking documentation " * 40),
    ]:
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        fid = store.upsert_file(pid, str(path), path.suffix, hashlib.sha1(path.read_bytes()).hexdigest())
        store.add_chunks(fid, [text], ["L1-2"])
    (root / "retrieve.py").write_text("changed implementation")
    out = R.task_context("Find context retrieval ranking and its tests", Store(db_path(), read_only=True),
                         Config(), cwd=str(root), max_tokens=2000)
    assert any(c.get("evidence_role") == "test" for c in out["chunks"])
    test = next(c for c in out["chunks"] if c.get("evidence_role") == "test")
    assert test["source_freshness"]["state"] == "current"
    assert test["text_origin"] == "indexed_snapshot"
    changed = next(c for c in out["chunks"] if "retrieve.py:" in c["cite"] and "/tests/" not in c["cite"])
    assert changed["source_freshness"]["state"] == "changed"
    assert "next_action" in changed
    assert out["estimated_tokens"] == R.tokens(json.dumps(out)) <= 2000
