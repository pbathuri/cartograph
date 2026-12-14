"""A stale connection must fail closed even if some modern tool names are present."""
import copy
import json

from typer.testing import CliRunner

from cartograph import capabilities as C
from cartograph import mcp_server as M
from cartograph.cli import app
from cartograph.config import db_path


def packet():
    return {"scope": "project", "corpus_revision": "revision", "completeness": {
        "receipt_version": 1, "status": "partial", "exhaustive": False, "omitted_candidates": 2,
        "missing_candidate_types": ["tests"], "text_truncated": True}}


def test_modern_but_partial_packet_is_valid():
    report = C.assess_connection(M.tool_list(), C.connection_status(M.tool_list(), C.source_fingerprint()), packet())
    assert report["state"] == "ready"
    assert report["task_response_verified"]


def test_legacy_receipt_and_missing_tool_are_detected():
    tools = [t for t in M.tool_list() if t["name"] != "expand_evidence"]
    report = C.assess_connection(tools, {"contract_version": 1, "state": "current"}, {})
    assert report["state"] == "degraded"
    assert "missing_completeness_receipt" in report["issues"]
    assert "missing_tool:expand_evidence" in report["issues"]


def test_schema_and_read_only_checks():
    tools = copy.deepcopy(M.tool_list())
    task = next(t for t in tools if t["name"] == "task_context")
    del task["inputSchema"]["properties"]["required_evidence"]
    task["annotations"]["readOnlyHint"] = False
    report = C.assess_connection(tools, {"contract_version": 1, "state": "current"}, packet())
    assert "missing_required_evidence_parameter" in report["issues"]
    assert "read_only_not_declared:task_context" in report["issues"]


def test_malformed_receipt_is_rejected():
    value = packet()
    value["completeness"].update(exhaustive=True, omitted_candidates=True, text_truncated="false")
    assert len(C.packet_issues(value)) == 3
    assert C.packet_issues([]) == ["task_packet_not_object"]


def test_connection_status_needs_no_database_and_detects_source_drift(monkeypatch):
    monkeypatch.setattr(M, "_STARTUP_BUILD", "older-build")
    reply = json.loads(M._handle({"id": 1, "method": "tools/call", "params": {"name": "connection_status"}}))
    status = json.loads(reply["result"]["content"][0]["text"])
    assert status["state"] == "restart_required"
    assert status["startup_source_fingerprint"] != status["installed_source_fingerprint"]
    assert not db_path().exists()


def test_real_stdio_probe_without_graph():
    report = C.probe_connection(timeout=15)
    assert report["state"] == "capabilities_only", report
    assert not report["connected_host_verified"]
    assert not report["task_response_verified"]
    assert not db_path().exists()


def test_probe_missing_project_fails_without_creating_graph():
    report = C.probe_connection(project="missing", timeout=15)
    assert report["state"] == "degraded"
    assert not db_path().exists()


def test_saved_legacy_host_packet_causes_nonzero_cli_exit(tmp_path):
    path = tmp_path / "packet.json"
    path.write_text('{"chunks": []}')
    result = CliRunner().invoke(app, ["mcp-check", "--packet", str(path)])
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["observed_packet_issues"] == ["missing_completeness_receipt"]


def test_timeout_is_reported(monkeypatch):
    import subprocess
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("probe", 1)
    monkeypatch.setattr(C.subprocess, "run", timeout)
    report = C.probe_connection(timeout=1)
    assert report["state"] == "degraded"
    assert "TimeoutExpired" in report["issues"][0]


def test_boolean_versions_are_invalid():
    value = packet()
    value["completeness"]["receipt_version"] = True
    assert "unsupported_task_receipt_version" in C.packet_issues(value)
    status = C.connection_status(M.tool_list(), C.source_fingerprint())
    status["contract_version"] = True
    assert "unsupported_connection_contract" in C.assess_connection(M.tool_list(), status)["issues"]


def test_malformed_and_failed_initialization_fail_closed(monkeypatch):
    from types import SimpleNamespace
    for reply in ({"id": 1, "error": {"code": -32601}}, {"id": 1, "result": []},
                  {"id": 1, "result": {"serverInfo": []}}):
        monkeypatch.setattr(C.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=json.dumps(reply)))
        report = C.probe_connection()
        assert report["state"] == "degraded", report


def test_nonobject_status_fails_closed(monkeypatch):
    from types import SimpleNamespace
    replies = [{"id": 1, "result": {"serverInfo": {"name": "cartograph"}, "protocolVersion": "2025-03-26"}},
               {"id": 2, "result": {"tools": M.tool_list()}},
               {"id": 3, "result": {"content": [{"text": "[]"}]}}]
    monkeypatch.setattr(C.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        stdout="\n".join(json.dumps(reply) for reply in replies)))
    assert C.probe_connection()["state"] == "degraded"
