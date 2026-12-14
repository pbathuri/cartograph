import json
import sqlite3

import pytest

from cartograph import ingest
from cartograph.config import Config
from cartograph.documents import Section, text_section
from cartograph.storage import Store


@pytest.fixture
def graph(tmp_path):
    store = Store(tmp_path / "graph.db")
    pid = store.upsert_project("example", str(tmp_path / "source"))
    return store, pid


def snapshot(store):
    with store.cursor() as c:
        return {table: [tuple(r) for r in c.execute(f"SELECT * FROM {table}")]
                for table in ("files", "chunks", "mentions")}


def test_unicode_normalization_and_locators():
    text = "𝑥 café\n\ud835 X \udc00\n\ud835\udc65"
    normalized, count = ingest.normalize_unicode(text)
    assert normalized == "𝑥 café\n\\ud835 X \\udc00\n𝑥"
    assert count == 2
    stats = ingest.IngestStats()
    pairs = ingest.chunk_sections([text_section(text)], target=15, overlap=0, stats=stats)
    assert stats.unicode_escapes == 2
    assert pairs[-1][1] == "L2-3"
    for value, locator in pairs:
        value.encode("utf-8")
        locator.encode("utf-8")


def test_atomic_replacement_archives_evidence_and_uses_new_ids(graph):
    store, pid = graph
    fid = store.replace_file_content(pid, "/example.txt", ".txt", "old", ["old text"])
    with store.cursor() as c:
        old_id = c.execute("SELECT id FROM chunks").fetchone()[0]
        c.execute("INSERT INTO mentions(entity_id,file_id,relation,count,evidence_chunk) VALUES(1,?,?,1,?)",
                  (fid, "uses", old_id))
    before = snapshot(store)
    assert store.replace_file_content(pid, "/example.txt", ".txt", "new", ["new text"]) == fid
    with store.cursor() as c:
        archived = json.loads(c.execute("SELECT payload FROM file_content_history").fetchone()[0])
        assert archived["file"]["hash"] == "old"
        assert archived["chunks"][0]["chunk_text"] == "old text"
        assert archived["mentions"][0]["evidence_chunk"] == old_id
        assert c.execute("SELECT id FROM chunks").fetchone()[0] > old_id
        assert [tuple(r) for r in c.execute("SELECT * FROM mentions")] == before["mentions"]
    assert before["mentions"]
    for statement in ("DELETE FROM file_content_history",
                      "UPDATE file_content_history SET payload='{}'"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            with store.cursor() as c:
                c.execute(statement)


def test_failed_insert_rolls_back_all_prior_evidence(graph):
    store, pid = graph
    fid = store.replace_file_content(pid, "/example.txt", ".txt", "old", ["old"])
    with store.cursor() as c:
        c.execute("INSERT INTO mentions(entity_id,file_id,relation,count) VALUES(1,?,'uses',1)", (fid,))
        c.execute("CREATE TRIGGER reject_new BEFORE INSERT ON chunks WHEN new.chunk_text='bad' "
                  "BEGIN SELECT RAISE(ABORT,'injected failure'); END")
    before = snapshot(store)
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        store.replace_file_content(pid, "/example.txt", ".txt", "new", ["first", "bad"])
    assert snapshot(store) == before
    with store.cursor() as c:
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='file_content_history'").fetchone()


def test_prevalidation_does_not_change_existing_content(graph):
    store, pid = graph
    store.replace_file_content(pid, "/example.txt", ".txt", "old", ["old"])
    before = snapshot(store)
    with pytest.raises(UnicodeEncodeError):
        store.replace_file_content(pid, "/example.txt", ".txt", "new", ["\ud835"])
    with pytest.raises(ValueError, match="Empty"):
        store.replace_file_content(pid, "/example.txt", ".txt", "new", [])
    assert snapshot(store) == before


def test_same_hash_retry_preserves_metadata_and_database_bytes(graph):
    store, pid = graph
    store.replace_file_content(pid, '/example.txt', '.txt', 'same', ['text'], size=4, mtime=123.0)
    before = store.path.read_bytes()
    assert store.replace_file_content(pid, '/example.txt', '.txt', 'same', ['text']) is None
    assert store.path.read_bytes() == before
    assert store.file_state(pid, '/example.txt')['size'] == 4


def test_ingest_empty_retry_zero_chunks_repair_and_source_change(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    path = root / "note.txt"
    path.write_text("old")
    store = Store(tmp_path / "graph.db")
    cfg = Config()
    assert ingest.ingest_path(root, store, cfg).files_indexed == 1
    before = snapshot(store)
    path.write_text("new content")
    monkeypatch.setattr(ingest, "_sections", lambda *a, **kw: [])
    result = ingest.ingest_path(root, store, cfg)
    assert result.empty_extractions == 1
    assert snapshot(store) == before
    monkeypatch.setattr(ingest, "_sections", lambda *a, **kw: [Section("new \ud835 content")])
    result = ingest.ingest_path(root, store, cfg)
    assert result.files_indexed == 1
    assert result.unicode_escapes == 1
    with store.cursor() as c:
        c.execute("DELETE FROM chunks")
    assert ingest.ingest_path(root, store, cfg).files_indexed == 1
    before = snapshot(store)
    path.write_text("changed again")

    def changing_source(p, **kwargs):
        # Content inference also reads sources; only change on the extraction call.
        if "ocr" in kwargs:
            p.write_text("changed DURING extraction")
        return [Section("unstable")]

    monkeypatch.setattr(ingest, "_sections", changing_source)
    assert ingest.ingest_path(root, store, cfg).source_changes == 1
    assert snapshot(store) == before


def test_protected_import_cannot_be_replaced(graph):
    store, pid = graph
    store.replace_file_content(pid, "/example.txt", ".txt", "old", ["old"])
    store.protect_project(pid, "SP laptop import")
    before = snapshot(store)
    with pytest.raises(ValueError, match="Protected"):
        store.replace_file_content(pid, "/example.txt", ".txt", "new", ["new"])
    assert snapshot(store) == before
