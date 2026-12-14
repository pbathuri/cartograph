import numpy as np
import json

from cartograph import embed
from cartograph.config import db_path, index_dir
from cartograph.storage import Store


def test_published_row_count_does_not_imply_full_corpus_coverage(tmp_path, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_HOME', str(tmp_path / 'isolated-home'))
    store = Store(db_path())
    pid = store.upsert_project('p', str(tmp_path))
    fid = store.upsert_file(pid, str(tmp_path / 'source.py'), '.py', 'test')
    store.add_chunks(fid, ['first', 'second', 'third'])
    out = index_dir()
    out.mkdir()
    np.save(out / 'chunk_ids.npy', np.array([1, 2]))
    np.save(out / 'project_ids.npy', np.array([pid, pid]))
    np.save(out / 'vectors.npy', np.ones((2, 2), dtype=np.float16))
    status = embed.index_status()
    assert status['state'] == 'partial'
    assert status['artifact_state'] == 'complete'
    assert status['done'] == 2 and status['total'] == 3
    assert 'row_counts_only' in status['coverage_basis']


def test_live_builder_lock_overrides_old_checkpoint_pid(tmp_path, monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_HOME', str(tmp_path / 'isolated-home'))
    checkpoint = embed.building_dir()
    checkpoint.mkdir(parents=True)
    (checkpoint / 'progress.json').write_text(json.dumps({'pid': 666, 'done': 5, 'total': 5, 'phase': 'publishing'}))
    embed._lock_path().write_text('777')
    monkeypatch.setattr(embed, 'pid_alive', lambda pid: pid == 777)
    status = embed.index_status()
    assert status['running'] and status['pid'] == 777
    assert status['phase'] == 'resuming checkpoint'
