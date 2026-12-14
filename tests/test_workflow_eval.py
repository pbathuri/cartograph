import os

import pytest

from cartograph.workflow_eval import run_evaluation


def test_real_stdio_workflows_are_isolated_and_preserve_graph(tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    sentinel = live / "graph.sqlite"
    sentinel.write_bytes(b"do not open or change this non-database")
    monkeypatch.setenv("CARTOGRAPH_HOME", str(live))
    before_env = dict(os.environ)
    report = run_evaluation()
    assert report["passed"], report
    assert report["transport"] == "mcp_stdio"
    assert report["live_graph_accessed"] is False
    assert report["llm_behavior_verified"] is False
    assert len(report["checks"]) >= 20
    assert {item["tool"] for item in report["trace"]} >= {
        "task_context", "graph_schema", "entity_evidence", "expand_evidence", "project_connections",
        "lineage_query", "lineage_evidence"}
    assert sentinel.read_bytes() == b"do not open or change this non-database"
    assert list(live.iterdir()) == [sentinel]
    assert dict(os.environ) == before_env


def test_missing_completeness_is_a_failed_evaluation(monkeypatch):
    from cartograph.workflow_eval import _Client

    original = _Client.call

    def old_response(self, name, args=None, **kwargs):
        response = original(self, name, args, **kwargs)
        if name == "task_context":
            response.pop("completeness", None)
        return response

    monkeypatch.setattr(_Client, "call", old_response)
    report = run_evaluation()
    assert report["passed"] is False and report["state"] == "failed"
    assert "completeness" in report["error"]
    assert {item["name"]: item["passed"] for item in report["checks"]}["fixture_graph_all_records_preserved"]


@pytest.mark.parametrize("timeout", [0, -1, 601, True, "90", float("nan")])
def test_timeout_is_bounded(timeout):
    with pytest.raises(ValueError):
        run_evaluation(timeout=timeout)
