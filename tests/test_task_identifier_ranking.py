"""Explicit code identifiers should survive mixing repaired and indexed evidence."""
import hashlib

import pytest

from cartograph import retrieve as R
from cartograph.config import Config, db_path
from cartograph.source_snapshots import repair_sources
from cartograph.storage import Store


@pytest.fixture
def mixed_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *a, **k: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [])
    root = tmp_path / "project"
    root.mkdir()
    store = Store(db_path())
    pid = store.upsert_project("project", str(root))

    def add(name, text):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        fid = store.upsert_file(pid, str(path), ".py", hashlib.sha1(path.read_bytes()).hexdigest())
        store.add_chunks(fid, [text], ["L1-3"])
        return path, fid

    cli, cli_id = add("cli.py", "# Old skill discovery command\ndef old_cli(): pass\n")
    grader, grader_id = add("src/grader.py", "def grade_live_cases():\n    # skill discovery uses exact identifiers\n    return True\n")
    tests, test_id = add("tests/test_grader.py", "def test_grade_live_cases():\n    assert grade_live_cases()\n")
    cli.write_text("# Explain skill discovery and scoped FTS query performance fix\ndef cli():\n    return 'updated command documentation'\n")
    repair_sources(store, project="project", apply=True)
    return store, root, grader, grader_id, cli_id, test_id


def test_named_implementation_precedes_generic_repaired_implementation(mixed_sources):
    store, root, _, grader_id, cli_id, test_id = mixed_sources
    packet = R.task_context(
        "Explain grade_live_cases skill discovery and scoped FTS query performance fix",
        store, Config(), cwd=str(root), top_k=2, max_tokens=5000,
        required_evidence=["implementation", "tests"],
    )
    assert [ch["file_id"] for ch in packet["chunks"]] == [grader_id, test_id]
    assert packet["chunks"][0]["text_origin"] == "indexed_snapshot"
    assert packet["chunks"][0]["source_freshness"]["state"] == "current"
    assert packet["completeness"]["receipt_version"] == 1
    assert packet["completeness"]["exhaustive"] is False
    assert packet["completeness"]["omitted_candidates"] > 0


def test_named_path_precedes_generic_repaired_implementation(mixed_sources):
    store, root, _, grader_id, _, _ = mixed_sources
    packet = R.task_context(
        "Explain src/grader.py skill discovery and scoped query performance",
        store, Config(), cwd=str(root), top_k=2, max_tokens=5000,
        required_evidence=["implementation"],
    )
    assert packet["chunks"][0]["file_id"] == grader_id


def test_named_historical_symbol_cannot_override_current_snapshot(mixed_sources):
    store, root, grader, grader_id, _, _ = mixed_sources
    grader.write_text("def replacement_grader():\n    return 'current skill discovery'\n")
    repair_sources(store, project="project", apply=True)
    packet = R.task_context(
        "Explain grade_live_cases skill discovery", store, Config(), cwd=str(root),
        top_k=8, max_tokens=6000, required_evidence=["implementation"],
    )
    grader_items = [ch for ch in packet["chunks"] if ch["file_id"] == grader_id]
    assert grader_items and all(ch["text_origin"] == "source_snapshot" for ch in grader_items)
    assert all("grade_live_cases" not in ch["text"] for ch in grader_items)


def test_identifier_boundary_does_not_promote_similarly_named_symbol():
    generic = {"text": "def grade_live_cases_old(): pass", "cite": "cli.py:L1"}
    exact = {"text": "def grade_live_cases(): pass", "cite": "grader.py:L1"}
    ranked = R._prioritize_identifiers("Explain grade_live_cases", [generic, exact])
    assert ranked == [exact, generic]
    assert "selection_reason" not in generic
    assert "exact requested identifier/path match" in exact["selection_reason"]


@pytest.mark.parametrize("goal", ["Explain skill discovery", "Explain absent_identifier"])
def test_no_literal_target_match_preserves_existing_candidate_order(goal):
    snapshot = {"text": "current skill discovery", "cite": "cli.py:L1"}
    indexed = {"text": "other skill discovery", "cite": "grader.py:L1"}
    candidates = [snapshot, indexed]
    assert R._prioritize_identifiers(goal, candidates) == candidates
    assert all("selection_reason" not in item for item in candidates)


def test_named_definition_recalled_beyond_broad_candidates_and_mentions(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_semantic_chunk_ids", lambda *a, **k: [])
    monkeypatch.setattr(R, "_semantic_in_projects", lambda *a, **k: [])
    store = Store(db_path())
    root = tmp_path / "recall"
    root.mkdir()
    pid = store.upsert_project("recall", str(root))
    for i in range(5):
        path = root / f"cli{i}.py"
        text = "from grader import grade_live_cases\n# skill discovery scoped FTS query performance fix\ngrade_live_cases()\n"
        path.write_text(text)
        fid = store.upsert_file(pid, str(path), ".py", hashlib.sha1(path.read_bytes()).hexdigest())
        store.add_chunks(fid, [text], ["L1-3"])
    path = root / "grader.py"
    text = "# unrelated preceding context\n" * 40 + "async def grade_live_cases():\n    return True\n"
    path.write_text(text)
    fid = store.upsert_file(pid, str(path), ".py", hashlib.sha1(path.read_bytes()).hexdigest())
    store.add_chunks(fid, [text], ["L1-42"])
    packet = R.task_context(
        "Explain grade_live_cases skill discovery and scoped FTS query performance fix",
        store, Config(), project="recall", top_k=2, max_tokens=4000,
        required_evidence=["implementation"],
    )
    assert packet["chunks"][0]["file_id"] == fid
    assert packet["chunks"][0]["text"].startswith("async def grade_live_cases")
    assert packet["chunks"][0]["text_truncated"]
    assert "syntax" in packet["chunks"][0]["selection_reason"]
    assert packet["definition_lookup"]["candidate_limit_per_symbol"] == 64
    assert packet["definition_lookup"]["candidate_limit_reached"] is False


def test_definition_lookup_reports_bound_instead_of_claiming_no_definition(tmp_path):
    from cartograph.task_evidence import definition_evidence

    store = Store(db_path())
    root = tmp_path / "bounded"
    root.mkdir()
    pid = store.upsert_project("bounded", str(root))
    path = root / "uses.py"
    text = "from grader import grade_live_cases\n"
    path.write_text(text)
    fid = store.upsert_file(pid, str(path), ".py", hashlib.sha1(path.read_bytes()).hexdigest())
    store.add_chunks(fid, [text] * 70, ["L1"] * 70)
    result = definition_evidence("Explain grade_live_cases", store, pid)
    assert result["candidate_limit_reached"] is True
    assert result["considered"] == 64
    assert result["items"] == []
    assert result["exhaustive"] is False


@pytest.mark.parametrize("declaration", ["def target_name(): pass", "async def target_name(): pass", "class target_name:", "class target_name(Base):"])
def test_python_definition_syntax_matches_declarations_only(declaration):
    from cartograph.task_evidence import python_definition_matches

    text = "from module import target_name\ntarget_name()\n# def target_name(): pass\n" + declaration
    matches = python_definition_matches(text, ["target_name"])
    assert len(matches) == 1 and text[matches[0][1]:] == declaration
    assert not python_definition_matches("def target_name_old(): pass", ["target_name"])


@pytest.mark.parametrize("budget", [1000, 2000])
def test_definition_packet_budget_includes_lookup_and_required_test(mixed_sources, budget):
    import json

    store, root, _, grader_id, _, test_id = mixed_sources
    packet = R.task_context(
        "Explain grade_live_cases implementation and tests", store, Config(),
        cwd=str(root), top_k=2, max_tokens=budget, required_evidence=["implementation", "tests"],
    )
    assert packet["definition_lookup"]["max_symbols"] == 4
    assert packet["estimated_tokens"] == R.tokens(json.dumps(packet)) <= budget
    assert packet["chunks"][0]["file_id"] == grader_id
    if budget == 2000:
        assert [ch["file_id"] for ch in packet["chunks"]] == [grader_id, test_id]
        assert packet["completeness"]["missing_candidate_types"] == []
    elif any(ch["file_id"] == test_id for ch in packet["chunks"]):
        assert packet["completeness"]["missing_candidate_types"] == []
    else:
        # A smaller envelope may lose the test candidate, but must disclose that
        # requirement gap rather than treating the lookup metadata as evidence.
        assert packet["completeness"]["status"] == "partial"
        assert packet["completeness"]["missing_candidate_types"] == ["tests"]


@pytest.mark.parametrize("goal", ["Explain src/grader.py", r"Explain src\grader.py"])
@pytest.mark.parametrize("cite", ["/project/src/grader.py:L1", r"C:\project\src\grader.py:L1"])
def test_path_ranking_normalizes_separators_without_rewriting_evidence(goal, cite):
    generic = {"text": "current generic source", "cite": "cli.py:L1"}
    target = {"text": r"literal = 'a\b'", "cite": cite}
    before = dict(target)
    assert R._prioritize_identifiers(goal, [generic, target]) == [target, generic]
    assert target["text"] == before["text"] and target["cite"] == before["cite"]
