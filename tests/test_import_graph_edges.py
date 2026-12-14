import pytest

from cartograph import graphnet as G
from cartograph.config import Config, db_path
from cartograph.storage import Store


@pytest.mark.parametrize("protected_name,register", [("SP Laptop | original", False),
                                                     ("SP Laptop Recovery | recovered", False),
                                                     ("Imported snapshot", True)])
def test_graph_recomputation_preserves_every_protected_edge(protected_name, register, monkeypatch):
    np = pytest.importorskip("numpy")
    store = Store(db_path())
    local = store.upsert_project("local", "/local")
    imported = store.upsert_project(protected_name, "C:/Imported")
    second = store.upsert_project("second-local", "/second")
    if register:
        store.protect_project(imported, "generic-import")
    for relation in ("PROJECT_SIMILAR", "PROJECT_COACTIVE", "PROJECT_SHARES_ENTITY"):
        store.add_edge(local, relation, imported, '{"original":"incoming"}')
        store.add_edge(imported, relation, second, '{"original":"outgoing"}')
    store.add_edge(local, "PROJECT_SIMILAR", second, '{"old":"recompute"}')
    store.add_edge(local, "PROJECT_COACTIVE", second, '{"old":"recompute"}')
    with store.cursor() as db:
        before = [tuple(row) for row in db.execute(
            "SELECT * FROM edges WHERE src_id=? OR dst_id=? ORDER BY id", (imported, imported))]
    monkeypatch.setattr(G, "_project_centroids", lambda store: {
        local: np.array([1.0, 0.0]), imported: np.array([1.0, 0.0]), second: np.array([1.0, 0.0]),
    })
    monkeypatch.setattr(G, "file_index", lambda store: ({}, {}))
    monkeypatch.setattr(G, "map_doc_paths", lambda paths, *args: set(paths))
    monkeypatch.setattr(G, "read_activity", lambda path: [{
        "docs": [local, imported, second], "ts": 10.0,
    }])
    result = G.build_graph(store, Config(), now=10.0)
    assert result["n_similar"] == result["n_coactive"] == 1
    with store.cursor() as db:
        after = [tuple(row) for row in db.execute(
            "SELECT * FROM edges WHERE src_id=? OR dst_id=? ORDER BY id", (imported, imported))]
        updated = [row[0] for row in db.execute(
            "SELECT metadata FROM edges WHERE src_id=? AND dst_id=?", (local, second))]
    assert after == before
    assert len(updated) == 2 and all('"w"' in value and '"old"' not in value for value in updated)


def test_graph_without_protected_projects_still_recomputes(monkeypatch):
    store = Store(db_path())
    one = store.upsert_project("one", "/one")
    two = store.upsert_project("two", "/two")
    store.add_edge(one, "PROJECT_COACTIVE", two, '{"old":"remove"}')
    monkeypatch.setattr(G, "_project_centroids", lambda store: {})
    monkeypatch.setattr(G, "file_index", lambda store: ({}, {}))
    monkeypatch.setattr(G, "read_activity", lambda path: [])
    G.build_graph(store, Config())
    with store.cursor() as db:
        assert db.execute("SELECT count(*) FROM edges").fetchone()[0] == 0
