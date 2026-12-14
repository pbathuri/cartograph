import pytest

from cartograph.config import Config, db_path, index_dir
from cartograph.storage import Store


def test_index_is_incremental_and_swaps_atomically(tmp_path, monkeypatch):
    pytest.importorskip("sentence_transformers")
    monkeypatch.setenv("CARTOGRAPH_HOME", str(tmp_path / "home"))
    import numpy as np

    from cartograph.embed import build_index
    cfg, store = Config(), Store(db_path())
    pid = store.upsert_project("p", str(tmp_path / "p"), "ml_experiment")
    f1 = store.upsert_file(pid, "a.md", ".md", "h1")
    store.add_chunks(f1, ["gradient descent notes", "walk forward backtest", "roofline model"])
    first = build_index(store, cfg)
    assert first["embedded"] == 3 and first["reused"] == 0
    v_before = np.load(index_dir() / "vectors.npy")[:3].copy()

    f2 = store.upsert_file(pid, "b.md", ".md", "h2")
    store.add_chunks(f2, ["deflated sharpe ratio"])
    second = build_index(store, cfg)
    assert second == {**second, "vectors": 4, "embedded": 1, "reused": 3}
    assert np.array_equal(np.load(index_dir() / "vectors.npy")[:3], v_before)   # reused rows copied exactly
    assert not (index_dir().parent / "index.building").exists()

    assert build_index(store, cfg, full=True)["embedded"] == 4


@pytest.fixture
def inventory_corpus():
    store = Store(db_path())
    with store.cursor() as db:
        db.executemany('INSERT INTO files(id,project_id,path,ext,hash) VALUES (?,?,?,?,?)',
                       [(7, 20, 'b.py', '.py', 'b'), (2, 10, 'a.py', '.py', 'a'),
                        (9, None, 'no-project.py', '.py', 'n'), (12, 999, 'unresolved-project.py', '.py', 'u')])
        db.executemany('INSERT INTO chunks(id,file_id,chunk_text,ordinal) VALUES (?,?,?,?)',
                       [(12, 2, 'payload ' * 1000, 0), (3, 7, 'payload ' * 1000, 0),
                        (8, 9, 'null project', 0), (17, 7, 'second b', 1),
                        (22, 12, 'unresolved project retained', 0), (6, 404, 'orphan excluded', 0)])
    return store


def test_inventory_covering_query_preserves_exact_pairs_and_order(inventory_corpus):
    from cartograph.embed import _inventory_sql
    with inventory_corpus.cursor() as db:
        sql = _inventory_sql(db)
        actual = [tuple(row) for row in db.execute(sql)]
        expected = [tuple(row) for row in db.execute(
            'SELECT ch.id,f.project_id FROM chunks ch JOIN files f ON f.id=ch.file_id ORDER BY ch.id')]
        plan = [row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + sql)]
    assert actual == expected == [(3, 20), (8, None), (12, 10), (17, 20), (22, 999)]
    assert any('COVERING INDEX idx_files_project' in detail for detail in plan), plan
    assert any('COVERING INDEX idx_chunks_file' in detail for detail in plan), plan
    assert not any(detail == 'SCAN ch' for detail in plan), plan


@pytest.mark.parametrize('index', ['idx_files_project', 'idx_chunks_file'])
@pytest.mark.parametrize('replacement', ['missing', 'partial', 'wrong_column'])
def test_inventory_legacy_index_fallback_preserves_pairs(inventory_corpus, index, replacement):
    from cartograph.embed import _inventory_sql
    with inventory_corpus.cursor() as db:
        db.execute('DROP INDEX ' + index)
        table, column = ('files', 'project_id') if index == 'idx_files_project' else ('chunks', 'file_id')
        if replacement == 'partial':
            db.execute(f'CREATE INDEX {index} ON {table}({column}) WHERE {column} IS NOT NULL')
        elif replacement == 'wrong_column':
            db.execute(f'CREATE INDEX {index} ON {table}(id)')
        sql = _inventory_sql(db)
        assert 'INDEXED BY' not in sql
        assert [tuple(row) for row in db.execute(sql)] == [(3, 20), (8, None), (12, 10), (17, 20), (22, 999)]
