import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from cartograph import local_search as L


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_HOME', str(tmp_path / 'home'))
    (tmp_path / 'home').mkdir()
    graph = tmp_path / 'graph.sqlite'
    graph.write_bytes(b'original graph')
    monkeypatch.setattr(L, '_power_allowed', lambda: True)
    monkeypatch.setattr(L, '_local_model', lambda cfg: 'a' * 64)
    return graph


def test_query_cache_and_graph_policy_invalidation(env, monkeypatch):
    calls = []
    monkeypatch.setattr(L, '_chat', lambda cfg, msg: calls.append(msg) or {'queries': ['corneal transport']})
    assert L.assist_query('eye drug model', graph=env)['queries'] == ['corneal transport']
    assert L.assist_query('eye drug model', graph=env)['cached'] is True
    env.write_bytes(b'new original graph')
    assert L.assist_query('eye drug model', graph=env)['cached'] is False
    Path(str(env) + '.library.sqlite').write_bytes(b'changed policy')
    assert L.assist_query('eye drug model', graph=env)['cached'] is False
    assert len(calls) == 3


def test_model_digest_invalidates(env, monkeypatch):
    monkeypatch.setattr(L, '_chat', lambda *a: {'queries': ['proof']})
    assert not L.assist_query('math', graph=env)['cached']
    monkeypatch.setattr(L, '_local_model', lambda cfg: 'b' * 64)
    assert not L.assist_query('math', graph=env)['cached']


@pytest.mark.parametrize('raw', [[], {'queries': ['a'] * 4}, {'queries': [1]}, {'queries': ['x' * 161]}, {'queries': ['bad\nquery']}, {'queries': [], 'command': 'rm'}])
def test_invalid_queries_fallback_not_cached(env, monkeypatch, raw):
    calls = []
    monkeypatch.setattr(L, '_chat', lambda *a: calls.append(1) or raw)
    for _ in range(2):
        assert L.assist_query('find', graph=env)['queries'] == []
    assert len(calls) == 2


def test_rerank_existing_ids_preserves_every_candidate_and_no_paths_sent(env, monkeypatch):
    messages = []
    candidates = [{'id': 1, 'name': 'a.pdf', 'path': '/private/secret', 'snippet': 'proof'}, {'id': 2, 'name': 'b.pdf', 'snippet': 'experiment'}]
    monkeypatch.setattr(L, '_chat', lambda cfg, msg: messages.append(msg) or {'order': [2], 'reasons': {'2': 'matching experiment'}})
    result = L.rerank('experiment', candidates, graph=env)
    assert result['order'] == [2, 1] and result['reasons'] == {2: 'matching experiment'}
    assert '/private/secret' not in messages[0]
    assert L.rerank('experiment', candidates, graph=env)['cached']
    candidates[1]['snippet'] = 'different source'
    assert not L.rerank('experiment', candidates, graph=env)['cached']


@pytest.mark.parametrize('response', [{'order': [999], 'reasons': {}}, {'order': [True], 'reasons': {}}, {'order': [1, 1], 'reasons': {}}, {'order': [1], 'reasons': {'999': 'invented'}}, {'order': [1], 'reasons': {'1': 'a' * 161}}, {'order': [1], 'reasons': {}, 'path': '/invented'}])
def test_rank_injection_rejected(env, monkeypatch, response):
    monkeypatch.setattr(L, '_chat', lambda *a: response)
    result = L.rerank('find', [{'id': 1}], graph=env)
    assert result['order'] == [1] and result['status'] == 'unavailable'


def test_low_power_and_busy_no_inference(env, monkeypatch):
    monkeypatch.setattr(L, '_chat', lambda *a: pytest.fail('model must not run'))
    monkeypatch.setattr(L, '_power_allowed', lambda: False)
    assert L.assist_query('find', graph=env)['status'] == 'power_deferred'
    monkeypatch.setattr(L, '_power_allowed', lambda: True)
    L._LOCK.acquire()
    try:
        assert L.assist_query('find', graph=env)['status'] == 'busy'
    finally:
        L._LOCK.release()


def test_timeout_falls_back_without_graph_mutation(env, monkeypatch):
    before = hashlib.sha256(env.read_bytes()).digest()
    def timeout(*args):
        raise TimeoutError('timeout')
    monkeypatch.setattr(L, '_chat', timeout)
    assert L.assist_query('find', graph=env)['status'] == 'unavailable'
    assert hashlib.sha256(env.read_bytes()).digest() == before


@pytest.mark.parametrize('endpoint', ['https://example.com', 'http://localhost:11435', 'http://127.0.0.1:11435/proxy', 'http://user@127.0.0.1:11435', 'http://127.0.0.1:11435?redirect=foo'])
def test_nonliteral_loopback_endpoints_rejected(env, monkeypatch, endpoint):
    (L.home() / 'local-search.json').write_text(json.dumps({'endpoint': endpoint}))
    monkeypatch.setattr(L, '_chat', lambda *a: pytest.fail('No request permitted'))
    assert L.assist_query('find', graph=env)['status'] == 'unavailable'


def test_disabled(env, monkeypatch):
    (L.home() / 'local-search.json').write_text('{"enabled":false}')
    monkeypatch.setattr(L, '_local_model', lambda *a: pytest.fail('disabled must not probe'))
    assert L.assist_query('find', graph=env)['status'] == 'disabled'


def test_cache_bound(env):
    for i in range(260):
        L._cached(env, str(i), {'queries': [str(i)]})
    with sqlite3.connect(L.home() / 'local-search-cache.sqlite') as db:
        assert db.execute('select count(*) from cache').fetchone()[0] == 256
    assert L._cached(env, '0') is None


def test_cache_cannot_alias_graph(env):
    (L.home() / 'local-search-cache.sqlite').symlink_to(env)
    assert L._cached(env, 'x', {'queries': []}) is None
    assert env.read_bytes() == b'original graph'


class Response:
    status = 200
    def __init__(self, data):self.data = data
    def read(self, n):return self.data[:n]


class Connection:
    response = None
    def __init__(self, *a, **kw):pass
    def request(self, *a, **kw):pass
    def getresponse(self):return self.response
    def close(self):pass


def test_cloud_model_metadata_rejected_before_chat(env, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv('CARTOGRAPH_HOME', str(env.parent / 'home'))
    monkeypatch.setattr(L.http.client, 'HTTPConnection', Connection)
    monkeypatch.setattr(L, '_power_allowed', lambda: True)
    monkeypatch.setattr(L, '_chat', lambda *a: pytest.fail('private data must not reach remote-backed model'))
    Connection.response = Response(json.dumps({'models': [{'name': 'qwen2.5:3b', 'digest': 'a'*64, 'remote_host': 'https://remote'}]}).encode())
    assert L.assist_query('private file', graph=env)['status'] == 'unavailable'


def test_transport_response_bound_no_redirect(env, monkeypatch):
    monkeypatch.setattr(L.http.client, 'HTTPConnection', Connection)
    Connection.response = Response(b'x' * (L._MAX_RESPONSE+1))
    with pytest.raises(ValueError):
        L._chat(L._settings(), 'query')
    Connection.response.status = 302
    with pytest.raises(ValueError):
        L._chat(L._settings(), 'query')
    Connection.response.status = 200


def test_large_candidate_tail_retained_and_cacheable(env, monkeypatch):
    monkeypatch.setattr(L, '_chat', lambda *a: {'order': [2], 'reasons': {}})
    candidates = [{'id': i} for i in range(50)]
    assert set(L.rerank('find', candidates, graph=env)['order']) == set(range(50))
    assert L.rerank('find', candidates, graph=env)['cached']


def test_hardlinked_cache_or_lock_never_alters_other_file(env, monkeypatch):
    import os
    protected = env.parent / 'protected-index.npy'
    protected.write_bytes(b'original vectors')
    cache = L.home() / 'local-search-cache.sqlite'
    os.link(protected, cache)
    assert L._cached(env, 'x', {'queries': []}) is None
    assert protected.read_bytes() == b'original vectors'
    cache.unlink()
    os.link(protected, L.home() / 'local-search-inference.lock')
    monkeypatch.setattr(L, '_chat', lambda *a: pytest.fail('hardlink lock rejected'))
    assert L.assist_query('find', graph=env)['status'] == 'unavailable'
    assert protected.read_bytes() == b'original vectors'


@pytest.mark.parametrize('suffix', ['-journal', '-wal', '-shm'])
def test_cache_journal_alias_rejected(env, suffix):
    import os
    protected = env.parent / 'protected.npy'
    protected.write_bytes(b'published index')
    os.link(protected, str(L.home() / 'local-search-cache.sqlite') + suffix)
    assert L._cached(env, 'x', {'queries': ['find']}) is None
    assert protected.read_bytes() == b'published index'


def test_partial_ranking_retains_all_and_bounds_reasons(env, monkeypatch):
    monkeypatch.setattr(L, '_chat', lambda *a: {'order': [7, 2], 'reasons': {'7': 'Specific relevant evidence'}})
    result = L.rerank('find', [{'id': i, 'name': str(i)} for i in range(20)], graph=env)
    assert result['order'][:2] == [7, 2]
    assert len(result['order']) == 20 and set(result['order']) == set(range(20))


@pytest.mark.parametrize('response', [
    {'order': list(range(6)), 'reasons': {}},
    {'order': [1], 'reasons': {'2': 'Not selected'}},
    {'order': [1], 'reasons': {'1': 'x' * 49}},
])
def test_ranking_output_budget_rejects_bad_payload(env, monkeypatch, response):
    monkeypatch.setattr(L, '_chat', lambda *a: response)
    result = L.rerank('bounded', [{'id': i} for i in range(12)], graph=env)
    assert result['status'] == 'unavailable'
    assert result['order'] == list(range(12))


@pytest.mark.parametrize('busy', [False, True])
def test_windows_nonblocking_lock_branch(tmp_path, monkeypatch, busy):
    import sys
    from types import SimpleNamespace
    calls = []
    def locking(fd, mode, count):
        calls.append((mode, count))
        if busy:
            raise OSError('locked')
    monkeypatch.setitem(sys.modules, 'msvcrt', SimpleNamespace(LK_NBLCK=2, locking=locking))
    monkeypatch.setattr(L.sys, 'platform', 'win32')
    with (tmp_path / 'inference.lock').open('a') as lock:
        assert L._try_inference_lock(lock) is not busy
    assert calls == [(2, 1)]
    assert (tmp_path / 'inference.lock').read_bytes() == b'\0'


def test_lock_path_cannot_alias_graph_even_without_hardlink(env, monkeypatch):
    target = L.home() / 'local-search-inference.lock'
    target.write_bytes(b'protected graph')
    monkeypatch.setattr(L, '_chat', lambda *a: pytest.fail('unsafe lock must not infer'))
    result = L.assist_query('search', graph=target)
    assert result['status'] == 'unavailable'
    assert target.read_bytes() == b'protected graph'
