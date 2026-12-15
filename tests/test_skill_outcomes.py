import hashlib
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from cartograph.platform_support import supports_secure_file_ops


from cartograph import skill_catalog as C
from cartograph import skill_outcomes as O
from cartograph.config import home


requires_secure_files = pytest.mark.skipif(not supports_secure_file_ops(), reason="Artifact hashing requires POSIX descriptor-pinned file access")


@pytest.fixture
def prepared(tmp_path):
    root = tmp_path / 'sources'
    root.mkdir()
    source = root / 'SKILL.md'
    source.write_text('---\nname: compiler\ndescription: compiler checks\n---\nRun compiler checks.\n')
    C.sync_catalog([str(root)])
    item = C.search_skills('compiler')['skills'][0]
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'result.txt').write_text('compiler checks passed')
    kwargs = dict(goal='compiler checks', skill_id=item['id'], version=item['version'],
                  workspace=str(workspace), reason='Use the compiler procedure', request_id='begin-1')
    return kwargs, source, workspace


def apply(run_id, request_id='apply-1'):
    return O.record_skill(run_id, stage='applied', summary='Used the compiler procedure to inspect the project', request_id=request_id)


@requires_secure_files
def test_state_ordering_and_agent_reported_evidence(prepared):
    kwargs, _, _ = prepared
    started = O.begin_skill(**kwargs)
    run_id = started['run_id']
    assert started['skill']['text'].endswith('Run compiler checks.\n')
    assert [e['stage'] for e in started['run']['events']] == ['selected', 'instructions_delivered']
    assert 'skill' not in O.read_skill_run(run_id)
    with pytest.raises(ValueError, match='requires an applied'):
        O.record_skill(run_id, stage='outcome', summary='Looks complete', outcome='succeeded', request_id='too-early', evidence=['result.txt'])
    apply(run_id)
    with pytest.raises(ValueError, match='at least one'):
        O.record_skill(run_id, stage='outcome', summary='Looks complete', outcome='succeeded', request_id='no-evidence')
    done = O.record_skill(run_id, stage='outcome', summary='Compiler output was recorded', outcome='succeeded', request_id='done', evidence=['result.txt'])
    event = done['events'][-1]
    assert event['assessment'] == 'agent_reported'
    assert event['evidence'][0]['sha256'] == hashlib.sha256(b'compiler checks passed').hexdigest()
    assert 'contents' not in event['evidence'][0]
    assert O.list_skill_runs()['reported_outcomes'] == {'succeeded': 1}
    with pytest.raises(ValueError, match='transition'):
        apply(run_id, 'too-late')


def test_stale_source_and_history_after_catalog_update(prepared):
    kwargs, source, _ = prepared
    run = O.begin_skill(**kwargs)
    source.write_text(source.read_text() + 'Changed.\n')
    with pytest.raises(ValueError, match='not current'):
        apply(run['run_id'])
    assert len(O.read_skill_run(run['run_id'])['events']) == 2
    C.sync_catalog([str(source.parent)])
    with pytest.raises(ValueError, match='not current'):
        O.begin_skill(**(kwargs | {'request_id': 'old-version'}))
    assert O.begin_skill(**kwargs) == run
    abandoned = O.record_skill(run['run_id'], stage='outcome', summary='Source instructions changed', outcome='abandoned', request_id='abandon')
    assert abandoned['version'] == kwargs['version']


@requires_secure_files
def test_outcome_remains_pinned_after_application(prepared):
    kwargs, source, _ = prepared
    run_id = O.begin_skill(**kwargs)['run_id']
    apply(run_id)
    source.write_text(source.read_text() + 'New instructions.\n')
    C.sync_catalog([str(source.parent)])
    done = O.record_skill(run_id, stage='outcome', summary='Recorded artifact from original procedure', outcome='succeeded', evidence=['result.txt'], request_id='done')
    assert done['version'] == kwargs['version']


def test_idempotence_and_concurrent_transition(prepared):
    kwargs, _, _ = prepared
    with ThreadPoolExecutor(max_workers=4) as pool:
        begins = list(pool.map(lambda _: O.begin_skill(**kwargs), range(4)))
    assert all(run == begins[0] for run in begins)
    run_id = begins[0]['run_id']
    with pytest.raises(ValueError, match='different payload'):
        O.begin_skill(**(kwargs | {'reason': 'Different reason'}))
    with ThreadPoolExecutor(max_workers=4) as pool:
        applied = list(pool.map(lambda _: apply(run_id), range(4)))
    assert all(run == applied[0] for run in applied)
    assert len(O.read_skill_run(run_id)['events']) == 3
    with pytest.raises(ValueError, match='transition'):
        apply(run_id, 'other-key')
    with pytest.raises(ValueError, match='different payload'):
        O.record_skill(run_id, stage='applied', summary='Changed application description here', request_id='apply-1')


def test_racing_distinct_application_keys_only_one_wins(prepared):
    kwargs, _, _ = prepared
    run_id = O.begin_skill(**kwargs)['run_id']
    def attempt(index):
        try:
            apply(run_id, f'apply-{index}')
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1
    assert len(O.read_skill_run(run_id)['events']) == 3


@requires_secure_files
def test_artifact_paths_missing_escape_and_bounds(prepared, tmp_path):
    kwargs, _, workspace = prepared
    outside = tmp_path / 'outside.txt'
    outside.write_text('private')
    (workspace / 'alias').symlink_to(outside)
    (workspace / 'directory').mkdir()
    (workspace / 'large').write_bytes(b'x' * (2 * 1024 * 1024 + 1))
    run_id = O.begin_skill(**kwargs)['run_id']
    apply(run_id)
    for path in ['missing', '../outside.txt', str(outside), 'alias', 'directory', 'large']:
        with pytest.raises(ValueError):
            O.record_skill(run_id, stage='outcome', summary='Report with invalid artifact', outcome='succeeded', request_id=f'bad-{path}', evidence=[path])
    assert len(O.read_skill_run(run_id)['events']) == 3


def test_read_only_calls_do_not_create_files(tmp_path, monkeypatch):
    fresh = tmp_path / 'new-home'
    monkeypatch.setenv('CARTOGRAPH_HOME', str(fresh))
    assert O.list_skill_runs()['total'] == 0
    with pytest.raises(ValueError, match='Unknown'):
        O.read_skill_run('missing')
    with pytest.raises(ValueError, match='Unknown'):
        apply('missing')
    assert not fresh.exists()


def test_journal_does_not_mutate_graph_catalog_or_source(prepared):
    kwargs, source, _ = prepared
    graph = home() / 'graph.sqlite'
    graph.write_bytes(b'graph sentinel')
    protected = [graph, C.catalog_path(), source]
    before = [p.read_bytes() for p in protected]
    run_id = O.begin_skill(**kwargs)['run_id']
    apply(run_id)
    O.record_skill(run_id, stage='outcome', summary='Procedure did not complete', outcome='failed', request_id='failed')
    O.list_skill_runs()
    O.read_skill_run(run_id)
    assert [p.read_bytes() for p in protected] == before


@pytest.mark.parametrize('link_kind', ['symlink', 'hardlink'])
@pytest.mark.parametrize('target_name', ['graph.sqlite', 'sources.sqlite', 'lineage.sqlite', 'skills/catalog.json'])
def test_journal_rejects_aliases(prepared, link_kind, target_name):
    kwargs, _, _ = prepared
    target = home() / target_name
    if not target.exists():
        target.write_bytes(b'protected sentinel')
    before = target.read_bytes()
    if link_kind == 'symlink':
        O.outcomes_path().symlink_to(target)
    else:
        os.link(target, O.outcomes_path())
    for call in [lambda: O.begin_skill(**kwargs), O.list_skill_runs, lambda: O.read_skill_run('unknown')]:
        with pytest.raises(ValueError, match='symlink|unaliased'):
            call()
    assert target.read_bytes() == before


def test_append_only_sql_and_bounded_listing(prepared):
    kwargs, _, _ = prepared
    O.begin_skill(**kwargs)
    with sqlite3.connect(O.outcomes_path()) as db:
        with pytest.raises(sqlite3.IntegrityError, match='append-only'):
            db.execute('DELETE FROM events')
    assert O.list_skill_runs(skill_id=kwargs['skill_id'], limit=1)['total'] == 1
    assert O.list_skill_runs(skill_id='unknown')['total'] == 0
    for limit in [0, 101, True, '1']:
        with pytest.raises(ValueError):
            O.list_skill_runs(limit=limit)


@requires_secure_files
def test_success_retry_does_not_reread_deleted_artifact(prepared):
    kwargs, _, workspace = prepared
    run_id = O.begin_skill(**kwargs)['run_id']
    apply(run_id)
    record = dict(stage='outcome', summary='Recorded actual compiler result artifact', outcome='succeeded',
                  evidence=['result.txt'], request_id='done')
    first = O.record_skill(run_id, **record)
    (workspace / 'result.txt').unlink()
    assert O.record_skill(run_id, **record) == first


def test_idempotent_begin_survives_missing_workspace(prepared):
    kwargs, _, workspace = prepared
    first = O.begin_skill(**kwargs)
    (workspace / 'result.txt').unlink()
    workspace.rmdir()
    assert O.begin_skill(**kwargs) == first


@requires_secure_files
def test_nested_symlink_and_hardlink_artifacts_rejected(prepared, tmp_path):
    kwargs, _, workspace = prepared
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'secret').write_text('secret')
    (workspace / 'nested').symlink_to(outside, target_is_directory=True)
    os.link(outside / 'secret', workspace / 'hardlink')
    run_id = O.begin_skill(**kwargs)['run_id']
    apply(run_id)
    for artifact in ['nested/secret', 'hardlink']:
        with pytest.raises(ValueError):
            O.record_skill(run_id, stage='outcome', summary='Invalid artifact observation attempt', outcome='succeeded',
                           evidence=[artifact], request_id=artifact)
    assert len(O.read_skill_run(run_id)['events']) == 3


@requires_secure_files
def test_oversized_combined_evidence_rolls_back(prepared):
    kwargs, _, workspace = prepared
    paths = []
    for index in range(5):
        name = f'large-{index}'
        (workspace / name).write_bytes(b'x' * (2 * 1024 * 1024))
        paths.append(name)
    run_id = O.begin_skill(**kwargs)['run_id']
    apply(run_id)
    with pytest.raises(ValueError, match='8 MiB'):
        O.record_skill(run_id, stage='outcome', summary='Too many large artifacts', outcome='succeeded',
                       evidence=paths, request_id='too-large')
    assert len(O.read_skill_run(run_id)['events']) == 3


def test_explicit_selection_without_recommendation_is_allowed(prepared, monkeypatch):
    kwargs, _, _ = prepared
    monkeypatch.setattr(C, 'search_skills', lambda _: {'skills': [], 'algorithm_version': 'test-ranker'})
    begun = O.begin_skill(**kwargs)
    assert begun['run']['recommended'] is False
    assert begun['run']['recommended_ids'] == []
    assert begun['run']['recommendation_algorithm'] == 'test-ranker'
    assert begun['run']['recommendation_authority'] == 'none'


def test_record_request_ids_are_scoped_per_run_and_operation(prepared):
    kwargs, _, _ = prepared
    first = O.begin_skill(**kwargs)['run_id']
    second = O.begin_skill(**(kwargs | {'request_id': 'begin-2'}))['run_id']
    assert apply(first)['stage'] == 'applied'
    assert apply(second)['stage'] == 'applied'
    assert len(O.read_skill_run(first)['events']) == 3
    assert len(O.read_skill_run(second)['events']) == 3
    with pytest.raises(ValueError, match='different payload'):
        O.record_skill(first, stage='applied', summary='Changed description for same request', request_id='apply-1')
    third = O.begin_skill(**(kwargs | {'request_id': 'apply-1'}))['run_id']
    assert apply(third, 'apply-1')['stage'] == 'applied'


@requires_secure_files
def test_replaced_workspace_rejected_but_abandon_without_evidence_allowed(prepared):
    kwargs, _, workspace = prepared
    begun = O.begin_skill(**kwargs)
    run_id = begun['run_id']
    apply(run_id)
    original = workspace.with_name('original-workspace')
    workspace.rename(original)
    workspace.mkdir()
    (workspace / 'result.txt').write_text('different directory artifact')
    with pytest.raises(ValueError, match='Workspace identity changed'):
        O.record_skill(run_id, stage='outcome', summary='Replacement workspace artifact attempt', outcome='succeeded',
                       evidence=['result.txt'], request_id='replaced')
    assert len(O.read_skill_run(run_id)['events']) == 3
    (workspace / 'result.txt').unlink()
    workspace.rmdir()
    abandoned = O.record_skill(run_id, stage='outcome', summary='Original workspace is no longer available',
                               outcome='abandoned', request_id='abandon')
    assert abandoned['outcome'] == 'abandoned'


def test_begin_receipt_scopes_replayed_observation_to_original_delivery(prepared):
    kwargs, source, workspace = prepared
    first = O.begin_skill(**kwargs)
    observation = first['skill']['source_observation']
    assert observation['scope'] == 'original_delivery'
    assert observation['observed_at'] == first['delivery_receipt']['delivered_at']
    assert first['delivery_receipt']['observation_scope'] == 'original_delivery'
    assert 'no fresh source check' in first['delivery_receipt']['retry_semantics']
    assert first['run']['workspace_identity'] == {'device': workspace.stat().st_dev, 'inode': workspace.stat().st_ino}
    source.unlink()
    (workspace / 'result.txt').unlink()
    workspace.rmdir()
    replay = O.begin_skill(**kwargs)
    assert replay == first
    assert len(O.read_skill_run(first['run_id'])['events']) == 2


def test_replay_during_uncommitted_first_schema(prepared):
    """A visible new journal file is not evidence that its schema is committed."""
    writer = O._connect(True)
    reader = O._connect()
    try:
        assert reader is not None
        assert O._replay(reader, 'first', {'operation': 'begin'}) is None
    finally:
        reader.close()
        writer.rollback()
        writer.close()
    kwargs, _, _ = prepared
    first = O.begin_skill(**kwargs)
    assert O.begin_skill(**kwargs) == first
