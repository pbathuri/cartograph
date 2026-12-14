import json
from types import SimpleNamespace

import pytest

from cartograph.config import Config, db_path
from cartograph.storage import Store
from cartograph.retention import import_inventory, assert_import_inventory


def imported(store):
    p = store.upsert_project('SP Laptop | preserved', 'C:/Storage/preserved')
    f = store.upsert_file(p, 'C:/Storage/preserved/note.md', '.md', 'hash')
    store.add_chunks(f, ['archived corneal evidence'])
    return p, f


def test_stale_marker_refuses_maintenance():
    s = Store(db_path())
    with s.cursor() as d:
        d.execute('CREATE TABLE sp_imports(pack TEXT PRIMARY KEY, imported TEXT, cross_links INTEGER)')
        d.execute('INSERT INTO sp_imports VALUES(?,?,?)', ('sp-laptop-2026-12-04-v1', 'then', 0))
    with pytest.raises(ValueError, match='Stale import marker'):
        import_inventory(s)


def test_direct_evidence_loss_trips_gate():
    s = Store(db_path())
    _, f = imported(s)
    before = import_inventory(s)
    with s.cursor() as d:
        d.execute('DELETE FROM chunks WHERE file_id=?', (f,))
    with pytest.raises(ValueError, match='inventory changed'):
        assert_import_inventory(s, before)


def test_imported_relationships_survive_local_link_refresh():
    from cartograph.entities import link_projects
    s = Store(db_path())
    p, _ = imported(s)
    local = s.upsert_project('local', '/local')
    meta = json.dumps({'via': ['paper:archived'], 'provenance': 'original import'})
    s.add_edge(local, 'PROJECT_SHARES_ENTITY', p, meta)
    before = import_inventory(s)
    link_projects(s)
    assert_import_inventory(s, before)
    with s.cursor() as d:
        assert d.execute('SELECT metadata FROM edges WHERE src_id=? AND dst_id=?',(local,p)).fetchone()[0] == meta


def test_protected_relationship_change_trips_gate():
    s = Store(db_path())
    p, _ = imported(s)
    local = s.upsert_project('local', '/local')
    s.add_edge(local, 'PROJECT_SIMILAR', p, 'original')
    before = import_inventory(s)
    with s.cursor() as d:
        d.execute("UPDATE edges SET metadata='changed'")
    with pytest.raises(ValueError, match='inventory changed'):
        assert_import_inventory(s, before)


def test_registered_snapshot_is_not_reingested_as_local_files(tmp_path):
    from cartograph.ingest import ingest_path
    root = tmp_path / 'snapshot'
    root.mkdir()
    (root / '.git').mkdir()
    note = root / 'README.md'
    note.write_text('Original imported snapshot text')
    s = Store(db_path())
    ingest_path(root, s, Config())
    pid = s.project_id_by_name('snapshot')
    s.protect_project(pid, 'external-workstation')
    note.write_text('Changed live file must not overwrite imported snapshot')
    result = ingest_path(root, s, Config())
    assert result.files_indexed == 0
    with s.cursor() as d:
        assert d.execute('SELECT chunk_text FROM chunks').fetchone()[0] == 'Original imported snapshot text'


def test_field_links_do_not_rewrite_imported_snapshot():
    from cartograph.ingest import _link_shared_fields
    s = Store(db_path())
    s.upsert_project('SP Laptop | source', 'C:/source', 'research_paper')
    s.upsert_project('local', '/local', 'research_paper')
    before = import_inventory(s)
    _link_shared_fields(s)
    assert_import_inventory(s, before)


def test_entity_backfill_preserves_imported_provenance():
    from cartograph.entities import backfill
    s = Store(db_path())
    _, fid = imported(s)
    with s.cursor() as d:
        d.execute("INSERT INTO entities(kind,name) VALUES('paper','archive-only')")
        eid = d.execute("SELECT id FROM entities WHERE name='archive-only'").fetchone()[0]
        cid = d.execute('SELECT id FROM chunks WHERE file_id=?',(fid,)).fetchone()[0]
        d.execute("INSERT INTO mentions(entity_id,file_id,relation,count,evidence_chunk) VALUES(?,?,'CITES',0,?)",(eid,fid,cid))
        original = tuple(d.execute('SELECT * FROM mentions WHERE file_id=?',(fid,)).fetchone())
    backfill(s)
    with s.cursor() as d:
        assert tuple(d.execute('SELECT * FROM mentions WHERE file_id=?',(fid,)).fetchone()) == original


def test_nightly_ingestion_keeps_archived_projects(tmp_path, monkeypatch):
    from cartograph import improve, graphnet, evals
    from cartograph.persona import profile
    root = tmp_path / 'local'
    root.mkdir()
    (root / '.git').mkdir()
    (root / 'README.md').write_text('Current local project evidence')
    cfg = Config(roots=[str(root)])
    s = Store(db_path())
    p, f = imported(s)
    before = import_inventory(s)
    monkeypatch.setattr(improve, 'load_config', lambda: cfg)
    monkeypatch.setattr(improve, 'ensure_frontier_root', lambda c: c)
    monkeypatch.setattr(graphnet, 'build_graph', lambda *a, **k: {})
    persona = SimpleNamespace(preferences={}, learned_alpha=0, n_signals=0, top_fields=lambda n: [])
    monkeypatch.setattr(profile, 'load_persona', lambda *a: persona)
    monkeypatch.setattr(profile, 'build_from_corpus', lambda *a: persona)
    monkeypatch.setattr(profile, 'save_persona', lambda *a: None)
    monkeypatch.setattr(evals, 'run_eval', lambda *a, **k: {'ok':False})
    result = improve.run(do_scout=False, do_index=False, do_tune=False)
    assert result['steps']['ingest']['ok']
    assert_import_inventory(s, before)
    with s.cursor() as d:
        assert d.execute('SELECT count(*) FROM files WHERE id=? AND project_id=?',(f,p)).fetchone()[0] == 1
