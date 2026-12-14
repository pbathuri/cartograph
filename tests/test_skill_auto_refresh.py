import json
import subprocess
import sys

from cartograph import skill_catalog as C


def make_skill(root, text='First instructions'):
    path = root / 'sample' / 'SKILL.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\nname: compiler\ndescription: Compiler workflow\n---\n' + text)
    return path


def test_read_only_refresh_does_not_touch_filesystem(monkeypatch):
    monkeypatch.setattr(C, 'catalog_path', lambda: (_ for _ in ()).throw(AssertionError('filesystem accessed')))
    result = C.ensure_catalog_refresh()
    assert result['state'] == 'read_only' and result['local_only']


def test_refresh_keeps_default_and_explicit_roots_and_versions(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    local = make_skill(tmp_path / '.agents/skills')
    custom = make_skill(tmp_path / 'explicit', 'Custom instructions')
    C.sync_catalog([str(custom.parent.parent)])
    old = C.catalog_path().read_bytes()
    result = C.ensure_catalog_refresh(allow_write=True)
    assert result['ok'] and result['state'] == 'refreshed'
    assert C.catalog_status()['sources'] == 2
    baseline = json.loads(old)['sources']
    now = json.loads(C.catalog_path().read_bytes())['sources']
    assert all(now[k]['versions'] == v['versions'] for k, v in baseline.items())
    first = next(v['current_hash'] for v in now.values() if v['path'] == str(local))
    local.write_text(local.read_text() + '\nChanged')
    C.ensure_catalog_refresh(allow_write=True, force=True)
    now = json.loads(C.catalog_path().read_bytes())['sources']
    assert first in next(v['versions'] for v in now.values() if v['path'] == str(local))


def test_refresh_debounces_but_force_rechecks(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    path = make_skill(tmp_path / '.agents/skills')
    first = C.ensure_catalog_refresh(allow_write=True)
    before = C.catalog_path().read_bytes()
    path.write_text(path.read_text() + '\nNew')
    second = C.ensure_catalog_refresh(allow_write=True)
    assert first['state'] == 'refreshed' and second['state'] == 'fresh'
    assert second['debounced'] and C.catalog_path().read_bytes() == before
    assert C.ensure_catalog_refresh(allow_write=True, force=True)['versions_added'] == 1


def test_missing_source_preserves_history_and_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    path = make_skill(tmp_path / '.agents/skills')
    C.ensure_catalog_refresh(allow_write=True)
    path.unlink()
    result = C.ensure_catalog_refresh(allow_write=True, force=True)
    assert result['missing'] == 1 and result['versions'] == 1


def test_partial_failure_is_not_debounced_as_success(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    root = tmp_path / 'custom'
    make_skill(root)
    C.sync_catalog([str(root)])
    root.rename(tmp_path / 'unavailable')
    first = C.ensure_catalog_refresh(allow_write=True)
    second = C.ensure_catalog_refresh(allow_write=True)
    assert first['state'] == second['state'] == 'partial'
    assert not first['ok'] and not second['ok'] and second['debounced']
    assert first['versions'] == 1 and first['unavailable'] == 1


def test_corrupt_catalog_is_preserved_and_failure_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    path = C.catalog_path()
    path.parent.mkdir(parents=True)
    path.write_text('corrupt catalog')
    result = C.ensure_catalog_refresh(allow_write=True)
    assert result['state'] == 'failed' and not result['ok']
    assert path.read_text() == 'corrupt catalog'
    assert C.refresh_status()['state'] == 'failed'


def test_refresh_guard_contention_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    make_skill(tmp_path / '.agents/skills')
    with C._guard(C.catalog_path().with_name('refresh.guard')):
        result = C.ensure_catalog_refresh(allow_write=True)
    assert result['state'] == 'busy' and not result['ok']
    assert not C.catalog_path().exists()


def test_dead_sync_owner_can_be_recovered_without_erasing_history(tmp_path):
    root = tmp_path / 'root'
    make_skill(root)
    C.sync_catalog([str(root)])
    before = C.catalog_path().read_bytes()
    dead = subprocess.Popen([sys.executable, '-c', 'pass'])
    dead.wait()
    C.catalog_path().with_suffix('.lock').write_text(str(dead.pid))
    assert C.sync_catalog([str(root)])['changed'] is False
    assert C.catalog_path().read_bytes() == before


def test_unknown_sync_lock_is_never_reclaimed(tmp_path):
    root = tmp_path / 'root'
    make_skill(root)
    C.catalog_path().parent.mkdir(parents=True)
    C.catalog_path().with_suffix('.lock').write_text('')
    import pytest
    with pytest.raises(ValueError, match='locked'):
        C.sync_catalog([str(root)])


def test_automatic_refresh_refuses_redirected_catalog_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    target = tmp_path / 'elsewhere'
    target.mkdir()
    C.catalog_path().parent.parent.mkdir(parents=True, exist_ok=True)
    C.catalog_path().parent.symlink_to(target, target_is_directory=True)
    result = C.ensure_catalog_refresh(allow_write=True)
    assert result['state'] == 'failed'
    assert not list(target.iterdir())


def test_catalog_change_invalidates_refresh_debounce(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    make_skill(tmp_path / '.agents/skills')
    C.ensure_catalog_refresh(allow_write=True)
    C.sync_catalog([str(tmp_path / 'explicit')])
    result = C.ensure_catalog_refresh(allow_write=True)
    assert not result['debounced'] and result['state'] == 'partial'


def test_bounded_sync_retains_unobserved_history(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    make_skill(root)
    C.sync_catalog([str(root)])
    ticks = iter(range(100))
    monkeypatch.setattr(C.time, 'monotonic', lambda: next(ticks))
    result = C.sync_catalog([str(root)], max_seconds=1)
    assert result['errors'] and result['unavailable'] == 1
    assert result['versions'] == 1 and result['missing'] == 0


def test_nightly_records_partial_refresh_without_false_success(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from cartograph import improve, graphnet, evals
    from cartograph.config import Config
    from cartograph.persona import profile
    calls = []
    def partial(**kwargs):
        calls.append(kwargs)
        return {'ok': False, 'state': 'partial', 'errors': ['scan limit']}
    monkeypatch.setattr(C, 'ensure_catalog_refresh', partial)
    monkeypatch.setattr(improve, 'load_config', lambda: Config())
    monkeypatch.setattr(improve, 'ensure_frontier_root', lambda config: config)
    monkeypatch.setattr(graphnet, 'build_graph', lambda *a, **k: {})
    persona = SimpleNamespace(preferences={}, learned_alpha=0, n_signals=0, top_fields=lambda n: [])
    monkeypatch.setattr(profile, 'load_persona', lambda *a: persona)
    monkeypatch.setattr(profile, 'build_from_corpus', lambda *a: persona)
    monkeypatch.setattr(profile, 'save_persona', lambda *a: None)
    monkeypatch.setattr(evals, 'run_eval', lambda *a, **k: {'ok': False})
    messages = []
    result = improve.run(do_ingest=False, do_scout=False, do_index=False, do_tune=False, progress=messages.append)
    assert calls == [{'allow_write': True, 'force': True}]
    assert not result['steps']['skills']['ok']
    assert result['steps']['skills']['result']['state'] == 'partial'
    assert 'skills: ok' not in messages


def test_invalid_refresh_receipt_cannot_crash_startup(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    make_skill(tmp_path / '.agents/skills')
    C.ensure_catalog_refresh(allow_write=True)
    receipt = C.catalog_path().with_name('refresh.json')
    receipt.write_text(json.dumps({'schema': 1, 'state': 'refreshed', 'ok': True, 'attempted_epoch': 'bad'}))
    assert C.refresh_status()['state'] == 'failed'
    assert C.ensure_catalog_refresh(allow_write=True)['state'] == 'refreshed'


def test_nonfinite_refresh_bounds_are_rejected():
    import pytest
    for invalid in [float('nan'), float('inf'), -1, True]:
        with pytest.raises(ValueError):
            C.ensure_catalog_refresh(allow_write=True, min_interval_seconds=invalid)
    for invalid in [float('nan'), float('inf'), 0, True]:
        with pytest.raises(ValueError):
            C.sync_catalog([], max_seconds=invalid)


def test_scan_limits_apply_across_roots(tmp_path, monkeypatch):
    first, second = tmp_path / 'a', tmp_path / 'b'
    make_skill(first)
    make_skill(second)
    monkeypatch.setattr(C, 'AUTO_MAX_FILES', 1)
    result = C.sync_catalog([str(first), str(second)], max_seconds=10)
    assert result['sources'] == 1
    assert any('Global skill file' in error for error in result['errors'])


def test_byte_budget_keeps_history_without_reading_extra_sources(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    make_skill(root)
    C.sync_catalog([str(root)])
    monkeypatch.setattr(C, 'AUTO_MAX_BYTES', 0)
    result = C.sync_catalog([str(root)], max_seconds=10)
    assert result['versions'] == 1 and result['unavailable'] == 1
    assert any('byte budget' in error for error in result['errors'])


def test_managed_catalog_opt_out_disables_even_forced_refresh_without_io(monkeypatch):
    monkeypatch.setenv('CARTOGRAPH_SKILL_AUTO_REFRESH', '0')
    monkeypatch.setattr(C, 'catalog_path', lambda: (_ for _ in ()).throw(AssertionError('filesystem accessed')))
    result = C.ensure_catalog_refresh(allow_write=True, force=True)
    assert result['state'] == 'disabled' and result['reason'] == 'managed_catalog_opt_out'


def test_default_production_refresh_remains_enabled_after_opt_out(tmp_path, monkeypatch):
    monkeypatch.setattr(C.Path, 'home', lambda: tmp_path)
    path = make_skill(tmp_path / '.agents/skills')
    monkeypatch.delenv('CARTOGRAPH_SKILL_AUTO_REFRESH', raising=False)
    assert C.ensure_catalog_refresh(allow_write=True)['state'] == 'refreshed'
    before = C.catalog_path().read_bytes()
    path.write_text(path.read_text() + '\nUpdated instructions')
    monkeypatch.setenv('CARTOGRAPH_SKILL_AUTO_REFRESH', '0')
    assert C.ensure_catalog_refresh(allow_write=True, force=True)['state'] == 'disabled'
    assert C.catalog_path().read_bytes() == before
    monkeypatch.delenv('CARTOGRAPH_SKILL_AUTO_REFRESH')
    assert C.ensure_catalog_refresh(allow_write=True, force=True)['versions_added'] == 1
