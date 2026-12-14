"""Read-only import integrity gates for unattended maintenance."""
from __future__ import annotations

import hashlib
import json

from .storage import Store


def import_inventory(store: Store) -> dict:
    """Fail closed on stale import receipts; return protected corpus counts for comparison."""
    protected = store.protected_project_ids()
    with Store(store.path, read_only=True).cursor() as db:
        if store.has_table("project_retention"):
            missing = db.execute("SELECT count(*) FROM project_retention r LEFT JOIN projects p "
                                 "ON p.id=r.project_id WHERE p.id IS NULL").fetchone()[0]
            if missing:
                raise ValueError("Protected imported projects are missing; repair before maintenance")
        if store.has_table("sp_imports"):
            packs = {r[0] for r in db.execute("SELECT pack FROM sp_imports")}
            for pack, prefix in (("sp-laptop-2026-12-04-v1", "SP Laptop |*"),
                                 ("sp-laptop-recovery-v2", "SP Laptop Recovery |*")):
                if pack in packs:
                    n = db.execute("SELECT count(*) FROM chunks c JOIN files f ON f.id=c.file_id "
                                   "JOIN projects p ON p.id=f.project_id WHERE p.name GLOB ?", (prefix,)).fetchone()[0]
                    if not n:
                        raise ValueError(f"Stale import marker {pack}: imported evidence is absent")
        if store.has_table("sp_laptop_source"):
            orphaned = db.execute("SELECT count(*) FROM sp_laptop_source s LEFT JOIN files f "
                                  "ON f.id=s.file_id WHERE f.id IS NULL").fetchone()[0]
            if orphaned:
                raise ValueError("Orphaned SP provenance; reconcile before maintenance")
        inventory = {}
        for pid in sorted(protected):
            files = db.execute("SELECT count(*) FROM files WHERE project_id=?", (pid,)).fetchone()[0]
            chunks = db.execute("SELECT count(*) FROM chunks c JOIN files f ON f.id=c.file_id "
                                "WHERE f.project_id=?", (pid,)).fetchone()[0]
            mentions = db.execute("SELECT count(*) FROM mentions m JOIN files f ON f.id=m.file_id "
                                  "WHERE f.project_id=?", (pid,)).fetchone()[0]
            edges = [tuple(row) for row in db.execute(
                "SELECT src_id,relation,dst_id,metadata FROM edges WHERE src_id=? OR dst_id=? "
                "ORDER BY src_id,relation,dst_id", (pid, pid))]
            edge_hash = hashlib.sha256(json.dumps(edges).encode()).hexdigest()
            inventory[pid] = (files, chunks, mentions, edge_hash)
        return inventory


def assert_import_inventory(store: Store, before: dict) -> None:
    after = import_inventory(store)
    if any(after.get(pid) != counts for pid, counts in before.items()):
        raise ValueError("Protected import inventory changed; refusing to publish maintenance results")
