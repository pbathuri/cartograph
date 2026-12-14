import hashlib

import pytest

from cartograph.storage import Store
from cartograph.source_snapshots import repair_sources, snapshot_candidates, expand_snapshot, snapshot_revision, snapshot_path


@pytest.fixture
def graph(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    source = root / 'example.py'
    source.write_text('old_term = 1\n')
    store = Store(tmp_path / 'graph.sqlite')
    pid = store.upsert_project('sample', str(root))
    fid = store.upsert_file(pid, str(source), '.py', hashlib.sha1(source.read_bytes()).hexdigest())
    with store.cursor() as c:
        c.execute('INSERT INTO chunks(file_id,chunk_text,ordinal,locator) VALUES(?,?,0,?)', (fid, 'old_term = 1', 'L1'))
    return store, source, pid, fid


def test_dryrun_history_and_main_graph_unchanged(graph):
    store, source, pid, fid = graph
    before = store.path.read_bytes()
    assert snapshot_revision(store) == 'absent'
    source.write_text('new_term = 2\n')
    assert repair_sources(store, project='sample')['counts']['planned'] == 1
    assert snapshot_revision(store) == 'absent'
    a = repair_sources(store, project='sample', apply=True)
    sid = a['files'][0]['snapshot_id']
    assert a['counts']['created'] == 1
    assert repair_sources(store, project='sample', apply=True)['counts']['unchanged'] == 1
    result = snapshot_candidates(store, pid, 'new_term')
    assert result['current_file_ids'] == [fid]
    assert result['items'][0]['snapshot_id'] == sid
    source.write_text('next_term = 3\n')
    assert not snapshot_candidates(store, pid, 'new_term')['items']
    assert repair_sources(store, project='sample', apply=True)['counts']['created'] == 1
    old = expand_snapshot(store, sid, project='sample')
    assert old['chunks'][0]['text'] == 'new_term = 2'
    assert old['source_freshness']['state'] == 'changed'
    assert old['semantic_freshness'] == 'not_indexed'
    assert store.path.read_bytes() == before
    with store.cursor() as c:
        assert c.execute('SELECT chunk_text FROM chunks').fetchone()[0] == 'old_term = 1'


def test_empty_missing_and_scope(graph):
    store, source, pid, fid = graph
    source.write_text('')
    sid = repair_sources(store, project='sample', apply=True)['files'][0]['snapshot_id']
    assert snapshot_candidates(store, pid, 'old_term')['current_file_ids'] == [fid]
    with pytest.raises(ValueError):
        expand_snapshot(store, sid, project='other')
    with pytest.raises(ValueError):
        expand_snapshot(store, sid, project='sample', expected_source_hash='bad')
    source.unlink()
    assert repair_sources(store, project='sample', apply=True)['counts']['skipped'] == 1
    assert not snapshot_candidates(store, pid, 'old_term')['current_file_ids']
    with pytest.raises(ValueError, match='anchor ordinal'):
        expand_snapshot(store, sid, project='sample')


def test_protected_and_bad_sources(graph):
    store, source, pid, fid = graph
    store.protect_project(pid, 'import')
    source.write_text('changed')
    assert repair_sources(store, project='sample', apply=True)['status'] == 'protected'
    assert snapshot_revision(store) == 'absent'


def test_corrupt_sidecar_and_graph_identity(graph):
    store, source, pid, fid = graph
    source.write_text('new_term')
    repair_sources(store, project='sample', apply=True)
    with store.cursor() as c:
        c.execute('UPDATE files SET hash=? WHERE id=?', ('0'*40, fid))
    assert not snapshot_candidates(store, pid, 'new_term')['current_file_ids']
    side = snapshot_path(store)
    side.write_bytes(b'corrupt database')
    before = store.path.read_bytes()
    assert 'error' in snapshot_candidates(store, pid, 'new_term')
    assert repair_sources(store, project='sample', apply=True)['counts']['skipped'] == 1
    assert store.path.read_bytes() == before


@pytest.mark.parametrize('content,reason', [(b'\xff','non_utf8_source'), (b'\x00','binary_source')])
def test_bad_encoding(graph, content, reason):
    store, source, _, _ = graph
    source.write_bytes(content)
    assert repair_sources(store, project='sample', apply=True)['reasons'] == {reason: 1}
    assert snapshot_revision(store) == 'absent'


def test_symlink_escape(graph, tmp_path):
    store, source, _, _ = graph
    outside = tmp_path / 'outside.py'
    outside.write_text('outside')
    source.unlink()
    source.symlink_to(outside)
    assert repair_sources(store, project='sample', apply=True)['reasons'] == {'outside_project_or_symlink_escape': 1}


def test_limits_and_normalized_exact_bytes(graph):
    store, source, pid, _ = graph
    source.write_bytes(b'new_term = 1\r\nsecond_line = 2\r\n')
    assert repair_sources(store, project='sample', max_bytes=2)['reasons'] == {'size_limit': 1}
    first = repair_sources(store, project='sample', apply=True)
    sid = first['files'][0]['snapshot_id']
    expanded = expand_snapshot(store, sid, project='sample')
    assert expanded['chunks'][0]['text'] == 'new_term = 1\nsecond_line = 2'
    assert expanded['chunks'][0]['locator'] == 'L1-2'
    assert expanded['source_hash'] == hashlib.sha1(source.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        expand_snapshot(store, sid, project='sample', max_tokens=1)
    second = source.with_name('second.py')
    second.write_text('initial')
    store.upsert_file(pid, str(second), '.py', hashlib.sha1(second.read_bytes()).hexdigest())
    assert repair_sources(store, project='sample', limit=1)['status'] == 'partial'


def test_legacy_import_protection(graph):
    store, source, _, _ = graph
    store.upsert_project('SP Laptop | legacy', str(source.parent))
    assert repair_sources(store, project='SP Laptop | legacy', apply=True)['status'] == 'protected'
    assert snapshot_revision(store) == 'absent'


def test_window_budget_and_count_before_limit(graph):
    import json
    store, source, pid, _ = graph
    source.write_text(('new_term ' + 'x'*100 + '\n') * 80)
    sid = repair_sources(store, project='sample', apply=True)['files'][0]['snapshot_id']
    found = snapshot_candidates(store, pid, 'new_term', limit=1)
    assert found['considered'] > len(found['items']) == 1
    assert found['validated_heads_count'] == 1
    packet = expand_snapshot(store, sid, project='sample', ordinal=2, before=2, after=2, max_tokens=500)
    assert packet['estimated_tokens'] == (len(json.dumps(packet))+3)//4 <= 500
    assert any(c['ordinal'] == 2 for c in packet['chunks'])
    assert not packet['receipt']['complete_within_requested_window']
    assert not packet['receipt']['covers_entire_file']
    with pytest.raises(ValueError, match='anchor ordinal'):
        expand_snapshot(store, sid, project='sample', ordinal=999)
    for kwargs in ({'before': True}, {'after': 6}, {'max_tokens': True}, {'ordinal': False}):
        with pytest.raises(ValueError):
            expand_snapshot(store, sid, project='sample', **kwargs)
    for kwargs in ({'apply': 1}, {'limit': True}, {'max_bytes': True}):
        with pytest.raises(ValueError):
            repair_sources(store, project='sample', **kwargs)


def test_idempotence_revision_and_missing_freshness(graph):
    store, source, _, _ = graph
    source.write_text('new_term')
    sid = repair_sources(store, project='sample', apply=True)['files'][0]['snapshot_id']
    revision = snapshot_revision(store)
    raw = snapshot_path(store).read_bytes()
    repair_sources(store, project='sample', apply=True)
    assert snapshot_revision(store) == revision
    assert snapshot_path(store).read_bytes() == raw
    source.unlink()
    assert expand_snapshot(store, sid, project='sample')['source_freshness']['state'] == 'unavailable'


def test_source_change_before_commit_rolls_back_snapshot(graph, monkeypatch):
    import sqlite3
    from cartograph import source_snapshots as S
    store, source, _, _ = graph
    before = store.path.read_bytes()
    source.write_text('captured version')
    real_chunk = S.chunk_sections

    def changed_during_chunking(sections):
        source.write_text('new user work during capture')
        return real_chunk(sections)

    monkeypatch.setattr(S, 'chunk_sections', changed_during_chunking)
    result = S.repair_sources(store, project='sample', apply=True)
    assert result['counts']['created'] == 0
    assert result['counts']['skipped'] == 1
    with sqlite3.connect(snapshot_path(store)) as db:
        assert db.execute('SELECT count(*) FROM snapshots').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM heads').fetchone()[0] == 0
    assert source.read_text() == 'new user work during capture'
    assert store.path.read_bytes() == before


def test_sidecar_paths_are_graph_specific(graph):
    store, source, _, _ = graph
    source.write_text('new_term')
    other = Store(store.path.with_name('other.sqlite'))
    pid = other.upsert_project('sample', str(source.parent))
    other.upsert_file(pid, str(source), '.py', '0'*40)
    named = Store(store.path.with_name('source_snapshots.sqlite'))
    pid = named.upsert_project('sample', str(source.parent))
    named.upsert_file(pid, str(source), '.py', '0'*40)
    paths = {snapshot_path(s) for s in (store, other, named)}
    assert len(paths) == 3
    for s in (store, other, named):
        before = s.path.read_bytes()
        assert repair_sources(s, project='sample', apply=True)['counts']['created'] == 1
        assert s.path.read_bytes() == before
        assert snapshot_path(s).name == s.path.name + '.sources.sqlite'


def test_sidecar_symlink_never_writes_graph(graph):
    store, source, _, _ = graph
    source.write_text('new_term')
    side = snapshot_path(store)
    side.symlink_to(store.path)
    before = store.path.read_bytes()
    with pytest.raises(ValueError, match='Unsafe'):
        snapshot_path(store)
    with pytest.raises(ValueError, match='Unsafe'):
        snapshot_revision(store)
    assert repair_sources(store, project='sample', apply=True)['counts']['skipped'] == 1
    assert store.path.read_bytes() == before


def test_aggregate_read_and_head_caps(graph, monkeypatch):
    import cartograph.source_snapshots as snapshots
    store, source, pid, _ = graph
    source.write_text('new_term first')
    other = source.with_name('other.py')
    other.write_text('new_term second')
    store.upsert_file(pid, str(other), '.py', '0'*40)
    repair_sources(store, project='sample', apply=True)
    monkeypatch.setattr(snapshots, 'MAX_SEARCH_BYTES', len(source.read_bytes()))
    result = snapshot_candidates(store, pid, 'new_term')
    assert result['partial'] and result['reason'] == 'read_budget'
    assert result['read_budget_used'] <= len(source.read_bytes())
    assert result['validated_heads_count'] == 1
    monkeypatch.setattr(snapshots, 'MAX_SEARCH_BYTES', 10000)
    monkeypatch.setattr(snapshots, 'MAX_HEADS', 1)
    result = snapshot_candidates(store, pid, 'new_term')
    assert result['partial'] and result['reason'] == 'head_validation_limit'
    assert result['validated_heads_count'] == 1
    monkeypatch.setattr(snapshots, '_read', lambda *a, **kw: pytest.fail('empty search read a source'))
    assert snapshot_candidates(store, pid, '   !!!')['validated_heads_count'] == 0
