"""Expand an indexed evidence handle into a bounded, read-only file window."""
from __future__ import annotations

import json

from .documents import cite, legacy_locator
from .retrieve import tokens
from .source_freshness import check_source
from .storage import Store


def expand_evidence(store: Store, chunk_id: int, *, project: str, before: int = 1,
                    after: int = 1, max_tokens: int = 2000,
                    expected_file_hash: str | None = None) -> dict:
    """Return adjacent indexed chunks with an honest window-completeness receipt.

    The exact project and optional indexed file hash bind the handle. Disk source
    freshness is observed once, never substituted for indexed text or used to
    assert semantic freshness. The complete JSON uses a characters/4 estimate.
    Unavoidably oversized fixed metadata raises instead of corrupting citations.
    """
    if not isinstance(project, str) or not project.strip():
        raise ValueError("An exact indexed project name is required")
    if not isinstance(chunk_id, int) or isinstance(chunk_id, bool) or chunk_id <= 0:
        raise ValueError("chunk_id must be a positive integer")
    for name, value in (("before", before), ("after", after)):
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 5:
            raise ValueError(f"{name} must be an integer in 0..5")
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or not 500 <= max_tokens <= 20000:
        raise ValueError("max_tokens must be an integer in 500..20000")

    # Never inherit WAL setup, migrations, or commits from a writable caller.
    readonly = Store(store.path, read_only=True)
    with readonly.cursor() as db:
        db.execute("BEGIN")
        anchor = db.execute(
            "SELECT ch.id,ch.file_id,ch.ordinal,f.path,f.hash,p.id project_id,p.name,p.path project_path "
            "FROM chunks ch JOIN files f ON f.id=ch.file_id JOIN projects p ON p.id=f.project_id "
            "WHERE ch.id=? AND p.name=?", (chunk_id, project)).fetchone()
        if anchor is None:
            raise ValueError("Evidence chunk not found in the requested indexed project")
        if expected_file_hash is not None and expected_file_hash != anchor["hash"]:
            raise ValueError("Stale evidence handle: indexed file hash differs from expected_file_hash")
        file_id = anchor["file_id"]
        order_value = anchor["ordinal"] if anchor["ordinal"] is not None else -9223372036854775808
        cols = ("SELECT ch.id,ch.file_id,ch.ordinal," + readonly.locator_sql() + " AS locator,"
                "substr(coalesce(ch.chunk_text,''),1,?) AS text,length(coalesce(ch.chunk_text,'')) AS text_chars "
                "FROM chunks ch WHERE ch.file_id=? ")
        previous = db.execute(cols + "AND (coalesce(ch.ordinal,-9223372036854775808),ch.id)<(?,?) "
                              "ORDER BY ch.ordinal DESC,ch.id DESC LIMIT ?",
                              (max_tokens * 4, file_id, order_value, chunk_id, before)).fetchall()
        following = db.execute(cols + "AND (coalesce(ch.ordinal,-9223372036854775808),ch.id)>(?,?) "
                               "ORDER BY ch.ordinal,ch.id LIMIT ?",
                               (max_tokens * 4, file_id, order_value, chunk_id, after)).fetchall()
        center = db.execute(cols + "AND ch.id=?", (max_tokens * 4, file_id, chunk_id)).fetchone()
        file_count = db.execute("SELECT count(*) FROM chunks WHERE file_id=?", (file_id,)).fetchone()[0]
        window = list(reversed(previous)) + [center] + list(following)

    freshness = check_source(anchor["path"], anchor["hash"], project_path=anchor["project_path"])
    # File provenance already carries the source path. Avoid duplicating long paths.
    freshness = {key: value for key, value in freshness.items() if key not in ("path", "resolved_path")}
    chunks = []
    original_chars = {}
    positions = {}
    for position, row in enumerate(window):
        original_chars[row["id"]] = row["text_chars"]
        positions[row["id"]] = position
        locator = row["locator"] or legacy_locator(anchor["path"], row["text"])
        chunks.append({"chunk_id": row["id"], "file_id": file_id, "project": project,
                       "ordinal": row["ordinal"], "cite": cite(anchor["path"], locator),
                       "locator_source": "stored" if row["locator"] else "legacy_inferred",
                       "text": row["text"], "text_truncated": len(row["text"]) < row["text_chars"],
                       "omitted_chars": row["text_chars"] - len(row["text"])})
    total_chars = sum(original_chars.values())
    anchor_position = positions[chunk_id]
    packet = {"project": project, "file": {"id": file_id, "path": anchor["path"], "indexed_hash": anchor["hash"]},
              "anchor_chunk_id": chunk_id, "text_origin": "indexed_snapshot", "source_freshness": freshness,
              "chunks": chunks, "receipt": {}, "token_estimator": "characters/4", "estimated_tokens": 0}

    def refresh():
        omitted_count = len(window) - len(chunks)
        truncated = any(item["text_truncated"] for item in chunks)
        packet["receipt"] = {
            "scope": "file_window", "requested_before": before, "requested_after": after,
            "requested_window_count": len(window), "returned_count": len(chunks), "omitted_count": omitted_count,
            "text_truncated": truncated, "omitted_chars": total_chars - sum(len(item["text"]) for item in chunks),
            "complete_within_requested_window": omitted_count == 0 and not truncated,
            "covers_entire_file": len(window) == file_count and omitted_count == 0 and not truncated,
        }
        # Include the estimate's own serialized digits in the fixed point.
        while packet["estimated_tokens"] != tokens(json.dumps(packet)):
            packet["estimated_tokens"] = tokens(json.dumps(packet))

    while True:
        refresh()
        if packet["estimated_tokens"] <= max_tokens:
            return packet
        neighbors = [item for item in chunks if item["chunk_id"] != chunk_id]
        if neighbors:
            victim = max(neighbors, key=lambda item: (abs(positions[item["chunk_id"]] - anchor_position),
                                                      positions[item["chunk_id"]]))
            chunks.remove(victim)
        elif chunks[0]["text"]:
            item = chunks[0]
            item["text"] = item["text"][:len(item["text"]) // 2]
            item["text_truncated"] = True
            item["omitted_chars"] = original_chars[chunk_id] - len(item["text"])
        else:
            raise ValueError("Budget too small for fixed evidence metadata; increase max_tokens")
