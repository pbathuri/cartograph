"""Bounded, read-only comparison of indexed SHA-1 provenance with a local source.

A matching source hash says nothing about the freshness of a semantic vector.
Foreign paths and unsupported fingerprints remain explicit rather than guessed.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path, PureWindowsPath

MAX_HASH_BYTES = 20 * 1024 * 1024
_BLOCK_BYTES = 1024 * 1024
_SHA1 = re.compile(r"[0-9a-fA-F]{40}\Z")


_WINDOWS_STAT_BINDING = os.name == "nt"


def _identity(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _same_file_binding(path_info: os.stat_result, fd_info: os.stat_result) -> bool:
    """Bind a path observation to an open file without mixing Windows ctime APIs.

    Windows stat(path) can report creation time as ctime while fstat(fd) reports
    change time (CPython issue157671). Retain IDs, size, mtime and shared birthtime
    across APIs; callers must also compare full path/path and fd/fd observations
    before/after reading so metadata changes are still rejected.
    """
    if not _WINDOWS_STAT_BINDING:
        return _identity(path_info) == _identity(fd_info)
    if _identity(path_info)[:4] != _identity(fd_info)[:4]:
        return False
    birth_path = getattr(path_info, "st_birthtime_ns", None)
    birth_fd = getattr(fd_info, "st_birthtime_ns", None)
    if birth_path is not None and birth_fd is not None:
        return birth_path == birth_fd
    # Older Windows runtimes expose creation time consistently as ctime but do
    # not expose birthtime. Without a shared birthtime, retain the exact check.
    return path_info.st_ctime_ns == fd_info.st_ctime_ns


def check_source(file_path: str, stored_hash: str | None,
                 project_path: str | None = None, *, max_bytes: int = MAX_HASH_BYTES) -> dict:
    """Check a regular local file without changing the source or the graph.

    Only Cartograph's full-file SHA-1 format is recognized. Relative paths need
    an absolute project root and cannot escape that root. Files exceeding the
    bound, changing during observation, or lacking comparable hashes are not
    asserted current. ``current`` means source bytes match indexed provenance,
    never that embeddings or an agent's conclusions are current.
    """
    result = {"state": "unverified", "path": str(file_path), "stored_hash": stored_hash,
              "hash_algorithm": None, "current_hash": None,
              "provenance": "indexed_source_hash", "semantic_freshness": "unverified"}

    def finish(state: str, reason: str) -> dict:
        result.update(state=state, reason=reason)
        return result

    if not isinstance(file_path, str) or not file_path.strip() or "\x00" in file_path:
        return finish("unverified", "invalid_path")
    windows = PureWindowsPath(file_path)
    if os.name != "nt" and (windows.drive or file_path.startswith("\\\\")):
        return finish("unavailable", "foreign_windows_path")
    try:
        source = Path(file_path)
        if not source.is_absolute():
            if not project_path or not Path(project_path).is_absolute():
                return finish("unverified", "relative_path_requires_project_root")
            root = Path(project_path).resolve()
            source = (root / source).resolve()
            if not source.is_relative_to(root):
                return finish("unverified", "relative_path_outside_project")
        else:
            source = source.resolve()
        result["resolved_path"] = str(source)
        before = source.stat(follow_symlinks=False)
    except (OSError, ValueError, RuntimeError):
        return finish("unavailable", "source_unavailable")
    if not stat.S_ISREG(before.st_mode):
        return finish("unavailable", "not_regular_file")
    if not isinstance(stored_hash, str) or not _SHA1.fullmatch(stored_hash):
        return finish("unverified", "unsupported_hash")
    result["hash_algorithm"] = "sha1"
    if max_bytes < 0 or before.st_size > max_bytes:
        return finish("unverified", "size_limit")

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(source, flags)
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not _same_file_binding(before, opened):
                return finish("unverified", "source_changed_during_check")
            digest, read_bytes = hashlib.sha1(), 0
            while block := stream.read(min(_BLOCK_BYTES, max_bytes - read_bytes + 1)):
                read_bytes += len(block)
                if read_bytes > max_bytes:
                    return finish("unverified", "size_limit")
                digest.update(block)
            after = os.fstat(stream.fileno())
        if _identity(after) != _identity(opened) or _identity(source.stat()) != _identity(before):
            return finish("unverified", "source_changed_during_check")
    except (OSError, ValueError):
        return finish("unavailable", "source_unavailable")
    result.update(current_hash=digest.hexdigest(), checked_bytes=read_bytes)
    return finish("current" if digest.hexdigest() == stored_hash.lower() else "changed",
                  "source_hash_matches" if digest.hexdigest() == stored_hash.lower() else "source_hash_differs")
