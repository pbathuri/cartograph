"""External staging safety with fixture graphs and deterministic vectors only."""
import shutil
from pathlib import Path

import pytest

from cartograph import embed, index_staging as staging
from cartograph.config import Config, index_dir
from test_index_resume import FakeModel, _corpus

np = pytest.importorskip("numpy")


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    model = FakeModel()
    monkeypatch.setattr(embed, "_model", lambda name, **kw: model)
    from cartograph import ann
    monkeypatch.setattr(ann, "available", lambda: False)
    store = _corpus(tmp_path, [("a", "alpha", 6)])
    return store, Config(), model


def pause(message):
    raise KeyboardInterrupt


def test_external_pause_resume_publish_backup(tmp_path, corpus):
    store, cfg, model = corpus
    embed.build_index(store, cfg)
    previous = (index_dir() / "vectors.npy").read_bytes()
    with store.cursor() as c:
        graph_before = c.execute("SELECT id, chunk_text FROM chunks ORDER BY id").fetchall()
    with pytest.raises(KeyboardInterrupt):
        embed.build_index(store, cfg, work_dir=tmp_path, full=True, batch=2, progress=pause)
    checkpoint = embed.building_dir()
    assert checkpoint.is_relative_to(tmp_path)
    assert embed.index_status()["phase"] == "paused"
    assert (index_dir() / "vectors.npy").read_bytes() == previous
    model.calls = 0
    result = embed.build_index(store, cfg, batch=2)
    assert result["resumed"] == 2 and model.calls == 0  # other rows reused from compatible published index
    assert checkpoint.exists()
    assert not staging.pointer_path(index_dir()).exists()
    assert (index_dir() / "vectors.npy").read_bytes() == (checkpoint / "vectors.npy").read_bytes()
    backups = list(checkpoint.parent.glob("backup-*"))
    assert len(backups) == 1 and (backups[0] / "vectors.npy").read_bytes() == previous
    with store.cursor() as c:
        assert c.execute("SELECT id, chunk_text FROM chunks ORDER BY id").fetchall() == graph_before


def test_missing_mount_blocks_even_implicit_build(tmp_path, corpus):
    store, cfg, _ = corpus
    with pytest.raises(KeyboardInterrupt):
        embed.build_index(store, cfg, work_dir=tmp_path, batch=2, progress=pause)
    checkpoint = embed.building_dir()
    checkpoint.rename(checkpoint.with_name("offline"))
    assert embed.index_status()["state"] == "unavailable"
    with pytest.raises(RuntimeError, match="unavailable"):
        embed.build_index(store, cfg)
    assert not checkpoint.exists()


def test_contract_mismatch_preserves_checkpoint(tmp_path, corpus):
    store, cfg, _ = corpus
    with pytest.raises(KeyboardInterrupt):
        embed.build_index(store, cfg, work_dir=tmp_path, batch=2, progress=pause)
    checkpoint = embed.building_dir()
    before = (checkpoint / "vectors.npy").read_bytes()
    cfg.embed_model = "different-model"
    with pytest.raises(RuntimeError, match="incompatible"):
        embed.build_index(store, cfg)
    assert (checkpoint / "vectors.npy").read_bytes() == before


def test_copy_failure_preserves_publication_and_resume(tmp_path, corpus, monkeypatch):
    store, cfg, _ = corpus
    embed.build_index(store, cfg)
    before = (index_dir() / "vectors.npy").read_bytes()
    real_copy = staging.copy_verified
    def fail(source, target):
        (target / "partial").write_text("incomplete")
        raise OSError("simulated cross-filesystem copy failure")
    monkeypatch.setattr(staging, "copy_verified", fail)
    with pytest.raises(OSError, match="copy failure"):
        embed.build_index(store, cfg, work_dir=tmp_path, full=True)
    checkpoint = embed.building_dir()
    assert (index_dir() / "vectors.npy").read_bytes() == before
    assert checkpoint.exists() and not list(index_dir().parent.glob("index.publish-*"))
    monkeypatch.setattr(staging, "copy_verified", real_copy)
    assert embed.build_index(store, cfg)["embedded"] == 0


def test_same_process_builder_cannot_steal_lock(corpus):
    store, cfg, _ = corpus
    lock = embed._acquire_lock()
    try:
        with pytest.raises(embed.BuildRunning):
            embed.build_index(store, cfg)
    finally:
        embed._release_lock(lock)


def test_verified_copy_tolerates_only_generated_appledouble_metadata(tmp_path, monkeypatch):
    import shutil
    source, target = tmp_path / 'source', tmp_path / 'target'
    source.mkdir()
    (source / 'vectors.npy').write_bytes(b'actual vector payload')
    (source / '._vectors.npy').write_bytes(b'source filesystem metadata')
    real = shutil.copy2
    def exfat_copy(src, dst):
        result = real(src, dst)
        Path(dst).with_name('._' + Path(dst).name).write_bytes(b'generated attributes')
        return result
    monkeypatch.setattr(shutil, 'copy2', exfat_copy)
    staging.copy_verified(source, target)
    assert (target / 'vectors.npy').read_bytes() == b'actual vector payload'
    (target / 'unexpected.npy').write_bytes(b'not metadata')
    with pytest.raises(RuntimeError, match='file list mismatch'):
        staging.copy_verified(source, target)


def test_completed_ann_is_reused_after_publication_failure(tmp_path, corpus, monkeypatch):
    from cartograph import ann
    store, cfg, _ = corpus
    original_build = ann.build
    monkeypatch.setattr(ann, 'MIN_ROWS', 1)
    monkeypatch.setattr(ann, 'build', lambda d, rows=None, progress=None:
                        original_build(d, rows=rows, min_rows=1, sample_size=10, iters=1, progress=progress))
    real_publish = staging.publish
    def failed_publish(*args, **kwargs):
        raise OSError('simulated publication interruption')
    monkeypatch.setattr(staging, 'publish', failed_publish)
    with pytest.raises(OSError, match='publication interruption'):
        embed.build_index(store, cfg, work_dir=tmp_path, ann_every=0)
    monkeypatch.setattr(staging, 'publish', real_publish)
    def must_not_retrain(*args, **kwargs):
        raise AssertionError('Completed compatible ANN must be reused')
    monkeypatch.setattr(ann, 'build', must_not_retrain)
    result = embed.build_index(store, cfg, ann_every=0)
    assert result['embedded'] == 0


def test_external_legacy_reuse_needs_explicit_verification(tmp_path, corpus):
    store, cfg, model = corpus
    embed.build_index(store, cfg)
    (index_dir() / "build-manifest.json").unlink()
    model.calls = 0
    assert embed.build_index(store, cfg, work_dir=tmp_path)["reused"] == 0
    assert model.calls == 6


def test_unowned_directory_and_invalid_batch_preserved(tmp_path, corpus):
    store, cfg, _ = corpus
    (tmp_path / "keep.txt").write_text("mine")
    with pytest.raises(ValueError):
        embed.build_index(store, cfg, work_dir=tmp_path, batch=0)
    assert (tmp_path / "keep.txt").read_text() == "mine"
    assert not staging.pointer_path(index_dir()).exists()


def test_low_disk_does_not_touch_old_index(tmp_path, corpus, monkeypatch):
    store, cfg, _ = corpus
    embed.build_index(store, cfg)
    before = (index_dir() / "vectors.npy").read_bytes()
    monkeypatch.setattr(staging.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(100, 99, 1))
    with pytest.raises(RuntimeError, match="insufficient local space"):
        embed.build_index(store, cfg, work_dir=tmp_path)
    assert (index_dir() / "vectors.npy").read_bytes() == before


def test_selective_index_preserves_other_vectors_excludes_missing(tmp_path, corpus):
    store, cfg, model = corpus
    embed.build_index(store, cfg)
    old_ids = np.load(index_dir() / "chunk_ids.npy")
    old_vecs = np.load(index_dir() / "vectors.npy")
    selected = store.upsert_project("selected", str(tmp_path / "selected"), "general")
    excluded = store.upsert_project("excluded", str(tmp_path / "excluded"), "general")
    store.add_chunks(store.upsert_file(selected, "s.md", ".md", "s"), ["selected new"])
    store.add_chunks(store.upsert_file(excluded, "x.md", ".md", "x"), ["excluded new"])
    model.calls = 0
    result = embed.build_index(store, cfg, work_dir=tmp_path, project_ids=[selected])
    assert result["embedded"] == 1 and model.calls == 1
    assert result["vectors"] == 7 and result["corpus_total"] == 8
    assert result["selected_total"] == 1 and not result["coverage_complete"]
    ids = np.load(index_dir() / "chunk_ids.npy")
    vectors = np.load(index_dir() / "vectors.npy")
    assert np.array_equal(ids[:6], old_ids) and np.array_equal(vectors[:6], old_vecs)
    assert excluded not in np.load(index_dir() / "project_ids.npy")


def test_selection_change_refuses_resume(tmp_path, corpus):
    store, cfg, _ = corpus
    pid = store.project_id_by_name("alpha")
    with pytest.raises(KeyboardInterrupt):
        embed.build_index(store, cfg, work_dir=tmp_path, project_ids=[pid], batch=2, progress=pause)
    with pytest.raises(RuntimeError, match="incompatible"):
        embed.build_index(store, cfg, project_ids=[])


def test_failed_swap_rolls_back_and_keeps_checkpoint(tmp_path, corpus, monkeypatch):
    from pathlib import Path
    store, cfg, _ = corpus
    embed.build_index(store, cfg)
    before = (index_dir() / "vectors.npy").read_bytes()
    original_rename = Path.rename
    original_swap = embed._swap_in
    def fail_publish(path, target):
        if path.name.startswith("index.publish-"):
            raise OSError("simulated swap failure")
        return original_rename(path, target)
    monkeypatch.setattr(Path, "rename", fail_publish)
    monkeypatch.setattr(embed, "_swap_in", lambda tmp, out: original_swap(tmp, out, attempts=1))
    with pytest.raises(RuntimeError, match="complete"):
        embed.build_index(store, cfg, work_dir=tmp_path)
    assert (index_dir() / "vectors.npy").read_bytes() == before
    assert (embed.building_dir() / "vectors.npy").exists()
    assert list(embed.building_dir().parent.glob("backup-*"))


def test_finished_checkpoint_retained_for_next_selection(tmp_path, corpus):
    store, cfg, _ = corpus
    pid = store.project_id_by_name("alpha")
    embed.build_index(store, cfg, work_dir=tmp_path, project_ids=[pid])
    checkpoints = set(tmp_path.glob("cartograph-*/checkpoint-*"))
    assert len(checkpoints) == 1
    embed.build_index(store, cfg, work_dir=tmp_path, project_ids=[])
    assert checkpoints < set(tmp_path.glob("cartograph-*/checkpoint-*"))


def test_corrupted_copy_rejected_before_publication(tmp_path, corpus, monkeypatch):
    store, cfg, _ = corpus
    embed.build_index(store, cfg)
    before = (index_dir() / "vectors.npy").read_bytes()
    original = staging.shutil.copy2
    def corrupt(source, target, **kwargs):
        result = original(source, target, **kwargs)
        if target.name == "vectors.npy":
            target.write_bytes(b"damaged")
        return result
    monkeypatch.setattr(staging.shutil, "copy2", corrupt)
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        embed.build_index(store, cfg, work_dir=tmp_path)
    assert (index_dir() / "vectors.npy").read_bytes() == before


def test_zero_ann_interval_still_builds_final_ann(corpus, monkeypatch):
    from cartograph import ann
    store, cfg, _ = corpus
    calls = []
    monkeypatch.setattr(ann, "available", lambda: True)
    monkeypatch.setattr(ann, "MIN_ROWS", 1)
    monkeypatch.setattr(ann, "build", lambda path, rows, progress=None: calls.append(rows.tolist()))
    embed.build_index(store, cfg, batch=2, ann_every=0)
    assert calls == [list(range(6))]


def test_unmount_before_allocation_never_recreates_parent(tmp_path, corpus, monkeypatch):
    store, cfg, _ = corpus
    original_resume = embed._resume
    disappeared = []
    def unmount(path, ids, dim):
        parent = path.parent
        parent.rename(parent.with_name(parent.name + "-offline"))
        disappeared.append(parent)
        return None
    monkeypatch.setattr(embed, "_resume", unmount)
    with pytest.raises(RuntimeError, match="unavailable"):
        embed.build_index(store, cfg, work_dir=tmp_path)
    assert disappeared and not disappeared[0].exists()
    assert staging.pointer_path(index_dir()).exists()
    monkeypatch.setattr(embed, "_resume", original_resume)


def test_unmount_after_copy_prevents_swap(tmp_path, corpus, monkeypatch):
    store, cfg, _ = corpus
    embed.build_index(store, cfg)
    before = (index_dir() / "vectors.npy").read_bytes()
    original_copy = staging.copy_verified
    moved = []
    def unmount(source, target):
        original_copy(source, target)
        if source.name.startswith("checkpoint-"):
            parent = source.parent
            parent.rename(parent.with_name(parent.name + "-offline"))
            moved.append(parent)
    monkeypatch.setattr(staging, "copy_verified", unmount)
    with pytest.raises(RuntimeError, match="unavailable"):
        embed.build_index(store, cfg, work_dir=tmp_path)
    assert moved and not moved[0].exists()
    assert (index_dir() / "vectors.npy").read_bytes() == before
    assert staging.pointer_path(index_dir()).exists()


def test_graph_change_during_build_refuses_publication(tmp_path, corpus):
    store, cfg, _ = corpus
    embed.build_index(store, cfg)
    before = (index_dir() / "vectors.npy").read_bytes()
    def change_graph(message):
        store.upsert_project("concurrent", str(tmp_path / "concurrent"), "general")
    with pytest.raises(RuntimeError, match="graph changed"):
        embed.build_index(store, cfg, work_dir=tmp_path, full=True, batch=2, progress=change_graph)
    assert (index_dir() / "vectors.npy").read_bytes() == before
    assert (embed.building_dir() / "vectors.npy").exists()


def test_final_ann_failure_never_publishes_partial_ann(tmp_path, corpus, monkeypatch):
    from cartograph import ann
    store, cfg, _ = corpus
    embed.build_index(store, cfg)
    before = (index_dir() / "vectors.npy").read_bytes()
    calls = []
    def partial_then_fail(path, rows, progress=None):
        calls.append(len(rows))
        (path / ann.ANN_DIR).mkdir(exist_ok=True)
        (path / ann.ANN_DIR / "partial").write_text("intermediate only")
        if len(rows) == 6:
            raise OSError("final ANN failure")
    monkeypatch.setattr(ann, "available", lambda: True)
    monkeypatch.setattr(ann, "MIN_ROWS", 1)
    monkeypatch.setattr(ann, "build", partial_then_fail)
    with pytest.raises(RuntimeError, match="final ANN build failed"):
        embed.build_index(store, cfg, work_dir=tmp_path, full=True, batch=2, ann_every=2)
    assert 2 in calls and calls[-1] == 6
    assert (index_dir() / "vectors.npy").read_bytes() == before
    assert not (index_dir() / ann.ANN_DIR / "partial").exists()
    assert (embed.building_dir() / ann.ANN_DIR / "partial").exists()


def test_owner_uses_actual_store_path(tmp_path, corpus):
    import json
    from cartograph.storage import Store
    _, cfg, _ = corpus
    actual = tmp_path / "other.sqlite"
    store = Store(actual)
    pid = store.upsert_project("other", str(tmp_path / "other"), "general")
    store.add_chunks(store.upsert_file(pid, "other.md", ".md", "other"), ["other chunk"])
    with pytest.raises(KeyboardInterrupt):
        embed.build_index(store, cfg, work_dir=tmp_path, batch=1, progress=pause)
    owner = json.loads((embed.building_dir().parent / staging.MARKER).read_text())
    assert owner["graph"] == str(actual.resolve())
