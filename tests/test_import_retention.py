import hashlib
import sqlite3

import pytest

from cartograph.config import db_path
from cartograph.storage import Store


def project(store, name, path):
    pid = store.upsert_project(name, path)
    fid = store.upsert_file(pid, path + "/evidence.md", ".md", "hash")
    store.add_chunks(fid, ["indispensable imported evidence"], ["L1"])
    with store.cursor() as db:
        db.execute("INSERT OR IGNORE INTO entities(id,kind,name) VALUES(1,'paper','paper:shared')")
        chunk = db.execute("SELECT id FROM chunks WHERE file_id=?", (fid,)).fetchone()[0]
        db.execute("INSERT INTO mentions(entity_id,file_id,relation,evidence_chunk) VALUES(1,?,'REFERENCES',?)",
                   (fid, chunk))
    return pid, fid


def snapshot(store):
    with sqlite3.connect(store.path) as db:
        return "\n".join(db.iterdump())


def test_nightly_outside_prune_preserves_legacy_and_registered_imports(tmp_path):
    store = Store(db_path())
    base, _ = project(store, "SP Laptop | Research synthesis", "C:/Storage/research")
    recovery, _ = project(store, "SP Laptop Recovery | Archive", "C:/Storage/recovered")
    generic, _ = project(store, "Other workstation import", "/offline/workstation")
    normal, _ = project(store, "Old local code", str(tmp_path / "old"))
    active, _ = project(store, "Current local code", str(tmp_path / "active"))
    store.protect_project(generic, "workstation-2026-12-07")
    assert store.protected_project_ids() == {base, recovery, generic}
    assert store.prune_outside([str(tmp_path / "active")]) == 1
    with store.cursor() as db:
        assert {row[0] for row in db.execute("SELECT id FROM projects")} == {base, recovery, generic, active}
        assert db.execute("SELECT count(*) FROM files WHERE project_id=?", (normal,)).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM mentions").fetchone()[0] == 4
        assert db.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'indispensable'").fetchone()[0] == 4


@pytest.mark.parametrize("name,register", [("SP Laptop | snapshot", False),
                                          ("SP Laptop Recovery | snapshot", False), ("Imported snapshot", True)])
def test_under_root_and_file_prune_do_not_remove_imported_evidence(tmp_path, name, register):
    store = Store(db_path())
    root = str(tmp_path / "root")
    pid, _ = project(store, name, root + "/snapshot")
    if register:
        store.protect_project(pid, "snapshot")
    before = snapshot(store)
    assert store.prune_files(pid, set()) == 0
    assert store.prune_projects_under(root, set()) == 0
    assert snapshot(store) == before


def test_ordinary_files_and_projects_still_prune(tmp_path):
    store = Store(db_path())
    root = str(tmp_path / "root")
    pid, _ = project(store, "ordinary", root + "/ordinary")
    assert store.prune_files(pid, set()) == 1
    assert store.prune_projects_under(root, set()) == 1
    assert not store.protected_project_ids()


@pytest.mark.parametrize("name,register", [("SP Laptop | snapshot", False), ("Generic snapshot", True)])
def test_protected_delete_requires_explicit_override(tmp_path, name, register):
    store = Store(db_path())
    pid, _ = project(store, name, str(tmp_path / "import"))
    if register:
        store.protect_project(pid, "archive-pack")
    before = snapshot(store)
    with pytest.raises(ValueError, match="allow_protected"):
        store.delete_project(pid)
    assert snapshot(store) == before
    store.delete_project(pid, allow_protected=True)
    with store.cursor() as db:
        assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM project_retention").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM mentions").fetchone()[0] == 0


def test_old_readonly_graph_retains_legacy_names_without_migration(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE projects(id INTEGER PRIMARY KEY,name TEXT,path TEXT)")
        db.executemany("INSERT INTO projects VALUES(?,?,?)", [
            (1,"SP Laptop | original","C:/original"), (2,"SP Laptop Recovery | recovered","C:/recovered"),
            (3,"ordinary","/code")])
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    readonly = Store(path, read_only=True)
    assert readonly.protected_project_ids() == {1, 2}
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT name FROM sqlite_master WHERE name='project_retention'").fetchone() is None
    with pytest.raises(sqlite3.OperationalError):
        readonly.protect_project(3, "import")


def test_registration_is_idempotent_and_rejects_missing_project(tmp_path):
    store = Store(db_path())
    pid, _ = project(store, "generic", str(tmp_path / "import"))
    store.protect_project(pid, "pack-one")
    store.protect_project(pid, "pack-one")
    assert store.protected_project_ids() == {pid}
    with store.cursor() as db:
        assert db.execute("SELECT count(*) FROM project_retention").fetchone()[0] == 1
    for origin in ("", "  ", None):
        with pytest.raises(ValueError):
            store.protect_project(pid, origin)
    with pytest.raises(ValueError, match="does not exist"):
        store.protect_project(9999, "pack")


def test_lower_level_delete_guard_still_refuses_if_prune_filter_is_bypassed(tmp_path, monkeypatch):
    store = Store(db_path())
    pid, _ = project(store, "SP Laptop | imported", str(tmp_path / "outside"))
    monkeypatch.setattr(store, "protected_project_ids", lambda: set())
    before = snapshot(store)
    with pytest.raises(ValueError, match="allow_protected"):
        store.prune_outside([])
    assert snapshot(store) == before
    assert store.project_id_by_name("SP Laptop | imported") == pid


def test_truthy_values_do_not_implicitly_authorize_protected_deletion(tmp_path):
    store = Store(db_path())
    pid, _ = project(store, "SP Laptop | imported", str(tmp_path / "outside"))
    for value in ("false", "true", 1):
        with pytest.raises(ValueError, match="allow_protected"):
            store.delete_project(pid, allow_protected=value)
    assert store.project_id_by_name("SP Laptop | imported") == pid
