"""Read-only connection contracts and bounded probes of a fresh MCP process.

A successful fresh-process probe does not certify an already connected host.
Validate its actual task packet too; tool names alone cannot establish readiness.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

CONTRACT_VERSION = 1
REQUIRED_TOOLS = ("connection_status", "graph_schema", "project_connections", "entity_evidence", "expand_source_snapshot",
                  "expand_evidence", "task_context", "skill_search", "skill_read", "skill_catalog_status",
                  "lineage_query", "lineage_evidence", "skill_run", "skill_runs",
                  "handoff_read", "handoff_resume", "alias_resolve", "alias_list", "skill_assessments", "task_read", "task_runs", "workflow_health", "skill_effectiveness")


def source_fingerprint() -> str:
    """Hash installed Python sources, not the user's graph or configuration."""
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def connection_status(tools: list[dict], startup_build: str) -> dict:
    from . import __version__
    from .platform_support import supports_secure_file_ops
    current = source_fingerprint()
    return {"contract_version": CONTRACT_VERSION, "package_version": __version__,
            "startup_source_fingerprint": startup_build, "installed_source_fingerprint": current,
            "state": "current" if current == startup_build else "restart_required",
            "tool_schema_fingerprint": hashlib.sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest(),
            "tool_names": [tool["name"] for tool in tools],
            "task_receipt_version": 1, "graph_schema_version": 1, "source_snapshot_version": 1, "lineage_version": 1,
            "skill_relevance_version": 1, "skill_outcomes_version": 1,
            "handoff_version": 1, "alias_version": 1, "skill_assessment_version": 1, "task_logging_version": 1, "workflow_health_version": 1, "skill_effectiveness_version": 1,
            "secure_file_operations_supported": supports_secure_file_ops(),
            "graph_access": "none", "scope": "this_server_process",
            "next_action": "Validate actual task_context completeness before relying on results; "
                           "reconnect only Cartograph if this process is stale."}


def packet_issues(packet: object) -> list[str]:
    """Fail closed for legacy or malformed receipts, including compact packets."""
    if not isinstance(packet, dict):
        return ["task_packet_not_object"]
    issues = []
    receipt = packet.get("completeness")
    if not isinstance(receipt, dict):
        return ["missing_completeness_receipt"]
    if type(receipt.get("receipt_version")) is not int or receipt["receipt_version"] != 1:
        issues.append("unsupported_task_receipt_version")
    if receipt.get("exhaustive") is not False:
        issues.append("task_packet_must_not_claim_exhaustive")
    if receipt.get("status") not in {"partial", "bounded_candidates"}:
        issues.append("invalid_completeness_status")
    if type(receipt.get("omitted_candidates")) is not int or receipt["omitted_candidates"] < 0:
        issues.append("invalid_omitted_candidates")
    missing = receipt.get("missing_candidate_types")
    if (not isinstance(missing, list)
            or any(not isinstance(value, str) or value not in {"source", "implementation", "tests"}
                   for value in missing)):
        issues.append("invalid_missing_candidate_types")
    if type(receipt.get("text_truncated")) is not bool:
        issues.append("invalid_text_truncated")
    if receipt.get("status") == "bounded_candidates" and (
            receipt.get("omitted_candidates") or missing or receipt.get("text_truncated")):
        issues.append("inconsistent_completeness_status")
    if not isinstance(packet.get("corpus_revision"), str) or not packet["corpus_revision"]:
        issues.append("missing_corpus_revision")
    if packet.get("scope") != "project":
        issues.append("missing_project_scope")
    return issues


def assess_connection(tools: list[dict], status: dict, packet: dict | None = None) -> dict:
    if (not isinstance(tools, list) or not isinstance(status, dict)
            or any(not isinstance(tool, dict) or not isinstance(tool.get("name"), str) for tool in tools)):
        raise ValueError("Malformed connection status or tool inventory")
    by_name = {tool["name"]: tool for tool in tools}
    issues = [f"missing_tool:{name}" for name in REQUIRED_TOOLS if name not in by_name]
    for name in REQUIRED_TOOLS:
        if name in by_name and by_name[name].get("annotations", {}).get("readOnlyHint") is not True:
            issues.append(f"read_only_not_declared:{name}")
    props = by_name.get("task_context", {}).get("inputSchema", {}).get("properties", {})
    if "required_evidence" not in props:
        issues.append("missing_required_evidence_parameter")
    if type(status.get("contract_version")) is not int or status["contract_version"] != CONTRACT_VERSION:
        issues.append("unsupported_connection_contract")
    if status.get("state") != "current":
        issues.append("server_restart_required")
    if any(type(status.get(key)) is not int or status[key] != 1
           for key in ("task_receipt_version", "graph_schema_version")):
        issues.append("unsupported_response_contract")
    startup = status.get("startup_source_fingerprint")
    if not isinstance(startup, str) or not startup or startup != status.get("installed_source_fingerprint"):
        issues.append("source_fingerprint_mismatch")
    if packet is not None:
        issues.extend(packet_issues(packet))
    return {"state": "degraded" if issues else "ready" if packet is not None else "capabilities_only",
            "issues": issues, "task_response_verified": packet is not None and not packet_issues(packet),
            "interpretation": "Receipt validity is not evidence completeness, source freshness or test success."}


def probe_connection(*, project: str | None = None, cwd: str | None = None,
                     timeout: float = 90, observed_packet: dict | None = None) -> dict:
    """Launch only our installed read-only server; never restart existing processes."""
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "connection_status"}},
    ]
    if project or cwd:
        args = {"goal": "Inspect implementation and tests for agent workflow verification", "max_tokens": 2400,
                "top_k": 3, "required_evidence": ["implementation", "tests"]}
        args.update({"project": project} if project else {"cwd": cwd})
        requests.append({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                         "params": {"name": "task_context", "arguments": args}})
    env = dict(os.environ, CARTOGRAPH_MCP_WARM="0", CARTOGRAPH_MCP_READ_ONLY="1")
    report = {"scope": "fresh_installed_process", "connected_host_verified": False}
    try:
        process = subprocess.run([sys.executable, "-m", "cartograph.mcp_server", "--read-only"],
                                 input="".join(json.dumps(req) + "\n" for req in requests), text=True,
                                 capture_output=True, env=env, timeout=timeout, check=True)
        replies = {reply["id"]: reply for line in process.stdout.splitlines() if line.strip()
                   for reply in [json.loads(line)]}
        def result(rid):
            reply = replies[rid]
            if "error" in reply:
                raise ValueError(f"RPC {rid} failed")
            value = reply["result"]
            if not isinstance(value, dict):
                raise ValueError(f"RPC {rid} result must be an object")
            if value.get("isError"):
                raise ValueError(f"Tool probe {rid} failed")
            return value
        initialized = result(1)
        if (initialized.get("serverInfo", {}).get("name") != "cartograph"
                or initialized.get("protocolVersion") != "2025-03-26"):
            raise ValueError("Unexpected MCP server identity or negotiated protocol")
        status = json.loads(result(3)["content"][0]["text"])
        packet = json.loads(result(4)["content"][0]["text"]) if project or cwd else None
        report.update(assess_connection(result(2)["tools"], status, packet), server=status)
        if packet is not None:
            report["task_receipt"] = packet.get("completeness")
            report["corpus_revision"] = packet.get("corpus_revision")
        if observed_packet is not None:
            report["observed_packet_issues"] = packet_issues(observed_packet)
            if report["observed_packet_issues"]:
                report["state"] = "degraded"
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        report.update(state="degraded", issues=[f"probe_failed:{type(exc).__name__}:{exc}"],
                      task_response_verified=False)
    report["next_action"] = ("Reconnect only Cartograph or use verified CLI task/query commands; "
                             "do not trust missing completeness and do not stop ingestion/index workers."
                             if report["state"] == "degraded" else
                             "Check connection_status and actual task receipts in each connected agent session.")
    return report
