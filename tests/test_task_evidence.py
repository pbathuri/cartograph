import sqlite3

import pytest

from cartograph.config import Config, db_path
from cartograph.storage import Store
from cartograph.task_evidence import _test_path, test_evidence


@pytest.fixture
def evidence_graph():
    store = Store(db_path())
    p = store.upsert_project("active", "/work/tests/active")
    other = store.upsert_project("other", "/work/other")

    def add(pid, path, text):
        file_id = store.upsert_file(pid, path, ".py", path)
        store.add_chunks(file_id, [text], ["L10-20"])

    add(p, "/work/tests/active/README.md", "context retrieval ranking " * 30)
    add(p, "/work/tests/active/src/retrieve.py", "context retrieval ranking " * 20)
    add(p, "/work/tests/active/tests/test_retrieval.py", "context retrieval ranking tests assert cited results")
    add(p, "/work/tests/active/tests/test_payroll.py", "tests payroll wages calculator withholding")
    add(p, "src/context.spec.ts", "context retrieval ranking spec expects scoped matches")
    add(other, "/work/other/tests/test_retrieval.py", "context retrieval ranking " * 50)
    return store, p


def test_requested_tests_have_relevant_content_and_citations(evidence_graph):
    store, p = evidence_graph
    rows = test_evidence("Find context retrieval ranking and its tests", store, Config(), p)
    assert len(rows) == 2
    assert {row["file_path"] for row in rows} == {
        "/work/tests/active/tests/test_retrieval.py", "src/context.spec.ts",
    }
    assert all(row["project_id"] == p for row in rows)
    assert all(row["locator"] == "L10-20" for row in rows)
    assert all(row["cite"].endswith(":L10-20") for row in rows)
    assert all(set(("chunk_id", "file_path", "project_name", "project_id", "chunk_text", "locator", "cite", "score"))
               <= row.keys() for row in rows)


@pytest.mark.parametrize("goal", ["Find context retrieval ranking", "Find tests", "Show its tests please",
                                       "Find test coverage", "Find tests for nonexistentterm"])
def test_no_arbitrary_test_injection(evidence_graph, goal):
    store, p = evidence_graph
    assert test_evidence(goal, store, Config(), p) == []


def test_project_and_path_filter_precede_limit(evidence_graph):
    store, p = evidence_graph
    rows = test_evidence("Find context retrieval tests", store, Config(), p, limit=1)
    assert len(rows) == 1
    assert rows[0]["file_path"].endswith(("test_retrieval.py", "context.spec.ts"))
    assert rows[0]["project_id"] == p


@pytest.mark.parametrize("path", [
    "tests/test_context.py", "test/context.py", "__tests__/context.ts",
    "src/test_context.py", "src/context_test.py", "src/context.test.ts",
    "src/context.spec.js", "src/context_test.tsx", "src/context_spec.jsx",
    "C:\\work\\repo\\tests\\context.py",
])
def test_test_path_conventions(path):
    root = "C:/work/repo" if path.startswith("C:") else "/work/tests/repo"
    assert _test_path(path, root)


@pytest.mark.parametrize("path", [
    "/work/tests/repo/src/context.py", "/work/tests/elsewhere/src/context.py",
    "src/testing.py", "docs/tests.md", "tests/README.md", "src/contest.ts",
])
def test_parent_test_folder_does_not_classify_source(path):
    assert not _test_path(path, "/work/tests/repo")


def test_no_graph_changes(evidence_graph):
    store, p = evidence_graph
    with sqlite3.connect(store.path) as db:
        before = "\n".join(db.iterdump())
    assert test_evidence("context retrieval tests", store, Config(), p)
    with sqlite3.connect(store.path) as db:
        assert "\n".join(db.iterdump()) == before


def test_invalid_project_or_zero_limit_returns_nothing(evidence_graph):
    store, p = evidence_graph
    assert test_evidence("context tests", store, Config(), p, limit=0) == []
    assert test_evidence("context tests", store, Config(), 99999) == []
