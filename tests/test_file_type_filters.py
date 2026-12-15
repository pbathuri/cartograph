"""Type restrictions precede candidate limits, inference and public adapters."""
import hashlib
import json
import re
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from cartograph import file_search as F, local_search as L, retrieve as R
from cartograph.config import db_path
from cartograph.source_library import set_preference
from cartograph.storage import Store
from test_desktop_files import corpus, server, request  # noqa: F401


def flat(result):
    return [item for group in result['groups'] for item in group]


def test_pdf_scope_precedes_fts_limit_and_preserves_graph(corpus):  # noqa: F811
    store, add = corpus
    for i in range(100):
        add(f'noise/{i}.py', 'corneal permeability')
    wanted, _ = add('research/rare.PDF', 'corneal permeability useful research')
    before = hashlib.sha256(db_path().read_bytes()).hexdigest()
    result = F.search_files(store, 'corneal permeability', 's', semantic=False, file_type='pdf')
    assert [x['id'] for x in flat(result)] == [wanted]
    assert result['filters'] == {'file_type': 'pdf'}
    assert hashlib.sha256(db_path().read_bytes()).hexdigest() == before


def test_semantic_pdf_fallback_finds_pdf_beyond_global_vector_candidates(corpus, monkeypatch):  # noqa: F811
    store, add = corpus
    code, _ = add('a.py', 'corneal permeability')
    pdf, _ = add('b.pdf', 'corneal permeability')
    with store.cursor() as c:
        cid = c.execute('select id from chunks where file_id=?', (code,)).fetchone()[0]
    monkeypatch.setattr(R, 'retrieve', lambda *a, **k: SimpleNamespace(method='hybrid', chunks=[{'chunk_id': cid, 'chunk_text':'code secret'}]))
    monkeypatch.setattr(L, 'assist_query', lambda *a, **k: {'queries':[], 'status':'ok'})
    seen = []
    def rank(q, candidates, **kw):
        seen.extend(candidates)
        return {'order':[x['id'] for x in candidates], 'reasons':{}, 'status':'ok'}
    monkeypatch.setattr(L, 'rerank', rank)
    result = F.search_files(store, 'corneal permeability', 's', file_type='pdf')
    assert [x['id'] for x in flat(result)] == [pdf]
    assert [x['id'] for x in seen] == [pdf]
    assert 'code secret' not in json.dumps(seen)
    assert 'globally bounded' in result['retrieval_scope']


@pytest.mark.parametrize('preference', ['hidden', 'excluded'])
def test_policy_and_type_intersect_before_model(corpus, monkeypatch, preference):  # noqa: F811
    store, add = corpus
    blocked, _ = add('private.pdf', 'corneal permeability secret document')
    allowed, _ = add('public.pdf', 'corneal permeability public document')
    add('public.py', 'corneal permeability code document')
    set_preference(Store(db_path()), blocked, **{preference:True})
    monkeypatch.setattr(R, 'retrieve', lambda *a, **k: SimpleNamespace(method='keyword', chunks=[]))
    monkeypatch.setattr(L, 'assist_query', lambda *a, **k: {'queries':[], 'status':'ok'})
    sent=[]
    monkeypatch.setattr(L, 'rerank', lambda q, candidates, **kw: sent.extend(candidates) or {'order':[x['id'] for x in candidates], 'status':'ok'})
    result=F.search_files(store,'corneal permeability','s',file_type='pdf')
    assert [x['id'] for x in flat(result)]==[allowed]
    assert [x['id'] for x in sent]==[allowed]


@pytest.mark.parametrize('kind,extension', [('pdf','.pdf'),('word','.docx'),('presentations','.pptm'),('spreadsheets','.csv'),('images','.png'),('code','.py'),('text','.md')])
def test_type_selection_keeps_matching_inventory_and_rejects_other_types(corpus, kind, extension):  # noqa: F811
    store,add=corpus
    wanted,_=add('needle'+extension)
    add('needle.unrelated')
    result=F.search_files(store,'needle','s',semantic=False,file_type=kind)
    assert [x['id'] for x in flat(result)]==[wanted]


@pytest.mark.parametrize('kind', ['PDF','unknown','',None,True,[]])
def test_invalid_type_fails_explicitly(corpus,kind):  # noqa: F811
    store,_=corpus
    with pytest.raises(ValueError,match='supported file type'):
        F.search_files(store,'document','s',semantic=False,file_type=kind)


def test_pdf_filter_cannot_return_exact_code_filename(corpus):  # noqa: F811
    store,add=corpus
    add('exact.py','corneal research')
    assert flat(F.search_files(store,'exact.py','s',semantic=False,file_type='pdf'))==[]
    with pytest.raises(ValueError):
        F.search_files(store,' ','s',semantic=False,file_type='pdf')


def test_cli_and_native_tool_apply_same_pdf_scope(corpus):  # noqa: F811
    store,add=corpus
    wanted,_=add('paper.pdf','corneal transport')
    add('paper.py','corneal transport')
    from cartograph.cli import app
    cli=CliRunner().invoke(app,['files-search','paper','--keyword','--type','pdf'])
    assert cli.exit_code==0,cli.output
    assert [x['id'] for x in flat(json.loads(cli.output))]==[wanted]
    from cartograph.mcp_server import _handle
    raw=json.loads(_handle({'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'library_search','arguments':{'query':'paper','semantic':False,'file_type':'pdf'}}}))
    result=json.loads(raw['result']['content'][0]['text'])
    assert [x['id'] for x in flat(result)]==[wanted]
    assert 'action_token' not in json.dumps(result)


def test_desktop_filter_and_plain_language_choices(corpus,server):  # noqa: F811
    store,add=corpus
    wanted,_=add('paper.pdf','research')
    add('paper.py','research')
    httpd,_=server
    _,page,_=request(httpd,'GET','/')
    token=re.search("const session='([^']+)'",page).group(1)
    status,raw,_=request(httpd,'POST','/search',{'query':'paper','semantic':False,'file_type':'pdf'}, {'Content-Type':'application/json','X-Carto-Session':token})
    result=json.loads(raw)
    assert status==200 and [x['id'] for x in flat(result)]==[wanted]
    from pathlib import Path
    html=(Path(F.__file__).parent/'viz/files.html').read_text()
    assert 'PDFs only' in html and 'Word documents' in html and 'Presentations' in html
