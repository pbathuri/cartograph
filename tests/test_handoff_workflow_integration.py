"""Native handoff capture/resume obeys write boundaries and retains original context."""
import hashlib
import json

import pytest
from typer.testing import CliRunner

from cartograph import retrieve as R
from cartograph.cli import app
from cartograph.config import db_path
from cartograph.mcp_server import _handle
from cartograph.storage import Store


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_HOME', str(tmp_path / 'home'))
    monkeypatch.setattr(R, '_semantic_chunk_ids', lambda *a, **kw: [])
    monkeypatch.setattr(R, '_semantic_in_projects', lambda *a, **kw: [])
    root = tmp_path / 'project'
    root.mkdir()
    path = root / 'transport.py'
    text = 'def retry_transport():\n    return "retry boundary"\n'
    path.write_text(text)
    store = Store(db_path())
    pid = store.upsert_project('active', str(root))
    fid = store.upsert_file(pid, str(path), '.py', hashlib.sha1(path.read_bytes()).hexdigest())
    store.add_chunks(fid, [text], ['L1-2'])
    return store, path


def call(name, args):
    response = json.loads(_handle({'id': 1, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}}))
    assert 'error' not in response, response
    assert not response['result'].get('isError'), response
    return json.loads(response['result']['content'][0]['text'])


def test_native_resume_current_and_stale_source_without_graph_mutation(fixture):
    store, source = fixture
    before = store.path.read_bytes()
    saved = call('handoff_create', dict(project='active', goal='retry transport', summary='Inspect retry boundary next',
                                        request_id='native-capture', max_tokens=2400))
    assert call('handoff_resume', {'handoff_id': saved['handoff_id']})['state'] == 'ready'
    source.write_text('Changed implementation')
    resumed = call('handoff_resume', {'handoff_id': saved['handoff_id']})
    assert resumed['state'] == 'needs_refresh'
    assert resumed['handoff']['task_packet'] == saved['task_packet']
    cli = CliRunner().invoke(app, ['handoff', 'resume', saved['handoff_id']])
    assert cli.exit_code == 2
    assert json.loads(cli.stdout)['state'] == 'needs_refresh'
    assert store.path.read_bytes() == before


def test_new_writers_refused_in_readonly_native_and_bare_methods(fixture, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_MCP_READ_ONLY', '1')
    names = {t['name'] for t in json.loads(_handle({'id': 1, 'method': 'tools/list'}))['result']['tools']}
    assert {'handoff_read', 'handoff_resume', 'alias_resolve', 'alias_list', 'skill_assessments'} <= names
    for name in ('handoff_create', 'skill_assess'):
        assert name not in names
        response = json.loads(_handle({'id': 2, 'method': name, 'params': {}}))
        assert response['error']['code'] == -32602


def test_alias_queries_are_explicit_and_do_not_rewrite_project_scope(fixture):
    store, _ = fixture
    before = store.path.read_bytes()
    resolved = call('alias_resolve', dict(kind='project', name='active'))
    assert resolved['state'] == 'not_linked'
    assert resolved['canonical'] == 'active'
    assert call('alias_list', {})['total'] == 0
    assert store.path.read_bytes() == before
