"""Native skill lifecycle tests use an explicitly isolated temporary home."""
import hashlib
import json

import pytest
from cartograph.platform_support import supports_secure_file_ops

from typer.testing import CliRunner

from cartograph.cli import app
from cartograph.config import db_path
from cartograph.mcp_server import _handle
from cartograph.skill_catalog import catalog_path, sync_catalog, search_skills


requires_secure_files = pytest.mark.skipif(not supports_secure_file_ops(), reason="Artifact hashing requires POSIX descriptor-pinned file access")


@pytest.fixture
def skill_workspace(tmp_path, monkeypatch):
    isolated_home = tmp_path / 'isolated-carto-home'
    isolated_home.mkdir()
    monkeypatch.setenv('CARTOGRAPH_HOME', str(isolated_home))
    assert db_path() == isolated_home / 'graph.sqlite'
    root = tmp_path / 'skills' / 'pagination-review'
    root.mkdir(parents=True)
    source = root / 'SKILL.md'
    source.write_text('---\nname: pagination-review\ndescription: Review pagination slicing and bounds.\n---\n'
                      'Inspect the slice end and report the exact boundary error.\n')
    sync_catalog([str(root.parent)])
    item = search_skills('pagination review', max_tokens=2000)['skills'][0]
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    return item, source, workspace, isolated_home


def call(name, args=None):
    response = json.loads(_handle({'id': 1, 'method': 'tools/call',
                                  'params': {'name': name, 'arguments': args or {}}}))
    assert 'error' not in response, response
    assert not response['result'].get('isError'), response
    return json.loads(response['result']['content'][0]['text'])


@requires_secure_files
def test_native_lifecycle_without_graph_or_catalog_changes(skill_workspace):
    item, source, workspace, isolated_home = skill_workspace
    assert not (isolated_home / 'graph.sqlite').exists()
    original_catalog = catalog_path().read_bytes()
    begin = call('skill_begin', dict(goal='Review pagination slicing', skill_id=item['id'], version=item['version'],
                                    workspace=str(workspace), reason='Matches pagination review scope', request_id='begin-1'))
    assert begin['skill']['text'] == source.read_text()
    assert begin['skill']['version'] == hashlib.sha256(source.read_bytes()).hexdigest()
    run_id = begin['run_id']
    artifact = workspace / 'review.md'
    artifact.write_text('Slice end excludes the final expected element; use start + page_size.\n')
    call('skill_record', dict(run_id=run_id, stage='applied', summary='Inspected slice bounds and wrote review.',
                             request_id='apply-1', evidence=['review.md']))
    outcome = call('skill_record', dict(run_id=run_id, stage='outcome', outcome='succeeded',
                                       summary='Reported the boundary defect with a concrete correction.',
                                       request_id='finish-1', evidence=['review.md']))
    assert 'agent_reported' in json.dumps(outcome)
    read = call('skill_run', {'run_id': run_id})
    assert item['version'] in json.dumps(read)
    assert hashlib.sha256(artifact.read_bytes()).hexdigest() in json.dumps(read)
    assert call('skill_runs', {'skill_id': item['id']})['total'] == 1
    assert catalog_path().read_bytes() == original_catalog
    assert not (isolated_home / 'graph.sqlite').exists()


def test_read_only_mcp_hides_writers(skill_workspace, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_MCP_READ_ONLY', '1')
    response = json.loads(_handle({'id': 1, 'method': 'tools/list'}))
    names = {tool['name'] for tool in response['result']['tools']}
    assert {'skill_run', 'skill_runs'} <= names
    assert not {'skill_begin', 'skill_record'} & names
    denied = json.loads(_handle({'id': 2, 'method': 'tools/call', 'params': {'name': 'skill_begin', 'arguments': {}}}))
    assert 'error' in denied
    bare = json.loads(_handle({'id': 3, 'method': 'skill_begin', 'params': {}}))
    assert 'error' in bare and 'read-only' in bare['error']['message']
    assert call('skill_runs')['total'] == 0


def test_cli_pins_exact_version_and_reads_run(skill_workspace):
    item, _, workspace, _ = skill_workspace
    runner = CliRunner()
    result = runner.invoke(app, ['skills', 'begin', item['id'], '--version', item['version'], '--goal',
                                 'Review pagination', '--workspace', str(workspace), '--reason',
                                 'Applicable to pagination', '--request-id', 'cli-start'])
    assert result.exit_code == 0, result.output
    run_id = json.loads(result.stdout)['run_id']
    result = runner.invoke(app, ['skills', 'run', run_id])
    assert result.exit_code == 0, result.output
    assert item['version'] in result.stdout


def test_unknown_evidence_argument_is_rejected_before_writing(skill_workspace):
    item, _, workspace, _ = skill_workspace
    begin = call('skill_begin', dict(goal='Review pagination', skill_id=item['id'], version=item['version'],
                                    workspace=str(workspace), reason='Matches pagination review', request_id='strict-start'))
    run_id = begin['run_id']
    before = call('skill_run', {'run_id': run_id})
    reply = json.loads(_handle({'id': 4, 'method': 'tools/call', 'params': {'name': 'skill_record', 'arguments': {
        'run_id': run_id, 'stage': 'applied', 'summary': 'Inspected pagination bounds carefully',
        'request_id': 'bad-field', 'artifacts': ['review.md']}}}))
    assert reply['result']['isError']
    assert 'unknown arguments' in reply['result']['content'][0]['text']
    assert call('skill_run', {'run_id': run_id}) == before
