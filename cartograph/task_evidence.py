"""Small, explicit test-evidence channel for project-scoped task packets."""
from __future__ import annotations

import posixpath
import re

from .config import Config
from .documents import cite, legacy_locator
from .storage import Store

_TEST_REQUEST = re.compile(r"\b(?:tests?|testing|specs?|testcases?)\b", re.I)
_GENERIC = frozenset({
    "test", "tests", "testing", "spec", "specs", "testcase", "testcases",
    "find", "locate", "show", "related", "relevant", "associated", "suite",
    "unit", "regression", "please", "include", "including", "coverage",
})
_CODE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}


def _test_path(path: str | None, root: str) -> bool:
    """Recognize test source paths without mistaking a repo's parent for its test folder."""
    normalized = posixpath.normpath((path or "").replace("\\", "/")).lower()
    root = posixpath.normpath(root.replace("\\", "/")).lower().rstrip("/")
    if root and normalized.startswith(root + "/"):
        relative = normalized[len(root) + 1:]
    elif normalized.startswith("/") or re.match(r"^[a-z]:/", normalized):
        # Unmapped external absolute paths retain filename conventions, but an
        # ancestor named tests must not classify their ordinary source files.
        relative = posixpath.basename(normalized)
    else:
        relative = normalized
    parts = relative.split("/")
    filename = parts[-1]
    stem, ext = posixpath.splitext(filename)
    if ext not in _CODE_EXTENSIONS:
        return False
    if any(part in {"tests", "test", "__tests__"} for part in parts[:-1]):
        return True
    if ext == ".py":
        return filename.startswith("test_") or filename.endswith("_test.py")
    return bool(re.search(r"(?:[._](?:test|spec))$", stem))


def test_evidence(goal: str, store: Store, cfg: Config, project_id: int, limit: int = 2) -> list[dict]:
    """Return relevant test chunks only when requested, preserving citations and scope.

    No model is loaded. File conventions and project membership are applied in
    SQL before ranking/limiting FTS candidates. Generic requests like 'find tests'
    return nothing rather than injecting arbitrary test files.
    """
    if limit <= 0 or not _TEST_REQUEST.search(goal):
        return []
    from .retrieve import keywords, sanitize
    terms = [term for term in keywords(goal) if term.lower() not in _GENERIC]
    if not terms:
        return []
    query = sanitize(" ".join(terms))
    if not query:
        return []
    readonly = Store(store.path, read_only=True)
    with readonly.cursor() as db:
        project = db.execute("SELECT path FROM projects WHERE id=?", (project_id,)).fetchone()
        if project is None:
            return []
        root = project["path"] or ""
        db.create_function("cartograph_test_path", 1, lambda path: _test_path(path, root), deterministic=True)
        # Keep the row filter outside FTS5 xFilter; see Store.search_chunks.
        sql = (
            f"SELECT ch.id AS chunk_id,ch.chunk_text,{readonly.locator_sql()} AS locator,"
            "f.path AS file_path,p.name AS project_name,p.id AS project_id,hit.score AS score "
            "FROM (SELECT rowid,bm25(chunks_fts) AS score FROM chunks_fts WHERE chunks_fts MATCH ? AND +rowid IN "
            "(SELECT c2.id FROM files f2 JOIN chunks c2 ON c2.file_id=f2.id "
            "WHERE f2.project_id=? AND cartograph_test_path(f2.path)) ORDER BY score LIMIT ?) hit "
            "JOIN chunks ch ON ch.id=hit.rowid JOIN files f ON f.id=ch.file_id "
            "JOIN projects p ON p.id=f.project_id ORDER BY hit.score"
        )
        rows = [dict(row) for row in db.execute(sql, (query, project_id, min(int(limit), 50)))]
    for row in rows:
        if not row.get("locator"):
            row["locator"] = legacy_locator(row["file_path"], row["chunk_text"])
        row["cite"] = cite(row["file_path"], row["locator"])
    return rows


# This public API is not a pytest test when imported into a test module.
test_evidence.__test__ = False


def implementation_evidence(goal: str, store: Store, project_id: int, limit: int = 1) -> list[dict]:
    """Bounded implementation-only lookup for an explicit task evidence requirement."""
    from .completeness import evidence_role
    from .retrieve import keywords, sanitize
    terms = [term for term in keywords(goal) if term.lower() not in
             _GENERIC | {"review", "implementation", "implement", "code", "function", "functions"}]
    if not terms or not 1 <= limit <= 2:
        return []
    readonly = Store(store.path, read_only=True)
    with readonly.cursor() as db:
        project = db.execute("SELECT path FROM projects WHERE id=?", (project_id,)).fetchone()
        if project is None:
            return []
        db.create_function("cartograph_implementation_path", 1,
                           lambda p: evidence_role(p or "", project["path"] or "") == "implementation",
                           deterministic=True)
        # Keep the row filter outside FTS5 xFilter; see Store.search_chunks.
        rows = db.execute(
            f"SELECT ch.id chunk_id,ch.chunk_text,{readonly.locator_sql()} locator,f.path file_path,"
            "p.name project_name,p.id project_id,hit.score FROM "
            "(SELECT rowid,bm25(chunks_fts) score FROM chunks_fts WHERE chunks_fts MATCH ? AND +rowid IN "
            "(SELECT c.id FROM files f JOIN chunks c ON c.file_id=f.id WHERE f.project_id=? "
            "AND cartograph_implementation_path(f.path)) ORDER BY score LIMIT ?) hit "
            "JOIN chunks ch ON ch.id=hit.rowid JOIN files f ON f.id=ch.file_id "
            "JOIN projects p ON p.id=f.project_id ORDER BY hit.score",
            (sanitize(" ".join(terms)), project_id, limit)).fetchall()
    out = [dict(row) for row in rows]
    for item in out:
        item["locator"] = item["locator"] or legacy_locator(item["file_path"], item["chunk_text"])
        item["cite"] = cite(item["file_path"], item["locator"])
    return out


def python_definition_matches(text: str, symbols: list[str]) -> list[tuple[str, int]]:
    """Recognize bounded source syntax, not an AST declaration or runtime fact."""
    if not symbols:
        return []
    names = "|".join(re.escape(name) for name in symbols)
    pattern = re.compile(r"^[ \t]*(?:async[ \t]+def|def|class)[ \t]+(" + names
                         + r")(?=[ \t]*(?:\(|:|\[))", re.M)
    return [(match.group(1), match.start()) for match in pattern.finditer(text)]


def definition_evidence(goal: str, store: Store, project_id: int) -> dict:
    """Recall explicit Python symbols independently of broad OR-query ranking.

    At most four bare identifiers, 64 scoped candidates per symbol and 8,192 characters of
    each candidate are inspected. Absence from this channel never proves absence
    of a declaration; source syntax matches still require provenance validation.
    """
    from .completeness import evidence_role
    from .retrieve import _explicit_identifiers
    symbols = [name for name in _explicit_identifiers(goal)
               if re.fullmatch(r"[A-Za-z_]\w{1,127}", name)][:4]
    result = {"items": [], "symbols": symbols, "candidate_ids": [], "considered": 0,
              "max_symbols": 4, "candidate_limit_per_symbol": 64, "max_text_chars": 8192,
              "candidate_limit_reached": False, "text_limit_reached": False,
              "definitions_omitted": 0, "exhaustive": False,
              "semantics": "bounded Python definition syntax matches; not AST or runtime proof"}
    if not symbols:
        return result
    readonly = Store(store.path, read_only=True)
    found, candidates = {}, set()
    with readonly.cursor() as db:
        project = db.execute("SELECT path FROM projects WHERE id=?", (project_id,)).fetchone()
        if project is None:
            return result
        root = project["path"] or ""
        db.create_function("cartograph_python_implementation", 1,
                           lambda path: str(path or "").lower().endswith(".py")
                           and evidence_role(path or "", root) == "implementation", deterministic=True)
        for symbol in symbols:
            rows = db.execute(
                f"SELECT ch.id chunk_id,substr(coalesce(ch.chunk_text,''),1,8192) chunk_text,"
                f"length(coalesce(ch.chunk_text,'')) source_text_chars,{readonly.locator_sql()} locator,"
                "f.path file_path,p.name project_name,p.id project_id,hit.score FROM "
                "(SELECT rowid,bm25(chunks_fts) score FROM chunks_fts WHERE chunks_fts MATCH ? AND +rowid IN "
                "(SELECT c.id FROM files f JOIN chunks c ON c.file_id=f.id WHERE f.project_id=? "
                "AND cartograph_python_implementation(f.path)) ORDER BY score LIMIT 65) hit "
                "JOIN chunks ch ON ch.id=hit.rowid JOIN files f ON f.id=ch.file_id "
                "JOIN projects p ON p.id=f.project_id ORDER BY hit.score",
                ('"' + symbol + '"', project_id)).fetchall()
            result["candidate_limit_reached"] |= len(rows) > 64
            for row in rows[:64]:
                item = dict(row)
                candidates.add(item["chunk_id"])
                result["text_limit_reached"] |= item["source_text_chars"] > 8192
                matches = python_definition_matches(item["chunk_text"], [symbol])
                if matches and item["chunk_id"] not in found:
                    item["locator"] = item["locator"] or legacy_locator(item["file_path"], item["chunk_text"])
                    item["cite"] = cite(item["file_path"], item["locator"])
                    found[item["chunk_id"]] = item
    result["items"] = list(found.values())[:4]
    result["definitions_omitted"] = max(0, len(found) - len(result["items"]))
    result["candidate_ids"] = sorted(candidates)
    result["considered"] = len(candidates)
    return result
