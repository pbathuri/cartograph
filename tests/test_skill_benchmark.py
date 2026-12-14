import hashlib
import json
import os

import pytest

from cartograph import skill_benchmark as B


def skill(name, identity):
    text = f'---\nname: {name}\ndescription: Bounded verification skill\n---\nRead evidence and report limits.\n'
    return dict(skill_id=identity * 64, version=hashlib.sha256(text.encode()).hexdigest(), text=text)


@pytest.fixture
def suite(tmp_path):
    if not hasattr(os, 'getuid') or not hasattr(os, 'O_NOFOLLOW'):
        pytest.skip('Paired replay requires explicit POSIX ownership/no-follow support')
    root = tmp_path / 'suite'
    root.mkdir()
    B.prepare_suite(root, {'context-verification': skill('cartograph-workflow', 'a'),
                           'test-planning': skill('testing-strategy', 'b')})
    for case in B.CASES:
        for arm in ('baseline', 'assisted'):
            decisions = dict(case['expected'])
            if arm == 'baseline':
                first = next(iter(decisions))
                decisions[first] = not decisions[first]
            (root / case['case_id'] / arm / 'answer.json').write_text(json.dumps({'decisions': decisions, 'summary': 'Bounded answer'}))
    return root


def test_fixed_paired_scores_hashes_and_determinism(suite):
    result = B.verify_suite(suite)
    assert result == B.verify_suite(suite)
    assert len(result['results']) == 2 and len(result['artifacts']) == 31
    for family in result['results']:
        assert len(family['pairs']) == 3
        assert all(p['baseline_score'] == 7 and p['assisted_score'] == p['max_score'] == 8 for p in family['pairs'])
    assert 'not_actor_authentication' in result['verification']


def test_mandatory_arms_and_input_integrity(suite):
    output = suite / B.CASES[0]['case_id'] / 'baseline/answer.json'
    output.unlink()
    with pytest.raises(FileNotFoundError):
        B.verify_suite(suite)
    task = output.with_name('task.json')
    task.write_text('{}')
    with pytest.raises(ValueError, match='fixed replay'):
        B.verify_suite(suite)


def test_regrades_outputs_instead_of_trusting_result(suite):
    path = suite / B.CASES[0]['case_id'] / 'assisted/answer.json'
    data = json.loads(path.read_text())
    data['decisions'] = {k: not v for k, v in data['decisions'].items()}
    path.write_text(json.dumps(data))
    pair = B.verify_suite(suite)['results'][0]['pairs'][0]
    assert pair['assisted_score'] == 0 and pair['baseline_score'] == 7
    data['verified'] = True
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='decisions and summary'):
        B.verify_suite(suite)


def test_skill_hash_and_fixed_grader_identity(suite):
    p = suite / B.CASES[0]['case_id'] / 'assisted/skill.md'
    p.write_text(p.read_text() + 'Changed instructions')
    with pytest.raises(ValueError, match='pin/instructions'):
        B.verify_suite(suite)
    manifest = suite / 'manifest.json'
    data = json.loads(manifest.read_text())
    data['case_digest'] = '0' * 64
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='fixed evaluator'):
        B.verify_suite(suite)


def test_output_type_and_alias_rejected(suite):
    p = suite / B.CASES[0]['case_id'] / 'baseline/answer.json'
    data = json.loads(p.read_text())
    data['decisions'][next(iter(data['decisions']))] = 1
    p.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='JSON booleans'):
        B.verify_suite(suite)
    alias = p.with_name('alias.json')
    os.link(p, alias)
    with pytest.raises(ValueError, match='unaliased'):
        B.verify_suite(suite)


def test_family_gates_are_specific():
    assert B.family_matches('context-verification', 'verify stale source context')
    assert B.family_matches('test-planning', 'regression test strategy')
    assert not B.family_matches('test-planning', 'code review')
    assert not B.family_matches('context-verification', 'code system model')
    assert not B.family_matches('arbitrary', 'verify source')


def test_unknown_platform_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delattr(os, 'getuid', raising=False)
    with pytest.raises(ValueError, match='POSIX'):
        B.prepare_suite(tmp_path, {})


def test_independent_prepare_nonce_does_not_change_case_inputs(suite, tmp_path):
    other = tmp_path / 'other'
    other.mkdir()
    B.prepare_suite(other, {'context-verification': skill('cartograph-workflow', 'a'),
                            'test-planning': skill('testing-strategy', 'b')})
    one = json.loads((suite / 'manifest.json').read_text())
    two = json.loads((other / 'manifest.json').read_text())
    assert one['suite_nonce'] != two['suite_nonce']
    assert one['input_hashes'] == two['input_hashes']
    assert one['case_digest'] == two['case_digest']


@pytest.mark.parametrize('field,value', [('limitations', []), ('suite_nonce', 'fake'),
                                         ('skills', {'context-verification': None, 'test-planning': None})])
def test_manifest_cannot_remove_limits_or_corrupt_pins(suite, field, value):
    path = suite / 'manifest.json'
    data = json.loads(path.read_text())
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        B.verify_suite(suite)


def test_preparation_rejects_wrong_skill_family_before_writes(tmp_path):
    if not hasattr(os, 'getuid') or not hasattr(os, 'O_NOFOLLOW'):
        pytest.skip('Requires POSIX ownership/no-follow support')
    with pytest.raises(ValueError, match='family/version'):
        B.prepare_suite(tmp_path, {'context-verification': skill('unrelated', 'a'),
                                   'test-planning': skill('testing-strategy', 'b')})
    assert not list(tmp_path.iterdir())


def _pins():
    return {'context-verification': skill('cartograph-workflow', 'a'),
            'test-planning': skill('testing-strategy', 'b')}


@pytest.mark.skipif(os.name != 'posix', reason='Requires secure POSIX preparation')
@pytest.mark.parametrize('replacement', ['existing_directory', 'symlink_before', 'symlink_after'])
def test_prepare_raced_child_never_follows_or_reuses(tmp_path, monkeypatch, replacement):
    root = tmp_path / 'suite'
    root.mkdir()
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    sentinel = foreign / 'keep.txt'
    sentinel.write_text('unchanged')
    original = os.mkdir
    injected = False

    def racing_mkdir(path, mode=0o777, *, dir_fd=None):
        nonlocal injected
        if path == B.CASES[0]['case_id'] and not injected:
            injected = True
            if replacement == 'existing_directory':
                original(path, mode, dir_fd=dir_fd)
            elif replacement == 'symlink_before':
                os.symlink(foreign, path, dir_fd=dir_fd)
            else:
                original(path, mode, dir_fd=dir_fd)
                os.rmdir(path, dir_fd=dir_fd)
                os.symlink(foreign, path, dir_fd=dir_fd)
                return
        return original(path, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'mkdir', racing_mkdir)
    with pytest.raises((ValueError, OSError)):
        B.prepare_suite(root, _pins())
    assert sentinel.read_text() == 'unchanged'
    assert sorted(p.name for p in foreign.iterdir()) == ['keep.txt']
    assert not (root / 'manifest.json').exists()


@pytest.mark.skipif(os.name != 'posix', reason='Requires secure POSIX preparation')
@pytest.mark.parametrize('replacement', ['regular', 'symlink', 'hardlink'])
def test_prepare_exclusive_file_write_preserves_raced_file(tmp_path, monkeypatch, replacement):
    root = tmp_path / 'suite'
    root.mkdir()
    foreign = tmp_path / 'foreign.txt'
    foreign.write_text('unchanged')
    original = B._write_exclusive
    injected = False

    def racing_write(parent, name, raw):
        nonlocal injected
        if name == 'task.json' and not injected:
            injected = True
            if replacement == 'regular':
                fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
                with os.fdopen(fd, 'wb') as f:
                    f.write(b'unchanged')
            elif replacement == 'symlink':
                os.symlink(foreign, name, dir_fd=parent)
            else:
                os.link(foreign, name, dst_dir_fd=parent)
        return original(parent, name, raw)

    monkeypatch.setattr(B, '_write_exclusive', racing_write)
    with pytest.raises(FileExistsError):
        B.prepare_suite(root, _pins())
    assert foreign.read_text() == 'unchanged'
    assert (root / B.CASES[0]['case_id'] / 'baseline/task.json').read_text() == 'unchanged'
    assert not (root / 'manifest.json').exists()


@pytest.mark.skipif(os.name != 'posix', reason='Requires secure POSIX preparation')
def test_prepare_revalidates_root_without_cleanup(tmp_path, monkeypatch):
    root = tmp_path / 'suite'
    root.mkdir()
    moved = tmp_path / 'original-suite'
    original = B._write_exclusive
    injected = False

    def replace_root(parent, name, raw):
        nonlocal injected
        result = original(parent, name, raw)
        if not injected:
            injected = True
            root.rename(moved)
            root.mkdir()
            (root / 'keep.txt').write_text('replacement preserved')
        return result

    monkeypatch.setattr(B, '_write_exclusive', replace_root)
    with pytest.raises(ValueError, match='root identity'):
        B.prepare_suite(root, _pins())
    assert (root / 'keep.txt').read_text() == 'replacement preserved'
    assert (moved / B.CASES[0]['case_id'] / 'baseline/task.json').is_file()
    assert not (root / 'manifest.json').exists()


def test_prepare_unsupported_guard_precedes_writes(tmp_path, monkeypatch):
    def unsupported(operation):
        raise ValueError('secure operations unavailable')
    monkeypatch.setattr(B, 'require_secure_file_ops', unsupported)
    with pytest.raises(ValueError, match='secure operations'):
        B.prepare_suite(tmp_path, _pins())
    assert not list(tmp_path.iterdir())


def test_read_rejects_parent_replaced_after_open(suite, tmp_path, monkeypatch):
    foreign = tmp_path / 'foreign'
    foreign.mkdir()
    (foreign / 'task.json').write_text('must not be returned')
    folder = suite / B.CASES[0]['case_id'] / 'baseline'
    saved = folder.with_name('saved-baseline')
    original = B._open_directory
    injected = False

    def racing_open(parent, name):
        nonlocal injected
        fd = original(parent, name)
        if name == 'baseline' and not injected:
            injected = True
            folder.rename(saved)
            folder.symlink_to(foreign, target_is_directory=True)
        return fd

    monkeypatch.setattr(B, '_open_directory', racing_open)
    with pytest.raises(ValueError, match='directory identity changed'):
        B._read(suite, B.CASES[0]['case_id'] + '/baseline/task.json')
    assert (foreign / 'task.json').read_text() == 'must not be returned'


@pytest.mark.skipif(os.name != 'posix', reason='Requires secure POSIX preparation')
def test_prepare_manifest_is_exclusive_and_partial_files_remain(tmp_path, monkeypatch):
    original = B._write_exclusive

    def raced_manifest(parent, name, raw):
        if name == 'manifest.json':
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
            with os.fdopen(fd, 'wb') as f:
                f.write(b'preserve existing manifest')
        return original(parent, name, raw)

    monkeypatch.setattr(B, '_write_exclusive', raced_manifest)
    with pytest.raises(FileExistsError):
        B.prepare_suite(tmp_path, _pins())
    assert (tmp_path / 'manifest.json').read_text() == 'preserve existing manifest'
    assert (tmp_path / B.CASES[-1]['case_id'] / 'assisted/task.json').is_file()
