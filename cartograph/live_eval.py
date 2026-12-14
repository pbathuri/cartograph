"""Isolated, traced bridge to the real Cartograph stdio MCP server.

This is an evaluation boundary, not an OS sandbox. Only register freshly created,
owned fixtures; neither this module nor its manifest authenticates fixture truth.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
try:
    import fcntl
except ImportError:  # Core Cartograph remains importable on Windows.
    fcntl = None
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import stat
import sys
import time

from .platform_support import supports_secure_file_ops


def platform_supported() -> bool:
    return supports_secure_file_ops() and fcntl is not None and hasattr(os, "getuid")


def require_platform() -> None:
    if not platform_supported():
        raise ValueError("Live evaluation requires POSIX directory handles, no-follow access and flock "
                         "(supported on Linux/macOS); no unsafe pathname fallback is used")


MARKER = "live-eval.json"
WRITERS = {"skill_begin", "skill_record", "handoff_create"}
READERS = {"connection_status", "task_context", "coverage_report", "graph_stats", "graph_schema",
           "project_connections", "entity_evidence", "expand_evidence", "expand_source_snapshot",
           "lineage_query", "lineage_evidence", "skill_search", "skill_read", "skill_run", "skill_runs",
           "skill_catalog_status", "handoff_read", "handoff_resume", "alias_resolve", "alias_list",
           "retrieve_context"}
LIMIT = 2 * 1024 * 1024


def _fingerprint():
    h = hashlib.sha256()
    for p in sorted(Path(__file__).parent.rglob("*.py")):
        h.update(str(p.relative_to(Path(__file__).parent)).encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def _safe(base, path):
    base, path = Path(base).absolute(), Path(path).absolute()
    if ".." in path.parts or path == base or not path.is_relative_to(base):
        raise ValueError("path must be a strict descendant")
    for p in [path, *path.parents]:
        if p.is_symlink():
            raise ValueError("symlinks are forbidden")
    return path


def _identity(path):
    s = path.stat()
    return [s.st_dev, s.st_ino]


def register_run(root: Path, *, home: Path, workspace: Path, case_id: str,
                 project: str, allowed_writes=(), allowed_files=("report.md", "answer.json"), checks=None):
    require_platform()
    root = Path(root).absolute()
    if not root.is_dir() or root.is_symlink() or root.stat().st_uid != os.getuid():
        raise ValueError("run root must be an existing owned directory")
    if not root.name.startswith("cartograph-live-eval-") or set(p.name for p in root.iterdir()) != {"home", "workspace"}:
        raise ValueError("register only a fresh dedicated evaluation fixture")
    live = Path.home() / ".cartograph"
    if root == live or root.is_relative_to(live):
        raise ValueError("production home cannot be a fixture")
    home, workspace = _safe(root, home), _safe(root, workspace)
    if home != root / "home" or workspace != root / "workspace":
        raise ValueError("home and workspace must use canonical fixture paths")
    if not home.is_dir() or not workspace.is_dir() or home == workspace or home.is_relative_to(workspace) or workspace.is_relative_to(home):
        raise ValueError("home and workspace must be separate existing directories")
    if not set(allowed_writes) <= WRITERS:
        raise ValueError("writer is not permitted")
    graph = _safe(home, home / "graph.sqlite")
    if not graph.is_file() or graph.stat().st_nlink != 1 or graph.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("fixture graph.sqlite must exist")
    for tree in (home, workspace):
        if any(p.is_symlink() for p in tree.rglob("*")):
            raise ValueError("fixture symlinks are forbidden")
    for name in allowed_files:
        if Path(name).is_absolute():
            raise ValueError("artifact paths must be relative")
        _safe(workspace, workspace / name)
    pinned_checks = {}
    for name, check in (checks or {}).items():
        files = [check["script"], *check.get("inputs", [])]
        hashes = {}
        for relative in files:
            path = _file({"workspace": str(workspace)}, relative)
            if relative in allowed_files or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("check inputs must be immutable regular fixture files")
            hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        pinned_checks[name] = {"script": check["script"], "hashes": hashes}
    manifest = dict(version=1, checks=pinned_checks, root=str(root), home=str(home), workspace=str(workspace),
                    case_id=case_id, project=project, allowed_writes=list(allowed_writes),
                    allowed_files=list(allowed_files), identity=_identity(root),
                    home_identity=_identity(home), workspace_identity=_identity(workspace),
                    graph_identity=_identity(graph), software_fingerprint=_fingerprint())
    with (root / MARKER).open("x") as f:
        json.dump(manifest, f, indent=2)
    return manifest


def _manifest(root, *, require_current_software=True):
    root = Path(root).absolute()
    marker = _safe(root, root / MARKER)
    m = json.loads(marker.read_text())
    if str(root) != m["root"] or _identity(root) != m["identity"]:
        raise ValueError("run root identity changed")
    for key in ("home", "workspace"):
        path = _safe(root, m[key])
        if _identity(path) != m[key + "_identity"]:
            raise ValueError(key + " identity changed")
        if any(p.is_symlink() for p in path.rglob("*")):
            raise ValueError("fixture symlinks are forbidden")
    graph = _safe(Path(m["home"]), Path(m["home"]) / "graph.sqlite")
    if _identity(graph) != m["graph_identity"] or graph.stat().st_nlink != 1:
        raise ValueError("fixture graph identity changed")
    if require_current_software and _fingerprint() != m["software_fingerprint"]:
        raise ValueError("software changed since registration; create a fresh run")
    return m


@contextmanager
def _directory_fd(m, workspace=False):
    fds = []
    try:
        root_fd = os.open(m["root"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fds.append(root_fd)
        info = os.fstat(root_fd)
        if [info.st_dev, info.st_ino] != m["identity"]:
            raise ValueError("run root identity changed")
        current = root_fd
        if workspace:
            current = os.open("workspace", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                              dir_fd=root_fd)
            fds.append(current)
            info = os.fstat(current)
            if [info.st_dev, info.st_ino] != m["workspace_identity"]:
                raise ValueError("workspace identity changed")
        yield current
    finally:
        for fd in reversed(fds):
            os.close(fd)


@contextmanager
def _artifact_fd(m, relative, flags):
    _file(m, relative)
    parts = Path(relative).parts
    parents = []
    with _directory_fd(m, workspace=True) as directory:
        try:
            for component in parts[:-1]:
                directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                    dir_fd=directory)
                parents.append(directory)
            fd = os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600,
                         dir_fd=directory)
            try:
                _regular_fd(fd)
                yield fd
            finally:
                os.close(fd)
        finally:
            for parent in reversed(parents):
                os.close(parent)


def _regular_fd(fd):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("file must be regular and must not have hardlinks")
    return info


def _trace(root, m, event):
    with _directory_fd(m) as directory:
        fd = os.open("trace.jsonl", os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW |
                     os.O_NONBLOCK, 0o600, dir_fd=directory)
        with os.fdopen(fd, "a+") as f:
            _regular_fd(f.fileno())
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            seq = sum(1 for _ in f) + 1
            event.update(seq=seq, case_id=m["case_id"], timestamp=time.time())
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())


def _tracked(root, tool, args, action):
    require_platform()
    m = _manifest(root)
    start = time.monotonic()
    encoded = json.dumps(args, ensure_ascii=False)
    event = dict(tool=tool, args=args if len(encoded.encode()) <= 65536 else
                 {"omitted_bytes": len(encoded.encode()), "sha256": hashlib.sha256(encoded.encode()).hexdigest()})
    try:
        result = action(m)
        event.update(result=result, success=not (isinstance(result, dict) and
                     ("error" in result or result.get("exit_code", 0) != 0 or result.get("result", {}).get("isError", False))))
        if tool == "files/read" and isinstance(result, str):
            event["sha256"] = hashlib.sha256(result.encode()).hexdigest()
        return result
    except Exception as exc:
        event.update(error={"type": type(exc).__name__, "message": str(exc)}, success=False)
        raise
    finally:
        event.update(elapsed_ms=round((time.monotonic() - start) * 1000, 2),
                     response_chars=len(json.dumps(event.get("result", event.get("error")))))
        _trace(root, m, event)


def _rpc(m, method, params, deadline):
    env = {**os.environ, "CARTOGRAPH_HOME": m["home"], "CARTOGRAPH_MCP_WARM": "0",
           "HOME": m["home"], "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "CARTOGRAPH_MCP_READ_ONLY": "0" if m["allowed_writes"] else "1",
           "CARTOGRAPH_SKILL_AUTO_REFRESH": "0",  # Seeded catalog is part of the frozen fixture.
           "PYTHONPATH": str(Path(__file__).parent.parent), "PYTHONDONTWRITEBYTECODE": "1"}
    requests = [dict(jsonrpc="2.0", id=1, method="initialize", params={"protocolVersion": "2025-06-18"}),
                dict(jsonrpc="2.0", method="notifications/initialized"),
                dict(jsonrpc="2.0", id=2, method=method, params=params)]
    p = subprocess.Popen([sys.executable, "-m", "cartograph.mcp_server"], cwd=m["workspace"],
                         env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        p.stdin.write(("\n".join(map(json.dumps, requests)) + "\n").encode())
        p.stdin.close()
        chunks = {p.stdout: bytearray(), p.stderr: bytearray()}
        with selectors.DefaultSelector() as sel:
            for stream in chunks:
                sel.register(stream, selectors.EVENT_READ)
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("MCP invocation exceeded 30 seconds")
                for key, _ in sel.select(remaining):
                    data = os.read(key.fileobj.fileno(), 65536)
                    if not data:
                        sel.unregister(key.fileobj)
                    chunks[key.fileobj].extend(data)
                    if sum(map(len, chunks.values())) > LIMIT:
                        raise ValueError("MCP output exceeds 2 MiB")
        p.wait(timeout=max(.001, deadline - time.monotonic()))
        if p.returncode:
            raise RuntimeError("MCP exited unsuccessfully: " + chunks[p.stderr].decode(errors="replace")[-2000:])
        responses = [json.loads(line) for line in chunks[p.stdout].splitlines() if line.strip()]
        result = next((r for r in responses if r.get("id") == 2), None)
        if result is None:
            raise RuntimeError("MCP returned no matching response")
        return result
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
        for stream in (p.stdout, p.stderr):
            stream.close()


def _catalog(m, deadline):
    response = _rpc(m, "tools/list", {}, deadline)
    if "error" in response:
        raise RuntimeError(json.dumps(response["error"]))
    return [t for t in response["result"]["tools"] if
            (t["name"] in READERS and t.get("annotations", {}).get("readOnlyHint") is True)
            or t["name"] in m["allowed_writes"]]


def catalog(root):
    return _tracked(root, "tools/list", {}, lambda m: _catalog(m, time.monotonic() + 30))


def invoke(root, tool, args):
    def call(m):
        deadline = time.monotonic() + 30
        if not isinstance(tool, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", tool):
            raise ValueError("invalid tool name")
        if not isinstance(args, dict) or len(json.dumps(args).encode()) > 65536:
            raise ValueError("arguments must be an object of at most 64 KiB")
        tools = {t["name"]: t for t in _catalog(m, deadline)}
        if tool not in tools:
            raise ValueError("tool is not allowed")
        schema = tools[tool]["inputSchema"]
        if set(args) - set(schema.get("properties", {})):
            raise ValueError("unknown tool argument")
        args_copy = dict(args)
        if tool == "skill_begin" and args.get("workspace") != m["workspace"]:
            raise ValueError("skill workspace must match the registered workspace")
        if tool == "handoff_create" and args.get("project") != m["project"]:
            raise ValueError("handoff project must match the registered project")
        return _rpc(m, "tools/call", {"name": tool, "arguments": args_copy}, deadline)
    return _tracked(root, tool, args, call)


def _file(m, relative):
    if not isinstance(relative, str) or Path(relative).is_absolute():
        raise ValueError("file path must be relative")
    return _safe(m["workspace"], Path(m["workspace"]) / relative)


def read_file(root, relative):
    def read(m):
        with _artifact_fd(m, relative, os.O_RDONLY) as fd:
            if os.fstat(fd).st_size > 1024 * 1024:
                raise ValueError("file exceeds 1 MiB")
            with os.fdopen(os.dup(fd), "rb") as f:
                data = f.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("file exceeds 1 MiB")
            return data.decode()
    return _tracked(root, "files/read", {"path": relative}, read)


def write_file(root, relative, text):
    def write(m):
        _file(m, relative)
        if relative not in m["allowed_files"]:
            raise ValueError("file is not an allowed output artifact")
        data = text.encode()
        if len(data) > 1024 * 1024:
            raise ValueError("file exceeds 1 MiB")
        with _artifact_fd(m, relative, os.O_WRONLY | os.O_CREAT) as fd:
            os.ftruncate(fd, 0)
            with os.fdopen(os.dup(fd), "wb") as f:
                f.write(data)
        return {"path": relative, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return _tracked(root, "files/write", {"path": relative, "text": text}, write)


def run_check(root, name):
    def check(m):
        spec = m.get("checks", {}).get(name)
        if spec is None:
            raise ValueError("unknown registered check")
        for relative, expected in spec["hashes"].items():
            path = _file(m, relative)
            if path.stat().st_nlink != 1 or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError("registered check input changed")
        env = {"PATH": os.environ.get("PATH", ""), "CARTOGRAPH_HOME": m["home"],
               "HOME": m["home"], "TMPDIR": m["workspace"], "PYTHONDONTWRITEBYTECODE": "1"}
        p = subprocess.Popen([sys.executable, "-I", "-B", str(_file(m, spec["script"]))],
                             cwd=m["workspace"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 30
            chunks = {p.stdout: bytearray(), p.stderr: bytearray()}
            with selectors.DefaultSelector() as sel:
                for stream in chunks:
                    sel.register(stream, selectors.EVENT_READ)
                while sel.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("check exceeded 30 seconds")
                    for key, _ in sel.select(remaining):
                        data = os.read(key.fileobj.fileno(), 65536)
                        if not data:
                            sel.unregister(key.fileobj)
                        chunks[key.fileobj].extend(data)
                        if sum(map(len, chunks.values())) > LIMIT:
                            raise ValueError("check output exceeds 2 MiB")
            p.wait(timeout=max(.001, deadline - time.monotonic()))
            return {"exit_code": p.returncode, "stdout": chunks[p.stdout].decode(errors="replace"),
                    "stderr": chunks[p.stderr].decode(errors="replace")}
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdout.close()
            p.stderr.close()
    return _tracked(root, "checks/run", {"name": name}, check)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("catalog", "call", "read", "write", "check"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--tool")
    parser.add_argument("--name")
    parser.add_argument("--args", default="{}")
    parser.add_argument("--args-file", type=Path)
    parser.add_argument("--path")
    parser.add_argument("--text")
    opts = parser.parse_args()
    try:
        require_platform()
    except ValueError as exc:
        parser.error(str(exc))
    if opts.operation == "catalog":
        result = catalog(opts.root)
    elif opts.operation == "call":
        raw = opts.args
        if opts.args_file:
            m = _manifest(opts.root)
            path = _safe(m["workspace"], opts.args_file)
            raw = read_file(opts.root, str(path.relative_to(m["workspace"])))
        result = invoke(opts.root, opts.tool, json.loads(raw))
    elif opts.operation == "check":
        result = run_check(opts.root, opts.name)
    elif opts.operation == "read":
        result = read_file(opts.root, opts.path)
    else:
        result = write_file(opts.root, opts.path, opts.text)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
