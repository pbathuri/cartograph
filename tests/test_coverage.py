import hashlib
import json
import sys

import pytest

from cartograph.config import Config, db_path, index_dir
from cartograph.coverage import coverage_report
from cartograph.storage import Store


def corpus():
    store = Store(db_path())
    p = store.upsert_project("p", "/p")
    q = store.upsert_project("q", "/q")
    a = store.upsert_file(p, "a.md", ".md", "a")
    b = store.upsert_file(q, "b.md", ".md", "b")
    store.add_chunks(a, ["one", "two"])
    store.add_chunks(b, ["three"])
    return store, p, q


def index(ids, pids, *, building=False, zero_last=False):
    np = pytest.importorskip("numpy")
    root = index_dir().with_name("index.building") if building else index_dir()
    root.mkdir(parents=True)
    np.save(root / "chunk_ids.npy", np.array(ids, dtype=np.int64))
    np.save(root / "project_ids.npy", np.array(pids, dtype=np.int64))
    vectors = np.ones((len(ids), 4), dtype=np.float16)
    if zero_last:
        vectors[-1] = 0
    np.save(root / "vectors.npy", vectors)
    if building:
        (root / "progress.json").write_text(json.dumps({"done": len(ids) - int(zero_last)}))


def test_absent_is_readonly_and_missing_is_reported():
    store, _, _ = corpus()
    before = hashlib.sha256(store.path.read_bytes()).hexdigest()
    report = coverage_report(store, Config())
    assert report["state"] == "absent"
    assert report["missing_chunks"] == 3
    assert report["indexed_chunks"] == 0
    assert not index_dir().exists()
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == before


def test_exact_ids_do_not_claim_content_freshness():
    store, p, q = corpus()
    index([1, 2, 3], [p, p, q])
    report = coverage_report(store, Config())
    assert report["state"] == "id_complete"
    assert report["indexed_chunks"] == 3
    assert report["missing_chunks"] == report["orphaned_index_rows"] == 0
    assert report["content_freshness"] == "unverified"
    assert report["id_coverage_ratio"] == 1


def test_missing_and_orphan_ids_not_just_row_count():
    store, p, q = corpus()
    index([1, 3, 99], [p, q, p])
    report = coverage_report(store, Config())
    assert report["state"] == "partial"
    assert report["indexed_chunks"] == 2
    assert report["missing_chunks"] == report["orphaned_index_rows"] == 1
    scoped = coverage_report(store, Config(), project_id=p)
    assert scoped["corpus_chunks"] == 2 and scoped["indexed_chunks"] == 1
    assert scoped["missing_chunks"] == scoped["orphaned_index_rows"] == 1


def test_building_zero_rows_are_not_indexed():
    store, p, q = corpus()
    index([1, 2, 3], [p, p, q], building=True, zero_last=True)
    report = coverage_report(store, Config())
    assert report["served_index"] == "building"
    assert report["artifact_state"] == "building"
    assert report["indexed_chunks"] == 2 and report["missing_chunks"] == 1


def test_published_remains_served_while_new_build_runs():
    store, p, q = corpus()
    index([1], [p])
    index([1, 2, 3], [p, p, q], building=True)
    report = coverage_report(store, Config())
    assert report["served_index"] == "published"
    assert report["artifact_state"] == "building"
    assert report["indexed_chunks"] == 1 and report["missing_chunks"] == 2


@pytest.mark.parametrize("ids", [[2, 1, 3], [1, 1, 3]])
def test_unsorted_or_duplicate_index_is_invalid(ids):
    store, p, q = corpus()
    index(ids, [p, p, q])
    report = coverage_report(store, Config())
    assert report["state"] == "invalid"
    assert report["missing_chunks"] is None


def test_corrupt_and_incomplete_artifacts_are_invalid():
    store, _, _ = corpus()
    index_dir().mkdir(parents=True)
    (index_dir() / "chunk_ids.npy").write_bytes(b"bad")
    assert coverage_report(store, Config())["state"] == "invalid"
    (index_dir() / "project_ids.npy").write_bytes(b"bad")
    (index_dir() / "vectors.npy").write_bytes(b"bad")
    assert coverage_report(store, Config())["state"] == "invalid"


def test_missing_numpy_is_unknown_not_false_complete(monkeypatch):
    store, p, q = corpus()
    index([1, 2, 3], [p, p, q])
    monkeypatch.setitem(sys.modules, "numpy", None)
    report = coverage_report(store, Config())
    assert report["state"] == "unavailable"
    assert report["missing_chunks"] is None


def test_cache_invalidates_on_corpus_change_and_returns_copy():
    store, p, q = corpus()
    index([1, 2, 3], [p, p, q])
    first = coverage_report(store, Config())
    first["state"] = "mutated"
    assert coverage_report(store, Config())["state"] == "id_complete"
    file_id = store.upsert_file(p, "new.md", ".md", "new")
    store.add_chunks(file_id, ["four"])
    second = coverage_report(store, Config())
    assert second["missing_chunks"] == 1
    assert second["revision"] != first["revision"]


def test_vector_shape_mismatch_is_invalid():
    np = pytest.importorskip("numpy")
    store, p, q = corpus()
    index([1, 2, 3], [p, p, q])
    np.save(index_dir() / "vectors.npy", np.ones((2, 4), dtype=np.float16))
    report = coverage_report(store, Config())
    assert report["state"] == "invalid"
    assert report["missing_chunks"] is None


def test_index_swap_invalidates_cache():
    np = pytest.importorskip("numpy")
    store, p, q = corpus()
    index([1, 2, 3], [p, p, q])
    assert coverage_report(store, Config())["state"] == "id_complete"
    np.save(index_dir() / "chunk_ids.npy", np.array([1, 3, 99], dtype=np.int64))
    np.save(index_dir() / "project_ids.npy", np.array([p, q, p], dtype=np.int64))
    report = coverage_report(store, Config())
    assert report["state"] == "partial"
    assert report["missing_chunks"] == report["orphaned_index_rows"] == 1


def test_wrong_project_assignments_are_not_complete_coverage():
    store, p, q = corpus()
    index([1, 2, 3], [q, p, p])
    report = coverage_report(store, Config())
    assert report["state"] == "partial"
    assert report["indexed_chunks"] == 1
    assert report["missing_chunks"] == report["mismatched_project_rows"] == 2
    # The IDs exist; project disagreement is not falsely reported as a missing ID.
    assert report["orphaned_index_rows"] == 0
    scoped = coverage_report(store, Config(), project_id=p)
    assert scoped["indexed_chunks"] == 1
    assert scoped["missing_chunks"] == scoped["mismatched_project_rows"] == 1
    # Saved project p contains ID 3, which currently belongs to q.
    assert scoped["orphaned_index_rows"] == 1


def test_building_wrong_project_and_zero_rows_are_distinguished():
    store, p, q = corpus()
    index([1, 2, 3], [q, p, q], building=True, zero_last=True)
    report = coverage_report(store, Config())
    assert report["indexed_chunks"] == 1
    assert report["missing_chunks"] == 2
    assert report["mismatched_project_rows"] == 1
    assert report["orphaned_index_rows"] == 0
