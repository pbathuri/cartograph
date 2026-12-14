"""Held-out task fixtures exercise applicability, not stored source instructions."""
import json

import pytest

from cartograph import skill_catalog as C
from cartograph.skill_relevance import ALGORITHM_VERSION
from test_skill_catalog import skill


@pytest.fixture
def catalog(tmp_path):
    root = tmp_path / "skills"
    skill(root, "review", name="code-review", description="Review code changes for bugs and correctness")
    skill(root, "context", name="context-first", version="2.7", description="Ground code tasks in prior graph context")
    skill(root, "writing", name="evidence-preserving-manuscript-editing",
          description="Revise scientific manuscripts while preserving evidence and meaning")
    skill(root, "azure", name="azure-deploy", description="Deploy applications to Azure with code checks")
    skill(root, "capacity", name="capacity", description="Find Azure capacity for models and code")
    C.sync_catalog([str(root)])
    return root


@pytest.mark.parametrize(("query", "expected"), [
    ("Please review code for correctness before merging", "code-review"),
    ("Use context-first version 2.7", "context-first"),
    ("Revise the scientific manuscript and preserve its meaning", "evidence-preserving-manuscript-editing"),
    ("Deploy an application to Azure", "azure-deploy"),
    ("capacity", "capacity"),
])
def test_relevant_intent_and_exact_names(catalog, query, expected):
    result = C.search_skills(query, max_tokens=5000)
    assert result["skills"][0]["name"] == expected
    assert result["decision"] == "recommended"
    assert result["algorithm_version"] == ALGORITHM_VERSION
    assert result["skills"][0]["reasons"]
    assert result["activation"] == "manual" and result["selection"] == "none"


@pytest.mark.parametrize("query", [
    "Improve the knowledge graph while preserving existing code and evidence",
    "What is 2 plus 2?", "Deploy an application", "Find capacity for models",
])
def test_unrelated_tasks_abstain(catalog, query):
    result = C.search_skills(query)
    assert result["skills"] == []
    assert result["decision"] == "no_suitable_skill"
    assert result["reasons"]


def test_no_source_or_script_reads_and_exact_version(catalog, monkeypatch):
    before = C.catalog_path().read_bytes()
    def fail(*args, **kwargs):
        raise AssertionError("Search must not read source instructions or references")
    monkeypatch.setattr(C, "_read_regular", fail)
    result = C.search_skills("context-first")
    assert result["skills"][0]["declared_version"] == "2.7"
    assert result["skills"][0]["source_check"] == "read_skill"
    assert C.catalog_path().read_bytes() == before


@pytest.mark.parametrize("state", ["missing", "unavailable"])
def test_noncurrent_sources_not_recommended(catalog, monkeypatch, state):
    data = C._load()
    for source in data["sources"].values():
        source["status"] = state
    monkeypatch.setattr(C, "_load", lambda: data)
    assert C.search_skills("context-first")["decision"] == "no_suitable_skill"


def test_collisions_keep_distinct_provenance_and_versions(catalog):
    skill(catalog, "other-context", name="context-first", version="3", description="A different context workflow")
    C.sync_catalog([str(catalog)])
    result = C.search_skills("context-first", max_tokens=5000)["skills"]
    assert len(result) == 2
    assert len({item["id"] for item in result}) == 2
    assert len({item["version"] for item in result}) == 2
    assert all(item["name_conflict"] for item in result)


@pytest.mark.parametrize("budget", [200, 350, 500, 1000])
def test_budget_includes_decision_and_reasons(catalog, budget):
    result = C.search_skills("context-first", max_tokens=budget)
    assert result["estimated_tokens"] == (len(json.dumps(result)) + 3) // 4 <= budget
    assert (result["decision"] == "recommended") == bool(result["skills"])
    if not result["skills"]:
        assert result["decision"] == "candidates_omitted"


def test_allowed_tools_are_not_applicability(catalog):
    path = skill(catalog, "tools", name="unrelated", description="A cooking workflow")
    path.write_text(path.read_text().replace("metadata:", "allowed-tools: [graph, manuscript, Azure]\nmetadata:"))
    C.sync_catalog([str(catalog)])
    assert C.search_skills("graph manuscript Azure")["skills"] == []


@pytest.mark.parametrize(("name", "description", "query"), [
    ("retry-audit", "Audit API retry timeout behavior and transport regression tests", "retry timeout"),
    ("spectroscopy", "Interpret fluorescence microscopy lifetime spectroscopy", "fluorescence spectroscopy"),
])
def test_distinctive_task_coverage_in_small_catalogs(tmp_path, name, description, query):
    root = tmp_path / "skills"
    skill(root, "relevant", name=name, description=description)
    skill(root, "other", name="poster-studio", description="Compose botanical watercolor posters")
    C.sync_catalog([str(root)])
    result = C.search_skills(query)
    assert result["decision"] == "recommended"
    assert [item["name"] for item in result["skills"]] == [name]
