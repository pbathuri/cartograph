"""Evidence expansion preserves scope, provenance, anchor, and explicit omissions."""
import hashlib
import json
import sqlite3

import pytest

from cartograph import evidence as E
from cartograph.config import db_path
from cartograph.retrieve import tokens
from cartograph.storage import Store


@pytest.fixture
def evidence_graph(tmp_path):
    source = tmp_path / "source.py"
    source.write_text("Current source content.\n", encoding="utf-8")
    fingerprint = hashlib.sha1(source.read_bytes()).hexdigest()
    store = Store(db_path())
    local = store.upsert_project("active", str(tmp_path))
    other = store.upsert_project("other", str(tmp_path / "elsewhere"))
    fid = store.upsert_file(local, str(source), ".py", fingerprint)
    other_file = store.upsert_file(other, str(tmp_path / "unrelated.py"), ".py", "other-hash")
    with store.cursor() as db:
        # Deliberately non-increasing ID order: ordinal determines adjacency.
        db.executemany("INSERT INTO chunks(id,file_id,chunk_text,ordinal,locator) VALUES(?,?,?,?,?)", [
            (50, fid, "first portion", 0, "L1-2"),
            (20, fid, "second portion", 1, "L3-4"),
            (90, fid, "anchor portion", 2, "L5-6"),
            (10, fid, "fourth portion", 3, "L7-8"),
            (70, fid, "last portion", 4, "L9-10"),
            (91, other_file, "External private evidence", 2, "L1")])
    return store, source, fingerprint, fid


def test_default_window_is_ordered_and_project_scoped(evidence_graph):
    store, _, fingerprint, _ = evidence_graph
    result = E.expand_evidence(store, 90, project="active", expected_file_hash=fingerprint)
    assert [item["chunk_id"] for item in result["chunks"]] == [20, 90, 10]
    assert [item["ordinal"] for item in result["chunks"]] == [1, 2, 3]
    assert all(item["project"] == "active" and item["cite"] for item in result["chunks"])
    assert result["receipt"]["scope"] == "file_window"
    assert result["receipt"]["complete_within_requested_window"] is True
    assert result["receipt"]["covers_entire_file"] is False
    assert result["source_freshness"]["state"] == "current"
    assert result["source_freshness"]["semantic_freshness"] == "unverified"
    assert result["text_origin"] == "indexed_snapshot"


@pytest.mark.parametrize("anchor,expected", [(50, [50, 20]), (70, [10, 70])])
def test_file_boundaries_do_not_invent_missing_chunks(evidence_graph, anchor, expected):
    store, _, _, _ = evidence_graph
    result = E.expand_evidence(store, anchor, project="active")
    assert [item["chunk_id"] for item in result["chunks"]] == expected
    assert result["receipt"]["requested_window_count"] == 2
    assert result["receipt"]["omitted_count"] == 0


def test_full_file_window_is_labeled_separately(evidence_graph):
    store, _, _, _ = evidence_graph
    result = E.expand_evidence(store, 90, project="active", before=5, after=5)
    assert len(result["chunks"]) == 5
    assert result["receipt"]["covers_entire_file"] is True
    assert result["receipt"]["complete_within_requested_window"] is True


@pytest.mark.parametrize("project,anchor", [("other", 90), ("active", 91), ("missing", 90), ("active", 999)])
def test_anchor_must_belong_to_exact_project(evidence_graph, project, anchor):
    store, _, _, _ = evidence_graph
    with pytest.raises(ValueError, match="requested indexed project"):
        E.expand_evidence(store, anchor, project=project)


def test_stale_handle_hash_is_rejected(evidence_graph):
    store, _, _, _ = evidence_graph
    with pytest.raises(ValueError, match="Stale evidence handle"):
        E.expand_evidence(store, 90, project="active", expected_file_hash="superseded-hash")


def test_disk_change_does_not_replace_indexed_snapshot(evidence_graph):
    store, source, fingerprint, _ = evidence_graph
    source.write_text("New on-disk implementation not indexed.\n")
    result = E.expand_evidence(store, 90, project="active", expected_file_hash=fingerprint)
    assert result["source_freshness"]["state"] == "changed"
    assert result["chunks"][1]["text"] == "anchor portion"
    assert "New on-disk implementation" not in json.dumps(result)


def test_archived_windows_source_is_explicitly_unavailable(evidence_graph):
    store, _, _, fid = evidence_graph
    with store.cursor() as db:
        db.execute("UPDATE files SET path=? WHERE id=?", ("C:/Storage/archive.pdf", fid))
    result = E.expand_evidence(store, 90, project="active")
    assert result["source_freshness"]["state"] == "unavailable"
    assert result["chunks"][1]["text"] == "anchor portion"


@pytest.mark.parametrize("budget", [500, 900, 2000])
def test_whole_unicode_packet_budget_keeps_anchor_and_reports_omissions(evidence_graph, budget):
    store, _, _, fid = evidence_graph
    with store.cursor() as db:
        db.execute("UPDATE chunks SET chunk_text=? WHERE file_id=?", ("研究😀" * 3000, fid))
    result = E.expand_evidence(store, 90, project="active", before=2, after=2, max_tokens=budget)
    assert tokens(json.dumps(result)) <= budget
    assert result["estimated_tokens"] == tokens(json.dumps(result))
    assert 90 in [item["chunk_id"] for item in result["chunks"]]
    receipt = result["receipt"]
    assert receipt["complete_within_requested_window"] is False
    assert receipt["omitted_count"] == 5 - len(result["chunks"])
    assert receipt["omitted_chars"] == 5 * len("研究😀" * 3000) - sum(len(c["text"]) for c in result["chunks"])
    assert receipt["omitted_count"] or receipt["text_truncated"]


def test_farthest_neighbors_trim_before_anchor(evidence_graph):
    store, _, _, fid = evidence_graph
    with store.cursor() as db:
        db.execute("UPDATE chunks SET chunk_text=? WHERE file_id=?", ("x" * 1000, fid))
    result = E.expand_evidence(store, 90, project="active", before=2, after=2, max_tokens=1100)
    ids = [item["chunk_id"] for item in result["chunks"]]
    assert 90 in ids
    if 50 in ids or 70 in ids:
        assert 20 in ids and 10 in ids


def test_same_ordinal_neighbors_are_ordered_by_id(evidence_graph):
    store, _, _, fid = evidence_graph
    with store.cursor() as db:
        db.executemany("INSERT INTO chunks(id,file_id,chunk_text,ordinal,locator) VALUES(?,?,?,?,?)", [
            (80, fid, "same ordinal before", 2, "L5"), (100, fid, "same ordinal after", 2, "L6")])
    result = E.expand_evidence(store, 90, project="active")
    assert [item["chunk_id"] for item in result["chunks"]] == [80, 90, 100]


@pytest.mark.parametrize("kwargs", [{"before": -1}, {"before": 6}, {"after": 6}, {"after": True},
                                    {"max_tokens": 499}, {"max_tokens": 20001}])
def test_invalid_window_or_budget_is_rejected(evidence_graph, kwargs):
    store, _, _, _ = evidence_graph
    with pytest.raises(ValueError):
        E.expand_evidence(store, 90, project="active", **kwargs)


def test_expansion_hashes_source_once_and_changes_neither_graph_nor_file(evidence_graph, monkeypatch):
    store, source, _, _ = evidence_graph
    with sqlite3.connect(store.path) as db:
        before = "\n".join(db.iterdump())
    graph_hash = hashlib.sha256(store.path.read_bytes()).hexdigest()
    content, mtime = source.read_bytes(), source.stat().st_mtime_ns
    calls, actual = [], E.check_source

    def track(*args, **kwargs):
        calls.append(args)
        return actual(*args, **kwargs)

    monkeypatch.setattr(E, "check_source", track)
    E.expand_evidence(store, 90, project="active", before=5, after=5)
    assert len(calls) == 1
    with sqlite3.connect(store.path) as db:
        assert "\n".join(db.iterdump()) == before
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == graph_hash
    assert source.read_bytes() == content and source.stat().st_mtime_ns == mtime
