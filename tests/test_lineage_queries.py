"""Cross-project declaration inventories remain scoped, bounded and non-destructive."""
import copy
import hashlib
import json
import sqlite3

import pytest
from typer.testing import CliRunner

from cartograph.cli import app
from cartograph.config import Config, db_path
from cartograph.lineage_store import import_lineage, lineage_path
from cartograph.lineage_queries import lineage_query, lineage_evidence
from cartograph.mcp_server import _handle
from cartograph.storage import Store


@pytest.fixture
def fixture(tmp_path):
    store = Store(db_path())
    roots = {}
    for name in ('producer', 'consumer'):
        root = tmp_path / name
        root.mkdir()
        store.upsert_project(name, str(root))
        roots[name] = root
    (roots['producer'] / 'build.py').write_text('write_schema("schema.json")\n', encoding="utf-8", newline="\n")
    (roots['producer'] / 'schema.json').write_text('{"fields": ["value"]}\n', encoding="utf-8", newline="\n")
    (roots['consumer'] / 'read.py').write_text('def load():\n    return read_schema("schema.json")\n', encoding="utf-8", newline="\n")
    (roots['consumer'] / 'test_read.py').write_text('from read import load\nassert load()["value"]\n', encoding="utf-8", newline="\n")

    def assertion(key, relation, project, path, target):
        raw = (roots[project] / path).read_bytes()
        return dict(id=key, relation=relation, source=dict(project=project, path=path), target=target,
                    evidence=[dict(start_line=1, end_line=len(raw.decode().splitlines()),
                                   sha256=hashlib.sha256(raw).hexdigest(), quote='\n'.join(raw.decode('utf-8').splitlines()))])

    resource = dict(project='producer', path='schema.json', kind='schema')
    manifest = dict(schema_version=1, manifest_id='shared-schema', assertions=[
        assertion('build', 'PRODUCES_ARTIFACT', 'producer', 'build.py', resource),
        assertion('read', 'CONSUMES_SCHEMA', 'consumer', 'read.py', resource),
        assertion('test', 'TESTS_SYMBOL', 'consumer', 'test_read.py',
                  dict(project='consumer', path='read.py', kind='symbol', symbol='load'))])
    return store, manifest, roots


def test_empty_queries_do_not_create_sidecar(fixture):
    store, _, _ = fixture
    page = lineage_query(store, 'producer')
    assert page['lineage_state'] == 'unpopulated'
    assert page['matched_count'] == 0
    assert 'unknown' in page['extraction_completeness']
    assert not lineage_path(store).exists()


def test_pagination_cross_project_scope_and_resource_identity(fixture):
    store, manifest, _ = fixture
    before = store.path.read_bytes()
    import_lineage(store, manifest, apply=True)
    first = lineage_query(store, 'producer', limit=1)
    second = lineage_query(store, 'producer', limit=1, cursor=first['next_cursor'])
    assert first['matched_count'] == second['matched_count'] == 2
    assert first['items'][0]['assertion_id'] != second['items'][0]['assertion_id']
    assert first['has_more'] and not second['has_more']
    assert first['revision'] == second['revision']
    records = lineage_query(store, 'producer', resource_project='producer', resource_path='schema.json')['items']
    assert {r['relation'] for r in records} == {'PRODUCES_ARTIFACT', 'CONSUMES_SCHEMA'}
    assert lineage_query(store, 'producer', direction='outgoing')['matched_count'] == 1
    assert lineage_query(store, 'consumer', relations=['TESTS_SYMBOL'])['matched_count'] == 1
    assert store.path.read_bytes() == before


def test_declarations_and_evidence_never_claim_runtime_success(fixture):
    store, manifest, _ = fixture
    import_lineage(store, manifest, apply=True)
    item = lineage_query(store, 'consumer', relations=['TESTS_SYMBOL'])['items'][0]
    assert item['assertion_status'] == 'declared'
    assert item['runtime_status'] == 'unverified'
    assert item['provenance_status']['statement_truth'] == 'unverified'
    assert item['provenance_status']['source_freshness']['state'] == 'current'
    assert 'quote' not in item['evidence'][0]
    evidence = lineage_evidence(store, item['assertion_id'], project='consumer')
    assert evidence['receipt']['complete_within_recorded_evidence']
    assert evidence['receipt']['runtime_verified'] is False
    assert 'assert load' in evidence['evidence'][0]['quote']
    assert evidence['estimated_tokens'] == (len(json.dumps(evidence))+3)//4 <= 4000
    with pytest.raises(ValueError):
        lineage_evidence(store, item['assertion_id'], project='producer')


def test_stale_source_and_historical_versions_remain_readable(fixture):
    store, manifest, roots = fixture
    import_lineage(store, manifest, apply=True)
    first = lineage_query(store, 'producer', limit=1)
    old_id = first['items'][0]['assertion_id']
    (roots['producer']/'build.py').write_text('new producer source\n', encoding="utf-8", newline="\n")
    old = lineage_evidence(store, old_id, project='producer')
    assert old['provenance_status']['source_freshness']['state'] == 'changed'
    assert old['evidence'][0]['quote'] == 'write_schema("schema.json")'
    replacement = copy.deepcopy(manifest)
    replacement['assertions'] = replacement['assertions'][1:]
    import_lineage(store, replacement, apply=True)
    assert lineage_evidence(store, old_id, project='producer')['historical']
    assert lineage_query(store, 'producer')['matched_count'] == 1
    assert lineage_query(store, 'producer', include_history=True)['matched_count'] == 3
    with pytest.raises(ValueError, match='cursor|Cursor'):
        lineage_query(store, 'producer', cursor=first['next_cursor'])


def test_scope_cursor_and_filters_reject_ambiguous_requests(fixture):
    store, manifest, _ = fixture
    import_lineage(store, manifest, apply=True)
    first = lineage_query(store, 'producer', limit=1)
    for args in ({'project': 'consumer', 'cursor': first['next_cursor']},
                 {'project': 'missing'}, {'project': 'producer', 'relations': ['PROJECT_SIMILAR']},
                 {'project': 'producer', 'resource_path': 'schema.json'},
                 {'project': 'producer', 'include_history': 1}):
        with pytest.raises(ValueError):
            lineage_query(store, **args)


def test_cli_mcp_and_context_handle_preserve_graph(fixture, monkeypatch):
    from cartograph import retrieve as R
    monkeypatch.setattr(R, '_semantic_chunk_ids', lambda *a, **kw: [])
    monkeypatch.setattr(R, '_semantic_in_projects', lambda *a, **kw: [])
    store, manifest, _ = fixture
    before = store.path.read_bytes()
    import_lineage(store, manifest, apply=True)
    response = json.loads(_handle({'id': 1, 'method': 'tools/call', 'params': {
        'name': 'lineage_query', 'arguments': {'project': 'producer'}}}))
    assert not response['result'].get('isError'), response
    native = json.loads(response['result']['content'][0]['text'])
    cli = CliRunner().invoke(app, ['query', 'lineage', 'producer'])
    assert cli.exit_code == 0, cli.output
    assert json.loads(cli.stdout)['matched_count'] == native['matched_count'] == 2
    packet = R.task_context('Inspect schema consumers', store, Config(), project='producer', max_tokens=2400)
    assert packet['lineage_context']['tool'] == 'lineage_query'
    assert packet['completeness']['exhaustive'] is False
    assert store.path.read_bytes() == before


def test_empty_manifest_retires_all_assertions_without_erasing_history(fixture):
    store, manifest, _ = fixture
    import_lineage(store, manifest, apply=True)
    old_id = lineage_query(store, 'producer')['items'][0]['assertion_id']
    manifest['assertions'] = []
    import_lineage(store, manifest, apply=True)
    assert lineage_query(store, 'producer')['matched_count'] == 0
    assert lineage_query(store, 'producer', include_history=True)['matched_count'] == 2
    assert lineage_evidence(store, old_id, project='producer')['historical']


def test_historical_evidence_survives_project_registration_removal(fixture):
    store, manifest, _ = fixture
    import_lineage(store, manifest, apply=True)
    old_id = lineage_query(store, 'producer')['items'][0]['assertion_id']
    with store.cursor() as db:
        db.execute('DELETE FROM projects')
    item = lineage_evidence(store, old_id, project='producer')
    assert item['evidence'][0]['quote'] == 'write_schema("schema.json")'
    assert item['provenance_status']['graph_identity'] == 'changed'
    with pytest.raises(ValueError):
        lineage_evidence(store, old_id, project='unrelated')


def test_crlf_lineage_keeps_raw_bytes_and_canonical_line_quote(fixture):
    store, manifest, roots = fixture
    source = roots['consumer'] / 'read.py'
    raw = b'def load():\r\n    return read_schema("schema.json")\r\n'
    source.write_bytes(raw)
    assertion = copy.deepcopy(manifest['assertions'][1])
    digest = hashlib.sha256(raw).hexdigest()
    assertion['evidence'][0]['sha256'] = digest
    assertion['evidence'][0]['quote'] = '\n'.join(raw.decode('utf-8').splitlines())
    manifest['assertions'] = [assertion]
    graph_before = store.path.read_bytes()
    import_lineage(store, manifest, apply=True)
    item = lineage_query(store, 'consumer')['items'][0]
    saved = lineage_evidence(store, item['assertion_id'], project='consumer')
    assert saved['evidence'][0]['sha256'] == digest
    assert saved['evidence'][0]['quote'] == assertion['evidence'][0]['quote']
    with sqlite3.connect(lineage_path(store).as_uri() + '?mode=ro', uri=True) as db:
        assert db.execute('SELECT raw FROM sources WHERE sha256=?', (digest,)).fetchone()[0] == raw
    assert source.read_bytes() == raw and store.path.read_bytes() == graph_before
    manifest['assertions'][0]['evidence'][0]['quote'] = 'different quoted content'
    with pytest.raises(ValueError, match='quote mismatch'):
        import_lineage(store, manifest, apply=True)
