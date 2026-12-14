import copy
import hashlib
import os
import sqlite3
import subprocess

import pytest

from cartograph.storage import Store
from cartograph.lineage_store import (
    import_lineage, lineage_path, lineage_revision, provenance_status, read_assertions,
)


@pytest.fixture
def graph(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    source = root / 'build.py'
    source.write_bytes(b'output = "result.csv"\r\nprint(output)\r\n')
    store = Store(tmp_path / 'graph.sqlite')
    pid = store.upsert_project('sample', str(root))
    manifest = {'schema_version': 1, 'manifest_id': 'build', 'assertions': [{
        'id': 'result', 'relation': 'PRODUCES_ARTIFACT',
        'source': {'project': 'sample', 'path': 'build.py'},
        'target': {'project': 'sample', 'path': 'result.csv', 'kind': 'artifact'},
        'evidence': [{'start_line': 1, 'end_line': 2,
                      'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                      'quote': 'output = "result.csv"\nprint(output)'}],
    }]}
    return store, source, pid, manifest


def test_dryrun_idempotence_and_history(graph):
    store, source, _, manifest = graph
    before = store.path.read_bytes()
    raw = source.read_bytes()
    assert read_assertions(store) == []
    assert lineage_revision(store) == 'absent'
    assert import_lineage(store, manifest)['status'] == 'planned'
    assert lineage_revision(store) == 'absent'
    first = import_lineage(store, manifest, apply=True)
    revision = lineage_revision(store)
    assert import_lineage(store, manifest, apply=True)['status'] == 'unchanged'
    assert lineage_revision(store) == revision
    second_manifest = copy.deepcopy(manifest)
    second_manifest['assertions'][0]['target']['path'] = 'another.csv'
    second = import_lineage(store, second_manifest, apply=True)
    assert second['version_id'] != first['version_id']
    assert read_assertions(store)[0]['target']['path'] == 'another.csv'
    with sqlite3.connect(lineage_path(store)) as side:
        assert side.execute('SELECT count(*) FROM manifest_versions').fetchone()[0] == 2
        assert side.execute('SELECT count(*) FROM assertions').fetchone()[0] == 2
        assert side.execute('SELECT raw FROM sources').fetchone()[0] == raw
    assert store.path.read_bytes() == before


@pytest.mark.parametrize('mutation', [
    lambda m: m.update(schema_version=True),
    lambda m: m.update(extra=1),
    lambda m: m['assertions'].append(copy.deepcopy(m['assertions'][0])),
    lambda m: m['assertions'][0].update(relation='CALLS'),
    lambda m: m['assertions'][0]['target'].update(kind='symbol'),
    lambda m: m['assertions'][0]['source'].update(project='sam'),
    lambda m: m['assertions'][0]['source'].update(path='../build.py'),
    lambda m: m['assertions'][0]['source'].update(path='/build.py'),
    lambda m: m['assertions'][0]['target'].update(path='a/../result.csv'),
    lambda m: m['assertions'][0]['target'].update(path='C:/result.csv'),
    lambda m: m['assertions'][0]['evidence'][0].update(sha256='0' * 64),
    lambda m: m['assertions'][0]['evidence'][0].update(quote='wrong'),
    lambda m: m['assertions'][0]['evidence'][0].update(start_line=True),
    lambda m: m['assertions'][0]['evidence'][0].update(end_line=3),
    lambda m: m['assertions'][0].update(evidence=[]),
])
def test_invalid_atomic(graph, mutation):
    store, _, _, manifest = graph
    mutation(manifest)
    with pytest.raises(ValueError):
        import_lineage(store, manifest, apply=True)
    assert not lineage_path(store).exists()


def test_invalid_replacement_preserves_head(graph):
    store, _, _, manifest = graph
    first = import_lineage(store, manifest, apply=True)
    revision = lineage_revision(store)
    manifest['assertions'].append(copy.deepcopy(manifest['assertions'][0]))
    manifest['assertions'][1]['id'] = 'second'
    manifest['assertions'][1]['evidence'][0]['quote'] = 'wrong'
    with pytest.raises(ValueError):
        import_lineage(store, manifest, apply=True)
    assert lineage_revision(store) == revision
    assert read_assertions(store)[0]['version_id'] == first['version_id']


def test_freshness_does_not_promote_truth(graph):
    store, source, _, manifest = graph
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    status = provenance_status(store, payload)
    assert status['source_freshness']['state'] == 'current'
    assert status['target_freshness']['state'] == 'unknown'
    assert status['statement_truth'] == 'unverified'
    assert status['checked_bytes'] == len(source.read_bytes())
    assert provenance_status(store, payload, max_bytes=0)['checked_bytes'] == 0
    source.write_text('changed\n')
    assert provenance_status(store, payload)['source_freshness']['state'] == 'changed'
    source.unlink()
    assert provenance_status(store, payload)['source_freshness']['state'] == 'unknown'


@pytest.mark.parametrize('side', ['source', 'target'])
def test_protected_project_on_either_side(graph, side):
    store, source, _, manifest = graph
    pid = store.upsert_project('imported', str(source.parent))
    store.protect_project(pid, 'SP import')
    manifest['assertions'][0][side]['project'] = 'imported'
    with pytest.raises(ValueError, match='protected_project'):
        import_lineage(store, manifest, apply=True)
    assert not lineage_path(store).exists()


@pytest.mark.parametrize('side', ['source', 'target'])
def test_symlink_escape(graph, tmp_path, side):
    store, source, _, manifest = graph
    (source.parent / 'escape').symlink_to(tmp_path)
    manifest['assertions'][0][side]['path'] = 'escape/absent.py'
    with pytest.raises(ValueError, match='symlink_escape'):
        import_lineage(store, manifest, apply=True)


@pytest.mark.parametrize('kind', ['symlink', 'hardlink', 'snapshot_hardlink'])
def test_sidecar_alias_rejected(graph, kind):
    store, _, _, manifest = graph
    path = lineage_path(store)
    if kind == 'symlink':
        path.symlink_to(store.path)
    elif kind == 'hardlink':
        os.link(store.path, path)
    else:
        snapshot = store.path.with_name(store.path.name + '.sources.sqlite')
        snapshot.write_bytes(b'protected')
        os.link(snapshot, path)
    with pytest.raises(ValueError):
        import_lineage(store, manifest, apply=True)


def test_symbol_requires_existing_target_and_is_only_declared(graph):
    store, source, _, manifest = graph
    assertion = manifest['assertions'][0]
    assertion['relation'] = 'TESTS_SYMBOL'
    assertion['target'].update(kind='symbol', symbol='not_runtime_verified', path='missing.py')
    with pytest.raises(ValueError):
        import_lineage(store, manifest)
    assertion['target']['path'] = source.name
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    assert payload['assertion_status'] == 'declared'
    assert payload['runtime_status'] == 'unverified'
    assert payload['target']['sha256'] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_recheck_rolls_back_stale_publish(graph, monkeypatch):
    import cartograph.lineage_store as module
    store, source, _, manifest = graph
    original = module._recheck
    calls = 0

    def change_on_commit(*args):
        nonlocal calls
        calls += 1
        if calls == 4:
            source.write_text('changed before commit')
        original(*args)

    monkeypatch.setattr(module, '_recheck', change_on_commit)
    with pytest.raises(ValueError, match='source_changed'):
        import_lineage(store, manifest, apply=True)
    assert read_assertions(store) == []
    with sqlite3.connect(lineage_path(store)) as side:
        assert side.execute('SELECT count(*) FROM manifest_versions').fetchone()[0] == 0
        assert side.execute('SELECT count(*) FROM sources').fetchone()[0] == 0


def test_manifest_heads_are_independent(graph):
    store, _, _, manifest = graph
    import_lineage(store, manifest, apply=True)
    manifest['manifest_id'] = 'other'
    import_lineage(store, manifest, apply=True)
    assert {p['manifest_id'] for p in read_assertions(store)} == {'build', 'other'}


def test_binary_target_and_target_freshness(graph):
    store, source, _, manifest = graph
    target = source.parent / 'result.bin'
    target.write_bytes(b'\x00\xff\x80')
    manifest['assertions'][0]['target']['path'] = target.name
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    assert provenance_status(store, payload)['target_freshness']['state'] == 'current'
    target.write_bytes(b'\x00\xff\x81')
    assert provenance_status(store, payload)['target_freshness']['state'] == 'changed'


def test_source_byte_history_survives_new_version(graph):
    store, source, _, manifest = graph
    original = source.read_bytes()
    import_lineage(store, manifest, apply=True)
    source.write_bytes(b'new output\n')
    manifest['assertions'][0]['evidence'] = [{
        'start_line': 1, 'end_line': 1,
        'sha256': hashlib.sha256(source.read_bytes()).hexdigest(), 'quote': 'new output'}]
    import_lineage(store, manifest, apply=True)
    with sqlite3.connect(lineage_path(store)) as side:
        rows = side.execute('SELECT raw FROM sources').fetchall()
        assert {row[0] for row in rows} == {original, b'new output\n'}
        assert side.execute('SELECT count(*) FROM assertions').fetchone()[0] == 2


def test_graph_project_identity_change_invalidates_provenance(graph):
    store, _, pid, manifest = graph
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    store.protect_project(pid, 'new import')
    status = provenance_status(store, payload)
    assert status['graph_identity'] == 'changed'
    assert status['source_freshness']['state'] == 'unknown'


def test_range_and_source_limits(graph):
    store, source, _, manifest = graph
    source.write_text('x\n' * 101)
    evidence = manifest['assertions'][0]['evidence'][0]
    evidence.update(end_line=101, quote='\n'.join(['x'] * 101),
                    sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match='range'):
        import_lineage(store, manifest)
    source.write_bytes(b'x' * (2 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match='size_limit'):
        import_lineage(store, manifest)
    assert not lineage_path(store).exists()


@pytest.fixture
def nested_repository(graph):
    store, source, _, manifest = graph
    repo = source.parent
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    package = repo / 'src' / 'package'
    package.mkdir(parents=True)
    nested_source = package / source.name
    nested_source.write_bytes(source.read_bytes())
    store.upsert_project('nested', str(package))
    assertion = manifest['assertions'][0]
    assertion['source']['project'] = 'nested'
    assertion['target'].update(project='nested', scope='repository')
    return store, repo, package, manifest


def test_repository_target_keeps_indexed_root(nested_repository):
    store, repo, package, manifest = nested_repository
    before = store.path.read_bytes()
    target = repo / 'result.csv'
    target.write_text('a,b\n')
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    assert payload['target']['project_path'] == str(package)
    assert payload['target']['resource_root'] == str(repo)
    assert payload['target']['resolved_path'] == str(target)
    assert payload['source']['project_path'] == str(package)
    assert provenance_status(store, payload)['target_freshness']['state'] == 'current'
    assert store.path.read_bytes() == before


def test_repository_scope_requires_real_git_root(graph):
    store, source, _, manifest = graph
    manifest['assertions'][0]['target']['scope'] = 'repository'
    with pytest.raises(ValueError, match='repository_root_not_found'):
        import_lineage(store, manifest)
    (source.parent / '.git').mkdir()
    with pytest.raises(ValueError, match='invalid_repository_marker'):
        import_lineage(store, manifest)


@pytest.mark.parametrize('path', ['../outside.csv', '/outside.csv', 'escape/out.csv'])
def test_repository_target_escape_rejected(nested_repository, path):
    store, repo, _, manifest = nested_repository
    (repo / 'escape').symlink_to(repo.parent)
    manifest['assertions'][0]['target']['path'] = path
    with pytest.raises(ValueError):
        import_lineage(store, manifest, apply=True)
    assert not lineage_path(store).exists()


def test_repository_marker_replacement_invalidates(nested_repository):
    store, repo, _, manifest = nested_repository
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    (repo / '.git').rename(repo / 'old-git')
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    assert provenance_status(store, payload)['graph_identity'] == 'changed'


def test_nearer_repository_invalidates(nested_repository):
    store, _, package, manifest = nested_repository
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    subprocess.run(['git', 'init', '-q', str(package)], check=True)
    assert provenance_status(store, payload)['graph_identity'] == 'changed'


@pytest.mark.parametrize('scope', ['../', 'global', None, 1])
def test_invalid_repository_scope(graph, scope):
    store, _, _, manifest = graph
    manifest['assertions'][0]['target']['scope'] = scope
    with pytest.raises(ValueError, match='scope'):
        import_lineage(store, manifest)


def test_repository_directory_activity_is_not_identity_replacement(nested_repository, monkeypatch):
    from cartograph import lineage_store as L
    store, root, _, manifest = nested_repository
    original = L.subprocess.run
    def with_directory_activity(*args, **kwargs):
        result = original(*args, **kwargs)
        os.utime(root / '.git', None)
        return result
    monkeypatch.setattr(L.subprocess, 'run', with_directory_activity)
    assert import_lineage(store, manifest, apply=True)['status'] == 'created'
    assert provenance_status(store, read_assertions(store)[0])['graph_identity'] == 'current'


def test_source_cannot_select_repository_scope(nested_repository):
    store, _, _, manifest = nested_repository
    manifest['assertions'][0]['source']['scope'] = 'repository'
    with pytest.raises(ValueError, match='source fields'):
        import_lineage(store, manifest)


def test_project_target_default_stays_in_package(nested_repository):
    store, _, package, manifest = nested_repository
    del manifest['assertions'][0]['target']['scope']
    import_lineage(store, manifest, apply=True)
    payload = read_assertions(store)[0]
    assert payload['target']['scope'] == 'project'
    assert payload['target']['resource_root'] == str(package)
