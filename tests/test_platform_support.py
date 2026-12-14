"""Unsupported hosts retain core imports/lifecycles and never bypass file guards."""
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from cartograph import live_eval, live_eval_cases, platform_support as P, selective_ingest
from cartograph import skill_catalog as C, skill_outcomes as O


@pytest.mark.parametrize('missing', ['O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK', 'dir_fd', 'follow_symlinks', 'posix'])
def test_capability_probe_requires_all_primitives(monkeypatch, missing):
    opener, stater = object(), object()
    mock = SimpleNamespace(name='posix', O_DIRECTORY=1, O_NOFOLLOW=2, O_NONBLOCK=4,
                           open=opener, stat=stater, supports_dir_fd={opener, stater},
                           supports_follow_symlinks={stater})
    if missing == 'dir_fd':
        mock.supports_dir_fd = set()
    elif missing == 'follow_symlinks':
        mock.supports_follow_symlinks = set()
    elif missing == 'posix':
        mock.name = 'nt'
    else:
        delattr(mock, missing)
    monkeypatch.setattr(P, 'os', mock)
    assert P.supports_secure_file_ops() is False
    with pytest.raises(ValueError, match='POSIX'):
        P.require_secure_file_ops('Intake')


def test_unsupported_live_and_intake_fail_before_io(tmp_path, monkeypatch):
    monkeypatch.setattr(P, 'supports_secure_file_ops', lambda: False)
    monkeypatch.setattr(live_eval, 'supports_secure_file_ops', lambda: False)
    def forbidden(*args, **kwargs):
        pytest.fail('Unsupported operation reached file, fixture or database access')
    monkeypatch.setattr(live_eval, '_manifest', forbidden)
    monkeypatch.setattr(live_eval_cases.tempfile, 'mkdtemp', forbidden)
    monkeypatch.setattr(selective_ingest, '_observe', forbidden)
    calls = [lambda: live_eval.register_run(tmp_path, home=tmp_path, workspace=tmp_path, case_id='x', project='x'),
             lambda: live_eval.catalog(tmp_path),
             lambda: live_eval.read_file(tmp_path, 'secret'),
             lambda: live_eval.write_file(tmp_path, 'report.md', 'do not write'),
             lambda: live_eval.invoke(tmp_path, 'task_context', {}),
             lambda: live_eval.run_check(tmp_path, 'check'),
             lambda: live_eval_cases.prepare_live_cases(tmp_path),
             lambda: selective_ingest.ingest_selected(object(), project='x', root=tmp_path, paths=['source.py'], apply=True),
             lambda: selective_ingest.ingest_selected(object(), project='x', root=tmp_path, paths=['source.py'])]
    for call in calls:
        with pytest.raises(ValueError, match='POSIX'):
            call()
    assert list(tmp_path.iterdir()) == []


def test_missing_fcntl_does_not_break_core_imports():
    script = '''import builtins
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == "fcntl":
        raise ModuleNotFoundError("simulated unsupported platform")
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
from cartograph import live_eval
from cartograph.cli import app
from cartograph.mcp_server import tool_list
assert live_eval.fcntl is None
assert not live_eval.platform_supported()
assert any(tool["name"] == "task_context" for tool in tool_list())
print("core-imports-ok")
'''
    result = subprocess.run([sys.executable, '-B', '-c', script], capture_output=True, text=True,
                            env={**os.environ, 'CARTOGRAPH_MCP_WARM': '0'}, timeout=30)
    assert result.returncode == 0, result.stderr
    assert 'core-imports-ok' in result.stdout


def test_no_artifact_skill_lifecycle_remains_portable(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    skill = source / 'SKILL.md'
    skill.write_text('---\nname: checks\ndescription: compiler checks\n---\nInspect compiler output.\n')
    C.sync_catalog([str(source)])
    chosen = C.search_skills('checks')['skills'][0]
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    (workspace / 'result.txt').write_text('observed output')
    before = C.catalog_path().read_bytes()
    monkeypatch.setattr(P, 'supports_secure_file_ops', lambda: False)
    run = O.begin_skill(goal='compiler checks', skill_id=chosen['id'], version=chosen['version'],
                        workspace=str(workspace), reason='Applicable checks', request_id='begin')['run_id']
    O.record_skill(run, stage='applied', summary='Inspected compiler instructions', request_id='applied')
    events = O.read_skill_run(run)['events']
    with pytest.raises(ValueError, match='Artifact evidence observation requires POSIX'):
        O.record_skill(run, stage='outcome', outcome='succeeded', summary='Claimed recorded output',
                       request_id='unsupported', evidence=['result.txt'])
    assert O.read_skill_run(run)['events'] == events
    result = O.record_skill(run, stage='outcome', outcome='failed', summary='Artifact observation unsupported', request_id='failed')
    assert result['outcome'] == 'failed'
    assert C.catalog_path().read_bytes() == before
    assert O.list_skill_runs()['total'] == 1
    assert (workspace / 'result.txt').read_text() == 'observed output'
    assert not (Path(os.environ['CARTOGRAPH_HOME']) / 'graph.sqlite').exists()
