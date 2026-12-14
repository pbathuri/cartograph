import hashlib
import os
import sqlite3

import pytest

from cartograph import retrieve
from cartograph.handoffs import create_handoff, read_handoff, resume_handoff, handoff_path
from cartograph.storage import Store
from cartograph.skill_catalog import sync_catalog, search_skills
from cartograph.source_snapshots import repair_sources


@pytest.fixture
def graph(tmp_path, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_HOME', str(tmp_path / 'home'))
    monkeypatch.setattr(retrieve, '_semantic_chunk_ids', lambda *a, **k: [])
    monkeypatch.setattr(retrieve, '_semantic_in_projects', lambda *a, **k: [])
    root = tmp_path / 'project'
    root.mkdir()
    source = root / 'example.py'
    source.write_text('transport_retry_timeout = 1\n', encoding="utf-8", newline="\n")
    store = Store(tmp_path / 'graph.sqlite')
    pid = store.upsert_project('sample', str(root))
    fid = store.upsert_file(pid, str(source), '.py', hashlib.sha1(source.read_bytes()).hexdigest())
    store.add_chunks(fid, [source.read_text()], ['L1'])
    return store, source, pid, fid


def create(graph, **kwargs):
    return create_handoff(graph[0], project='sample', goal='transport retry timeout',
                          summary='Investigated transport', request_id=kwargs.pop('request_id', 'first'), **kwargs)


def test_ready_immutable_history_and_no_main_writes(graph):
    store = graph[0]
    before = store.path.read_bytes()
    saved = create(graph, test_results=['reported passed'])
    assert saved['evidence_handles']
    assert saved['capture_receipt']['packet_origin'] == 'internal_task_context'
    assert read_handoff(store, saved['handoff_id']) == saved
    side_before = handoff_path(store).read_bytes()
    result = resume_handoff(store, saved['handoff_id'])
    assert result['state'] == 'ready', result['checks']
    assert result['handoff'] == saved
    assert create(graph, test_results=['reported passed']) == saved
    second = create(graph, request_id='second')
    assert second['handoff_id'] != saved['handoff_id']
    assert read_handoff(store, saved['handoff_id']) == saved
    assert store.path.read_bytes() == before
    with sqlite3.connect(handoff_path(store)) as db:
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            db.execute('UPDATE handoffs SET payload=?', ('{}',))
    # Resume itself leaves the saved handoff unchanged.
    before_resume = handoff_path(store).read_bytes()
    resume_handoff(store, second['handoff_id'])
    assert handoff_path(store).read_bytes() == before_resume
    assert side_before


@pytest.mark.parametrize('change', ['changed', 'removed'])
def test_disk_drift_without_graph_change(graph, change):
    saved = create(graph)
    before = graph[0].path.read_bytes()
    graph[1].write_text('new bytes', encoding="utf-8", newline="\n") if change == 'changed' else graph[1].unlink()
    result = resume_handoff(graph[0], saved['handoff_id'])
    assert result['state'] == 'needs_refresh'
    assert 'evidence:0' in result['reasons']
    assert graph[0].path.read_bytes() == before
    assert result['handoff'] == saved


@pytest.mark.parametrize('change', ['graph', 'snapshot', 'lineage', 'index', 'project'])
def test_revision_drift(graph, change, tmp_path):
    saved = create(graph)
    store = graph[0]
    if change == 'graph':
        store.upsert_project('other', str(tmp_path / 'other'))
    elif change == 'project':
        store.upsert_project('sample', str(tmp_path / 'elsewhere'))
    elif change == 'snapshot':
        graph[1].write_text('transport retry timeout changed', encoding="utf-8", newline="\n")
        repair_sources(store, project='sample', apply=True)
    elif change == 'lineage':
        store.path.with_name(store.path.name + '.lineage.sqlite').write_bytes(b'changed')
    else:
        from cartograph.config import index_dir
        index_dir().mkdir(parents=True)
        (index_dir() / 'progress.json').write_text('{}', encoding="utf-8", newline="\n")
    assert resume_handoff(store, saved['handoff_id'])['state'] == 'needs_refresh'


def test_snapshot_handle_pins_hash_and_ordinal(graph):
    graph[1].write_text('transport retry timeout repaired', encoding="utf-8", newline="\n")
    repair_sources(graph[0], project='sample', apply=True)
    saved = create(graph)
    handle = saved['evidence_handles'][0]
    assert handle['tool'] == 'expand_source_snapshot'
    assert handle['ordinal'] == 0
    assert handle['expected_source_hash'] == hashlib.sha1(graph[1].read_bytes()).hexdigest()
    assert resume_handoff(graph[0], saved['handoff_id'])['state'] == 'ready'


def test_skill_pinned_full_and_changed_version(graph, tmp_path):
    root = tmp_path / 'skills'
    path = root / 'transport' / 'SKILL.md'
    path.parent.mkdir(parents=True)
    original = '---\nname: transport\ndescription: transport retry timeout\n---\nFull instructions.\n'
    path.write_text(original, encoding="utf-8", newline="\n")
    sync_catalog([str(root)])
    candidate = search_skills('transport retry timeout')['skills'][0]
    selection = {'skill_id': candidate['id'], 'version': candidate['version']}
    saved = create(graph, skills=[selection])
    assert saved['skills'][0]['text'] == original
    assert resume_handoff(graph[0], saved['handoff_id'])['state'] == 'ready'
    path.write_text(original + 'New instructions.\n', encoding="utf-8", newline="\n")
    assert resume_handoff(graph[0], saved['handoff_id'])['state'] == 'needs_refresh'
    sync_catalog([str(root)])
    result = resume_handoff(graph[0], saved['handoff_id'])
    assert result['state'] == 'needs_refresh'
    assert result['handoff']['skills'][0]['text'] == original
    with pytest.raises(ValueError, match='current saved'):
        create(graph, request_id='old-version', skills=[selection])


def test_noinit_unknown_empty_stale_and_bounds(graph, tmp_path):
    store = graph[0]
    with pytest.raises(ValueError, match='Unknown'):
        read_handoff(store, 'missing')
    assert not handoff_path(store).exists()
    with pytest.raises(ValueError):
        create_handoff(store, project='sam', goal='x', summary='x', request_id='bad-scope')
    with pytest.raises(ValueError):
        create(graph, max_tokens=True)
    with pytest.raises(ValueError):
        create(graph, request_id='bad id')
    with pytest.raises(ValueError, match='2 MiB'):
        create(graph, test_results=['\u20ac' * 16000] * 100)
    graph[1].unlink()
    saved = create(graph)
    assert resume_handoff(store, saved['handoff_id'])['state'] == 'needs_refresh'
    store.upsert_project('empty', str(tmp_path))
    empty = create_handoff(store, project='empty', goal='nothing', summary='No evidence', request_id='empty')
    assert resume_handoff(store, empty['handoff_id'])['state'] == 'needs_refresh'


@pytest.mark.parametrize('alias', ['graph', 'source', 'lineage', 'catalog'])
@pytest.mark.parametrize('link', ['symlink', 'hardlink'])
def test_sidecar_alias_rejected(graph, tmp_path, alias, link):
    from cartograph.skill_catalog import catalog_path
    store = graph[0]
    targets = {'graph': store.path, 'source': store.path.with_name(store.path.name + '.sources.sqlite'),
               'lineage': store.path.with_name(store.path.name + '.lineage.sqlite'), 'catalog': catalog_path()}
    target = targets[alias]
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_bytes(b'preserve')
    before = target.read_bytes()
    side = handoff_path(store)
    side.symlink_to(target) if link == 'symlink' else os.link(target, side)
    with pytest.raises(ValueError):
        create(graph)
    assert target.read_bytes() == before


def test_mixed_capture_rejected(graph, monkeypatch):
    real = retrieve.task_context
    def changed(*args, **kwargs):
        packet = real(*args, **kwargs)
        graph[0].upsert_project('other', '/other')
        return packet
    monkeypatch.setattr(retrieve, 'task_context', changed)
    with pytest.raises(ValueError, match='changed during'):
        create(graph)
    assert not handoff_path(graph[0]).exists()


@pytest.mark.parametrize('field,value', [('goal', 'another goal'), ('project', 'other'),
                                        ('skills', [{'skill_id': 'id', 'version': 'version'}]),
                                        ('summary', 'different report')])
def test_request_id_mismatch_rejected(graph, field, value):
    saved = create(graph)
    args = dict(project='sample', goal='transport retry timeout', summary='Investigated transport', request_id='first')
    args[field] = value
    with pytest.raises(ValueError, match='different handoff request'):
        create_handoff(graph[0], **args)
    assert read_handoff(graph[0], saved['handoff_id']) == saved


def test_request_id_race_mismatch_rejected(graph, monkeypatch):
    from cartograph import handoffs
    saved = create(graph)
    real = handoffs._lookup
    calls = 0

    def missed_initial_lookup(*args):
        nonlocal calls
        calls += 1
        return None if calls == 1 else real(*args)

    monkeypatch.setattr(handoffs, '_lookup', missed_initial_lookup)
    with pytest.raises(ValueError, match='different handoff request'):
        create(graph, test_results=['competing request'])
    assert read_handoff(graph[0], saved['handoff_id']) == saved


@pytest.mark.parametrize('field,value', [('test_results', 'passed'), ('test_results', [{}]),
                                        ('open_questions', {}), ('open_questions', ['x'] * 101)])
def test_report_list_validation(graph, field, value):
    with pytest.raises(ValueError):
        create(graph, **{field: value})


def test_unsynced_skill_cannot_be_pinned(graph, tmp_path):
    root = tmp_path / 'skills'
    path = root / 'transport' / 'SKILL.md'
    path.parent.mkdir(parents=True)
    path.write_text('---\nname: transport\ndescription: transport retry timeout\n---\nOriginal\n', encoding="utf-8", newline="\n")
    sync_catalog([str(root)])
    candidate = search_skills('transport retry timeout')['skills'][0]
    path.write_text('Unsynced source change', encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match='source is not current'):
        create(graph, skills=[{'skill_id': candidate['id'], 'version': candidate['version']}])
    assert not handoff_path(graph[0]).exists()


@pytest.mark.parametrize('filename', ['ann/codes.npy', 'ann.json', 'build-manifest.json'])
def test_ann_or_manifest_only_drift(graph, filename):
    from cartograph.config import index_dir
    saved = create(graph)
    path = index_dir() / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'changed')
    result = resume_handoff(graph[0], saved['handoff_id'])
    assert result['state'] == 'needs_refresh'
    assert 'index_revision' in result['reasons']


def test_external_building_index_and_published_precedence(graph, tmp_path):
    import json
    from cartograph.config import index_dir
    from cartograph.handoffs import _state
    from cartograph.index_staging import pointer_path
    external = tmp_path / 'external-checkpoint'
    external.mkdir()
    pointer_path(index_dir()).parent.mkdir(parents=True, exist_ok=True)
    pointer_path(index_dir()).write_text(json.dumps({'index': str(index_dir().resolve()),
                                                   'checkpoint': str(external)}), encoding="utf-8", newline="\n")
    saved = create(graph)
    (external / 'ann.json').write_text('{}', encoding="utf-8", newline="\n")
    assert resume_handoff(graph[0], saved['handoff_id'])['state'] == 'needs_refresh'
    # Once a published index exists, unrelated external build writes are ignored.
    index_dir().mkdir()
    for filename in ('vectors.npy', 'chunk_ids.npy', 'project_ids.npy'):
        (index_dir() / filename).write_bytes(b'published')
    before = _state(graph[0], 'sample')['index_revision']
    (external / 'ann.json').write_text('{"new":true}', encoding="utf-8", newline="\n")
    assert _state(graph[0], 'sample')['index_revision'] == before


def test_source_changes_during_capture_rejected(graph, monkeypatch):
    real = retrieve.task_context

    def changed(*args, **kwargs):
        packet = real(*args, **kwargs)
        graph[1].write_text('modified after retrieval', encoding="utf-8", newline="\n")
        return packet

    monkeypatch.setattr(retrieve, 'task_context', changed)
    with pytest.raises(ValueError, match='Source changed during'):
        create(graph)
    assert not handoff_path(graph[0]).exists()


@pytest.fixture
def lineage_graph(graph, tmp_path):
    from cartograph.lineage_store import import_lineage
    from cartograph.lineage_queries import lineage_query
    target_root = tmp_path / 'consumer'
    target_root.mkdir()
    target = target_root / 'result.csv'
    target.write_text('result\n1\n', encoding="utf-8", newline="\n")
    graph[0].upsert_project('consumer', str(target_root))
    manifest = {'schema_version': 1, 'manifest_id': 'handoff-build', 'assertions': [{
        'id': 'result', 'relation': 'PRODUCES_ARTIFACT',
        'source': {'project': 'sample', 'path': graph[1].name},
        'target': {'project': 'consumer', 'path': 'result.csv', 'kind': 'artifact'},
        'evidence': [{'start_line': 1, 'end_line': 1,
                      'sha256': hashlib.sha256(graph[1].read_bytes()).hexdigest(),
                      'quote': graph[1].read_text().strip()}]}]}
    import_lineage(graph[0], manifest, apply=True)
    assertion_id = lineage_query(graph[0], 'sample')['items'][0]['assertion_id']
    return graph, manifest, assertion_id, target


def test_lineage_capture_ready_and_original_quotes(lineage_graph):
    graph, _, assertion_id, _ = lineage_graph
    saved = create(graph, lineage_ids=[assertion_id])
    assert saved['lineage_ids'] == [assertion_id]
    record = saved['lineage_evidence'][0]
    assert record['assertion_id'] == assertion_id
    assert record['evidence'][0]['quote'] == graph[1].read_text().strip()
    assert resume_handoff(graph[0], saved['handoff_id'])['state'] == 'ready'
    assert create(graph, lineage_ids=[assertion_id, assertion_id]) == saved
    incoming = create_handoff(graph[0], project='consumer', goal='result artifact', summary='Consumer context',
                              request_id='incoming', lineage_ids=[assertion_id])
    assert not incoming['evidence_handles']
    assert resume_handoff(graph[0], incoming['handoff_id'])['state'] == 'ready'


@pytest.mark.parametrize('endpoint', ['source', 'target'])
def test_lineage_endpoint_drift(lineage_graph, endpoint):
    graph, _, assertion_id, target = lineage_graph
    saved = create(graph, lineage_ids=[assertion_id])
    (graph[1] if endpoint == 'source' else target).write_text('changed', encoding="utf-8", newline="\n")
    resumed = resume_handoff(graph[0], saved['handoff_id'])
    assert resumed['state'] == 'needs_refresh'
    assert f'lineage:{assertion_id}' in resumed['reasons']
    assert resumed['handoff']['lineage_evidence'] == saved['lineage_evidence']


def test_lineage_missing_endpoint_capture_needs_refresh(lineage_graph):
    graph, _, assertion_id, target = lineage_graph
    target.unlink()
    saved = create(graph, lineage_ids=[assertion_id])
    assert resume_handoff(graph[0], saved['handoff_id'])['state'] == 'needs_refresh'
    target.write_text('result\n1\n', encoding="utf-8", newline="\n")
    assert resume_handoff(graph[0], saved['handoff_id'])['state'] == 'needs_refresh'


def test_lineage_superseded_manifest_preserves_old_ids(lineage_graph):
    import copy
    from cartograph.lineage_store import import_lineage
    from cartograph.lineage_queries import lineage_evidence
    graph, manifest, assertion_id, target = lineage_graph
    saved = create(graph, lineage_ids=[assertion_id])
    newer = copy.deepcopy(manifest)
    newer['assertions'][0]['id'] = 'new-result'
    import_lineage(graph[0], newer, apply=True)
    old = lineage_evidence(graph[0], assertion_id, project='sample')
    assert old['historical']
    assert old['evidence'] == saved['lineage_evidence'][0]['evidence']
    resumed = resume_handoff(graph[0], saved['handoff_id'])
    assert resumed['state'] == 'needs_refresh'
    assert f'lineage:{assertion_id}' in resumed['reasons']
    assert resumed['handoff'] == saved


def test_lineage_wrong_scope_and_validation(lineage_graph, tmp_path):
    graph, _, assertion_id, _ = lineage_graph
    graph[0].upsert_project('unrelated', str(tmp_path / 'unrelated'))
    with pytest.raises(ValueError, match='exact project scope'):
        create_handoff(graph[0], project='unrelated', goal='transport', summary='report',
                       request_id='wrong-scope', lineage_ids=[assertion_id])
    for value in ([True], [0], [-1], '1', list(range(1, 22))):
        with pytest.raises(ValueError, match='lineage_ids'):
            create(graph, lineage_ids=value)
