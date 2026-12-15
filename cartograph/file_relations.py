"""On-demand comparisons among ranked file candidates. No persistent graph writes."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import time


def revision_key(path: str) -> str:
    name = Path(path.replace("\\", "/")).stem.casefold()
    name = re.sub(
        r"(?:[ _.-]+(?:v(?:ersion)?|rev(?:ision)?)[ _.-]*\d+(?:\.\d+)*|[ _.-]+(?:final|draft|revised|copy)|\s*\(\d+\))+$",
        "",
        name,
    )
    return re.sub(r"[^\w]+", " ", name).strip()


def stable_hash(raw: str, budget: dict) -> tuple[str | None, str]:
    """Read only regular, fully allocated local files; refuse links and placeholder-like files."""
    p = Path(raw)
    if not p.is_absolute() or p.is_symlink():
        return None, "unavailable_or_symlink"
    # Avoid following a symlink anywhere in the path, including external/archive aliases.
    if any(parent.is_symlink() for parent in p.parents):
        return None, "symlink_path_not_read"
    try:
        s = p.stat(follow_symlinks=False)
        if not stat.S_ISREG(s.st_mode):
            return None, "not_regular"
        if getattr(s, "st_flags", 0) & 0x40000000:
            return None, "cloud_placeholder_not_read"
        if s.st_size and getattr(s, "st_blocks", s.st_size // 512 + 1) * 512 < s.st_size:
            return None, "sparse_or_cloud_placeholder_not_read"
        if s.st_size > min(16 * 1024 * 1024, budget["bytes"]) or time.monotonic() > budget["deadline"]:
            return None, "verification_budget_exceeded"
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns) != (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
            ):
                return None, "changed_during_observation"
            digest = hashlib.sha256()
            while True:
                if time.monotonic() > budget["deadline"]:
                    return None, "verification_budget_exceeded"
                block = stream.read(min(1048576, budget["bytes"] + 1))
                if not block:
                    break
                budget["bytes"] -= len(block)
                if budget["bytes"] < 0:
                    return None, "verification_budget_exceeded"
                digest.update(block)
            after = os.fstat(stream.fileno())
            now = p.stat(follow_symlinks=False)

            def attrs(v):
                return (v.st_dev, v.st_ino, v.st_size, v.st_mtime_ns, v.st_ctime_ns)

            if attrs(before) != attrs(after) or attrs(after) != attrs(now):
                return None, "changed_during_observation"
            return digest.hexdigest(), "current_bytes_verified"
    except OSError:
        return None, "unavailable_or_unreadable"


def inspect_relations(store, file_ids: list[int]) -> dict:
    from .file_search import file_record

    if not 1 <= len(file_ids) <= 30 or any(type(i) is not int for i in file_ids):
        raise ValueError("Compare between 1 and 30 indexed files.")
    records = [file_record(store, i) for i in dict.fromkeys(file_ids)]
    budget = {"bytes": 64 * 1024 * 1024, "deadline": time.monotonic() + 5}
    observations = []
    for row in records:
        digest, state = stable_hash(row["path"], budget)
        observations.append({"id": row["id"], "sha256": digest, "state": state})
    groups = {}
    for item in observations:
        if item["sha256"]:
            groups.setdefault(item["sha256"], []).append(item["id"])
    paths = {row["id"]: row["path"] for row in records}
    exact = [ids for ids in groups.values() if len({paths[i] for i in ids}) > 1]
    families = {}
    for row in records:
        key = revision_key(row["path"])
        if len(key) >= 5:
            families.setdefault((row["project_id"], key), []).append(row["id"])
    possible = []
    exact_sets = [set(g) for g in exact]
    for (_, key), ids in families.items():
        if len(ids) > 1 and not any(set(ids) <= g for g in exact_sets):
            possible.append(
                {
                    "label": key,
                    "file_ids": ids,
                    "basis": "similar_filename_within_same_indexed_project",
                    "status": "possible_versions_not_verified_lineage",
                    "recommended_version": None,
                }
            )
    return {
        "exact_duplicate_groups": exact,
        "possible_revision_families": possible,
        "observations": observations,
        "scope": "selected_search_results_only",
        "exhaustive": False,
        "notice": "Exact copies were byte-checked during this request. Possible versions are filename hints, "
        "not proven history; no latest or authoritative version is selected. Originals remain unchanged.",
    }
