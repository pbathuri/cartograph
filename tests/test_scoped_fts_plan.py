"""Scoped ranking must not restart the FTS query once per project chunk."""
import sqlite3

import pytest

from cartograph.config import Config, db_path
from cartograph.storage import Store
from cartograph.task_evidence import implementation_evidence, test_evidence as find_test_evidence


@pytest.mark.parametrize("channel", ["chunks", "tests", "implementation"])
def test_scoped_fts_ranking_uses_one_match_scan(channel, monkeypatch):
    store = Store(db_path())
    local = store.upsert_project("local", "/local")
    other = store.upsert_project("other", "/other")
    for pid, root in [(local, "/local"), (other, "/other")]:
        for path in ["tests/test_schema.py", "src/schema.py"]:
            fid = store.upsert_file(pid, f"{root}/{path}", ".py", "hash")
            store.add_chunks(fid, ["schema consumer", "schema producer test", "schema " * 8], ["L1", "L2", "L3"])
    plans = []
    original_connect = sqlite3.connect

    class CheckedConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if "FROM chunks_fts WHERE" in sql and " IN " in sql and not sql.startswith("EXPLAIN"):
                plans.extend(super().execute("EXPLAIN QUERY PLAN " + sql, parameters).fetchall())
            return super().execute(sql, parameters)

    def connect(*args, **kwargs):
        return original_connect(*args, **kwargs, factory=CheckedConnection)

    monkeypatch.setattr(sqlite3, "connect", connect)
    if channel == "chunks":
        rows = store.search_chunks('"schema"', limit=2, project_id=local)
    elif channel == "tests":
        rows = find_test_evidence("schema tests", store, Config(), local, limit=2)
    else:
        rows = implementation_evidence("schema implementation", store, local, limit=2)
    assert len(rows) == 2
    assert all(row["project_id"] == local for row in rows)
    assert rows[0]["score"] <= rows[1]["score"]
    if channel == "tests":
        assert all("tests/test_schema.py" in row["file_path"] for row in rows)
    elif channel == "implementation":
        assert all("src/schema.py" in row["file_path"] for row in rows)
    # '=' in FTS5's virtual index detail means the engine reopens MATCH for every
    # scoped row ID. With large imported projects that repeats global BM25 stats
    # hundreds of thousands of times. Keep scope filtering outside xFilter.
    fts_plans = [row[3] for row in plans if "SCAN chunks_fts VIRTUAL TABLE" in row[3]]
    assert fts_plans
    assert all("=" not in plan.split(":", 1)[-1] for plan in fts_plans), fts_plans


def test_scoped_fts_matches_reference_bm25_order_and_scores():
    store = Store(db_path())
    local = store.upsert_project("local", "/local")
    external = store.upsert_project("external", "/external")
    for pid in (local, external):
        fid = store.upsert_file(pid, f"/{pid}/source.py", ".py", "hash")
        store.add_chunks(fid, ["schema", "schema consumer", "consumer " * 5, "no match"])
    query = '"schema" OR "consumer"'
    with store.cursor() as db:
        expected = db.execute(
            "SELECT rowid, bm25(chunks_fts) score FROM chunks_fts WHERE chunks_fts MATCH ? "
            "AND rowid IN (SELECT c.id FROM chunks c JOIN files f ON f.id=c.file_id WHERE f.project_id=?) "
            "ORDER BY score LIMIT 2", (query, local)).fetchall()
    actual = store.search_chunks(query, limit=2, project_id=local)
    assert [(row["chunk_id"], row["score"]) for row in actual] == [tuple(row) for row in expected]
