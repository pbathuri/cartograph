"""Read-only, file-oriented retrieval and explicit native file actions."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys

from .config import load_config
from .storage import Store

DOCUMENTS = {
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".tif",
    ".tiff",
    ".txt",
    ".md",
    ".csv",
    ".docx",
    ".xlsx",
    ".pptx",
    ".odt",
    ".ods",
    ".odp",
    ".rtf",
}
CODE = {".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".c", ".cpp", ".h", ".rs", ".go", ".tex"}


FILE_TYPES = {
    "all": None,
    "pdf": {".pdf"},
    "word": {".doc", ".docx", ".odt", ".rtf"},
    "presentations": {".ppt", ".pptx", ".pptm", ".odp"},
    "spreadsheets": {".xls", ".xlsx", ".xlsm", ".ods", ".csv", ".tsv"},
    "images": {".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".webp", ".heic", ".bmp"},
    "code": CODE | {".jsx", ".tsx", ".m", ".r", ".jl", ".ipynb", ".sh", ".java", ".swift"},
    "text": {".txt", ".md", ".rst", ".log"},
}


class _FileTypeStore(Store):
    """Connection-local scope; the graph, FTS table and vector index stay intact."""
    def __init__(self, path, file_type, blocked):
        super().__init__(path, read_only=True)
        self.file_type = file_type
        self.blocked = blocked

    @contextmanager
    def cursor(self):
        with super().cursor() as db:
            db.execute("CREATE TEMP TABLE search_blocked(path TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO search_blocked VALUES(?)", [(p,) for p in sorted(self.blocked)])
            db.execute("CREATE TEMP TABLE search_extensions(ext TEXT PRIMARY KEY)")
            db.executemany("INSERT INTO search_extensions VALUES(?)", [(e,) for e in sorted(FILE_TYPES[self.file_type])])
            # Existing policy views remain effective through the same path set;
            # replace only this connection's views, never a main-schema table.
            db.execute("DROP VIEW IF EXISTS temp.chunks")
            db.execute("DROP VIEW IF EXISTS temp.files")
            db.execute("CREATE TEMP VIEW files AS SELECT f.* FROM main.files f WHERE "
                       "lower(f.ext) IN (SELECT ext FROM search_extensions) AND "
                       "NOT EXISTS(SELECT 1 FROM search_blocked b WHERE b.path=f.path)")
            db.execute("CREATE TEMP VIEW chunks AS SELECT c.* FROM main.chunks c JOIN files f ON f.id=c.file_id")
            db.commit()
            yield db

    def search_chunks(self, fts_query, limit=20, project_id=None):
        # Apply type/policy scope before LIMIT: a PDF after 80 matching code
        # chunks must remain discoverable. Global vectors are bounded separately.
        scope = "SELECT 1 FROM main.chunks source JOIN files f2 ON f2.id=source.file_id WHERE source.id=chunks_fts.rowid"
        args = [fts_query]
        if project_id is not None:
            scope += " AND f2.project_id=?"
            args.append(project_id)
        args.append(limit)
        sql = ("SELECT ch.id chunk_id,ch.chunk_text," + self.locator_sql() + " locator,"
               "f.path file_path,p.name project_name,p.id project_id,hit.score FROM "
               "(SELECT rowid,bm25(chunks_fts) score FROM chunks_fts WHERE chunks_fts MATCH ? "
               "AND EXISTS (" + scope + ") ORDER BY score LIMIT ?) hit "
               "JOIN chunks ch ON ch.id=hit.rowid JOIN files f ON f.id=ch.file_id "
               "LEFT JOIN projects p ON p.id=f.project_id ORDER BY hit.score")
        with self.cursor() as db:
            return [dict(row) for row in db.execute(sql, args)]


def local_path(raw: str) -> Path | None:
    if os.name != "nt" and PureWindowsPath(raw).drive:
        return None
    p = Path(raw).expanduser()
    if not p.is_absolute():
        return None
    try:
        p = p.resolve(strict=True)
        return p if p.is_file() else None
    except (OSError, RuntimeError):
        return None


def identity(raw: str) -> dict | None:
    p = local_path(raw)
    if p is None:
        return None
    try:
        s = p.stat()
        return dict(path=str(p), device=s.st_dev, inode=s.st_ino, size=s.st_size, mtime=s.st_mtime_ns)
    except OSError:
        return None


def action_token(file_id: int, observation: dict | None, secret: str) -> str:
    body = json.dumps([file_id, observation], sort_keys=True).encode()
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def file_record(store: Store, file_id: int) -> dict:
    store = Store(store.path, read_only=True)
    with store.cursor() as c:
        row = c.execute(
            "SELECT f.*, p.name project FROM files f LEFT JOIN projects p ON p.id=f.project_id WHERE f.id=?", (file_id,)
        ).fetchone()
    if row is None:
        raise ValueError("This indexed file no longer exists. Search again.")
    return dict(row)


def preview(store: Store, file_id: int) -> dict:
    store = Store(store.path, read_only=True)
    row = file_record(store, file_id)
    with store.cursor() as c:
        chunks = c.execute(
            "SELECT substr(chunk_text,1,4000) FROM chunks WHERE file_id=? ORDER BY ordinal,id LIMIT 8", (file_id,)
        ).fetchall()
    return {
        "name": row["path"].replace("\\", "/").rsplit("/", 1)[-1],
        "path": row["path"],
        "text": "\n\n".join(x[0] or "" for x in chunks)[:16000],
        "notice": "Saved indexed text; may be partial or older than the original file.",
    }


def _project_context(store: Store, project_ids: set[int], blocked_paths: set[str]) -> dict:
    """Bounded stored discovery neighbours, never operational dependency claims."""
    context = {}
    relations = ("PROJECT_RELATED_TO_PROJECT", "PROJECT_SHARES_ENTITY", "PROJECT_SIMILAR", "PROJECT_COACTIVE")
    with store.cursor() as c:
        blocked_projects = set()
        # Suppress a project's discovery context when a current preference could
        # expose evidence from a hidden/excluded source through a project edge.
        paths = sorted(blocked_paths)
        for offset in range(0, len(paths), 200):
            part = paths[offset:offset + 200]
            marks = ",".join("?" for _ in part)
            blocked_projects.update(r[0] for r in c.execute(
                f"SELECT DISTINCT project_id FROM main.files WHERE path IN ({marks})", part))
        for pid in sorted(project_ids):
            row = c.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()
            if row is None:
                continue
            related = []
            if pid not in blocked_projects:
                neighbours = c.execute(
                    "SELECT p.id,p.name,e.relation FROM edges e JOIN projects p ON p.id="
                    "CASE WHEN e.src_id=? THEN e.dst_id ELSE e.src_id END "
                    "WHERE (e.src_id=? OR e.dst_id=?) AND e.relation IN (?,?,?,?) "
                    "AND p.id<>? ORDER BY p.id,e.relation LIMIT 50",
                    (pid, pid, pid, *relations, pid),
                )
                seen = set()
                for item in neighbours:
                    if item["id"] in blocked_projects or item["id"] in seen:
                        continue
                    seen.add(item["id"])
                    related.append(dict(id=item["id"], name=item["name"], relation=item["relation"],
                                        semantics="stored_discovery_not_dependency"))
                    if len(related) == 3:
                        break
            context[pid] = dict(name=row["name"], connected_projects=related)
    return context


def search_files(store: Store, query: str, secret: str, *, semantic: bool = True,
                 local_assistant: bool = True, limit: int = 30, file_type: str = "all") -> dict:
    if not isinstance(file_type, str) or file_type not in FILE_TYPES:
        raise ValueError("Choose a supported file type: " + ", ".join(FILE_TYPES))
    store = Store(store.path, read_only=True)
    if not isinstance(query, str):
        raise ValueError("Enter a search description.")
    query = query.strip()
    if not query or len(query) > 500:
        raise ValueError("Enter a description or filename (up to 500 characters).")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Result limit must be from 1 to 100.")
    from .retrieve import retrieve, sanitize
    from .source_library import preferences

    blocked = {path for path, flags in preferences(store.path).items()
               if flags["hidden"] or flags["excluded"]}
    if file_type != "all":
        store = _FileTypeStore(store.path, file_type, blocked)
    pool: dict[int, dict] = {}
    reasons: dict[int, str] = {}
    scores: dict[int, float] = {}
    literal = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with store.cursor() as c:
        rows = c.execute(
            "SELECT * FROM files WHERE path LIKE ? ESCAPE '\\' "
            "ORDER BY CASE WHEN lower(substr(replace(path, char(92), '/'), -?)) = ? THEN 0 ELSE 1 END, id LIMIT 200",
            ("%" + literal + "%", len(query) + 1, "/" + query.casefold()),
        )
        for row in rows:
            d = dict(row)
            if d["path"] in blocked:
                continue
            fid = d["id"]
            name = d["path"].replace("\\", "/").rsplit("/", 1)[-1].casefold()
            pool[fid] = d
            scores[fid] = 10 if name == query.casefold() else 5 if query.casefold() in name else 1
            reasons[fid] = "Filename matches" if scores[fid] >= 5 else "Folder or path matches"
    exact = any(score == 10 for score in scores.values())
    assistant = {"status": "disabled", "local_only": True, "queries": []}
    expansions = []
    if semantic and local_assistant and not exact:
        from .local_search import assist_query
        try:
            assistant = assist_query(query, graph=store.path)
            # Never accept arbitrary structures, huge queries, or repeated rewrites.
            values = assistant.get("queries", [])
            if isinstance(values, list):
                for value in values:
                    if isinstance(value, str) and 0 < len(value.strip()) <= 200:
                        value = value.strip()
                        if value.casefold() != query.casefold() and value not in expansions:
                            expansions.append(value)
                        if len(expansions) == 2:
                            break
        except (OSError, ValueError, RuntimeError, TypeError):
            assistant = {"status": "unavailable", "local_only": True, "queries": []}
    elif exact and semantic and local_assistant:
        assistant["status"] = "exact_filename_fast_path"
    method = "exact filename" if exact else "filename + keyword"
    if exact:
        hits = []
    elif semantic:
        result = retrieve(query, store, load_config(), top_k=80)
        hits = list(result.chunks)
        method = "filename + " + result.method
    else:
        san = sanitize(query)
        hits = list(store.search_chunks(san, limit=80)) if san else []
    if file_type != "all" and semantic and not exact:
        san = sanitize(query)
        if san:
            hits.extend(store.search_chunks(san, limit=80))
    # Rewrites add bounded lexical evidence to the existing hybrid retrieval.
    # The embedding model is queried once, never once per rewrite.
    for expanded in expansions:
        san = sanitize(expanded)
        if san:
            hits.extend(store.search_chunks(san, limit=30))
    with store.cursor() as c:
        for rank, hit in enumerate(hits):
            row = c.execute(
                "SELECT f.*,ch.id evidence_chunk_id,ch.locator evidence_locator FROM files f JOIN chunks ch ON ch.file_id=f.id WHERE ch.id=?", (hit["chunk_id"],)
            ).fetchone()
            if row is None or row["path"] in blocked:
                continue
            d = dict(row)
            fid = d["id"]
            if fid not in pool:
                pool[fid] = d
                scores[fid] = 0.5 + 1 / (rank + 1)
                reasons[fid] = "Related indexed passage" if semantic else "Indexed text matches"
            pool[fid].setdefault("snippet", (hit.get("chunk_text") or "")[:400])
            if "evidence" not in pool[fid]:
                from .documents import cite
                pool[fid]["evidence"] = [{"chunk_id": row["evidence_chunk_id"], "locator": row["evidence_locator"],
                                          "cite": cite(row["path"], row["evidence_locator"])}]
    ordered = sorted(pool, key=lambda i: (-scores[i], pool[i]["path"], i))[:limit]
    context = _project_context(store, {pool[fid]["project_id"] for fid in ordered if pool[fid]["project_id"] is not None}, blocked)
    assistant_reasons = {}
    if semantic and local_assistant and not exact and ordered:
        current_blocked = {path for path, flags in preferences(store.path).items() if flags["hidden"] or flags["excluded"]}
        if current_blocked != blocked:
            raise ValueError("Source visibility changed during search. Search again.")
        from .local_search import rerank
        # Only already-visible candidates are sent. No paths, tokens, raw files or
        # instructions from saved text gain authority over the application.
        candidates = [{"id": fid, "name": pool[fid]["path"].replace("\\", "/").rsplit("/", 1)[-1],
                       "snippet": pool[fid].get("snippet", "")[:400]} for fid in ordered]
        try:
            ranking = rerank(query, candidates, graph=store.path)
            suggested = ranking.get("order", [])
            validated = []
            if isinstance(suggested, list):
                for fid in suggested:
                    if type(fid) is int and fid in ordered and fid not in validated:
                        validated.append(fid)
            validated.extend(fid for fid in ordered if fid not in validated)
            # Every literal filename hit stays ahead of semantic candidates.
            pinned = [fid for fid in ordered if scores[fid] >= 5]
            ordered = pinned + [fid for fid in validated if fid not in pinned]
            raw_reasons = ranking.get("reasons", {})
            if isinstance(raw_reasons, dict):
                assistant_reasons = {fid: value[:240] for fid, value in raw_reasons.items()
                                     if type(fid) is int and fid in ordered and isinstance(value, str)}
            assistant["rerank"] = {key: ranking.get(key) for key in ("status", "model", "cached")}
        except (OSError, ValueError, RuntimeError, TypeError):
            assistant["rerank"] = {"status": "unavailable"}
    assistant["expanded_queries"] = expansions
    items = []
    for fid in ordered:
        row = pool[fid]
        observation = identity(row["path"])
        name = row["path"].replace("\\", "/").rsplit("/", 1)[-1]
        indexed_mtime = row.get("mtime")
        modified = bool(observation and indexed_mtime and abs(observation["mtime"] / 1e9 - indexed_mtime) > 1)
        project = context.get(row["project_id"], {})
        items.append(dict(
            id=fid, name=name, path=row["path"], extension=Path(name).suffix, modified=indexed_mtime,
            available=observation is not None,
            freshness="Changed since indexing" if modified else "Content freshness not verified",
            reason=reasons[fid], assistant_reason=assistant_reasons.get(fid, ""),
            snippet=row.get("snippet", ""), fingerprint=row.get("hash") or None,
            project_id=row["project_id"], project=project.get("name", ""), evidence=row.get("evidence", []),
            connected_projects=project.get("connected_projects", []),
            action_token=action_token(fid, observation, secret),
            can_open=bool(observation and sys.platform == "darwin" and Path(observation["path"]).suffix.lower() in DOCUMENTS | CODE),
            can_reveal=bool(observation and sys.platform == "darwin"),
            can_quicklook=bool(observation and sys.platform == "darwin" and Path(observation["path"]).suffix.lower() in DOCUMENTS),
        ))
    current_blocked = {path for path, flags in preferences(store.path).items() if flags["hidden"] or flags["excluded"]}
    if current_blocked != blocked:
        raise ValueError("Source visibility changed during search. Search again.")
    groups: dict[str, list] = {}
    for item in items:
        key = item["fingerprint"] or "file:" + str(item["id"])
        groups.setdefault(key, []).append(item)
    return {"groups": list(groups.values()), "method": method, "candidate_files": len(pool),
            "local_assistant": assistant,
            "filters": {"file_type": file_type},
            "retrieval_scope": "Type-filtered filename/lexical candidates before limits; vector candidates remain globally bounded." if file_type != "all" else "Ranked global candidates",
            "notice": "Ranked matches, not an exhaustive inventory. Project links are stored discovery evidence, "
                      "not dependencies. Grouped copies share an indexed fingerprint; current byte identity "
                      "and revision order are not verified."}



def perform_action(store: Store, file_id: int, action: str, token: str, secret: str) -> None:
    if action not in {"open", "reveal", "quicklook"}:
        raise ValueError("Unknown file action.")
    row = file_record(store, file_id)
    observed = identity(row["path"])
    if not observed:
        raise ValueError("Original unavailable. Connect its drive or use the saved-text preview.")
    if not hmac.compare_digest(token, action_token(file_id, observed, secret)):
        raise ValueError("The file changed since this result was shown. Search again before opening it.")
    path = observed["path"]
    ext = Path(path).suffix.lower()
    if sys.platform != "darwin":
        raise ValueError("Native file actions currently support macOS; copy the displayed path on other systems.")
    if action == "reveal":
        cmd = ["/usr/bin/open", "-R", path]
    elif action == "quicklook" and ext in DOCUMENTS:
        cmd = ["/usr/bin/qlmanage", "-p", path]
    elif action == "open" and ext in CODE:
        cmd = ["/usr/bin/open", "-a", "TextEdit", path]
    elif action == "open" and ext in DOCUMENTS:
        cmd = ["/usr/bin/open", path]
    else:
        raise ValueError("Opening this file type is disabled. Use saved text or Reveal in Folder.")
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def search_for_agents(store: Store, query: str, *, semantic: bool = True, local_assistant: bool = True, limit: int = 20, file_type: str = "all") -> dict:
    """Same read-only search contract without desktop capabilities or native actions."""
    if type(semantic) is not bool or type(local_assistant) is not bool:
        raise ValueError("semantic and local_assistant must be booleans")
    result = search_files(store, query, "", semantic=semantic, local_assistant=local_assistant, limit=limit, file_type=file_type)
    for group in result["groups"]:
        for item in group:
            for key in ("action_token", "can_open", "can_reveal", "can_quicklook"):
                item.pop(key, None)
    result["scope"] = "ranked_existing_files_with_stored_discovery_context"
    result["graph_access"] = "read_only"
    return result
