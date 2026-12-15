"""The graph store: one SQLite file holding projects, files, chunks, skills, edges + an FTS5 index.
Local-first, zero servers. The same design that scaled to >1M chunks in the engine Cartograph is
distilled from — but with a clean, dependency-free schema anyone can inspect."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE, path TEXT, field TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS project_retention (
    project_id INTEGER PRIMARY KEY REFERENCES projects(id),
    origin TEXT NOT NULL,
    protected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY, project_id INTEGER, path TEXT, ext TEXT, hash TEXT,
    UNIQUE(project_id, path)
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY, file_id INTEGER, chunk_text TEXT, ordinal INTEGER
);
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY, src_id INTEGER, relation TEXT, dst_id INTEGER, metadata TEXT,
    UNIQUE(src_id, relation, dst_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    chunk_text, content='chunks', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, chunk_text) VALUES (new.id, new.chunk_text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, chunk_text) VALUES ('delete', old.id, old.chunk_text);
END;
CREATE INDEX IF NOT EXISTS idx_files_project ON files(project_id);
CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file_id);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_id, relation);
"""

# Deterministic entities + their evidence (see entities.py). Separate so read-only callers can check for it.
ENTITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, UNIQUE(kind, name)
);
CREATE TABLE IF NOT EXISTS mentions (
    entity_id INTEGER NOT NULL, file_id INTEGER NOT NULL, relation TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0, evidence_chunk INTEGER, confidence REAL, extractor TEXT,
    first_seen REAL, last_seen REAL,
    PRIMARY KEY (entity_id, file_id, relation)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_mentions_file ON mentions(file_id);
"""

# Temporal agent memory (see memory.py): rows are never overwritten, only closed by valid_to/superseded_by.
MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, project_id INTEGER,
    source TEXT, session TEXT, anchors TEXT, tags TEXT, confidence REAL DEFAULT 1.0,
    created_at REAL NOT NULL, valid_from REAL NOT NULL, valid_to REAL, superseded_by INTEGER, reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_memories_project ON memories(project_id, valid_to);
CREATE INDEX IF NOT EXISTS idx_memories_session ON memories(source, session);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text, tags, content='memories', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, text, tags) VALUES (new.id, new.text, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text, tags) VALUES ('delete', old.id, old.text, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text, tags ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, text, tags) VALUES ('delete', old.id, old.text, old.tags);
    INSERT INTO memories_fts(rowid, text, tags) VALUES (new.id, new.text, new.tags);
END;
"""

# Columns added after v1. Existing graphs gain them in place (ADD COLUMN is O(1) in SQLite); NULL means
# "not recorded yet" and every reader treats it that way.
MIGRATIONS = {
    "files": (("size", "INTEGER"), ("mtime", "REAL")),
    "chunks": (("locator", "TEXT"),),
}


def _migrate(c: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


class Store:
    def __init__(self, path: str | Path, read_only: bool = False, *, initialize: bool = True, respect_exclusions: bool = True) -> None:
        self.path = Path(path)
        self.read_only = read_only
        self.respect_exclusions = respect_exclusions
        if not initialize and not self.path.is_file():
            raise FileNotFoundError("Existing graph required when initialization is disabled")
        if not read_only and initialize:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.cursor() as c:
                c.executescript(SCHEMA)
                c.executescript(ENTITY_SCHEMA)
                c.executescript(MEMORY_SCHEMA)
                _migrate(c)

    @contextmanager
    def cursor(self) -> Iterator[sqlite3.Connection]:
        if self.read_only:
            conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=30)
        else:
            conn = sqlite3.connect(self.path, timeout=30)
            conn.execute("PRAGMA journal_mode=WAL")
        conn.row_factory = sqlite3.Row
        try:
            if self.read_only and self.respect_exclusions:
                from .source_library import install_context_views
                install_context_views(conn, self.path)
                conn.commit()  # Finish temp-table setup before callers start a read transaction.
            yield conn
            if not self.read_only:
                conn.commit()
        finally:
            conn.close()

    # ---- writes ----
    def upsert_project(self, name: str, path: str, field: str = "") -> int:
        with self.cursor() as c:
            c.execute("INSERT OR IGNORE INTO projects(name, path, field) VALUES(?,?,?)", (name, path, field))
            c.execute("UPDATE projects SET path=? WHERE name=? AND path IS NOT ?", (path, name, path))
            if field:
                c.execute("UPDATE projects SET field=? WHERE name=? AND (field='' OR field IS NULL)", (field, name))
            return c.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()[0]

    def file_state(self, project_id: int, path: str) -> dict | None:
        """The stored fingerprint of a file (hash, size, mtime), or None if it was never ingested."""
        with self.cursor() as c:
            row = c.execute("SELECT * FROM files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
        return dict(row) if row else None

    def upsert_file(self, project_id: int, path: str, ext: str, hash_: str,
                    size: int | None = None, mtime: float | None = None) -> int | None:
        """Insert or update a file row. Returns the file id when its chunks must be (re)written, or None
        when the content is unchanged (its size/mtime are refreshed so the next run can skip reading it)."""
        with self.cursor() as c:
            row = c.execute("SELECT id, hash FROM files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
            if row and row["hash"] == hash_:
                if size is not None:
                    c.execute("UPDATE files SET size=?, mtime=? WHERE id=?", (size, mtime, row["id"]))
                return None  # unchanged -> skip
            if row:
                c.execute("DELETE FROM chunks WHERE file_id=?", (row["id"],))
                c.execute("UPDATE files SET hash=?, size=?, mtime=? WHERE id=?", (hash_, size, mtime, row["id"]))
                return row["id"]
            cur = c.execute("INSERT INTO files(project_id, path, ext, hash, size, mtime) VALUES(?,?,?,?,?,?)",
                            (project_id, path, ext, hash_, size, mtime))
            return cur.lastrowid

    def replace_file_content(self, project_id: int, path: str, ext: str, hash_: str,
                             texts: list[str], locators: list[str] | None = None,
                             size: int | None = None, mtime: float | None = None) -> int | None:
        """Atomically publish extracted content, retaining previous evidence in append-only history.

        Empty extraction is never a successful replacement. Existing public append/upsert APIs
        remain available for callers that deliberately manage their own content lifecycle.
        """
        if not texts or not any(t.strip() for t in texts):
            raise ValueError("Empty extraction must not replace stored content")
        locs = locators if locators is not None else [None] * len(texts)
        if len(locs) != len(texts):
            raise ValueError("Each chunk must have a matching locator")
        for value in [path, ext, hash_, *texts, *locs]:
            if value is not None:
                value.encode("utf-8")  # validate before opening a write transaction
        with self.cursor() as c:
            c.execute("BEGIN IMMEDIATE")
            if project_id in self._protected_projects(c):
                raise ValueError("Protected imported project cannot be replaced by filesystem ingestion")
            row = c.execute("SELECT * FROM files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
            old_chunks = [] if row is None else c.execute(
                "SELECT * FROM chunks WHERE file_id=? ORDER BY ordinal", (row["id"],)).fetchall()
            if row and row["hash"] == hash_ and old_chunks:
                if size is not None and (row["size"] != size or row["mtime"] != mtime):
                    c.execute("UPDATE files SET size=?,mtime=? WHERE id=?", (size, mtime, row["id"]))
                return None
            # Capture before deletion: SQLite otherwise reuses the highest deleted row IDs,
            # accidentally associating existing semantic vectors with different text.
            next_id = c.execute("SELECT COALESCE(MAX(id),0)+1 FROM chunks").fetchone()[0]
            if row:
                c.execute("CREATE TABLE IF NOT EXISTS file_content_history ("
                          "id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, "
                          "archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, payload TEXT NOT NULL)")
                for operation in ("UPDATE", "DELETE"):
                    c.execute(f"CREATE TRIGGER IF NOT EXISTS file_content_history_no_{operation.lower()} "
                              f"BEFORE {operation} ON file_content_history BEGIN "
                              "SELECT RAISE(ABORT,'file content history is append-only'); END")
                mentions = c.execute("SELECT * FROM mentions WHERE file_id=?", (row["id"],)).fetchall()
                payload = json.dumps({"file": dict(row), "chunks": [dict(r) for r in old_chunks],
                                      "mentions": [dict(r) for r in mentions]}, ensure_ascii=True)
                c.execute("INSERT INTO file_content_history(file_id,payload) VALUES(?,?)", (row["id"], payload))
                fid = row["id"]
                c.execute("DELETE FROM chunks WHERE file_id=?", (fid,))
                # record_file reconciles mentions after publication, preserving first_seen for
                # continuing facts. The snapshot retains their previous chunk evidence.
                c.execute("UPDATE files SET ext=?,hash=?,size=?,mtime=? WHERE id=?", (ext, hash_, size, mtime, fid))
            else:
                fid = c.execute("INSERT INTO files(project_id,path,ext,hash,size,mtime) VALUES(?,?,?,?,?,?)",
                                (project_id, path, ext, hash_, size, mtime)).lastrowid
            c.executemany("INSERT INTO chunks(id,file_id,chunk_text,ordinal,locator) VALUES(?,?,?,?,?)",
                          [(next_id + i, fid, t, i, loc or None) for i, (t, loc) in enumerate(zip(texts, locs))])
            return fid

    def ensure_file(self, project_id: int, path: str, ext: str = "screen") -> int:
        """Get-or-create a file row WITHOUT touching its chunks (unlike upsert_file, which replaces on
        hash change). Used by the vision pipeline to append screen-activity chunks to a daily 'file'."""
        with self.cursor() as c:
            row = c.execute("SELECT id FROM files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
            if row:
                return row["id"]
            cur = c.execute("INSERT INTO files(project_id, path, ext, hash) VALUES(?,?,?,?)",
                            (project_id, path, ext, "live"))
            return cur.lastrowid

    def recent_chunks(self, project_id: int, limit: int = 5) -> list[dict]:
        """Most-recently-inserted chunks for a project (highest chunk id = newest). For live context."""
        with self.cursor() as c:
            return [dict(r) for r in c.execute(
                "SELECT ch.id AS chunk_id, ch.chunk_text, f.path AS file_path FROM chunks ch "
                "JOIN files f ON f.id = ch.file_id WHERE f.project_id=? ORDER BY ch.id DESC LIMIT ?",
                (project_id, limit)).fetchall()]

    def project_id_at(self, name: str, path: str) -> int | None:
        with self.cursor() as c:
            row = c.execute("SELECT id FROM projects WHERE name=? AND path=?", (name, path)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _protected_projects(connection: sqlite3.Connection) -> set[int]:
        """Legacy imported names remain safe even before retention metadata is migrated."""
        protected = {row[0] for row in connection.execute(
            "SELECT id FROM projects WHERE name GLOB 'SP Laptop |*' OR name GLOB 'SP Laptop Recovery |*'")}
        if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_retention'").fetchone():
            protected.update(row[0] for row in connection.execute(
                "SELECT r.project_id FROM project_retention r JOIN projects p ON p.id=r.project_id"))
        return protected

    def protected_project_ids(self) -> set[int]:
        """Read import protections without creating tables or migrating an older graph."""
        with Store(self.path, read_only=True).cursor() as connection:
            return self._protected_projects(connection)

    def protect_project(self, project_id: int, origin: str) -> None:
        """Keep imported/snapshot evidence out of filesystem pruning; registration is idempotent."""
        if self.read_only:
            raise sqlite3.OperationalError("Cannot register project retention on a read-only graph")
        if not isinstance(origin, str) or not origin.strip():
            raise ValueError("A nonempty import origin is required")
        with self.cursor() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None:
                raise ValueError("Cannot protect a project that does not exist")
            connection.execute(
                "INSERT INTO project_retention(project_id,origin) VALUES(?,?) "
                "ON CONFLICT(project_id) DO UPDATE SET origin=excluded.origin", (project_id, origin.strip()))

    def prune_files(self, project_id: int, keep_paths: set[str]) -> int:
        """Delete a project's ingested files that are not in `keep_paths` (deleted from disk, now ignored,
        or now part of a sub-project), with their chunks and mentions. Screen-capture files are kept."""
        from .source_library import excluded_paths
        keep_paths = keep_paths | excluded_paths(self.path)
        with self.cursor() as c:
            c.execute("BEGIN IMMEDIATE")
            if project_id in self._protected_projects(c):
                return 0
            rows = c.execute("SELECT id, path FROM files WHERE project_id=? AND ext != 'screen'",
                             (project_id,)).fetchall()
            stale = [r["id"] for r in rows if r["path"] not in keep_paths]
            for i in range(0, len(stale), 500):
                ids = stale[i:i + 500]
                ph = ",".join("?" * len(ids))
                c.execute(f"DELETE FROM chunks WHERE file_id IN ({ph})", ids)
                c.execute(f"DELETE FROM mentions WHERE file_id IN ({ph})", ids)
                c.execute(f"DELETE FROM files WHERE id IN ({ph})", ids)
        return len(stale)

    def delete_project(self, project_id: int, *, allow_protected: bool = False) -> None:
        """Remove a project and its evidence. Imports require an explicit deletion override."""
        with self.cursor() as c:
            c.execute("BEGIN IMMEDIATE")
            if allow_protected is not True and project_id in self._protected_projects(c):
                raise ValueError("Protected imported project; explicit allow_protected=True is required to delete it")
            c.execute("DELETE FROM chunks WHERE file_id IN (SELECT id FROM files WHERE project_id=?)", (project_id,))
            c.execute("DELETE FROM mentions WHERE file_id IN (SELECT id FROM files WHERE project_id=?)", (project_id,))
            c.execute("DELETE FROM files WHERE project_id=?", (project_id,))
            c.execute("DELETE FROM edges WHERE src_id=? OR dst_id=?", (project_id, project_id))
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_retention'").fetchone():
                c.execute("DELETE FROM project_retention WHERE project_id=?", (project_id,))
            c.execute("DELETE FROM projects WHERE id=?", (project_id,))

    @staticmethod
    def _under(path: str, root: str) -> bool:
        """Separator- and case-correct 'path is root or inside root' (works on Windows and POSIX)."""
        import os
        a = os.path.normcase(os.path.normpath(path))
        b = os.path.normcase(os.path.normpath(root))
        return a == b or a.startswith(b.rstrip(os.sep) + os.sep)

    def prune_projects_under(self, root: str, keep_paths: set[str]) -> int:
        """Delete projects stored at or under `root` whose folder is no longer a discovered project
        (e.g. an old whole-folder blob after project discovery got finer). Returns how many were removed."""
        import os
        keep = {os.path.normcase(os.path.normpath(k)) for k in keep_paths}
        with self.cursor() as c:
            rows = c.execute("SELECT id, path FROM projects WHERE path IS NOT NULL AND path != ''").fetchall()
        protected = self.protected_project_ids()
        from .source_library import excluded_project_ids
        protected |= excluded_project_ids(self.path)
        stale = [r["id"] for r in rows if self._under(r["path"], root)
                 and os.path.normcase(os.path.normpath(r["path"])) not in keep and r["id"] not in protected]
        for pid in stale:
            self.delete_project(pid)
        return len(stale)

    def prune_outside(self, roots: list[str], keep_names: set[str] | None = None) -> int:
        """Delete projects whose folder is not under any configured root (left over from an old config or
        a folder that was moved away). Projects named in `keep_names` (e.g. live screen activity) stay."""
        keep_names = keep_names or set()
        with self.cursor() as c:
            rows = c.execute("SELECT id, name, path FROM projects").fetchall()
        protected = self.protected_project_ids()
        from .source_library import excluded_project_ids
        protected |= excluded_project_ids(self.path)
        stale = [r["id"] for r in rows
                 if r["name"] not in keep_names and r["path"]
                 and not any(self._under(r["path"], root) for root in roots) and r["id"] not in protected]
        for pid in stale:
            self.delete_project(pid)
        return len(stale)

    def project_id_by_name(self, name: str) -> int | None:
        with self.cursor() as c:
            row = c.execute("SELECT id FROM projects WHERE name=?", (name,)).fetchone()
            return row["id"] if row else None

    def add_chunks(self, file_id: int, texts: list[str], locators: list[str] | None = None) -> int:
        """Append chunks; `locators` (same length) say where each came from: `L12-40`, `p.3`, `slide 2`."""
        locs = locators if locators is not None else [None] * len(texts)
        with self.cursor() as c:
            c.executemany("INSERT INTO chunks(file_id, chunk_text, ordinal, locator) VALUES(?,?,?,?)",
                          [(file_id, t, i, loc or None) for i, (t, loc) in enumerate(zip(texts, locs))])
        return len(texts)

    def has_column(self, table: str, column: str) -> bool:
        """Whether an (older, possibly read-only) graph already has a migrated column."""
        cache = self.__dict__.setdefault("_cols", {})
        if table not in cache:
            with self.cursor() as c:
                cache[table] = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        return column in cache[table]

    def has_table(self, table: str) -> bool:
        cache = self.__dict__.setdefault("_tables", {})
        if table not in cache:
            with self.cursor() as c:
                cache[table] = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                         (table,)).fetchone() is not None
        return cache[table]

    def locator_sql(self, alias: str = "ch") -> str:
        return f"{alias}.locator" if self.has_column("chunks", "locator") else "NULL"

    def add_edge(self, src_id: int, relation: str, dst_id: int, metadata: str = "") -> None:
        with self.cursor() as c:
            c.execute("INSERT OR IGNORE INTO edges(src_id, relation, dst_id, metadata) VALUES(?,?,?,?)",
                      (src_id, relation, dst_id, metadata))

    def upsert_skill(self, name: str) -> int:
        with self.cursor() as c:
            c.execute("INSERT OR IGNORE INTO skills(name) VALUES(?)", (name,))
            return c.execute("SELECT id FROM skills WHERE name=?", (name,)).fetchone()[0]

    # ---- reads ----
    def search_chunks(self, fts_query: str, limit: int = 20, project_id: int | None = None) -> list[dict]:
        cols = (f"SELECT ch.id AS chunk_id, ch.chunk_text, {self.locator_sql()} AS locator, f.path AS file_path, "
                "p.name AS project_name, p.id AS project_id, hit.score AS score FROM ")
        joins = ("JOIN chunks ch ON ch.id = hit.rowid JOIN files f ON f.id = ch.file_id "
                 "LEFT JOIN projects p ON p.id = f.project_id ")
        if project_id is None:
            # Rank inside the FTS table first: joining before ORDER BY rank makes SQLite join every match.
            base = (cols + "(SELECT rowid, rank AS score FROM chunks_fts WHERE chunks_fts MATCH ? "
                    "ORDER BY rank LIMIT ?) hit " + joins + "ORDER BY hit.score")
            params: list[Any] = [fts_query, limit]
        else:
            # Unary + prevents FTS5 from reopening MATCH once per scoped rowid.
            # Rank only the filtered matches; ORDER BY rank would sort the global
            # match set before applying the project filter on large imported graphs.
            base = (cols + "(SELECT rowid, bm25(chunks_fts) AS score FROM chunks_fts WHERE chunks_fts MATCH ? AND +rowid IN "
                    "(SELECT c2.id FROM chunks c2 JOIN files f2 ON f2.id = c2.file_id WHERE f2.project_id = ?) "
                    "ORDER BY score LIMIT ?) hit " + joins + "ORDER BY hit.score")
            params = [fts_query, project_id, limit]
        with self.cursor() as c:
            return [dict(r) for r in c.execute(base, params).fetchall()]

    def stats(self) -> dict[str, int]:
        out = {}
        with self.cursor() as c:
            for t in ("projects", "files", "chunks", "skills", "edges"):
                try:
                    out[t] = c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                except sqlite3.Error:
                    out[t] = 0
        return out

    def graph_sample(self, max_nodes: int = 300) -> dict[str, list]:
        """Project graph for the visualizer: project nodes + shared-skill / relation edges."""
        nodes, edges = [], []
        with self.cursor() as c:
            for r in c.execute("SELECT p.id, p.name, p.field, "
                               "(SELECT count(*) FROM files f WHERE f.project_id=p.id) nf "
                               "FROM projects p LIMIT ?", (max_nodes,)).fetchall():
                d = dict(r)
                nodes.append({"id": f"p{d['id']}", "label": d["name"], "field": d["field"] or "",
                              "size": min(40, 8 + (d["nf"] or 0) // 5), "kind": "project"})
            pid = {n["id"] for n in nodes}
            for r in c.execute("SELECT src_id, relation, dst_id, metadata FROM edges WHERE relation IN "
                               "('PROJECT_RELATED_TO_PROJECT', 'PROJECT_SHARES_ENTITY') LIMIT 4000").fetchall():
                s, d = f"p{r['src_id']}", f"p{r['dst_id']}"
                if s in pid and d in pid:
                    try:
                        meta = json.loads(r["metadata"] or "{}")
                    except ValueError:
                        meta = {}
                    e = {"source": s, "target": d, "relation": r["relation"],
                         "weight": float(meta.get("score") or meta.get("weight") or 1.0)}
                    if meta.get("via"):
                        e["via"] = meta["via"][:5]
                    edges.append(e)
        return {"nodes": nodes, "edges": edges}
