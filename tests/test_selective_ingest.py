import hashlib
import sqlite3

import pytest

from cartograph import selective_ingest as S
from cartograph.documents import Section
from cartograph.storage import Store
from cartograph.platform_support import supports_secure_file_ops

pytestmark = pytest.mark.skipif(not supports_secure_file_ops(), reason="Selective intake requires POSIX descriptor-pinned file access")


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_HOME', str(tmp_path / 'home'))
    root = tmp_path / 'selected'
    root.mkdir()
    (root / 'compute.py').write_text('def energy(x):\n    return x * x\n')
    (root / 'notes.md').write_text('Computational notes and convergence checks.\n')
    store = Store(tmp_path / 'graph.sqlite')
    pid = store.upsert_project('existing', str(tmp_path / 'old'), 'hpc')
    fid = store.upsert_file(pid, '/old/preserved.py', '.py', 'oldhash', size=10, mtime=12)
    store.add_chunks(fid, ['Preserved original evidence'], ['L1'])
    with store.cursor() as db:
        db.execute("INSERT INTO skills(name) VALUES('original skill')")
        db.execute("INSERT INTO edges(src_id,relation,dst_id,metadata) VALUES(1,'related',1,'{}')")
        db.execute("INSERT INTO entities(kind,name) VALUES('function','preserved')")
        db.execute("INSERT INTO mentions(entity_id,file_id,relation,count) VALUES(1,?,'uses',1)", (fid,))
        db.execute("INSERT INTO memories(kind,text,created_at,valid_from) VALUES('note','preserved memory',1,1)")
    return store, root


def rows(store):
    with Store(store.path, read_only=True).cursor() as db:
        return {table: [tuple(row) for row in db.execute(f'SELECT * FROM {table}')]
                for table in ('projects', 'files', 'chunks', 'skills', 'edges', 'entities', 'mentions', 'memories', 'project_retention')}


def invoke(prepared, **kwargs):
    store, root = prepared
    return S.ingest_selected(store, **(dict(project='selected', root=str(root), paths=['compute.py', 'notes.md']) | kwargs))


def test_plan_is_read_only_then_apply_preserves_all_original_rows(prepared):
    store, root = prepared
    before = rows(store)
    digest = hashlib.sha256(store.path.read_bytes()).hexdigest()
    plan = invoke(prepared)
    assert plan['dry_run'] is True
    assert plan['files_planned'] == 2
    assert plan['new_file_ids'] == []
    assert rows(store) == before
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == digest
    result = invoke(prepared, apply=True)
    assert result['new_project_id'] == result['project_id']
    assert len(result['new_file_ids']) == 2
    assert result['chunks_added'] == 2
    after = rows(store)
    for table in before:
        assert after[table][:len(before[table])] == before[table]
    with Store(store.path, read_only=True).cursor() as db:
        assert db.execute("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH 'energy'").fetchone()[0] == 1
        file_row = db.execute('SELECT * FROM files WHERE id=?', (result['new_file_ids'][0],)).fetchone()
        assert file_row['hash'] == hashlib.sha1((root / 'compute.py').read_bytes()).hexdigest()
        assert file_row['size'] == (root / 'compute.py').stat().st_size
        assert db.execute('SELECT locator FROM chunks WHERE file_id=?', (file_row['id'],)).fetchone()[0] == 'L1-2'
    retry_before = rows(store)
    retry = invoke(prepared, apply=True)
    assert retry['files_skipped'] == 2
    assert retry['chunks_added'] == 0
    assert retry['new_project_id'] is None
    assert rows(store) == retry_before


def test_changed_existing_file_rejects_entire_batch(prepared):
    store, root = prepared
    invoke(prepared, apply=True, paths=['compute.py'])
    before = rows(store)
    (root / 'compute.py').write_text('Different contents')
    with pytest.raises(ValueError, match='different hash'):
        invoke(prepared, apply=True, paths=['notes.md', 'compute.py'])
    assert rows(store) == before


@pytest.mark.parametrize('name,origin', [('SP Laptop | imported', None), ('protected', 'imported-snapshot')])
def test_protected_projects_rejected(prepared, name, origin):
    store, root = prepared
    pid = store.upsert_project(name, str(root))
    if origin:
        store.protect_project(pid, origin)
    before = rows(store)
    with pytest.raises(ValueError, match='protected'):
        invoke(prepared, project=name, apply=True)
    assert rows(store) == before


def test_project_name_or_root_collision_rejected(prepared):
    store, root = prepared
    before = rows(store)
    with pytest.raises(ValueError, match='different root'):
        invoke(prepared, project='existing', apply=True)
    store.upsert_project('other-name', str(root))
    before = rows(store)
    with pytest.raises(ValueError, match='differently named'):
        invoke(prepared, apply=True)
    assert rows(store) == before


def test_external_retention_allows_only_additions_and_retries(prepared, monkeypatch):
    store, root = prepared
    monkeypatch.setattr(S, '_external_root', lambda root: True)
    first = invoke(prepared, apply=True, paths=['compute.py'])
    assert first['project_id'] in store.protected_project_ids()
    assert rows(store)['project_retention'][0][1] == 'selective-external'
    second = invoke(prepared, apply=True)
    assert second['files_skipped'] == 1
    assert len(second['new_file_ids']) == 1
    assert invoke(prepared, apply=True)['files_skipped'] == 2
    (root / 'compute.py').write_text('changed')
    before = rows(store)
    with pytest.raises(ValueError, match='different hash'):
        invoke(prepared, apply=True)
    assert rows(store) == before


@pytest.mark.parametrize('name', ['trajectory.xtc', 'checkpoint.pt', 'archive.zip', 'document.docx', '../escape.py', './notes.md', '/etc/passwd', 'nested//notes.md'])
def test_disallowed_paths_and_raw_data(prepared, name):
    store, root = prepared
    before = rows(store)
    with pytest.raises(ValueError):
        invoke(prepared, paths=[name], apply=True)
    assert rows(store) == before


def test_binary_symlink_and_hardlink_rejected(prepared):
    store, root = prepared
    before = rows(store)
    (root / 'binary.py').write_bytes(b'\x00binary')
    (root / 'link.py').symlink_to(root / 'compute.py')
    (root / 'hard.py').hardlink_to(root / 'notes.md')
    for path in ['binary.py', 'link.py', 'hard.py', 'missing.md']:
        with pytest.raises(ValueError):
            invoke(prepared, apply=True, paths=[path])
    assert rows(store) == before


def test_mutation_during_extraction_is_rejected(prepared, monkeypatch):
    store, root = prepared
    before = rows(store)
    original = S.ingest._sections
    def mutate(path, **kwargs):
        result = original(path, **kwargs)
        path.write_text('mutated during extraction')
        return result
    monkeypatch.setattr(S.ingest, '_sections', mutate)
    with pytest.raises(ValueError, match='changed during extraction'):
        invoke(prepared, apply=True)
    assert rows(store) == before


def test_mutation_before_commit_rolls_back(prepared, monkeypatch):
    store, root = prepared
    before = rows(store)
    original = S._plan
    calls = []
    def mutate(*args):
        result = original(*args)
        calls.append(1)
        if len(calls) == 2:
            (root / 'compute.py').write_text('changed before commit')
        return result
    monkeypatch.setattr(S, '_plan', mutate)
    with pytest.raises(ValueError, match='changed before commit'):
        invoke(prepared, apply=True)
    assert rows(store) == before


def test_pdf_pages_and_notebook_cells(prepared, monkeypatch):
    store, root = prepared
    (root / 'paper.pdf').write_bytes(b'%PDF-1.7\nfixture')
    original = S.ingest._sections
    def extract(path, **kwargs):
        assert kwargs == {'ocr': False}
        return [Section('Scientific paper result', 'p.19')] if path.suffix == '.pdf' else original(path, **kwargs)
    monkeypatch.setattr(S.ingest, '_sections', extract)
    (root / 'model.ipynb').write_text('{"cells":[{"source":["print(42)"]}]}')
    result = invoke(prepared, apply=True, paths=['paper.pdf', 'model.ipynb'])
    with Store(store.path, read_only=True).cursor() as db:
        locators = [row[0] for row in db.execute('SELECT locator FROM chunks WHERE file_id IN (?,?) ORDER BY id', result['new_file_ids'])]
    assert locators == ['p.19', 'cell 1']


@pytest.mark.parametrize('kind', ['file_bytes', 'batch_bytes', 'characters', 'chunks', 'empty'])
def test_resource_bounds(prepared, monkeypatch, kind):
    store, root = prepared
    before = rows(store)
    kwargs = {}
    if kind == 'file_bytes':
        kwargs['max_file_bytes'] = 2
    elif kind == 'batch_bytes':
        monkeypatch.setattr(S, 'MAX_TOTAL_BYTES', 40)
        kwargs['max_file_bytes'] = 40
    elif kind == 'characters':
        monkeypatch.setattr(S, 'MAX_CHARS', 5)
    elif kind == 'chunks':
        monkeypatch.setattr(S, 'MAX_CHUNKS', 1)
    else:
        (root / 'compute.py').write_text('')
    with pytest.raises(ValueError):
        invoke(prepared, apply=True, **kwargs)
    assert rows(store) == before


def test_uninitialized_schema_is_not_migrated(prepared, tmp_path):
    _, root = prepared
    graph = tmp_path / 'old.sqlite'
    with sqlite3.connect(graph) as db:
        db.execute('CREATE TABLE old_data (value TEXT)')
    before = graph.read_bytes()
    with pytest.raises(ValueError, match='initialized current Store'):
        S.ingest_selected(Store(graph, read_only=True), project='p', root=root, paths=['compute.py'])
    assert graph.read_bytes() == before


def test_read_only_store_cannot_apply(prepared):
    store, root = prepared
    with pytest.raises(ValueError, match='read-only Store'):
        S.ingest_selected(Store(store.path, read_only=True), project='p', root=root, paths=['compute.py'], apply=True)


def test_real_pdf_extraction(prepared):
    pypdf = pytest.importorskip('pypdf')
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    store, root = prepared
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                             NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
    content = DecodedStreamObject()
    content.set_data(b'BT /F1 12 Tf 72 720 Td (Computational convergence result) Tj ET')
    page[NameObject('/Contents')] = content
    with (root / 'paper.pdf').open('wb') as output:
        writer.write(output)
    result = invoke(prepared, apply=True, paths=['paper.pdf'])
    with Store(store.path, read_only=True).cursor() as db:
        row = db.execute('SELECT chunk_text,locator FROM chunks WHERE file_id=?', (result['new_file_ids'][0],)).fetchone()
    assert 'Computational convergence result' in row['chunk_text']
    assert row['locator'] == 'p.1'


def test_root_identity_swap_before_commit(prepared, monkeypatch):
    store, root = prepared
    before = rows(store)
    original = S._plan
    calls = []
    def swap(*args):
        result = original(*args)
        calls.append(1)
        if len(calls) == 2:
            root.rename(root.with_name('moved'))
            root.mkdir()
        return result
    monkeypatch.setattr(S, '_plan', swap)
    with pytest.raises(ValueError, match='Root identity'):
        invoke(prepared, apply=True)
    assert rows(store) == before


@pytest.mark.parametrize('overrides', [
    {'project': ''}, {'project': 'x' * 257}, {'project': 'bad\x00name'},
    {'paths': []}, {'paths': ['compute.py'] * 21}, {'paths': ['compute.py', 'compute.py']},
    {'max_file_bytes': True}, {'max_file_bytes': 20 * 1024 * 1024 + 1},
    {'root': 'relative'}, {'apply': 'yes'},
])
def test_bounded_request_metadata(prepared, overrides):
    store, _ = prepared
    before = rows(store)
    with pytest.raises(ValueError):
        invoke(prepared, **overrides)
    assert rows(store) == before
