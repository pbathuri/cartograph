"""Local assistance cannot fabricate files, override literals or cross source policies."""
import hashlib
import json
import re

import pytest
from typer.testing import CliRunner
from cartograph import file_search as F, local_search as L, retrieve as R
from cartograph.config import db_path
from cartograph.storage import Store
from cartograph.source_library import set_preference
from test_desktop_files import corpus, server, request  # noqa: F401


def hits(store, files):
    with store.cursor() as c:
        return [{"chunk_id": c.execute('select id from chunks where file_id=?', (fid,)).fetchone()[0],
                 "chunk_text": text} for fid, text in files]


def fake_retrieval(monkeypatch, passages):
    calls = []
    def retrieve(query, *a, **kw):
        calls.append(query)
        return R.RetrieveResult(query=query, method='hybrid', chunks=passages)
    monkeypatch.setattr(R, 'retrieve', retrieve)
    return calls


def fake_assistant(monkeypatch, *, queries=None, order=None):
    calls = []
    def expand(query, **kw):
        calls.append(('query', query))
        return {'queries': queries or [], 'status': 'ok', 'local_only': True, 'cached': False}
    def rank(query, candidates, **kw):
        calls.append(('rank', candidates))
        return {'order': order or [c['id'] for c in candidates], 'reasons': {}, 'status': 'ok'}
    monkeypatch.setattr(L, 'assist_query', expand)
    monkeypatch.setattr(L, 'rerank', rank)
    return calls


def test_exact_filename_skips_llm_and_both_content_retrievals(corpus, monkeypatch):  # noqa: F811
    store, add = corpus
    fid, _ = add('precise.pdf', 'corneal transport')
    monkeypatch.setattr(R, 'retrieve', lambda *a, **k: pytest.fail('semantic model not needed'))
    monkeypatch.setattr(Store, 'search_chunks', lambda *a, **k: pytest.fail('FTS not needed'))
    monkeypatch.setattr(L, 'assist_query', lambda *a, **k: pytest.fail('LLM not needed'))
    monkeypatch.setattr(L, 'rerank', lambda *a, **k: pytest.fail('LLM not needed'))
    result = F.search_files(store, 'precise.pdf', 's')
    assert result['groups'][0][0]['id'] == fid
    assert result['local_assistant']['status'] == 'exact_filename_fast_path'


def test_expansion_is_bounded_and_embedding_queried_once(corpus, monkeypatch):  # noqa: F811
    store, add = corpus
    fid, _ = add('a.txt', 'corneal transport')
    retrieval = fake_retrieval(monkeypatch, hits(store, [(fid, 'corneal transport')]))
    calls = fake_assistant(monkeypatch, queries=['corneal transport', 'endothelium', 'third ignored', 'x' * 400])
    searches = []
    monkeypatch.setattr(Store, 'search_chunks', lambda self, q, **kw: searches.append(q) or [])
    result = F.search_files(store, 'ocular kinetics', 's')
    assert retrieval == ['ocular kinetics']
    assert len(searches) == 2
    assert len(result['local_assistant']['expanded_queries']) == 2
    candidate = calls[-1][1][0]
    assert set(candidate) == {'id', 'name', 'snippet'}
    assert result['groups'][0][0]['evidence'][0]['chunk_id']


def test_false_model_ids_and_duplicates_never_create_files(corpus, monkeypatch):  # noqa: F811
    store, add = corpus
    a, _ = add('first.txt', 'first proof')
    b, _ = add('second.txt', 'second proof')
    fake_retrieval(monkeypatch, hits(store, [(a, 'first proof'), (b, 'second proof')]))
    fake_assistant(monkeypatch, order=[999999, True, str(a), b, b])
    result = F.search_files(store, 'unrelated query', 's')
    assert [f['id'] for g in result['groups'] for f in g] == [b, a]


def test_partial_filename_stays_ahead_of_reranked_semantic(corpus, monkeypatch):  # noqa: F811
    store, add = corpus
    a, _ = add('budget-notes.txt', 'allocation')
    b, _ = add('other.txt', 'allocation')
    fake_retrieval(monkeypatch, hits(store, [(b, 'allocation')]))
    fake_assistant(monkeypatch, order=[b, a])
    assert F.search_files(store, 'budget', 's')['groups'][0][0]['id'] == a


@pytest.mark.parametrize('semantic,assisted', [(False, True), (True, False)])
def test_optout_never_calls_local_assistant(corpus, monkeypatch, semantic, assisted):  # noqa: F811
    store, add = corpus
    fid, _ = add('paper.txt', 'corneal transport')
    fake_retrieval(monkeypatch, hits(store, [(fid, 'corneal transport')]))
    monkeypatch.setattr(L, 'assist_query', lambda *a, **k: pytest.fail('assistant disabled'))
    monkeypatch.setattr(L, 'rerank', lambda *a, **k: pytest.fail('assistant disabled'))
    F.search_files(store, 'corneal transport', 's', semantic=semantic, local_assistant=assisted)


def test_local_failure_retains_base_results(corpus, monkeypatch):  # noqa: F811
    store, add = corpus
    fid, _ = add('paper.txt', 'saved evidence')
    fake_retrieval(monkeypatch, hits(store, [(fid, 'saved evidence')]))
    def fail(*a, **k):
        raise OSError('local server offline')
    monkeypatch.setattr(L, 'assist_query', fail)
    monkeypatch.setattr(L, 'rerank', fail)
    result = F.search_files(store, 'find paper', 's')
    assert result['groups'][0][0]['id'] == fid
    assert result['local_assistant']['status'] == 'unavailable'


@pytest.mark.parametrize('flag', ['hidden', 'excluded'])
def test_policy_blocks_literal_hits_retrieval_hits_and_model_snippets(corpus, monkeypatch, flag):  # noqa: F811
    store, add = corpus
    good, _ = add('safe.txt', 'allowed context')
    private, path = add('private.txt', 'secret content')
    passages = hits(store, [(private, 'secret content'), (good, 'allowed context')])
    writer = Store(db_path())
    set_preference(writer, private, **{flag: True})
    fake_retrieval(monkeypatch, passages)
    calls = fake_assistant(monkeypatch)
    result = F.search_files(store, 'find source', 's')
    assert [f['id'] for g in result['groups'] for f in g] == [good]
    rank = next(c[1] for c in calls if c[0] == 'rank')
    assert 'secret content' not in json.dumps(rank) and str(path) not in json.dumps(rank)
    assert F.search_files(store, 'private.txt', 's', semantic=False)['groups'] == []


def test_policy_changed_during_expansion_fails_before_rerank(corpus, monkeypatch):  # noqa: F811
    store, add = corpus
    fid, _ = add('paper.txt', 'protected soon')
    fake_retrieval(monkeypatch, hits(store, [(fid, 'protected soon')]))
    def expand(*a, **k):
        set_preference(Store(db_path()), fid, excluded=True)
        return {'queries': [], 'status': 'ok'}
    monkeypatch.setattr(L, 'assist_query', expand)
    monkeypatch.setattr(L, 'rerank', lambda *a, **k: pytest.fail('must not send stale allowed candidates'))
    with pytest.raises(ValueError, match='visibility changed'):
        F.search_files(store, 'find this', 's')


def test_connections_are_actual_capped_discovery_and_graph_unchanged(corpus):  # noqa: F811
    store, add = corpus
    fid, _ = add('sample.txt', 'saved text')
    writer = Store(db_path())
    with writer.cursor() as c:
        pid = c.execute('select project_id from files where id=?', (fid,)).fetchone()[0]
    for i in range(5):
        target = writer.upsert_project('connected' + str(i), '/connected/' + str(i))
        writer.add_edge(pid, 'PROJECT_SHARES_ENTITY', target, '{}')
    before = hashlib.sha256(db_path().read_bytes()).hexdigest()
    result = F.search_files(store, 'sample.txt', 's', semantic=False)
    item = result['groups'][0][0]
    assert item['project'] == 'research'
    assert len(item['connected_projects']) == 3
    assert all(x['semantics'] == 'stored_discovery_not_dependency' for x in item['connected_projects'])
    assert hashlib.sha256(db_path().read_bytes()).hexdigest() == before


def test_agent_search_has_no_native_action_capabilities(corpus):  # noqa: F811
    store, add = corpus
    fid, _ = add('sample.txt', 'proof')
    result = F.search_for_agents(store, 'sample.txt', semantic=False)
    item = result['groups'][0][0]
    assert item['id'] == fid and result['graph_access'] == 'read_only'
    assert not {'action_token', 'can_open', 'can_reveal', 'can_quicklook'} & item.keys()


def test_mcp_library_search_is_available_to_readonly_host(corpus, monkeypatch):  # noqa: F811
    from cartograph import mcp_server as M
    store, add = corpus
    fid, _ = add('sample.txt', 'proof')
    monkeypatch.setenv('CARTOGRAPH_READ_ONLY', '1')
    response = json.loads(M._handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                    'params': {'name': 'library_search', 'arguments': {'query': 'sample.txt', 'semantic': False}}}))
    data = json.loads(response['result']['content'][0]['text'])
    assert data['groups'][0][0]['id'] == fid
    assert 'action_token' not in json.dumps(data)
    listed = next(t for t in M.TOOLS if t['name'] == 'library_search')
    assert not listed.get('writes')
    for key in ['semantic', 'local_assistant']:
        bad = json.loads(M._handle({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                   'params': {'name': 'library_search', 'arguments': {'query': 'x', key: 'false'}}}))
        assert bad['result']['isError']


def test_cli_files_search_exposes_same_readonly_results(corpus):  # noqa: F811
    from cartograph.cli import app
    store, add = corpus
    fid, _ = add('sample.txt', 'proof')
    result = CliRunner().invoke(app, ['files-search', 'sample.txt', '--keyword'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)['groups'][0][0]['id'] == fid


def test_http_checkbox_disables_assistant_and_build_tracks_core(server, monkeypatch):  # noqa: F811
    from cartograph import desktop as D
    httpd, _ = server
    page = request(httpd, 'GET', '/')[1]
    assert 'id="localAssistant" checked' in page
    token = re.search("const session='([^']+)'", page).group(1)
    received = []
    monkeypatch.setattr(D, 'search_files', lambda *a, **k: received.append(k) or {'groups': []})
    auth = {'Content-Type': 'application/json', 'X-Carto-Session': token}
    assert request(httpd, 'POST', '/search', {'query': 'paper', 'local_assistant': False}, auth)[0] == 200
    assert received[0]['local_assistant'] is False
    original = D.Path.read_bytes
    def replaced(path):
        value = original(path)
        return value + b'changed core' if path.name == 'local_search.py' else value
    before = D.build_id()
    monkeypatch.setattr(D.Path, 'read_bytes', replaced)
    assert D.build_id() != before


@pytest.mark.parametrize('flag', ['hidden', 'excluded'])
def test_related_project_policy_uses_real_preferences_and_filtered_store(corpus, flag):  # noqa: F811
    store, add = corpus
    visible, _ = add('visible.txt', 'allowed material')
    private, _ = add('private.txt', 'not allowed material')
    writer = Store(db_path())
    with writer.cursor() as c:
        source = c.execute('select project_id from files where id=?', (visible,)).fetchone()[0]
    target = writer.upsert_project('private-linked-project', '/elsewhere')
    writer.add_edge(source, 'PROJECT_SHARES_ENTITY', target, '{}')
    assert F.search_files(store, 'visible.txt', 's', semantic=False)['groups'][0][0]['connected_projects']
    set_preference(writer, private, **{flag: True})
    filtered = Store(db_path(), read_only=True)
    result = F.search_files(filtered, 'visible.txt', 's', semantic=False)
    assert result['groups'][0][0]['connected_projects'] == []
    assert 'private-linked-project' not in json.dumps(result)


@pytest.mark.parametrize('platform', ['linux', 'win32'])
def test_native_actions_are_not_advertised_on_unsupported_platform(corpus, monkeypatch, platform):  # noqa: F811
    store, add = corpus
    fid, _ = add('local.txt', 'allowed')
    monkeypatch.setattr(F.sys, 'platform', platform)
    result = F.search_files(store, 'local.txt', 's', semantic=False)['groups'][0][0]
    assert not result['can_open'] and not result['can_reveal'] and not result['can_quicklook']


def test_writable_store_cannot_bypass_excluded_preview(corpus):  # noqa: F811
    store, add = corpus
    fid, _ = add('private.txt', 'secret')
    writer = Store(db_path())
    set_preference(writer, fid, excluded=True)
    with pytest.raises(ValueError, match='no longer exists'):
        F.preview(writer, fid)
    assert F.search_files(writer, 'private.txt', 's', semantic=False)['groups'] == []
