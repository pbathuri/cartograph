"""Source freshness never treats missing or uncheckable evidence as current."""
import hashlib
import os
import sqlite3

import pytest

from cartograph import source_freshness as S
from cartograph.config import db_path
from cartograph.storage import Store


def sha1(data):
    return hashlib.sha1(data).hexdigest()


def test_current_and_changed_sources(tmp_path):
    path = tmp_path / "source.md"
    path.write_bytes(b"observed source")
    current = S.check_source(str(path), sha1(b"observed source"))
    assert current["state"] == "current"
    assert current["current_hash"] == current["stored_hash"]
    assert current["hash_algorithm"] == "sha1"
    assert current["semantic_freshness"] == "unverified"
    path.write_bytes(b"later revision")
    changed = S.check_source(str(path), current["stored_hash"])
    assert changed["state"] == "changed"
    assert changed["current_hash"] == sha1(b"later revision")


def test_uppercase_sha1_is_recognized(tmp_path):
    path = tmp_path / "source.txt"
    path.write_bytes(b"source")
    assert S.check_source(str(path), sha1(b"source").upper())["state"] == "current"


def test_missing_source_is_unavailable(tmp_path):
    assert S.check_source(str(tmp_path / "missing.pdf"), sha1(b"x"))["state"] == "unavailable"


@pytest.mark.skipif(os.name == "nt", reason="Windows paths are native on Windows")
@pytest.mark.parametrize("path", ["C:/Storage/paper.pdf", r"C:\Storage\paper.pdf", r"\\server\share\paper.pdf"])
def test_foreign_windows_paths_are_unavailable(path):
    result = S.check_source(path, sha1(b"x"))
    assert result["state"] == "unavailable" and result["reason"] == "foreign_windows_path"


def test_relative_paths_require_project_and_resolve_only_there(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "source.txt").write_bytes(b"correct project")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "source.txt").write_bytes(b"wrong cwd")
    expected = sha1(b"correct project")
    assert S.check_source("source.txt", expected)["state"] == "unverified"
    assert S.check_source("source.txt", expected, str(root))["state"] == "current"
    assert S.check_source("../source.txt", sha1(b"wrong cwd"), str(root))["state"] == "unverified"


def test_symlink_escape_from_relative_project_is_unverified(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"outside")
    (root / "linked.txt").symlink_to(outside)
    assert S.check_source("linked.txt", sha1(b"outside"), str(root))["state"] == "unverified"


@pytest.mark.parametrize("fingerprint", [None, "", "unknown", "a" * 32, "g" * 40, "a" * 64])
def test_unsupported_hashes_are_unverified_without_reading(tmp_path, monkeypatch, fingerprint):
    path = tmp_path / "source.txt"
    path.write_bytes(b"source")
    monkeypatch.setattr(S.os, "open", lambda *a, **k: pytest.fail("unsupported hashes must not open source"))
    assert S.check_source(str(path), fingerprint)["state"] == "unverified"


def test_large_source_is_not_hashed(tmp_path, monkeypatch):
    path = tmp_path / "source.txt"
    path.write_bytes(b"source")
    monkeypatch.setattr(S.os, "open", lambda *a, **k: pytest.fail("oversized source must not be opened"))
    result = S.check_source(str(path), sha1(b"source"), max_bytes=3)
    assert result["state"] == "unverified" and result["reason"] == "size_limit"


def test_zero_byte_bound_allows_empty_file(tmp_path):
    path = tmp_path / "empty.txt"
    path.write_bytes(b"")
    assert S.check_source(str(path), sha1(b""), max_bytes=0)["state"] == "current"


def test_directory_is_not_hashed(tmp_path):
    assert S.check_source(str(tmp_path), sha1(b"x"))["state"] == "unavailable"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO unsupported")
def test_fifo_is_rejected_before_open(tmp_path, monkeypatch):
    path = tmp_path / "source.pipe"
    os.mkfifo(path)
    monkeypatch.setattr(S.os, "open", lambda *a, **k: pytest.fail("FIFO must not be opened"))
    assert S.check_source(str(path), sha1(b"x"))["state"] == "unavailable"


def test_file_replaced_between_stat_and_open_is_unverified(tmp_path, monkeypatch):
    path = tmp_path / "source.txt"
    path.write_bytes(b"original")
    open_file = os.open

    def replace_then_open(file_path, flags):
        path.unlink()
        path.write_bytes(b"replaced source")
        return open_file(file_path, flags)

    monkeypatch.setattr(S.os, "open", replace_then_open)
    result = S.check_source(str(path), sha1(b"original"))
    assert result["state"] == "unverified" and result["reason"] == "source_changed_during_check"


def test_source_changed_during_read_is_unverified(tmp_path, monkeypatch):
    path = tmp_path / "source.txt"
    path.write_bytes(b"original")
    fstat = os.fstat
    calls = 0

    def mutate_before_final_stat(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            path.write_bytes(b"later contents")
        return fstat(fd)

    monkeypatch.setattr(S.os, "fstat", mutate_before_final_stat)
    result = S.check_source(str(path), sha1(b"original"))
    assert result["state"] == "unverified" and result["reason"] == "source_changed_during_check"


def test_source_check_does_not_modify_graph_or_file(tmp_path):
    path = tmp_path / "source.txt"
    path.write_bytes(b"stored evidence")
    before_stat = path.stat()
    store = Store(db_path())
    pid = store.upsert_project("project", str(tmp_path))
    fid = store.upsert_file(pid, str(path), ".txt", sha1(path.read_bytes()))
    store.add_chunks(fid, ["stored evidence"])
    with sqlite3.connect(store.path) as db:
        before = "\n".join(db.iterdump())
    assert S.check_source(str(path), sha1(b"stored evidence"))["state"] == "current"
    with sqlite3.connect(store.path) as db:
        assert "\n".join(db.iterdump()) == before
    assert path.read_bytes() == b"stored evidence"
    assert path.stat().st_mtime_ns == before_stat.st_mtime_ns
