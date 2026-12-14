"""Portable process observation and descriptor-pinned filesystem capabilities."""
from __future__ import annotations

import os


def supports_secure_file_ops() -> bool:
    """Whether Python exposes the primitives used to reject redirected paths."""
    return (os.name == "posix"
            and all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
            and os.open in getattr(os, "supports_dir_fd", ())
            and os.stat in getattr(os, "supports_dir_fd", ())
            and os.stat in getattr(os, "supports_follow_symlinks", ()))


def require_secure_file_ops(operation: str) -> None:
    if not supports_secure_file_ops():
        raise ValueError(f"{operation} requires POSIX directory handles and no-follow file access "
                         "(supported on Linux/macOS); no unsafe pathname fallback is used")


def _windows_process_may_be_alive(pid: int) -> bool:
    """Query process status without signals or terminate rights (Windows only)."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        # With a positive DWORD PID and constant access flags, error 87 means
        # no such process. Access denied and all other errors remain unknown.
        return ctypes.get_last_error() != 87
    try:
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE; also conservatively retains code259 exits.
    finally:
        kernel.CloseHandle(handle)


def process_may_be_alive(pid) -> bool:
    """False only for invalid IDs or confirmed absence; unknown status stays live.

    Windows os.kill(pid, 0) invokes TerminateProcess, so never use it there.
    This observation does not solve PID reuse or authenticate a lock's owner.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        if pid > 0xffffffff:  # Do not truncate a malformed value into a real PID.
            return True
        try:
            return _windows_process_may_be_alive(pid)
        except Exception:
            # Unavailable APIs or query failures must never authorize lock takeover.
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError, AttributeError):
        return True
    return True
