"""Reject incompatible selective builds before touching checkpoints or inventory."""
import pytest

from cartograph import ann, embed, index_staging
from cartograph.config import Config, index_dir
from test_index_resume import FakeModel, _corpus

np = pytest.importorskip('numpy')


@pytest.fixture
def published(tmp_path, monkeypatch):
    model = FakeModel()
    monkeypatch.setattr(embed, '_model', lambda name, **kw: model)
    monkeypatch.setattr(ann, 'available', lambda: False)
    store = _corpus(tmp_path, [('a', 'alpha', 3)])
    cfg = Config()
    embed.build_index(store, cfg)
    model.calls = 0
    return store, cfg, model


@pytest.mark.parametrize('changed', ['model', 'device', 'precision'])
@pytest.mark.parametrize('external', [False, True])
def test_selective_mismatch_fails_before_staging_inventory_or_allocation(
        tmp_path, published, monkeypatch, changed, external):
    store, cfg, model = published
    pid = store.project_id_by_name('alpha')
    before = {p.name: p.read_bytes() for p in index_dir().iterdir() if p.is_file()}
    graph_before = store.path.read_bytes()
    if changed == 'model':
        cfg.embed_model = 'different-model'
    elif changed == 'device':
        model.device = 'mps:0'
    else:
        model.dtype = 'torch.float16'

    def forbidden(*args, **kwargs):
        raise AssertionError('incompatible selective build reached a side effect or corpus inventory')

    monkeypatch.setattr(index_staging, 'select', forbidden)
    monkeypatch.setattr(store, 'cursor', forbidden)
    monkeypatch.setattr(np.lib.format, 'open_memmap', forbidden)
    # Explicit legacy permission must never override a known manifest mismatch.
    with pytest.raises(RuntimeError, match='compatible published.*contract') as error:
        embed.build_index(store, cfg, project_ids=[pid], allow_legacy_reuse=True,
                          work_dir=tmp_path if external else None)
    assert changed in str(error.value)
    assert '--project' in str(error.value) and '--full' in str(error.value)
    assert model.calls == 0
    assert store.path.read_bytes() == graph_before
    assert {p.name: p.read_bytes() for p in index_dir().iterdir() if p.is_file()} == before
    assert not index_staging.pointer_path(index_dir()).exists()
    assert not (index_dir().parent / 'index.building').exists()


def test_matching_selective_contract_reuses_and_explicit_full_rebuild_still_works(published):
    store, cfg, model = published
    pid = store.project_id_by_name('alpha')
    old = np.load(index_dir() / 'vectors.npy').copy()
    store.add_chunks(store.upsert_file(pid, 'new.md', '.md', 'new'), ['new text'])
    result = embed.build_index(store, cfg, project_ids=[pid])
    assert result['reused'] == 3 and result['embedded'] == 1 and model.calls == 1
    assert np.array_equal(np.load(index_dir() / 'vectors.npy')[:3], old)
    model.device = 'mps:0'
    model.calls = 0
    result = embed.build_index(store, cfg, full=True)
    assert result['reused'] == 0 and result['embedded'] == 4 and model.calls == 4


@pytest.mark.parametrize('external,explicit,allowed', [(False, False, True), (True, False, False), (True, True, True)])
def test_manifestless_selective_reuse_keeps_existing_legacy_rules(tmp_path, published, external, explicit, allowed):
    store, cfg, model = published
    pid = store.project_id_by_name('alpha')
    (index_dir() / 'build-manifest.json').unlink()
    options = dict(project_ids=[pid], work_dir=tmp_path if external else None, allow_legacy_reuse=explicit)
    if allowed:
        result = embed.build_index(store, cfg, **options)
        assert result['reused'] == 3 and result['embedded'] == 0 and model.calls == 0
    else:
        with pytest.raises(RuntimeError, match='verify legacy reuse explicitly'):
            embed.build_index(store, cfg, **options)
        assert not index_staging.pointer_path(index_dir()).exists()
        assert model.calls == 0
