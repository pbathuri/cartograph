"""Task packet receipts describe bounded selection, never universal evidence completeness."""
from __future__ import annotations

import re
import json
from pathlib import PurePath

EVIDENCE_TYPES = ("source", "implementation", "tests")


def requirements(goal: str, requested: list[str] | None = None) -> list[str]:
    if requested is not None:
        if not isinstance(requested, list) or any(x not in EVIDENCE_TYPES for x in requested):
            raise ValueError("required_evidence must contain only source, implementation, tests")
        return sorted(set(requested))
    if (re.search(r"\b(review|implement|fix|refactor|debug)\b", goal, re.I)
            or re.search(r"\band\b.{0,80}\btests?\b", goal, re.I)):
        return ["implementation", "tests"]
    return ["tests"] if re.search(r"\btests?\b", goal, re.I) else ["source"]


def evidence_role(path: str, root: str) -> str:
    from .task_evidence import _test_path
    if _test_path(path, root):
        return "test"
    if PurePath(path).suffix.lower() in {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".c",
                                       ".cpp", ".h", ".hpp", ".go", ".rs", ".java", ".cs", ".swift", ".kt"}:
        return "implementation"
    return "document"


def follow_up(packet: dict, missing: list[str]) -> dict:
    """Bounded suggestions from receipt metadata; never execute tools or grant authority."""
    actions = []
    if missing:
        actions.append({"reason": "missing_candidate_types", "tool": "task_context",
                        "required_evidence": missing,
                        "instruction": "Use the same actual goal/project with these types and a larger context budget or bounded targeted query; inspect relevance before repeating."})
    chunks = packet.get("chunks", [])
    stale = any(c.get("source_freshness", {}).get("state") in {"stale", "changed", "missing", "unavailable", "unverified"}
                for c in chunks)
    if stale:
        actions.append({"reason": "source_needs_validation",
                        "instruction": "Validate the cited source before relying on it; retain archived evidence as historical."})
    # Exact handles come from internally assembled evidence; never invent IDs or
    # drop version/hash preconditions when suggesting expansion.
    for chunk in chunks:
        handle = chunk.get("expand_with")
        if chunk.get("text_truncated") and isinstance(handle, dict) and handle.get("tool") in {
                "expand_evidence", "expand_source_snapshot"}:
            if len(json.dumps(handle)) <= 2000:
                actions.append({"reason": "truncated_evidence", "expand_with": dict(handle)})
                break
    return {"actions": actions[:3], "action_limit": 3,
            "automatic_execution": False,
            "semantics": "suggestions_not_task_failure_or_authorization; relevance_and_tests_require_verification"}


def task_receipt(packet: dict, considered: dict, required: list[str], *, compact: bool = False) -> dict:
    returned = {key: len(packet.get(key, [])) for key in considered}
    omitted = {key: max(0, count-returned[key]) for key, count in considered.items()}
    found = set()
    if packet.get("chunks"):
        found.add("source")
    for chunk in packet.get("chunks", []):
        if chunk.get("evidence_role") == "implementation":
            found.add("implementation")
        if chunk.get("evidence_role") == "test":
            found.add("tests")
    missing = sorted(set(required)-found)
    truncated = any(c.get("text_truncated", False) for c in packet.get("chunks", []))
    out = {"receipt_version": 1,
           "status": "partial" if (sum(omitted.values()) or missing or truncated
                                   or packet.get("source_snapshot_partial")
                                   or packet.get("skill_selection") == "candidates_omitted") else "bounded_candidates",
           "exhaustive": False, "omitted_candidates": sum(omitted.values()),
           "missing_candidate_types": missing, "text_truncated": truncated}
    if not compact:
        out.update(scope="ranked_project_candidates", considered=considered, returned=returned,
                   omitted=omitted, required_candidate_types=required, found_candidate_types=sorted(found),
                   requirements_check="types_only_not_relevance_or_test_execution",
                   limitation="Candidate counts are not total matches. Use structured queries for scoped inventories.")
        candidate = dict(out, follow_up=follow_up(packet, missing))
        budget = packet.get("max_tokens")
        # Optional guidance must fit in spare room; never evict source/test
        # evidence merely to add suggestions. Reserve space for token-count digits.
        if (not isinstance(budget, int) or budget <= 0 or
                len(json.dumps(dict(packet, completeness=candidate))) <= budget * 4 - 32):
            out = candidate
    return out
