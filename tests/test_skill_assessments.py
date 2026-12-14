import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from cartograph.platform_support import supports_secure_file_ops


from cartograph import skill_assessments as A
from cartograph import skill_catalog as C
from cartograph import skill_outcomes as O


requires_secure_files = pytest.mark.skipif(not supports_secure_file_ops(), reason="Artifact hashing requires POSIX descriptor-pinned file access")


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_HOME', str(tmp_path / 'home'))
    source = tmp_path / 'sources'
    source.mkdir()
    (source / 'SKILL.md').write_text('---\nname: compiler\ndescription: compiler checks\n---\nRun checks.\n')
    C.sync_catalog([str(source)])
    item = C.search_skills('compiler')['skills'][0]
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'result.txt').write_text('original result')
    (workspace / 'review.txt').write_text('review evidence')
    run = O.begin_skill(goal='compiler checks', skill_id=item['id'], version=item['version'],
                        workspace=str(workspace), reason='Use checks', request_id='begin')['run_id']
    return run, workspace


def finish(run):
    O.record_skill(run, stage='applied', summary='Used compiler checks on this project', request_id='apply')
    return O.record_skill(run, stage='outcome', summary='Recorded results', outcome='succeeded',
                          evidence=['result.txt'], request_id='finish')


def arguments(run, **kwargs):
    return dict(run_id=run, verdict='pass', reviewer='independent human administrator',
                reason='Compared requirement to result',
                criteria=[dict(name='correctness', result='pass', explanation='Reviewed result')],
                evidence=['review.txt'], request_id='assessment') | kwargs


@requires_secure_files
def test_separate_pinned_report_preserves_original_stores(prepared):
    run, workspace = prepared
    original = finish(run)
    main = A.assessments_path().parent.parent / 'index.sqlite'
    main.write_bytes(b'unrelated main index sentinel')
    paths = [O.outcomes_path(), C.catalog_path(), main]
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    report = A.assess_skill_run(**arguments(run))
    assert report['assessment'] == 'reviewer_reported'
    assert report['independence'] == 'unverified'
    assert report['reviewer_identity'] == 'caller_supplied_unverified'
    assert report['execution_verified'] is False
    assert report['recommendation_authority'] == 'none'
    assert report['original_outcome'] == original['events'][-1]
    assert report['original_outcome_sha256'] == hashlib.sha256(O._json(original['events'][-1]).encode()).hexdigest()
    assert report['original_artifact_observations'][0]['status'] == 'unchanged'
    assert report['assessment_evidence'][0]['sha256'] == hashlib.sha256(b'review evidence').hexdigest()
    assert report['skill_id'] == original['skill_id']
    assert report['version'] == original['version']
    assert before == {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    assert O.read_skill_run(run) == original
    assert A.read_skill_assessments(run)['reported_verdicts'] == {'pass': 1}


@pytest.mark.parametrize('change', ['modified', 'missing', 'symlink', 'hardlink'])
@requires_secure_files
def test_original_artifact_drift_fails_closed(prepared, change):
    run, workspace = prepared
    finish(run)
    artifact = workspace / 'result.txt'
    if change == 'modified':
        artifact.write_text('changed result')
    elif change == 'missing':
        artifact.unlink()
    elif change == 'symlink':
        artifact.unlink()
        artifact.symlink_to(workspace / 'review.txt')
    else:
        (workspace / 'alias').hardlink_to(artifact)
    with pytest.raises(ValueError, match='unchanged original'):
        A.assess_skill_run(**arguments(run))
    report = A.assess_skill_run(**arguments(run, verdict='inconclusive'))
    assert report['original_artifact_observations'][0]['status'] == ('changed' if change == 'modified' else 'unavailable')


def test_terminal_and_no_original_evidence(prepared):
    run, _ = prepared
    assert A.read_skill_assessments(run)['total'] == 0
    assert not A.assessments_path().exists()
    with pytest.raises(ValueError, match='terminal'):
        A.assess_skill_run(**arguments(run))
    O.record_skill(run, stage='outcome', summary='Abandoned attempt', outcome='abandoned', request_id='abandon')
    with pytest.raises(ValueError, match='unchanged original'):
        A.assess_skill_run(**arguments(run, evidence=[]))
    assert A.assess_skill_run(**arguments(run, verdict='inconclusive', evidence=[]))['verdict'] == 'inconclusive'


@requires_secure_files
def test_idempotence_and_append_only(prepared):
    run, workspace = prepared
    finish(run)
    kwargs = arguments(run)
    report = A.assess_skill_run(**kwargs)
    (workspace / 'result.txt').unlink()
    assert A.assess_skill_run(**kwargs) == report
    with pytest.raises(ValueError, match='different payload'):
        A.assess_skill_run(**(kwargs | {'reason': 'A different reason'}))
    A.assess_skill_run(**arguments(run, verdict='fail', request_id='second'))
    view = A.read_skill_assessments(run, limit=1)
    assert view['total'] == 2
    assert len(view['assessments']) == 1
    assert view['reported_verdicts'] == {'pass': 1, 'fail': 1}
    with sqlite3.connect(A.assessments_path()) as db:
        for table in ['assessments', 'requests']:
            with pytest.raises(sqlite3.IntegrityError, match='append-only'):
                db.execute(f'DELETE FROM {table}')


@pytest.mark.parametrize('override', [
    {'criteria': []}, {'criteria': [{}] * 21},
    {'criteria': [{'name': 'check', 'result': 'pass', 'explanation': 'x', 'independent': True}]},
    {'criteria': [{'name': 'check', 'result': 'unknown', 'explanation': 'x'}]},
    {'criteria': [{'name': 'check', 'result': 'pass', 'explanation': 'x' * 4097}]},
    {'reviewer': 'x' * 257}, {'verdict': 'verified'},
    {'evidence': ['../result.txt']}, {'evidence': ['/etc/passwd']},
    {'evidence': ['review.txt'] * 6}, {'evidence': ['review.txt'] * 2},
])
@requires_secure_files
def test_input_bounds(prepared, override):
    run, _ = prepared
    finish(run)
    with pytest.raises(ValueError):
        A.assess_skill_run(**arguments(run, **override))


@requires_secure_files
def test_workspace_inode_guard_even_without_evidence(prepared):
    run, workspace = prepared
    finish(run)
    workspace.rename(workspace.with_name('old-workspace'))
    workspace.mkdir()
    with pytest.raises(ValueError, match='Workspace identity'):
        A.assess_skill_run(**arguments(run, verdict='inconclusive', evidence=[]))


@requires_secure_files
def test_evidence_bound_and_symlink(prepared):
    run, workspace = prepared
    finish(run)
    (workspace / 'large').write_bytes(b'x' * (2 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match='2 MiB'):
        A.assess_skill_run(**arguments(run, evidence=['large']))
    (workspace / 'redirect').symlink_to(workspace / 'review.txt')
    with pytest.raises(ValueError, match='unaliased'):
        A.assess_skill_run(**arguments(run, evidence=['redirect']))


@requires_secure_files
def test_journal_alias_rejected(prepared):
    run, _ = prepared
    finish(run)
    A.assessments_path().symlink_to(O.outcomes_path())
    with pytest.raises(ValueError, match='symlinks'):
        A.assess_skill_run(**arguments(run))


@requires_secure_files
def test_concurrent_retries_record_once(prepared):
    run, _ = prepared
    finish(run)
    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(pool.map(lambda _: A.assess_skill_run(**arguments(run)), range(4)))
    assert all(report == reports[0] for report in reports)
    assert A.read_skill_assessments(run)['total'] == 1


@pytest.mark.parametrize('limit', [0, 51, True, '20'])
def test_read_limit_bounds(prepared, limit):
    run, _ = prepared
    with pytest.raises(ValueError, match='limit'):
        A.read_skill_assessments(run, limit=limit)
