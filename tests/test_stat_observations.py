"""Mixed Windows stat APIs must not hide real mutations or replacements."""
import hashlib
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from cartograph import source_freshness as freshness
from cartograph import source_snapshots, lineage_store, skill_catalog


def observation(**changes):
    values = dict(st_dev=7, st_ino=23, st_size=5, st_mtime_ns=100,
                  st_ctime_ns=200, st_birthtime_ns=50)
    values.update(changes)
    return SimpleNamespace(**values)


def test_windows_path_fd_binding_uses_shared_birthtime(monkeypatch):
    monkeypatch.setattr(freshness, '_WINDOWS_STAT_BINDING', True)
    assert freshness._same_file_binding(observation(), observation(st_ctime_ns=900))


@pytest.mark.parametrize('field', ['st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_birthtime_ns'])
def test_windows_binding_retains_file_and_version_fields(monkeypatch, field):
    monkeypatch.setattr(freshness, '_WINDOWS_STAT_BINDING', True)
    assert not freshness._same_file_binding(observation(), observation(**{field: 999}))


def test_legacy_windows_and_posix_keep_exact_ctime_binding(monkeypatch):
    monkeypatch.setattr(freshness, '_WINDOWS_STAT_BINDING', True)
    a, b = observation(), observation(st_ctime_ns=900)
    del a.st_birthtime_ns
    del b.st_birthtime_ns
    assert not freshness._same_file_binding(a, b)
    assert freshness._same_file_binding(a, a)
    monkeypatch.setattr(freshness, '_WINDOWS_STAT_BINDING', False)
    assert not freshness._same_file_binding(observation(), observation(st_ctime_ns=900))


def _copy_stat(info, **changes):
    names = ['st_mode', 'st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns']
    values = {name: getattr(info, name) for name in names}
    values.update(changes)
    return SimpleNamespace(**values)


def _simulate_windows_stat(monkeypatch, path, mutation):
    original_stat, original_fstat = Path.stat, os.fstat
    original = original_stat(path)
    birth = getattr(original, 'st_birthtime_ns', original.st_ctime_ns)
    observations = {'fd': 0}
    monkeypatch.setattr(freshness, '_WINDOWS_STAT_BINDING', True)

    def path_stat(current, *args, **kwargs):
        info = original_stat(current, *args, **kwargs)
        if current == path:
            changes = dict(st_birthtime_ns=birth, st_ctime_ns=birth)
            if observations['fd'] >= 2:
                if mutation == 'path_missing':
                    raise FileNotFoundError(str(path))
                if mutation == 'path_replaced':
                    changes['st_ino'] = info.st_ino + 1
                if mutation == 'path_metadata':
                    changes['st_ctime_ns'] = birth + 1
            return _copy_stat(info, **changes)
        return info

    def fd_stat(fd):
        info = original_fstat(fd)
        if info.st_dev == original.st_dev and info.st_ino == original.st_ino:
            observations['fd'] += 1
            change_time = birth + 1000000
            if observations['fd'] >= 2 and mutation == 'fd_metadata':
                change_time += 1
            return _copy_stat(info, st_birthtime_ns=birth, st_ctime_ns=change_time)
        return info

    monkeypatch.setattr(Path, 'stat', path_stat)
    monkeypatch.setattr(os, 'fstat', fd_stat)


def _read(kind, path, raw):
    if kind == 'freshness':
        return freshness.check_source(str(path), hashlib.sha1(raw).hexdigest())
    if kind == 'snapshot':
        return source_snapshots._read(str(path), str(path.parent), 1024)[0]
    if kind == 'lineage':
        return lineage_store._capture({'project_path': str(path.parent), 'path': path.name,
                                       'kind': 'artifact'}, required=True)[0]
    return skill_catalog._read_regular(path)


@pytest.mark.parametrize('kind', ['freshness', 'snapshot', 'lineage', 'catalog'])
def test_readers_accept_stable_windows_mixed_ctime_observations(tmp_path, monkeypatch, kind):
    path = tmp_path / 'source.py'
    raw = b'value = 42\r\n'
    path.write_bytes(raw)
    _simulate_windows_stat(monkeypatch, path, 'stable')
    result = _read(kind, path, raw)
    if kind == 'freshness':
        assert result['state'] == 'current'
        assert result['current_hash'] == hashlib.sha1(raw).hexdigest()
    else:
        assert result == raw


@pytest.mark.parametrize('kind', ['freshness', 'snapshot', 'lineage', 'catalog'])
@pytest.mark.parametrize('mutation', ['fd_metadata', 'path_metadata', 'path_replaced', 'path_missing'])
def test_readers_still_reject_mutation_replacement_and_disappearance(tmp_path, monkeypatch, kind, mutation):
    path = tmp_path / 'source.py'
    raw = b'value = 42\r\n'
    path.write_bytes(raw)
    _simulate_windows_stat(monkeypatch, path, mutation)
    if kind == 'freshness':
        assert _read(kind, path, raw)['state'] != 'current'
    else:
        with pytest.raises((OSError, ValueError)):
            _read(kind, path, raw)


@pytest.mark.skipif(os.name != 'nt', reason='Exercises actual Windows creation/change timestamp providers')
@pytest.mark.parametrize('kind', ['freshness', 'snapshot', 'lineage', 'catalog'])
def test_windows_rewritten_source_remains_readable_with_exact_bytes(tmp_path, kind):
    path = tmp_path / 'source.py'
    before = b'value = 41\r\n'
    current = b'value = 42\r\n'
    path.write_bytes(before)
    time.sleep(0.05)
    path.write_bytes(current)
    result = _read(kind, path, current)
    if kind == 'freshness':
        assert result['state'] == 'current'
        assert freshness.check_source(str(path), hashlib.sha1(before).hexdigest())['state'] == 'changed'
    else:
        assert result == current
