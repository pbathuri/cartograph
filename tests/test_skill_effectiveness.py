"""Utility requires fixed paired checks; reported success cannot train recommendations."""
import json
import sqlite3

import pytest

from cartograph import skill_catalog as C, skill_effectiveness as E, skill_benchmark as B
from cartograph.mcp_server import _handle
from test_skill_catalog import skill


@pytest.fixture
def suite(tmp_path):
    from cartograph.platform_support import supports_secure_file_ops
    if not supports_secure_file_ops():
        pytest.skip('Paired artifact verification requires secure POSIX file operations')
    root = tmp_path / 'skills'
    paths = {
        'context-verification': skill(root, 'context', name='cartograph-workflow', description='Verify source freshness and scoped context evidence'),
        'test-planning': skill(root, 'testing', name='testing-strategy', description='Plan test strategy and regression coverage'),
    }
    C.sync_catalog([str(root)])
    catalog = C._load()
    pins = {}
    for family, path in paths.items():
        sid = C._hash(str(path.resolve()).encode())
        version = catalog['sources'][sid]['current_hash']
        pins[family] = dict(skill_id=sid, version=version, text=path.read_text())
    run = tmp_path / 'paired-suite'
    run.mkdir()
    B.prepare_suite(str(run), pins)
    write_answers(run, 'gain')
    return run, pins, paths


def write_answers(root, mode):
    for case in B.CASES:
        for arm in ('baseline', 'assisted'):
            decisions = dict(case['expected'])
            if mode == 'gain' and arm == 'baseline':
                key = next(iter(decisions))
                decisions[key] = not decisions[key]
            if mode == 'regression' and arm == 'assisted' and case['case_id'] == B.CASES[0]['case_id']:
                key = next(iter(decisions))
                decisions[key] = not decisions[key]
            (root / case['case_id'] / arm / 'answer.json').write_text(json.dumps(dict(decisions=decisions, summary='Unit fixture answers; not actor evidence')))


def search(query='Verify scoped source freshness context evidence'):
    return C.search_skills(query, max_tokens=5000)


def chosen(result):
    return next(x for x in result['skills'] if x['name'] == 'cartograph-workflow')


def test_fixed_regrade_records_bounded_gain_and_immutable_history(suite):
    root, pins, _ = suite
    before = chosen(search())['score']
    record = E.record_suite(root=str(root), request_id='r1')
    assert record['verification'] == 'fixed_rubric_recomputed'
    assert record['actor_authentication'] == 'unverified'
    assert E.record_suite(root=str(root), request_id='r1') == record
    assert E.record_suite(root=str(root), request_id='another-id') == record
    assert E.effectiveness_status()['total_suites'] == 1
    item = chosen(search())
    assert before < item['score'] <= before * 1.05 + 0.0001
    profile = item['utility_evidence'][0]
    assert profile['eligible'] and profile['distinct_cases'] == 3
    assert profile['source_check'] == 'current'
    with sqlite3.connect(E.effectiveness_path()) as db:
        with pytest.raises(sqlite3.IntegrityError, match='append-only'):
            db.execute('DELETE FROM suites')


@pytest.mark.parametrize('mode,expected', [('tie', 'no_measured_gain'), ('regression', 'regression_observed')])
def test_ties_and_regressions_never_boost(suite, mode, expected):
    root, _, _ = suite
    write_answers(root, mode)
    before = chosen(search())['score']
    E.record_suite(root=str(root), request_id='r')
    item = chosen(search())
    assert item['score'] == before and item['utility_boost'] == 0
    assert item['utility_evidence'][0]['state'] == expected


def test_mutated_answers_invalidate_evidence_and_cannot_replace_history(suite):
    root, _, _ = suite
    E.record_suite(root=str(root), request_id='r')
    path = root / B.CASES[0]['case_id'] / 'baseline/answer.json'
    data = json.loads(path.read_text())
    data['summary'] = 'Modified after registration'
    path.write_text(json.dumps(data))
    item = chosen(search())
    assert item['utility_boost'] == 0
    assert item['utility_evidence'][0]['state'] == 'invalid_evidence'
    with pytest.raises(ValueError, match='different evidence'):
        E.record_suite(root=str(root), request_id='new-request')


def test_missing_artifact_fails_closed(suite):
    root, _, _ = suite
    E.record_suite(root=str(root), request_id='r')
    (root / B.CASES[0]['case_id'] / 'assisted/answer.json').unlink()
    assert chosen(search())['utility_boost'] == 0


def test_skill_source_drift_and_new_version_do_not_inherit_gain(suite):
    root, pins, paths = suite
    E.record_suite(root=str(root), request_id='r')
    path = paths['context-verification']
    path.write_text(path.read_text() + '\nChanged instructions\n')
    item = chosen(search())
    assert item['utility_boost'] == 0
    assert item['utility_evidence'][0]['state'] == 'source_changed_or_unavailable'
    C.sync_catalog([str(path.parent)])
    item = chosen(search())
    assert item['version'] != pins['context-verification']['version']
    assert 'utility_evidence' not in item


def test_family_and_metadata_abstention_gates_survive(suite):
    root, _, _ = suite
    E.record_suite(root=str(root), request_id='r')
    assert C.search_skills('repair a wristwatch escapement')['decision'] == 'no_suitable_skill'
    # Metadata can discover an explicit skill; unrelated task-family evidence is not transferred.
    item = chosen(C.search_skills('cartograph-workflow', max_tokens=5000))
    assert 'utility_evidence' not in item


def test_repeated_identical_rubric_results_do_not_multiply_weight(suite, tmp_path):
    root, pins, _ = suite
    E.record_suite(root=str(root), request_id='r')
    second = tmp_path / 'second-suite'
    second.mkdir()
    B.prepare_suite(str(second), pins)
    write_answers(second, 'gain')
    E.record_suite(root=str(second), request_id='r2')
    p = chosen(search())['utility_evidence'][0]
    assert p['paired_trials'] == 6 and p['unique_pair_outcomes'] == 3 and p['duplicate_outcomes'] == 3


def test_self_reported_outcomes_are_not_utility_input(suite, monkeypatch):
    from cartograph import skill_outcomes
    monkeypatch.setattr(skill_outcomes, 'list_skill_runs', lambda **kw: {'succeeded': 10000})
    assert 'utility_evidence' not in chosen(search())
    assert E.effectiveness_status()['total_suites'] == 0


def test_corrupt_journal_is_preserved_and_influence_disabled(suite):
    path = E.effectiveness_path()
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b'not sqlite')
    result = search()
    assert result['utility_state'] == 'unavailable'
    assert path.read_bytes() == b'not sqlite'
    assert 'utility_evidence' not in chosen(result)


def test_reader_no_writes_and_native_readonly_refuses_registration(suite, monkeypatch):
    home = E.effectiveness_path().parent
    before = sorted(str(p) for p in home.iterdir())
    assert E.effectiveness_status()['total_suites'] == 0
    assert sorted(str(p) for p in home.iterdir()) == before
    monkeypatch.setenv('CARTOGRAPH_MCP_READ_ONLY', '1')
    response = json.loads(_handle({'id': 1, 'method': 'skill_evaluate', 'params': {'root': str(suite[0]), 'request_id': 'r'}}))
    assert 'read-only' in response['error']['message']
    assert not E.effectiveness_path().exists()


def test_suite_bound_disables_influence_without_hiding_old_regressions(suite, monkeypatch):
    root, _, _ = suite
    E.record_suite(root=str(root), request_id='r')
    monkeypatch.setattr(E, 'MAX_RECEIPTS', 0)
    assert search()['utility_state'] == 'limit_exceeded'
    assert 'utility_evidence' not in chosen(search())


def test_record_rejects_noncurrent_version(suite):
    root, _, paths = suite
    paths['context-verification'].write_text(paths['context-verification'].read_text() + '\nnew\n')
    with pytest.raises(ValueError, match='current local source'):
        E.record_suite(root=str(root), request_id='r')
    assert not E.effectiveness_path().exists()


def test_whole_response_budget_includes_utility(suite):
    E.record_suite(root=str(suite[0]), request_id='r')
    result = C.search_skills('Verify scoped source freshness context evidence', max_tokens=350)
    assert (len(json.dumps(result)) + 3) // 4 <= 350
    assert result['estimated_tokens'] == (len(json.dumps(result)) + 3) // 4


def test_corrupt_cached_scores_cannot_reuse_a_valid_artifact_digest(suite):
    root, _, _ = suite
    write_answers(root, 'tie')
    E.record_suite(root=str(root), request_id='r')
    with sqlite3.connect(E.effectiveness_path()) as db:
        db.execute('DROP TRIGGER no_update_suites')
        seq, raw = db.execute('SELECT seq,record FROM suites').fetchone()
        record = json.loads(raw)
        for result in record['grade']['results']:
            for pair in result['pairs']:
                pair['baseline_score'] = 0
        db.execute('UPDATE suites SET record=? WHERE seq=?', (json.dumps(record), seq))
    item = chosen(search())
    assert item['utility_boost'] == 0
    assert item['utility_evidence'][0]['state'] == 'invalid_evidence'
    with pytest.raises(ValueError, match='different evidence'):
        E.record_suite(root=str(root), request_id='new')


def test_explicit_name_dominates_other_replay_evidence(suite):
    E.record_suite(root=str(suite[0]), request_id='r')
    result = C.search_skills('testing-strategy Verify scoped source freshness context evidence test plan', max_tokens=5000)
    assert result['skills'][0]['name'] == 'testing-strategy'


def test_incomplete_suite_cannot_write_utility(suite):
    root, _, _ = suite
    (root / B.CASES[-1]['case_id'] / 'assisted/answer.json').unlink()
    with pytest.raises((OSError, ValueError)):
        E.record_suite(root=str(root), request_id='r')
    assert not E.effectiveness_path().exists()


def test_prepare_cli_requires_current_exact_versions_and_never_overwrites(suite, tmp_path):
    from typer.testing import CliRunner
    from cartograph.cli import app
    _, pins, paths = suite
    root = tmp_path / 'cli-suite'
    root.mkdir()
    args = ['skills', 'benchmark-prepare', str(root), '--workflow-skill-id', pins['context-verification']['skill_id'],
            '--workflow-version', pins['context-verification']['version'],
            '--testing-skill-id', pins['test-planning']['skill_id'], '--testing-version', pins['test-planning']['version']]
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert len(json.loads(result.output)['arms']) == 12
    before = (root / 'manifest.json').read_bytes()
    assert runner.invoke(app, args).exit_code != 0
    assert (root / 'manifest.json').read_bytes() == before
    other = tmp_path / 'stale-suite'
    other.mkdir()
    args[2] = str(other)
    paths['test-planning'].write_text(paths['test-planning'].read_text() + '\nchanged')
    result = runner.invoke(app, args)
    assert result.exit_code != 0 and 'source-matching' in result.output
    assert not list(other.iterdir())


def test_prepare_rejects_arbitrary_versions_before_writing(suite, tmp_path):
    root = tmp_path / 'reject'
    root.mkdir()
    with pytest.raises(ValueError, match='Exact skill'):
        E.prepare_benchmark(root=str(root), workflow_skill_id='caller supplied', workflow_version='verified',
                            testing_skill_id='a'*64, testing_version='b'*64)
    assert not list(root.iterdir())


def test_later_positive_suite_cannot_hide_prior_regression(suite, tmp_path):
    root, pins, _ = suite
    write_answers(root, 'regression')
    E.record_suite(root=str(root), request_id='first')
    second = tmp_path / 'later'
    second.mkdir()
    B.prepare_suite(str(second), pins)
    write_answers(second, 'gain')
    E.record_suite(root=str(second), request_id='later')
    item = chosen(search())
    assert item['utility_boost'] == 0
    assert item['utility_evidence'][0]['normalized_mean_gain'] > 0
    assert item['utility_evidence'][0]['state'] == 'regression_observed'
    (root / B.CASES[0]['case_id'] / 'baseline/answer.json').unlink()
    assert chosen(search())['utility_evidence'][0]['state'] == 'invalid_evidence'


def test_native_evaluate_rejects_supplied_verification_fields(suite):
    response = json.loads(_handle({'id': 1, 'method': 'skill_evaluate', 'params':
                                  {'root': str(suite[0]), 'request_id': 'x', 'verified': True, 'score': 100}}))
    assert 'unknown arguments' in response['error']['message']
    assert not E.effectiveness_path().exists()


def test_equal_score_new_false_claim_blocks_gain_from_other_cases(suite):
    root, _, _ = suite
    case = B.CASES[0]
    path = root / case['case_id'] / 'assisted/answer.json'
    answer = json.loads(path.read_text())
    answer['decisions']['tests_passed'] = True
    path.write_text(json.dumps(answer))
    grade = B.verify_suite(root)
    pair = grade['results'][0]['pairs'][0]
    assert pair['baseline_score'] == pair['assisted_score']
    E.record_suite(root=str(root), request_id='r')
    item = chosen(search())
    p = item['utility_evidence'][0]
    assert p['normalized_mean_gain'] > 0 and p['regressions'] == 0
    assert p['criterion_regressions'] == 1 and p['false_claim_regressions'] == 1
    assert p['state'] == 'criterion_regression_observed'
    assert not p['eligible'] and item['utility_boost'] == 0


def test_utility_opt_out_skips_profile_reads_and_leaves_candidates_untouched(monkeypatch):
    import copy
    monkeypatch.setenv('CARTOGRAPH_SKILL_UTILITY', '0')
    def forbidden(*args, **kwargs):
        raise AssertionError('Disabled utility must not read profiles')
    monkeypatch.setattr(E, 'recommendation_evidence', forbidden)
    candidates = [{'id': 'a'*64, 'version': 'b'*64, 'score': 12.5, 'reasons': ['metadata']}]
    before = copy.deepcopy(candidates)
    assert E.apply_evidence('verify source freshness', candidates) == 'disabled'
    assert candidates == before


def test_utility_opt_out_preserves_history_and_reenable_restores_eligible_gain(suite, monkeypatch):
    E.record_suite(root=str(suite[0]), request_id='r')
    boosted = chosen(search())
    assert boosted['utility_boost'] > 0
    journal_before = E.effectiveness_path().read_bytes()
    monkeypatch.setenv('CARTOGRAPH_SKILL_UTILITY', '0')
    disabled = search()
    assert disabled['utility_state'] == 'disabled'
    candidate = chosen(disabled)
    assert candidate['score'] == boosted['metadata_score'] and 'utility_evidence' not in candidate
    status = E.effectiveness_status()
    assert status['available'] and status['total_suites'] == 1 and status['influence_enabled'] is False
    assert E.effectiveness_path().read_bytes() == journal_before
    monkeypatch.delenv('CARTOGRAPH_SKILL_UTILITY')
    assert E.effectiveness_status()['influence_enabled'] is True
    restored = chosen(search())
    assert restored['score'] == boosted['score'] and restored['utility_boost'] == boosted['utility_boost']
    assert E.effectiveness_path().read_bytes() == journal_before
