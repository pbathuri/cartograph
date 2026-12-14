"""Task logging records genuine lifecycle choices without rewriting read contracts."""
import hashlib
import json
import os
import sqlite3

import pytest
from cartograph.platform_support import supports_secure_file_ops

from typer.testing import CliRunner

from cartograph import task_logging as T, skill_catalog as C, skill_outcomes as S
from cartograph.config import Config, db_path
from cartograph.storage import Store
from cartograph import retrieve
from cartograph.cli import app
from cartograph.mcp_server import _handle


requires_secure_files = pytest.mark.skipif(not supports_secure_file_ops(), reason="Artifact hashing requires POSIX descriptor-pinned file access")


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    source = root / 'compiler.py'
    source.write_text('compiler checks validate compilation before release')
    store = Store(db_path())
    pid = store.upsert_project('project', str(root))
    fid = store.upsert_file(pid, str(source), '.py', hashlib.sha1(source.read_bytes()).hexdigest())
    store.add_chunks(fid, [source.read_text()], ['L1'])
    monkeypatch.setattr(retrieve, '_semantic_in_projects', lambda *a, **kw: [])
    monkeypatch.setattr(retrieve, '_semantic_chunk_ids', lambda *a, **kw: [])
    skill = tmp_path / 'skills' / 'compiler' / 'SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text('---\nname: compiler\ndescription: compiler checks\n---\nInspect compiler checks and document the result.\n')
    C.sync_catalog([str(skill.parent.parent)])
    monkeypatch.setattr(C, 'ensure_catalog_refresh', lambda **kw: {'ok': True, 'state': 'fresh', 'local_only': True}, raising=False)
    candidate = C.search_skills('compiler checks')['skills'][0]
    (root / 'result.txt').write_text('Observed the current compiler contract in source; no executed test claim.')
    return store, root, candidate


def begin(prepared, key='task-1'):
    store, root, _ = prepared
    return T.begin_task(store, Config(), goal='compiler checks', workspace=str(root), project='project', request_id=key)


def select(prepared, request='skill-1', **extra):
    _, root, item = prepared
    args = dict(goal='compiler checks', workspace=str(root), skill_id=item['id'], version=item['version'],
                reason='Applicable compiler inspection procedure', request_id=request)
    args.update(extra)
    return S.begin_skill(**args)['run_id']


def call(name, arguments=None):
    response = json.loads(_handle({'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments or {}}}))
    assert 'error' not in response, response
    result = response['result']
    assert not result.get('isError'), result
    return json.loads(result['content'][0]['text'])


def test_context_read_has_no_task_side_effect_and_begin_preserves_graph(prepared):
    store, root, _ = prepared
    graph = store.path.read_bytes()
    packet = retrieve.task_context('compiler checks', store, Config(), project='project')
    assert packet['completeness']['receipt_version'] == 1
    assert not T.tasks_path().exists()
    started = begin(prepared)
    assert started['state'] == 'open' and started['outcome'] is None
    assert started['context']['corpus_revision']
    assert started['context']['completeness']['exhaustive'] is False
    assert [e['stage'] for e in started['events']] == ['started']
    assert T.list_tasks()['open_tasks'] == 1
    assert store.path.read_bytes() == graph
    assert not S.outcomes_path().exists()


@requires_secure_files
def test_real_task_skill_lifecycle_and_history(prepared):
    task = begin(prepared)
    run = select(prepared)
    linked = T.link_skill(task['task_id'], run_id=run, reason='compiler procedure applies', request_id='link-1')
    assert linked['linked_skills'][0]['stage'] == 'instructions_delivered'
    with pytest.raises(ValueError, match='all linked'):
        T.finish_task(task['task_id'], outcome='succeeded', summary='Verified compiler source', evidence=['result.txt'], request_id='finish-1')
    S.record_skill(run, stage='applied', summary='Inspected compiler source following the saved procedure', request_id='apply')
    S.record_skill(run, stage='outcome', outcome='succeeded', summary='Documented observed compiler contract', evidence=['result.txt'], request_id='outcome')
    result = T.finish_task(task['task_id'], outcome='succeeded', summary='Verified compiler source', evidence=['result.txt'], request_id='finish-1')
    assert result['state'] == 'finished' and result['outcome'] == 'succeeded'
    assert result['events'][-1]['unresolved_skills'] == []
    assert result['events'][-1]['evidence'][0]['sha256'] == hashlib.sha256((prepared[1] / 'result.txt').read_bytes()).hexdigest()
    assert T.list_tasks()['open_tasks'] == 0
    with sqlite3.connect(T.tasks_path()) as db:
        for table in ('tasks', 'events', 'requests'):
            with pytest.raises(sqlite3.IntegrityError, match='append-only'):
                db.execute(f'DELETE FROM {table}')


def test_retries_replay_original_and_reject_conflicting_payload(prepared):
    task = begin(prepared)
    assert begin(prepared) == task
    with pytest.raises(ValueError, match='different payload'):
        T.begin_task(prepared[0], Config(), goal='other goal', workspace=str(prepared[1]), project='project', request_id='task-1')
    run = select(prepared)
    linked = T.link_skill(task['task_id'], run_id=run, reason='applicable', request_id='link')
    assert T.link_skill(task['task_id'], run_id=run, reason='applicable', request_id='link') == linked
    done = T.finish_task(task['task_id'], outcome='abandoned', summary='Task interrupted before application', request_id='stop')
    assert done['events'][-1]['unresolved_skills'][0]['stage'] == 'instructions_delivered'
    assert T.finish_task(task['task_id'], outcome='abandoned', summary='Task interrupted before application', request_id='stop') == done
    assert begin(prepared) == task  # original receipt, not falsely refreshed context
    with pytest.raises(ValueError, match='finished'):
        T.finish_task(task['task_id'], outcome='failed', summary='different report', request_id='new')


@requires_secure_files
def test_no_skill_requires_explicit_reason_and_evidence_for_success(prepared):
    task = begin(prepared)
    with pytest.raises(ValueError, match='no_skill_reason'):
        T.finish_task(task['task_id'], outcome='succeeded', summary='No special procedure needed', request_id='finish')
    with pytest.raises(ValueError, match='requires evidence'):
        T.finish_task(task['task_id'], outcome='succeeded', summary='No special procedure needed', no_skill_reason='No relevant catalog skill', request_id='finish')
    done = T.finish_task(task['task_id'], outcome='succeeded', summary='Source inspection complete', no_skill_reason='No applicable skill required for bounded inspection', evidence=['result.txt'], request_id='finish')
    assert done['events'][-1]['no_skill_reason']
    assert not S.outcomes_path().exists()


def test_wrong_goal_workspace_old_run_and_duplicate_link_rejected(prepared, tmp_path):
    old_run = select(prepared, request='old')
    task = begin(prepared)
    with pytest.raises(ValueError, match='predates'):
        T.link_skill(task['task_id'], run_id=old_run, reason='old selection', request_id='l1')
    wrong_goal = select(prepared, request='wrong', goal='different compiler goal')
    with pytest.raises(ValueError, match='goal/workspace'):
        T.link_skill(task['task_id'], run_id=wrong_goal, reason='wrong goal', request_id='l2')
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    wrong_workspace = select(prepared, request='else', workspace=str(elsewhere))
    with pytest.raises(ValueError, match='goal/workspace'):
        T.link_skill(task['task_id'], run_id=wrong_workspace, reason='wrong scope', request_id='l3')
    run = select(prepared, request='right')
    T.link_skill(task['task_id'], run_id=run, reason='correct', request_id='right')
    with pytest.raises(ValueError, match='already linked'):
        T.link_skill(task['task_id'], run_id=run, reason='repeat', request_id='different')


def test_failed_skill_blocks_success_but_can_close_failed_task(prepared):
    task = begin(prepared)
    run = select(prepared)
    T.link_skill(task['task_id'], run_id=run, reason='current procedure', request_id='link')
    S.record_skill(run, stage='applied', summary='Applied the compiler procedure to current source', request_id='apply')
    S.record_skill(run, stage='outcome', outcome='failed', summary='Compiler check found a discrepancy', request_id='outcome')
    with pytest.raises(ValueError, match='all linked'):
        T.finish_task(task['task_id'], outcome='succeeded', summary='Incorrect success', evidence=['result.txt'], request_id='finish')
    result = T.finish_task(task['task_id'], outcome='failed', summary='Compiler discrepancy retained', request_id='finish')
    assert result['events'][-1]['linked_skill_states'][0]['outcome'] == 'failed'


@requires_secure_files
def test_workspace_swap_and_unsafe_evidence_rejected(prepared):
    task = begin(prepared)
    _, root, _ = prepared
    os.link(root / 'result.txt', root / 'hardlink.txt')
    with pytest.raises(ValueError, match='unalias'):
        T.finish_task(task['task_id'], outcome='succeeded', summary='Source inspection complete', evidence=['hardlink.txt'], no_skill_reason='none required', request_id='finish')
    moved = root.with_name('moved')
    root.rename(moved)
    root.mkdir()
    (root / 'result.txt').write_text('replacement')
    with pytest.raises(ValueError, match='identity changed'):
        T.finish_task(task['task_id'], outcome='succeeded', summary='Source inspection complete', evidence=['result.txt'], no_skill_reason='none required', request_id='finish')


def test_mcp_writers_and_read_only_contract(prepared, monkeypatch):
    _, root, _ = prepared
    task = call('task_begin', dict(goal='compiler checks', workspace=str(root), project='project', request_id='native'))
    assert call('task_read', {'task_id': task['task_id']})['state'] == 'open'
    assert call('task_runs')['total'] == 1
    monkeypatch.setenv('CARTOGRAPH_MCP_READ_ONLY', '1')
    listed = json.loads(_handle({'id': 1, 'method': 'tools/list'}))['result']['tools']
    names = {x['name'] for x in listed}
    assert {'task_read', 'task_runs', 'task_context', 'skill_read'} <= names
    assert not {'task_begin', 'task_link_skill', 'task_finish'} & names
    for name in ('task_begin', 'task_link_skill', 'task_finish'):
        assert 'read-only' in json.loads(_handle({'id': 2, 'method': name, 'params': {}}))['error']['message']
    assert call('task_runs')['total'] == 1


def test_cli_begin_read_and_explicit_abstention(prepared):
    runner = CliRunner()
    start = runner.invoke(app, ['tasks', 'begin', 'compiler checks', '--workspace', str(prepared[1]), '--project', 'project', '--request-id', 'cli'])
    assert start.exit_code == 0, start.output
    task_id = json.loads(start.output)['task_id']
    result = runner.invoke(app, ['tasks', 'finish', task_id, '--outcome', 'abandoned', '--summary', 'Stopped before selecting skills', '--request-id', 'end', '--no-skill-reason', 'No skill selected before interruption'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)['outcome'] == 'abandoned'


def test_cross_task_reuse_rejected(prepared):
    first = begin(prepared, 'first')
    second = begin(prepared, 'second')
    run = select(prepared)
    T.link_skill(first['task_id'], run_id=run, reason='correct first task', request_id='link')
    with pytest.raises(ValueError, match='another task'):
        T.link_skill(second['task_id'], run_id=run, reason='cannot count twice', request_id='link')


def test_evidence_escape_and_degraded_refresh_reported(prepared, monkeypatch):
    monkeypatch.setattr(C, 'ensure_catalog_refresh', lambda **kw: {'ok': False, 'state': 'failed', 'local_only': True})
    task = begin(prepared)
    assert 'Catalog refresh degraded' in task['next_action']
    assert task['catalog_refresh']['ok'] is False
    with pytest.raises(ValueError, match='relative'):
        T.finish_task(task['task_id'], outcome='succeeded', summary='Source checked', request_id='finish', evidence=['../outside'], no_skill_reason='none required')


def test_link_bound(prepared, monkeypatch):
    task = begin(prepared)
    run = select(prepared)
    original = T._task
    def twenty(db, task_id):
        result = original(db, task_id)
        result['linked_skills'] = [{'run_id': str(i)} for i in range(20)]
        return result
    monkeypatch.setattr(T, '_task', twenty)
    with pytest.raises(ValueError, match='twenty'):
        T.link_skill(task['task_id'], run_id=run, reason='bounded', request_id='link')


def test_concurrent_idempotent_lifecycle(prepared):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        starts = list(pool.map(lambda _: begin(prepared), range(4)))
    assert len({t['task_id'] for t in starts}) == 1
    task_id = starts[0]['task_id']
    run = select(prepared)
    with ThreadPoolExecutor(max_workers=4) as pool:
        links = list(pool.map(lambda _: T.link_skill(task_id, run_id=run, reason='compiler procedure', request_id='link'), range(4)))
    assert all(result == links[0] for result in links)
    with ThreadPoolExecutor(max_workers=4) as pool:
        endings = list(pool.map(lambda _: T.finish_task(task_id, outcome='abandoned', summary='Interrupted before skill application', request_id='finish'), range(4)))
    assert all(result == endings[0] for result in endings)
    assert [e['stage'] for e in T.read_task(task_id)['events']] == ['started', 'skill_linked', 'finished']


def test_writable_startup_refresh_and_readonly_skip(monkeypatch):
    import io
    from cartograph import mcp_server as m
    calls = []
    monkeypatch.setattr(C, 'ensure_catalog_refresh', lambda **kw: calls.append(kw) or {'state': 'fresh', 'ok': True})
    monkeypatch.setattr(m.sys, 'stdin', io.StringIO(''))
    monkeypatch.setenv('CARTOGRAPH_MCP_WARM', '0')
    monkeypatch.setenv('CARTOGRAPH_MCP_READ_ONLY', '0')
    m.serve()
    assert calls == [{'allow_write': True}]
    monkeypatch.setattr(m.sys, 'stdin', io.StringIO(''))
    m.serve(read_only_mode=True)
    assert calls[-1] == {'allow_write': False}


@pytest.mark.parametrize('outcome', ['failed', 'abandoned'])
@pytest.mark.parametrize('replacement', [False, True])
def test_failed_or_abandoned_can_close_missing_or_replaced_workspace(prepared, outcome, replacement):
    task = begin(prepared)
    run = select(prepared)
    T.link_skill(task['task_id'], run_id=run, reason='compiler inspection selected', request_id='link')
    root = prepared[1]
    root.rename(root.with_name('original'))
    if replacement:
        root.mkdir()
        (root / 'result.txt').write_text('Replacement workspace is not valid task evidence')
    for denied_outcome, evidence in [('succeeded', []), ('succeeded', ['result.txt']), (outcome, ['result.txt'])]:
        with pytest.raises(ValueError, match='Workspace identity'):
            T.finish_task(task['task_id'], outcome=denied_outcome, summary='Cannot certify changed workspace',
                          evidence=evidence, request_id='denied')
    done = T.finish_task(task['task_id'], outcome=outcome, summary='Workspace unavailable before application', request_id='close')
    event = done['events'][-1]
    assert event['workspace_status'] == ('identity_changed' if replacement else 'missing')
    assert event['original_workspace_identity'] == task['workspace_identity']
    assert event['evidence'] == []
    assert event['unresolved_skills'][0]['stage'] == 'instructions_delivered'
    assert event['outcome'] == outcome
    assert T.finish_task(task['task_id'], outcome=outcome, summary='Workspace unavailable before application', request_id='close') == done


def test_missing_workspace_still_requires_explicit_no_skill_reason(prepared):
    task = begin(prepared)
    root = prepared[1]
    root.rename(root.with_name('original'))
    with pytest.raises(ValueError, match='no_skill_reason'):
        T.finish_task(task['task_id'], outcome='abandoned', summary='No workspace remains', request_id='close')
    result = T.finish_task(task['task_id'], outcome='abandoned', summary='No workspace remains', request_id='close',
                           no_skill_reason='Task interrupted before selecting a skill')
    assert result['events'][-1]['workspace_status'] == 'missing'


def test_required_evidence_native_cli_and_retry_binding(prepared):
    args = dict(goal='compiler checks', workspace=str(prepared[1]), project='project', request_id='required', required_evidence=['tests'])
    packet = call('task_begin', args)
    assert packet['context']['completeness']['required_candidate_types'] == ['tests']
    assert 'tests' in packet['context']['completeness']['missing_candidate_types']
    with pytest.raises(ValueError, match='different payload'):
        T.begin_task(prepared[0], Config(), **dict(args, required_evidence=['implementation']))
    result = CliRunner().invoke(app, ['tasks', 'begin', 'compiler checks', '--workspace', str(prepared[1]),
                                     '--project', 'project', '--request-id', 'cli-required', '--require', 'tests'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)['context']['completeness']['required_candidate_types'] == ['tests']


@pytest.mark.parametrize('required', [['source'] * 4, ['tests', 'tests'], ['source'] * 10000])
def test_required_evidence_bound_before_refresh_or_journal(prepared, monkeypatch, required):
    def unexpected_refresh(**kwargs):
        raise AssertionError('Invalid requirements must fail before refresh')
    monkeypatch.setattr(C, 'ensure_catalog_refresh', unexpected_refresh)
    with pytest.raises(ValueError, match='required_evidence'):
        T.begin_task(prepared[0], Config(), goal='compiler checks', workspace=str(prepared[1]),
                     project='project', request_id='invalid', required_evidence=required)
    assert not T.tasks_path().exists()


def test_required_evidence_schema_and_valid_retry(prepared):
    from cartograph.mcp_server import tool_list
    schema = next(tool for tool in tool_list() if tool['name'] == 'task_begin')['inputSchema']['properties']['required_evidence']
    assert schema['maxItems'] == 3 and schema['uniqueItems'] is True
    args = dict(goal='compiler checks', workspace=str(prepared[1]), project='project', request_id='all-types',
                required_evidence=['source', 'implementation', 'tests'])
    first = T.begin_task(prepared[0], Config(), **args)
    assert T.begin_task(prepared[0], Config(), **args) == first
