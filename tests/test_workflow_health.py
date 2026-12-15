import hashlib
import json

import pytest
from typer.testing import CliRunner

from cartograph import task_logging as T, skill_outcomes as S, skill_catalog as C
from cartograph.config import home
from cartograph.workflow_health import workflow_health
from cartograph.mcp_server import _handle, tool_list
from cartograph.cli import app


def call(name, arguments=None):
    raw = json.loads(_handle({'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments or {}}}))
    assert 'error' not in raw, raw
    result = raw['result']
    assert not result.get('isError'), result
    return json.loads(result['content'][0]['text'])


def snapshot():
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in home().rglob('*') if p.is_file()}


@pytest.fixture
def history():
    db = T._connect(True)
    for i in range(6):
        tid = str(i)
        packet = {'completeness': {'status': 'bounded_candidates' if i == 1 else 'partial'},
                  'skill_selection': 'no_suitable_skill' if i == 0 else 'candidates',
                  'chunks': [{'text': 'PRIVATE SOURCE TEXT MUST NOT APPEAR'}]}
        db.execute('INSERT INTO tasks VALUES(?,?)', (tid, json.dumps({'goal': 'PRIVATE TASK GOAL', 'context': packet})))
        T._event(db, tid, 'started')
    for tid, run in [('2', 'failed'), ('3', 'pending'), ('4', 'missing'), ('5', 'succeeded')]:
        T._event(db, tid, 'skill_linked', run_id=run)
    T._event(db, '1', 'finished', outcome='succeeded', no_skill_reason='No applicable skill needed')
    T._event(db, '2', 'finished', outcome='failed')
    T._event(db, '3', 'finished', outcome='abandoned')
    T._event(db, '5', 'finished', outcome='succeeded')
    db.commit()
    db.close()
    db = S._connect(True)
    for rid, stage in [('failed', 'outcome'), ('pending', 'instructions_delivered'), ('succeeded', 'outcome')]:
        db.execute('INSERT INTO runs VALUES(?,?)', (rid, '{}'))
        S._event(db, rid, stage, outcome=rid if stage == 'outcome' else None)
    db.commit()
    db.close()


def test_empty_health_does_not_create_files_or_infer_no_activity(monkeypatch):
    monkeypatch.setattr(C, 'ensure_catalog_refresh', lambda **kw: (_ for _ in ()).throw(AssertionError('refresh called')))
    before = snapshot()
    result = workflow_health()
    assert result['task_journal_status'] == 'absent'
    assert result['total_tasks'] == result['sampled_tasks'] == 0
    assert result['catalog_refresh']['state'] == 'never'
    assert any('untracked-agent coverage is unknown' in text for text in result['limitations'])
    assert snapshot() == before


def test_counts_are_scoped_and_metadata_only(history):
    before = snapshot()
    result = workflow_health(limit=6)
    assert result['task_journal_status'] == 'available'
    assert (result['total_tasks'], result['sampled_tasks'], result['omitted_tasks']) == (6, 6, 0)
    assert result['task_states'] == dict(open=2, reported_succeeded=2, reported_failed=1, reported_abandoned=1, unknown=0)
    assert result['explicit_no_skill_reasons'] == result['recommendation_abstentions'] == 1
    assert result['captured_context'] == dict(partial=5, bounded_candidates=1, unknown=0)
    assert result['linked_skills'] == dict(total_links_in_sample=4, sampled_links=4, omitted_links=0,
                                         incomplete=1, unavailable=1, reported_succeeded=1, reported_failed=1, reported_abandoned=0)
    assert result['cross_journal_atomic'] is False
    assert 'not_verified_efficacy' in result['authority']
    assert 'PRIVATE' not in json.dumps(result)
    assert not {'success_rate', 'efficacy_score', 'adoption_rate'} & result.keys()
    assert snapshot() == before


def test_omitted_task_counts_do_not_claim_global_outcomes(history):
    result = workflow_health(limit=2)
    assert (result['total_tasks'], result['sampled_tasks'], result['omitted_tasks']) == (6, 2, 4)
    assert result['task_states']['reported_failed'] == 0
    assert result['task_states']['reported_succeeded'] == 1
    assert result['task_states']['open'] == 1
    assert result['linked_skills']['sampled_links'] == 2


def test_corrupt_task_log_reports_unknown_not_zero(tmp_path):
    p = T.tasks_path()
    p.parent.mkdir(parents=True)
    p.write_text('not a database')
    before = snapshot()
    result = workflow_health()
    assert result['task_journal_status'] == 'unavailable'
    assert result['total_tasks'] is None and result['task_states'] is None
    assert result['linked_skills'] is None
    assert snapshot() == before


def test_unreadable_task_log_reports_unknown(monkeypatch):
    monkeypatch.setattr(T, '_connect', lambda: (_ for _ in ()).throw(PermissionError('unavailable')))
    result = workflow_health()
    assert result['task_journal_status'] == 'unavailable'
    assert result['sampled_tasks'] is None


def test_corrupt_skill_log_preserves_task_counts_and_reports_unavailable(history):
    S.outcomes_path().write_text('broken skill journal')
    before = snapshot()
    result = workflow_health()
    assert result['task_journal_status'] == 'available'
    assert result['total_tasks'] == 6
    assert result['linked_skills']['unavailable'] == 4
    assert result['skill_journal_error']
    assert snapshot() == before


def test_native_readonly_and_cli_do_not_write(history, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_MCP_READ_ONLY', '1')
    tool = next(t for t in tool_list() if t['name'] == 'workflow_health')
    assert tool['annotations']['readOnlyHint'] is True
    before = snapshot()
    native = call('workflow_health', {'limit': 2})
    assert native['sampled_tasks'] == 2
    result = CliRunner().invoke(app, ['tasks', 'health', '--limit', '2'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)['omitted_tasks'] == 4
    assert snapshot() == before


@pytest.mark.parametrize('limit', [0, 101, True, '50', -1])
def test_hard_limit_before_reads(limit, monkeypatch):
    monkeypatch.setattr(T, '_connect', lambda: (_ for _ in ()).throw(AssertionError('read attempted')))
    with pytest.raises(ValueError, match='1 to 100'):
        workflow_health(limit=limit)


def test_link_reader_cap_even_if_external_journal_exceeds_writer_bound(history):
    db = T._connect(True)
    for i in range(55):
        T._event(db, '5', 'skill_linked', run_id='missing-' + str(i))
    db.commit()
    db.close()
    result = workflow_health(limit=1)
    assert result['linked_skills']['total_links_in_sample'] == 56
    assert result['linked_skills']['sampled_links'] == 20
    assert result['linked_skills']['omitted_links'] == 36
    assert result['linked_skills']['unavailable'] == 20


def test_nightly_health_step_keeps_unavailable_explicit(monkeypatch):
    from types import SimpleNamespace
    from cartograph import improve, graphnet, evals
    from cartograph.config import Config
    from cartograph.persona import profile
    import cartograph.workflow_health as H
    order = []
    monkeypatch.setattr(C, 'ensure_catalog_refresh', lambda **kw: order.append('refresh') or {'ok': True})
    monkeypatch.setattr(H, 'workflow_health', lambda: order.append('health') or {'ok': False, 'task_journal_status': 'unavailable', 'total_tasks': None})
    monkeypatch.setattr(improve, 'load_config', lambda: Config())
    monkeypatch.setattr(improve, 'ensure_frontier_root', lambda config: config)
    monkeypatch.setattr(graphnet, 'build_graph', lambda *a, **k: {})
    persona = SimpleNamespace(preferences={}, learned_alpha=0, n_signals=0, top_fields=lambda n: [])
    monkeypatch.setattr(profile, 'load_persona', lambda *a: persona)
    monkeypatch.setattr(profile, 'build_from_corpus', lambda *a: persona)
    monkeypatch.setattr(profile, 'save_persona', lambda *a: None)
    monkeypatch.setattr(evals, 'run_eval', lambda *a, **k: {'ok': False})
    result = improve.run(do_ingest=False, do_scout=False, do_index=False, do_tune=False)
    assert order == ['refresh', 'health']
    assert not result['steps']['workflow_health']['ok']
    assert result['steps']['workflow_health']['result']['total_tasks'] is None
    assert 'workflow_health incomplete' in result['steps']['workflow_health']['error']


def test_attention_exposes_open_ids_and_exact_pins_without_source_text(history):
    before = snapshot()
    result = workflow_health(limit=6)
    attention = result['attention']
    assert {t['task_id'] for t in attention['tasks']} == {'0', '4'}
    assert all(t['captured_context_status'] == 'partial' for t in attention['tasks'])
    assert {s['run_id'] for s in attention['skills']} == {'failed', 'pending', 'missing'}
    assert all(s['pin_state'] == 'unavailable' for s in attention['skills'])
    assert attention['source_observation'] == 'captured_at_task_start_not_current_validation'
    assert 'PRIVATE' not in json.dumps(attention)
    assert snapshot() == before


def test_attention_records_pinned_version_and_historical_staleness_without_live_reads(history):
    db = T._connect(True)
    T._event(db, '4', 'skill_linked', run_id='pending', skill_id='exact-id', version='exact-version')
    db.execute('INSERT INTO tasks VALUES(?,?)', ('new', json.dumps({'context': {'completeness': {'status': 'partial'},
                   'chunks': [{'text': 'PRIVATE BODY', 'source_freshness': {'state': 'changed'}, 'text_truncated': True}]}})))
    T._event(db, 'new', 'started')
    db.commit()
    db.close()
    before = snapshot()
    result = workflow_health(limit=7)
    item = next(s for s in result['attention']['skills'] if s['skill_id'] == 'exact-id')
    assert item['version'] == 'exact-version' and item['stage'] == 'instructions_delivered'
    task = next(t for t in result['attention']['tasks'] if t['task_id'] == 'new')
    assert task['captured_evidence']['freshness_states'] == {'changed': 1}
    assert task['captured_evidence']['truncated_chunks'] == 1
    assert 'PRIVATE' not in json.dumps(result)
    assert snapshot() == before


def test_attention_has_independent_hard_output_bounds():
    db = T._connect(True)
    for i in range(25):
        tid = str(i)
        db.execute('INSERT INTO tasks VALUES(?,?)', (tid, json.dumps({'context': {'chunks': []}})))
        T._event(db, tid, 'started')
        T._event(db, tid, 'skill_linked', run_id='missing-' + tid)
    db.commit()
    db.close()
    result = workflow_health(limit=25)
    assert len(result['attention']['tasks']) == len(result['attention']['skills']) == 20
    assert result['attention']['omitted_tasks'] == result['attention']['omitted_skills'] == 5


def test_attention_skill_read_failure_is_unknown_not_empty_success(history, monkeypatch):
    monkeypatch.setattr(S, '_connect', lambda: (_ for _ in ()).throw(PermissionError('blocked')))
    result = workflow_health(limit=6)
    assert result['task_states']['open'] == 2
    assert result['attention']['skill_journal_status'] == 'unavailable'
    assert result['attention']['skills'] is None
    assert result['attention']['omitted_skills'] is None
    assert result['attention']['skill_journal_error'] == 'blocked'
    assert result['linked_skills']['unavailable'] == 4


@pytest.mark.parametrize('freshness', ['current', 'changed', 'unavailable', 'unverified'])
def test_attention_retains_real_source_freshness_states(freshness):
    db = T._connect(True)
    db.execute('INSERT INTO tasks VALUES(?,?)', ('t', json.dumps({'context': {'chunks': [
        {'source_freshness': {'state': freshness}}]}})))
    T._event(db, 't', 'started')
    db.commit()
    db.close()
    result = workflow_health()
    assert result['attention']['tasks'][0]['captured_evidence']['freshness_states'] == {freshness: 1}
