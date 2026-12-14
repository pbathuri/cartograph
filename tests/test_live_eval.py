import json

import pytest

from cartograph import live_eval as live
from cartograph.storage import Store

pytestmark = pytest.mark.skipif(not live.platform_supported(), reason="Live bridge requires POSIX descriptor-pinned file access and flock")


@pytest.fixture
def run(tmp_path):
    root = tmp_path.resolve() / 'cartograph-live-eval-test'
    home, workspace = root / 'home', root / 'workspace'
    home.mkdir(parents=True)
    workspace.mkdir()
    Store(home / 'graph.sqlite')
    (workspace / 'input.txt').write_text('fixture input')
    live.register_run(root, home=home, workspace=workspace, case_id='test', project='fixture',
                      allowed_writes=['skill_begin', 'skill_record', 'handoff_create'])
    return root


def test_actual_catalog_and_read_preserve_live_home(run, tmp_path, monkeypatch):
    sentinel = tmp_path / 'live-home'
    sentinel.mkdir()
    (sentinel / 'graph.sqlite').write_bytes(b'never open me')
    monkeypatch.setenv('CARTOGRAPH_HOME', str(sentinel))
    tools = live.catalog(run)
    names = {t['name'] for t in tools}
    assert {'connection_status', 'skill_begin', 'skill_record'} <= names
    assert not {'remember', 'supersede', 'record_use', 'skill_assess'} & names
    response = live.invoke(run, 'connection_status', {})
    assert 'error' not in response and not response['result'].get('isError')
    assert (sentinel / 'graph.sqlite').read_bytes() == b'never open me'
    assert set(p.name for p in sentinel.iterdir()) == {'graph.sqlite'}
    traces = [json.loads(s) for s in (run / 'trace.jsonl').read_text().splitlines()]
    assert [t['seq'] for t in traces] == [1, 2]
    assert all(t['success'] for t in traces)


@pytest.mark.parametrize('tool,args', [
    ('remember', {}), ('record_use', {}), ('supersede', {}), ('skill_assess', {}),
    ('not_a_tool', {}), ('connection_status', {'unknown': True}),
    ('skill_begin', {'workspace': '/elsewhere'}),
    ('handoff_create', {'project': 'production'}),
    ('connection_status', {'huge': 'x' * 65536}),
])
def test_rejections_are_traced(run, tool, args):
    with pytest.raises(ValueError):
        live.invoke(run, tool, args)
    trace = json.loads((run / 'trace.jsonl').read_text())
    assert trace['success'] is False and trace['tool'] == tool


def test_real_tool_error_preserved(run):
    response = live.invoke(run, 'retrieve_context', {})
    assert response['result']['isError'] is True
    trace = json.loads((run / 'trace.jsonl').read_text())
    assert trace['result'] == response and trace['success'] is False


def test_artifact_scope_and_hash(run):
    assert live.read_file(run, 'input.txt') == 'fixture input'
    result = live.write_file(run, 'report.md', 'observed')
    assert len(result['sha256']) == 64
    assert live.read_file(run, 'report.md') == 'observed'
    for path in ('input.txt', '../home/graph.sqlite', '/tmp/escaped'):
        with pytest.raises(ValueError):
            live.write_file(run, path, 'bad')
    assert (run / 'workspace/input.txt').read_text() == 'fixture input'


def test_symlinks_and_root_replacement_fail_closed(run, tmp_path):
    (run / 'workspace/link').symlink_to(tmp_path)
    with pytest.raises(ValueError, match='symlink'):
        live.read_file(run, 'link')
    (run / 'workspace/link').unlink()
    moved = run.with_name('moved')
    run.rename(moved)
    run.mkdir()
    (run / live.MARKER).write_text((moved / live.MARKER).read_text())
    with pytest.raises(ValueError, match='identity'):
        live.catalog(run)


def test_software_change_requires_new_run(run, monkeypatch):
    monkeypatch.setattr(live, '_fingerprint', lambda: 'changed')
    with pytest.raises(ValueError, match='software changed'):
        live.catalog(run)


def test_registration_never_overwrites(run):
    with pytest.raises(ValueError):
        live.register_run(run, home=run / 'home', workspace=run / 'workspace', case_id='other', project='other')
    assert json.loads((run / live.MARKER).read_text())['case_id'] == 'test'


def test_registered_check_executes_and_rejects_tampering(tmp_path, monkeypatch):
    root = tmp_path.resolve() / 'cartograph-live-eval-check'
    home, workspace = root / 'home', root / 'workspace'
    home.mkdir(parents=True)
    workspace.mkdir()
    Store(home / 'graph.sqlite')
    sentinel = tmp_path / 'live-sentinel'
    sentinel.write_text('untouched')
    monkeypatch.setenv('CARTOGRAPH_HOME', str(sentinel))
    (workspace / 'input.txt').write_text('input')
    (workspace / 'check.py').write_text('import json, os, sys\nprint(json.dumps({"home":os.environ["CARTOGRAPH_HOME"]}))\nsys.exit(1)\n')
    live.register_run(root, home=home, workspace=workspace, case_id='check', project='fixture',
                      checks={'contract': {'script': 'check.py', 'inputs': ['input.txt']}})
    result = live.run_check(root, 'contract')
    assert result['exit_code'] == 1
    assert json.loads(result['stdout'])['home'] == str(home)
    assert sentinel.read_text() == 'untouched'
    trace = json.loads((root / 'trace.jsonl').read_text())
    assert trace['success'] is False and trace['result'] == result
    with pytest.raises(ValueError, match='unknown registered check'):
        live.run_check(root, 'other')
    (workspace / 'input.txt').write_text('tampered')
    with pytest.raises(ValueError, match='input changed'):
        live.run_check(root, 'contract')


def test_registration_rejects_existing_unowned_shape(tmp_path):
    root = tmp_path.resolve() / 'existing-data'
    root.mkdir()
    with pytest.raises(ValueError, match='fresh dedicated'):
        live.register_run(root, home=root / 'home', workspace=root / 'workspace', case_id='bad', project='bad')


def test_hardlinked_reads_and_writes_do_not_touch_external_file(run, tmp_path):
    import os
    external = tmp_path / 'external.txt'
    external.write_text('preserve this')
    os.link(external, run / 'workspace/report.md')
    with pytest.raises(ValueError, match='hardlinks'):
        live.read_file(run, 'report.md')
    with pytest.raises(ValueError, match='hardlinks'):
        live.write_file(run, 'report.md', 'must not truncate')
    assert external.read_text() == 'preserve this'
    traces = [json.loads(line) for line in (run / 'trace.jsonl').read_text().splitlines()]
    assert len(traces) == 2 and not any(t['success'] for t in traces)


def test_hardlinked_trace_is_never_appended(run, tmp_path):
    import os
    external = tmp_path / 'external-trace'
    external.write_text('preserve trace')
    os.link(external, run / 'trace.jsonl')
    with pytest.raises(ValueError, match='hardlinks'):
        live.read_file(run, 'input.txt')
    assert external.read_text() == 'preserve trace'


def test_nonregular_artifact_rejected_without_blocking(run):
    import os
    os.mkfifo(run / 'workspace/report.md')
    with pytest.raises(ValueError, match='regular'):
        live.read_file(run, 'report.md')


def test_nested_artifact_traversal_uses_pinned_directories(run):
    nested = run / 'workspace/nested'
    nested.mkdir()
    (nested / 'input.txt').write_text('nested')
    assert live.read_file(run, 'nested/input.txt') == 'nested'


def test_writable_fixture_disables_automatic_catalog_refresh(run, monkeypatch):
    # This overrides even an enabled parent host, while retaining allowed skill
    # journal writers. Frozen fixture inputs must not change during tool reads.
    monkeypatch.setenv('CARTOGRAPH_SKILL_AUTO_REFRESH', '1')
    response = live.invoke(run, 'connection_status', {})
    assert 'error' not in response
    assert not (run / 'home' / 'skills').exists()
