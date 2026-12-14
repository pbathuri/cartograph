"""Owned external checkpoints and verified, same-filesystem index publication."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

MARKER = ".cartograph-staging.json"
RESERVE_BYTES = 2 * 1024**3



def directory_identity(path: Path) -> tuple[int, int]:
    try:
        st = path.stat()
        if not path.is_dir() or path.is_symlink():
            raise OSError("not an ordinary directory")
        return st.st_dev, st.st_ino
    except OSError as exc:
        raise RuntimeError(f"external checkpoint unavailable: {path}") from exc


class MountGuard:
    """Per-run mount/inode checks; never recreate a vanished external ancestor."""

    def __init__(self, checkpoint: Path):
        self.checkpoint = checkpoint
        self.paths = {p: directory_identity(p) for p in (checkpoint.parent.parent, checkpoint.parent)}
        self.bind_checkpoint()

    def validate(self, checkpoint: bool = True) -> None:
        for path, expected in self.paths.items():
            if directory_identity(path) != expected:
                raise RuntimeError(f"external staging directory changed: {path}")
        if checkpoint and directory_identity(self.checkpoint) != self.checkpoint_identity:
            raise RuntimeError(f"external checkpoint changed: {self.checkpoint}")

    def bind_checkpoint(self) -> None:
        self.validate(checkpoint=False)
        self.checkpoint_identity = directory_identity(self.checkpoint)


def identity(graph: Path, out: Path) -> dict:
    return {"graph": str(graph.resolve()), "index": str(out.resolve())}


def pointer_path(out: Path) -> Path:
    return out.with_name(out.name + ".work.json")


def read_pointer(out: Path) -> Path | None:
    p = pointer_path(out)
    if not p.exists():
        return None
    data = json.loads(p.read_text())
    if data.get("index") != str(out.resolve()):
        raise RuntimeError("index staging pointer belongs to another index")
    return Path(data["checkpoint"])


def select(root: Path | None, graph: Path, out: Path) -> Path | None:
    previous = read_pointer(out)
    if previous is not None:
        if not previous.is_dir():
            raise RuntimeError(f"external checkpoint unavailable (mount its drive): {previous}")
        if root is None:
            root = previous.parent.parent
    if root is None:
        return None
    root = root.expanduser().resolve()
    # Requiring an existing root prevents creating a shadow directory on an absent drive.
    if not root.is_dir():
        raise RuntimeError(f"staging work directory unavailable: {root}")
    root_identity = directory_identity(root)
    owner = identity(graph, out)
    key = hashlib.sha256(json.dumps(owner, sort_keys=True).encode()).hexdigest()[:24]
    owned = root / ("cartograph-" + key)
    checkpoint = previous or owned / ("checkpoint-" + uuid.uuid4().hex)
    if previous is not None and previous.parent != owned:
        raise RuntimeError(f"another checkpoint is registered: {previous}")
    if owned.exists():
        marker = owned / MARKER
        if owned.is_symlink() or not marker.is_file() or json.loads(marker.read_text()) != owner:
            raise RuntimeError(f"refusing unowned staging directory: {owned}")
    else:
        if directory_identity(root) != root_identity:
            raise RuntimeError("external staging root changed")
        owned.mkdir()
        (owned / MARKER).write_text(json.dumps(owner))
    if checkpoint.is_symlink():
        raise RuntimeError("checkpoint cannot be a symbolic link")
    if (owned / "carried").is_symlink():
        raise RuntimeError("carried checkpoint cannot be a symbolic link")
    if directory_identity(root) != root_identity:
        raise RuntimeError("external staging root changed")
    checkpoint.mkdir(exist_ok=True)
    p = pointer_path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_suffix(".tmp")
    temp.write_text(json.dumps(dict(owner, checkpoint=str(checkpoint), root=str(root),
                                    root_identity=root_identity)))
    os.replace(temp, p)
    return checkpoint


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(8 * 1024**2), b""):
            h.update(block)
    return h.hexdigest()


def copy_verified(source: Path, target: Path) -> None:
    if any(p.is_symlink() for p in source.rglob("*")):
        raise RuntimeError("index payload must not contain symbolic links")
    def metadata(name):
        return name.startswith("._") or name == ".DS_Store"

    def payload_files(root):
        return sorted(p.relative_to(root) for p in root.rglob("*")
                      if p.is_file() and not any(metadata(part) for part in p.relative_to(root).parts))

    # AppleDouble files hold macOS attributes on exFAT, not vector/ANN payload.
    # Keep them on the source but do not confuse their automatic creation with
    # missing or extra index data. Every actual payload is still hashed below.
    # mkdir without parents is essential: an unmounted drive must not be recreated locally.
    target.mkdir(exist_ok=True)
    for directory, dirs, files in os.walk(source):
        dirs[:] = [name for name in dirs if not metadata(name)]
        dest = target / Path(directory).relative_to(source)
        for name in dirs:
            (dest / name).mkdir(exist_ok=True)
        for name in files:
            if not metadata(name):
                shutil.copy2(Path(directory) / name, dest / name)
    originals = payload_files(source)
    copied = payload_files(target)
    if originals != copied:
        raise RuntimeError("publication copy file list mismatch")
    for name in originals:
        if digest(source / name) != digest(target / name):
            raise RuntimeError(f"publication copy checksum mismatch: {name}")


def publish(checkpoint: Path, out: Path, swap, reserve_bytes: int = RESERVE_BYTES,
            guard: MountGuard | None = None, before_swap=None) -> None:
    guard = guard or MountGuard(checkpoint)
    guard.validate()
    if reserve_bytes < RESERVE_BYTES:
        raise ValueError("publication reserve must be at least 2 GiB")
    size = sum(p.stat().st_size for p in checkpoint.rglob("*") if p.is_file())
    if shutil.disk_usage(out.parent).free < size + reserve_bytes:
        raise RuntimeError("insufficient local space for verified publication plus reserve")
    local = Path(tempfile.mkdtemp(prefix=out.name + ".publish-", dir=out.parent))
    try:
        guard.validate()
        copy_verified(checkpoint, local)
        guard.validate()
        # Copy the previous publication to an owned external backup before touching it.
        if out.exists() and any(out.iterdir()):
            backup = checkpoint.parent / ("backup-" + uuid.uuid4().hex)
            guard.validate()
            copy_verified(out, backup)
            guard.validate()
        if before_swap:
            before_swap()
        guard.validate()
        swap(local, out)
    finally:
        if local.exists():
            shutil.rmtree(local)
    pointer_path(out).unlink(missing_ok=True)
