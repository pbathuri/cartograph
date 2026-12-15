"""Read-only, file-oriented retrieval and explicit native file actions."""

from __future__ import annotations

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


def search_files(store: Store, query: str, secret: str, *, semantic: bool = True, limit: int = 30) -> dict:
    store = Store(store.path, read_only=True)
    query = query.strip()
    if not query or len(query) > 500:
        raise ValueError("Enter a description or filename (up to 500 characters).")
    from .retrieve import retrieve, sanitize

    pool: dict[int, dict] = {}
    reasons: dict[int, str] = {}
    scores: dict[int, float] = {}
    # Literal wildcard escaping. Filename/path retrieval also finds inventory-only files.
    literal = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    with store.cursor() as c:
        rows = c.execute(
            "SELECT * FROM files WHERE path LIKE ? ESCAPE '\\' "
            "ORDER BY CASE WHEN lower(substr(replace(path, char(92), '/'), -?)) = ? THEN 0 ELSE 1 END, id LIMIT 200",
            ("%" + literal + "%", len(query) + 1, "/" + query.casefold()),
        )
        for r in rows:
            d = dict(r)
            fid = d["id"]
            name = d["path"].replace("\\", "/").rsplit("/", 1)[-1].casefold()
            pool[fid] = d
            scores[fid] = 10 if name == query.casefold() else 5 if query.casefold() in name else 1
            reasons[fid] = "Filename matches" if scores[fid] >= 5 else "Folder or path matches"
    method = "filename + keyword"
    if semantic:
        result = retrieve(query, store, load_config(), top_k=80)
        hits = result.chunks
        method = "filename + " + result.method
    else:
        san = sanitize(query)
        hits = store.search_chunks(san, limit=80) if san else []
    with store.cursor() as c:
        for rank, hit in enumerate(hits):
            r = c.execute(
                "SELECT f.* FROM files f JOIN chunks ch ON ch.file_id=f.id WHERE ch.id=?", (hit["chunk_id"],)
            ).fetchone()
            if r is None:
                continue
            d = dict(r)
            fid = d["id"]
            if fid not in pool:
                pool[fid] = d
                scores[fid] = 0.5 + 1 / (rank + 1)
                reasons[fid] = "Related indexed passage" if semantic else "Indexed text matches"
            pool[fid].setdefault("snippet", (hit.get("chunk_text") or "")[:400])
    ordered = sorted(pool, key=lambda i: (-scores[i], pool[i]["path"], i))[:limit]
    items = []
    for fid in ordered:
        row = pool[fid]
        observation = identity(row["path"])
        name = row["path"].replace("\\", "/").rsplit("/", 1)[-1]
        indexed_mtime = row.get("mtime")
        modified = bool(observation and indexed_mtime and abs(observation["mtime"] / 1e9 - indexed_mtime) > 1)
        items.append(
            dict(
                id=fid,
                name=name,
                path=row["path"],
                extension=Path(name).suffix,
                modified=indexed_mtime,
                available=observation is not None,
                freshness="Changed since indexing" if modified else "Content freshness not verified",
                reason=reasons[fid],
                snippet=row.get("snippet", ""),
                fingerprint=row.get("hash") or None,
                action_token=action_token(fid, observation, secret),
                can_open=bool(observation and sys.platform == "darwin" and Path(observation["path"]).suffix.lower() in DOCUMENTS | CODE),
                can_reveal=bool(observation and sys.platform == "darwin"),
                can_quicklook=bool(
                    observation and sys.platform == "darwin" and Path(observation["path"]).suffix.lower() in DOCUMENTS
                ),
            )
        )
    # Group only observed candidates. Stored hashes do not establish fresh byte identity.
    groups: dict[str, list] = {}
    for item in items:
        key = item["fingerprint"] or "file:" + str(item["id"])
        groups.setdefault(key, []).append(item)
    return {
        "groups": list(groups.values()),
        "method": method,
        "candidate_files": len(pool),
        "notice": "Ranked matches, not an exhaustive inventory. Grouped copies share an indexed fingerprint; "
        "current byte identity and revision order are not verified.",
    }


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
