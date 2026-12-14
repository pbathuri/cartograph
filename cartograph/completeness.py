"""Task packet receipts describe bounded selection, never universal evidence completeness."""
from __future__ import annotations

import re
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
    return out
