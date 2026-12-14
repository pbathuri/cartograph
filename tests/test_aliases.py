import hashlib
import os
import sqlite3

import pytest

from cartograph.aliases import alias_path, list_aliases, resolve_alias, retire_alias, set_alias
from cartograph.storage import Store


@pytest.fixture
def store(tmp_path):
    graph = Store(tmp_path / 'graph.sqlite')
    for name in ('old-SP', 'current', 'next'):
        graph.upsert_project(name, str(tmp_path / name))
    with graph.cursor() as conn:
        conn.execute("INSERT INTO project_retention(project_id,origin) SELECT id,'sp_import' FROM projects WHERE name='old-SP'")
        conn.executemany('INSERT INTO entities(kind,name) VALUES(?,?)', [('package', 'old'), ('package', 'new'), ('topic', 'new')])
    return graph


def declare(store, alias='old-SP', canonical='current', request_id='one', **kwargs):
    return set_alias(store, kind=kwargs.pop('kind', 'project'), alias=alias, canonical=canonical,
                     reason=kwargs.pop('reason', 'Explicit reviewed association'),
                     evidence=kwargs.pop('evidence', ['Local curator declaration']), request_id=request_id, **kwargs)


def test_read_does_not_create_sidecar(store):
    assert list_aliases(store)['total'] == 0
    assert resolve_alias(store, kind='project', name='old-SP')['state'] == 'not_linked'
    assert not alias_path(store).exists()


def test_declare_chain_replay_and_preserve_originals(store):
    before = hashlib.sha256(store.path.read_bytes()).hexdigest()
    first = declare(store)
    assert first['statement_truth'] == 'unverified'
    side_before = alias_path(store).read_bytes()
    assert declare(store)['status'] == 'unchanged'
    list_aliases(store)
    resolve_alias(store, kind='project', name='old-SP')
    assert alias_path(store).read_bytes() == side_before
    declare(store, alias='current', canonical='next', request_id='two')
    resolved = resolve_alias(store, kind='project', name='old-SP')
    assert resolved['chain'] == ['old-SP', 'current', 'next']
    assert resolved['chain_count'] == 2
    assert resolved['state'] == 'declared'
    assert len(resolved['graph_ids']) == 3
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == before
    with sqlite3.connect(store.path) as conn:
        assert conn.execute('SELECT name FROM projects ORDER BY id').fetchall() == [('old-SP',), ('current',), ('next',)]
        assert conn.execute('SELECT count(*) FROM project_retention').fetchone()[0] == 1
    with sqlite3.connect(alias_path(store)) as conn:
        with pytest.raises(sqlite3.IntegrityError, match='append-only'):
            conn.execute('DELETE FROM alias_events')
        with pytest.raises(sqlite3.IntegrityError, match='append-only'):
            conn.execute("UPDATE alias_events SET action='retire'")


def test_conflict_cycles_and_scoped_request_id(store):
    declare(store)
    with pytest.raises(ValueError, match='conflicts'):
        declare(store, canonical='next')
    with pytest.raises(ValueError, match='retire'):
        declare(store, canonical='next', request_id='other')
    with pytest.raises(ValueError, match='cycle'):
        declare(store, alias='current', canonical='old-SP')
    # A request key belongs to an exact kind/alias, not all declarations.
    declare(store, alias='current', canonical='next')
    assert list_aliases(store)['total'] == 2


def test_retire_and_replace_history(store):
    original = declare(store)
    retired = retire_alias(store, kind='project', alias='old-SP', reason='Withdrawn', request_id='retire')
    assert retired['retired_event_id'] == original['event_id']
    assert retire_alias(store, kind='project', alias='old-SP', reason='Withdrawn', request_id='retire')['status'] == 'unchanged'
    assert resolve_alias(store, kind='project', name='old-SP')['state'] == 'not_linked'
    assert declare(store)['status'] == 'unchanged'  # Replay cannot reactivate a retired event.
    assert list_aliases(store)['total'] == 0
    declare(store, canonical='next', request_id='replace')
    assert resolve_alias(store, kind='project', name='old-SP')['canonical'] == 'next'
    result = list_aliases(store, history=True, limit=1, offset=1)
    assert result['total'] == 3
    assert result['aliases'][0]['action'] == 'retire'


@pytest.mark.parametrize('mutation', [
    "UPDATE projects SET id=90 WHERE name='current'",
    "UPDATE projects SET path='/other/root' WHERE name='current'",
    "UPDATE projects SET name='renamed' WHERE name='old-SP'",
])
def test_changed_identity(store, mutation):
    declare(store)
    with store.cursor() as conn:
        conn.execute(mutation)
    result = resolve_alias(store, kind='project', name='old-SP')
    assert result['state'] == 'identity_changed'
    assert result['canonical'] is None
    retire_alias(store, kind='project', alias='old-SP', reason='Stale identity', request_id='retire')


def test_entity_kinds_exact_names_and_validation(store):
    declare(store, kind='package', alias='old', canonical='new')
    assert resolve_alias(store, kind='package', name='old')['canonical'] == 'new'
    assert resolve_alias(store, kind='topic', name='new')['state'] == 'not_linked'
    for kwargs in ({'alias': 'missing'}, {'alias': 'OLD-SP'}, {'canonical': 'old-SP'},
                   {'kind': 'file'}, {'reason': ''}, {'evidence': []}, {'evidence': ['x'] * 6},
                   {'evidence': 'not a list'}, {'request_id': ''}):
        with pytest.raises(ValueError):
            declare(store, **kwargs)


@pytest.mark.parametrize('suffix', ['', '.sources.sqlite', '.lineage.sqlite', '.catalog.sqlite', '.handoffs.sqlite'])
@pytest.mark.parametrize('link', ['hard', 'symbolic'])
def test_protected_sidecar_paths(store, suffix, link):
    target = store.path.with_name(store.path.name + suffix)
    if suffix:
        target.write_bytes(b'protected original')
    side = alias_path(store)
    if link == 'hard':
        os.link(target, side)
    else:
        side.symlink_to(target)
    before = target.read_bytes()
    with pytest.raises(ValueError, match='Unsafe'):
        declare(store)
    with pytest.raises(ValueError, match='Unsafe'):
        list_aliases(store)
    assert target.read_bytes() == before


def test_bounded_chain_and_pagination(store):
    for i in range(34):
        store.upsert_project(f'p{i}', f'/p{i}')
    for i in range(31, -1, -1):
        declare(store, alias=f'p{i}', canonical=f'p{i+1}', request_id=f'r{i}')
    assert resolve_alias(store, kind='project', name='p0')['chain_count'] == 32
    with pytest.raises(ValueError, match='bounded depth'):
        declare(store, alias='p33', canonical='p0')
    for kwargs in ({'limit': 0}, {'limit': 101}, {'offset': -1}, {'history': 'yes'}, {'limit': True}):
        with pytest.raises(ValueError):
            list_aliases(store, **kwargs)


def test_replaced_graph_file_is_not_same_identity(store, tmp_path):
    declare(store)
    replacement = tmp_path / 'replacement.sqlite'
    replacement.write_bytes(store.path.read_bytes())
    replacement.replace(store.path)
    assert resolve_alias(store, kind='project', name='old-SP')['state'] == 'identity_changed'


@pytest.mark.parametrize('suffix', ['-journal', '-wal', '-shm'])
def test_sqlite_companion_cannot_alias_graph(store, suffix):
    companion = alias_path(store).with_name(alias_path(store).name + suffix)
    os.link(store.path, companion)
    original = store.path.read_bytes()
    with pytest.raises(ValueError, match='Unsafe'):
        declare(store)
    assert store.path.read_bytes() == original


def test_catalog_is_protected(store, tmp_path, monkeypatch):
    catalog = tmp_path / 'catalog.json'
    catalog.write_text('{"original": true}')
    monkeypatch.setattr('cartograph.aliases.catalog_path', lambda: catalog)
    os.link(catalog, alias_path(store))
    with pytest.raises(ValueError, match='Unsafe'):
        declare(store)
    assert catalog.read_text() == '{"original": true}'
