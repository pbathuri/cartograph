"""Capabilities required by descriptor-pinned filesystem operations."""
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
