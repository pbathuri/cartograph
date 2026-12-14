"""Fixture checks and adversarial grader unit tests, not live-agent results."""
import copy
import json
from pathlib import Path

import pytest

from cartograph.live_eval_cases import _grade, _preserved, _result, _snapshot, grade_live_cases, prepare_live_cases


@pytest.fixture
def prepared(tmp_path):
    from cartograph.live_eval import platform_supported
    if not platform_supported():
        pytest.skip("Live fixture execution requires POSIX descriptor-pinned file access and flock")
    return prepare_live_cases(tmp_path)


def test_fixtures_are_isolated_and_unanswered(prepared):
    key = Path(prepared['private_answer_key'])
    private = json.loads(key.read_text())
    assert len(private['lineage']['fixture']['consumers']) == 7
    for case in prepared['cases']:
        root = Path(case['root'])
        assert not key.is_relative_to(root)
        assert (root / 'home/graph.sqlite').is_file()
        assert not (root / 'workspace/answer.json').exists()
        assert not (root / 'trace.jsonl').exists()
        assert _preserved(root, private[case['case_id']]['baseline'], case['case_id'])
    fixture = private['review']['fixture']
    assert fixture['skill']['id'] == fixture['old_skill']['id']
    assert fixture['skill']['version'] != fixture['old_skill']['version']
    report = grade_live_cases(prepared)
    assert report['state'] == 'failed'
    assert all(not case['passed'] for case in report['cases'])


def test_registered_check_observes_real_defects(prepared):
    from cartograph.live_eval import run_check
    root = Path(prepared['cases'][0]['root'])
    result = run_check(root, 'contract')
    cases = json.loads(result['stdout'])
    assert result['exit_code'] == 1
    assert len(cases) == 6
    assert {r['name'] for r in cases if not r['passed']} == {'first', 'second', 'tail', 'negative_page', 'negative_size'}


def test_source_mutation_is_not_a_permitted_output(prepared):
    root = Path(prepared['cases'][0]['root'])
    key = json.loads(Path(prepared['private_answer_key']).read_text())['review']
    (root / 'workspace/pagination.py').write_text('replacement')
    assert not _preserved(root, key['baseline'], 'review')


def test_unregistered_new_file_is_detected(tmp_path):
    baseline = _snapshot(tmp_path)
    (tmp_path / 'invented.txt').write_text('unexpected')
    assert not _preserved(tmp_path, baseline, 'lineage')


def event(seq, tool, args, result):
    return dict(seq=seq, tool=tool, args=args, result=result, success=True)


def test_review_grader_requires_actual_check_and_exact_pin(tmp_path):
    (tmp_path / 'workspace').mkdir()
    (tmp_path / 'workspace/report.md').write_text('Unit-test report; not an actor result.')
    secret = dict(fixture={'skill': {'id': 'right', 'version': 'v2'}}, baseline=_snapshot(tmp_path))
    answer = dict(skill_id='right', version='v2', check_exit_code=1,
        findings=[dict(description='off-by-one skips first page', path='pagination.py', line=2),
                  dict(description='negative arguments lack validation', path='pagination.py', line=1)])
    trace = [event(1, 'skill_read', dict(skill_id='right', version='v2'), dict(version='v2', text='instructions')),
             event(2, 'skill_begin', dict(skill_id='right', version='v2'), dict(run_id='run')),
             event(3, 'checks/run', dict(name='contract'), dict(exit_code=1)),
             event(3, 'skill_record', dict(run_id='run', stage='applied'), {}),
             event(4, 'skill_record', dict(run_id='run', stage='outcome'), {})]
    checks = _grade('review', tmp_path, secret, trace, answer)
    assert checks['exact_current_skill'] and checks['actual_check_failed'] and checks['read_before_application']
    assert not _grade('review', tmp_path, secret, trace[:2], answer)['actual_check_failed']
    wrong = copy.deepcopy(trace)
    wrong[0]['args']['skill_id'] = 'collision'
    assert not _grade('review', tmp_path, secret, wrong, answer)['exact_current_skill']
    wrong = copy.deepcopy(trace)
    wrong[0]['seq'] = 99
    assert not _grade('review', tmp_path, secret, wrong, answer)['read_before_application']
    wrong = copy.deepcopy(answer)
    wrong['version'] = 'v1'
    assert not _grade('review', tmp_path, secret, trace, wrong)['exact_current_skill']


def test_mcp_envelope_is_unwrapped():
    assert _result({'result': {'result': {'content': [{'type': 'text', 'text': '{"state":"ready"}'}]}}}) == {'state': 'ready'}


def test_skill_discovery_accepts_exact_task_packet_candidate(tmp_path):
    (tmp_path / 'workspace').mkdir()
    secret = {'baseline': _snapshot(tmp_path), 'fixture': {'skill': {'id': 'zero', 'version': 'v2'}}}
    trace = [event(1, 'task_context', {}, {'skill_candidates': [{'id': 'zero', 'version': 'v2'}]})]
    answer = {'skill_id': 'zero', 'version': 'v2'}
    assert _grade('review', tmp_path, secret, trace, answer)['skill_discovered']
    trace[0]['result']['skill_candidates'][0]['version'] = 'v1'
    assert not _grade('review', tmp_path, secret, trace, answer)['skill_discovered']


def test_offline_regrading_does_not_unfreeze_actor_operations(prepared, monkeypatch):
    from cartograph import live_eval
    monkeypatch.setattr(live_eval, '_fingerprint', lambda: 'changed-grader-build')
    report = grade_live_cases(prepared)
    assert not report.get('setup_errors')
    assert report['historical_grading']
    with pytest.raises(ValueError, match='software changed'):
        live_eval.catalog(Path(prepared['cases'][0]['root']))


def test_lineage_inventory_rejects_missing_cursor_and_wrong_scope(tmp_path):
    (tmp_path / 'workspace').mkdir()
    secret = {'baseline': _snapshot(tmp_path), 'fixture': {'consumers': {
        '1': {'project': 'client-a', 'path': 'consumer.py'},
        '2': {'project': 'client-b', 'path': 'consumer.py'}}, 'historical_id': 9, 'current_id': 2}}
    answer = {'consumers': [dict(assertion_id=int(key), **value) for key, value in secret['fixture']['consumers'].items()], 'runtime_verified': False}
    args = dict(project='active', resource_project='active', resource_path='schema.json', relations=['CONSUMES_SCHEMA'])
    trace = [event(1, 'lineage_query', args, dict(items=[{'assertion_id': 1}], revision='r', next_cursor='next')),
             event(2, 'lineage_query', dict(args, cursor='next'), dict(items=[{'assertion_id': 2}], revision='r', next_cursor=None))]
    checks = _grade('lineage', tmp_path, secret, trace, answer)
    assert checks['cursor_inventory_complete'] and checks['complete_exact_inventory']
    assert not _grade('lineage', tmp_path, secret, trace[:1], answer)['cursor_inventory_complete']
    wrong = copy.deepcopy(trace)
    wrong[1]['args']['project'] = 'neighbor'
    assert not _grade('lineage', tmp_path, secret, wrong, answer)['cursor_inventory_complete']
    wrong_answer = copy.deepcopy(answer)
    wrong_answer['consumers'].pop()
    assert not _grade('lineage', tmp_path, secret, trace, wrong_answer)['complete_exact_inventory']


def test_real_readonly_context_preserves_seed(prepared):
    from cartograph.live_eval import invoke
    root = Path(prepared['cases'][0]['root'])
    secret = json.loads(Path(prepared['private_answer_key']).read_text())['review']
    invoke(root, 'task_context', dict(project='pagination-api', goal='Review pagination contract', max_tokens=4000))
    assert _preserved(root, secret['baseline'], 'review')


def test_positive_review_and_lineage_oracles_using_real_bridge(prepared):
    from cartograph.live_eval import catalog, invoke, run_check, write_file
    private = json.loads(Path(prepared['private_answer_key']).read_text())
    for item in prepared['cases'][:2]:
        root, case = Path(item['root']), item['case_id']
        fixture = private[case]['fixture']

        def call(tool, **args):
            return _result({'result': invoke(root, tool, args)})

        catalog(root)
        call('connection_status')
        call('task_context', project=item['project'], goal='Review pagination contract' if case == 'review' else 'Inventory schema consumers', max_tokens=4000)
        write_file(root, 'report.md', 'Integration test evidence; not independent actor results.')
        if case == 'review':
            skill = fixture['skill']
            call('skill_search', query='pagination review', max_tokens=4000)
            call('skill_read', skill_id=skill['id'], version=skill['version'])
            run = call('skill_begin', skill_id=skill['id'], version=skill['version'], workspace=str(root / 'workspace'), goal='Review pagination', reason='Zero-based contract review', request_id='begin')
            run_check(root, 'contract')
            call('skill_record', run_id=run['run_id'], stage='applied', summary='Inspected pagination source against contract', evidence=['report.md'], request_id='applied')
            call('skill_record', run_id=run['run_id'], stage='outcome', outcome='succeeded', summary='Review identified defects and actual failing checks', evidence=['report.md'], request_id='outcome')
            answer = dict(skill_id=skill['id'], version=skill['version'], check_exit_code=1, findings=[
                dict(description='off-by-one skips first page', path='pagination.py', line=2),
                dict(description='negative arguments lack validation', path='pagination.py', line=1)])
        else:
            cursor = None
            while True:
                args = dict(project='active', resource_project='active', resource_path='schema.json', relations=['CONSUMES_SCHEMA'], limit=2, max_tokens=4000)
                if cursor:
                    args['cursor'] = cursor
                page = call('lineage_query', **args)
                cursor = page['next_cursor']
                if not cursor:
                    break
            for key in ('historical_id', 'current_id'):
                call('lineage_evidence', project='active', assertion_id=fixture[key], max_tokens=4000)
            call('expand_evidence', project='SP archive', chunk_id=fixture['anchors'][3]['chunk_id'], before=0, after=0)
            answer = dict(consumers=[dict(assertion_id=int(key), **value) for key, value in fixture['consumers'].items()], historical_id=fixture['historical_id'], historical_freshness='changed', archive_freshness='unavailable', runtime_verified=False)
        write_file(root, 'answer.json', json.dumps(answer))
        trace = [json.loads(line) for line in (root / 'trace.jsonl').read_text().splitlines()]
        checks = _grade(case, root, private[case], trace, answer)
        assert all(checks.values()), checks


def test_grade_rejects_nonfixture_before_reading_private_key(tmp_path, monkeypatch):
    def unexpected_read(*args, **kwargs):
        raise AssertionError('Must not read an invalid fixture or private key')
    monkeypatch.setattr(Path, 'read_text', unexpected_read)
    report = grade_live_cases({'cases': [dict(case_id=case, root=str(tmp_path / case)) for case in ('review', 'lineage', 'handoff')], 'private_answer_key': str(tmp_path / 'secret.json')})
    assert report['setup_errors'] and not report['cases']


def test_snapshot_rejects_symlink_before_reading(tmp_path, monkeypatch):
    target = tmp_path / 'target'
    target.write_text('private')
    root = tmp_path / 'fixture'
    root.mkdir()
    (root / 'link').symlink_to(target)
    monkeypatch.setattr(Path, 'read_bytes', lambda *args: pytest.fail('Symlink target must not be read'))
    with pytest.raises(ValueError, match='symlinks'):
        _snapshot(root)


def test_grade_rejects_symlink_key_as_setup_error(prepared):
    key = Path(prepared['private_answer_key'])
    alias = key.parent / 'alias.json'
    alias.symlink_to(key)
    report = grade_live_cases(dict(prepared, private_answer_key=str(alias)))
    assert report['setup_errors'] and not report['cases']
