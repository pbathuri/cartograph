"""Process observation must not terminate owners or reclaim uncertain locks."""
import ctypes
from ctypes import wintypes
import os
from types import SimpleNamespace

import pytest

from cartograph import platform_support as P
from cartograph import embed, skill_catalog


class Function:
    def __init__(self, call):
        self.call = call
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.call(*args)


def windows(monkeypatch, *, handle=0x123456789ABC, error=0, code=259, query_ok=True, query_error=None):
    def query(opened, output):
        if query_error:
            raise query_error
        ctypes.cast(output, ctypes.POINTER(wintypes.DWORD)).contents.value = code
        return query_ok
    kernel = SimpleNamespace(OpenProcess=Function(lambda *args: handle),
                             GetExitCodeProcess=Function(query), CloseHandle=Function(lambda value: True))
    loads = []
    def load(name, **kwargs):
        loads.append((name, kwargs))
        return kernel
    monkeypatch.setattr(ctypes, 'WinDLL', load, raising=False)
    monkeypatch.setattr(ctypes, 'get_last_error', lambda: error, raising=False)
    monkeypatch.setattr(P, 'os', SimpleNamespace(name='nt', kill=lambda *a: pytest.fail('Windows must never signal a PID')))
    return kernel, loads


@pytest.mark.parametrize('code,expected', [(259, True), (0, False), (1, False)])
def test_windows_query_uses_pointer_sized_handle_and_closes(monkeypatch, code, expected):
    kernel, loads = windows(monkeypatch, code=code)
    assert P.process_may_be_alive(123) is expected
    assert loads == [('kernel32', {'use_last_error': True})]
    assert kernel.OpenProcess.calls == [(0x1000, False, 123)]
    assert kernel.OpenProcess.argtypes == [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    assert kernel.OpenProcess.restype is wintypes.HANDLE
    assert kernel.GetExitCodeProcess.argtypes == [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    assert kernel.GetExitCodeProcess.restype is wintypes.BOOL
    assert kernel.GetExitCodeProcess.calls[0][0] == 0x123456789ABC
    assert kernel.CloseHandle.argtypes == [wintypes.HANDLE]
    assert kernel.CloseHandle.restype is wintypes.BOOL
    assert kernel.CloseHandle.calls == [(0x123456789ABC,)]


@pytest.mark.parametrize('error,expected', [(87, False), (5, True), (0, True), (999, True)])
def test_windows_open_errors_only_confirmed_absence_is_dead(monkeypatch, error, expected):
    kernel, _ = windows(monkeypatch, handle=0, error=error)
    assert P.process_may_be_alive(123) is expected
    assert not kernel.GetExitCodeProcess.calls
    assert not kernel.CloseHandle.calls


@pytest.mark.parametrize('failure', ['return_false', 'exception'])
def test_windows_query_failure_remains_alive_and_closes(monkeypatch, failure):
    kernel, _ = windows(monkeypatch, query_ok=False, query_error=OSError('query unavailable') if failure == 'exception' else None)
    assert P.process_may_be_alive(123) is True
    assert kernel.CloseHandle.calls == [(0x123456789ABC,)]


def test_windows_unavailable_api_or_oversized_pid_never_signals(monkeypatch):
    kernel, _ = windows(monkeypatch)
    assert P.process_may_be_alive(2**40) is True
    assert not kernel.OpenProcess.calls
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *a, **kw: (_ for _ in ()).throw(OSError('unavailable')), raising=False)
    assert P.process_may_be_alive(123) is True


@pytest.mark.parametrize('error,expected', [(None, True), (ProcessLookupError(), False), (PermissionError(), True), (OSError('unknown'), True), (OverflowError(), True)])
def test_posix_probe_is_conservative(monkeypatch, error, expected):
    calls = []
    def probe(pid, signal):
        calls.append((pid, signal))
        if error:
            raise error
    monkeypatch.setattr(P, 'os', SimpleNamespace(name='posix', kill=probe))
    assert P.process_may_be_alive('123') is expected
    assert calls == [(123, 0)]


@pytest.mark.parametrize('pid', [None, '', 'invalid', 0, -1, float('inf')])
def test_invalid_pid_does_not_touch_process_api(monkeypatch, pid):
    monkeypatch.setattr(P, 'os', SimpleNamespace(name='nt', kill=lambda *a: pytest.fail('unexpected signal')))
    monkeypatch.setattr(P, '_windows_process_may_be_alive', lambda *a: pytest.fail('unexpected process query'))
    assert P.process_may_be_alive(pid) is False


def test_both_lock_probes_delegate_to_shared_safe_probe(monkeypatch):
    calls = []
    def probe(pid):
        calls.append(pid)
        return True
    monkeypatch.setattr(embed, 'process_may_be_alive', probe)
    monkeypatch.setattr(skill_catalog, 'process_may_be_alive', probe)
    assert embed.pid_alive(111) and skill_catalog._pid_alive(222)
    assert calls == [111, 222]


@pytest.mark.skipif(os.name != 'nt', reason='Actual Windows API smoke test')
def test_windows_current_process_survives_readonly_probe(monkeypatch):
    monkeypatch.setattr(os, 'kill', lambda *a: pytest.fail('Windows status check attempted a signal'))
    pid = os.getpid()
    assert P.process_may_be_alive(pid)
    assert embed.pid_alive(pid)
    assert skill_catalog._pid_alive(pid)
    assert os.getpid() == pid
