"""Immutable, opt-in source evidence. Never initialize or write the graph database."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import stat
from contextlib import closing

from .documents import text_section
from .ingest import TEXT_EXT, TEXT_NAMES, chunk_sections
from .source_freshness import _identity, _same_file_binding
from .storage import Store

MAX_BYTES = 2 * 1024 * 1024
MAX_HEADS = 200
MAX_SEARCH_BYTES = 8 * 1024 * 1024
_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
 id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, project_id INTEGER NOT NULL,
 project TEXT NOT NULL, project_path TEXT NOT NULL, file_path TEXT NOT NULL,
 base_hash TEXT NOT NULL, source_hash TEXT NOT NULL, raw BLOB NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(file_id, base_hash, source_hash));
CREATE TABLE IF NOT EXISTS snapshot_chunks (
 id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL, ordinal INTEGER NOT NULL,
 text TEXT NOT NULL, locator TEXT NOT NULL, UNIQUE(snapshot_id, ordinal));
CREATE TABLE IF NOT EXISTS heads (file_id INTEGER PRIMARY KEY, snapshot_id INTEGER NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS snapshot_fts USING fts5(text, content='snapshot_chunks', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS snapshot_ai AFTER INSERT ON snapshot_chunks BEGIN
 INSERT INTO snapshot_fts(rowid,text) VALUES(new.id,new.text); END;
"""


def snapshot_path(store) -> Path:
    """Each graph owns its sidecar; never follow a sidecar symlink into another DB."""
    graph = Path(store.path)
    side = graph.with_name(graph.name + '.sources.sqlite')
    if side.is_symlink() or side.resolve() == graph.resolve():
        raise ValueError('Unsafe snapshot sidecar path')
    if side.exists() and graph.exists() and os.path.samefile(side, graph):
        raise ValueError('Snapshot sidecar aliases graph database')
    return side


def _path(store):
    return snapshot_path(store)


def _ro(path):
    c = sqlite3.connect(Path(path).absolute().as_uri() + '?mode=ro', uri=True)
    c.row_factory = sqlite3.Row
    return c


def _revision(path) -> str:
    """Cheap separate revision, including committed WAL changes; absent reads create nothing."""
    parts = []
    for path in (path, Path(str(path) + '-wal')):
        try:
            s = path.stat()
            parts.append((s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))
        except FileNotFoundError:
            parts.append(None)
    return 'absent' if not any(parts) else hashlib.sha256(repr(parts).encode()).hexdigest()


def snapshot_revision(store) -> str:
    return _revision(_path(store))


def _read(path, root, maximum):
    if not path or '\x00' in path or (os.name != 'nt' and (PureWindowsPath(path).drive or path.startswith('\\\\'))):
        raise ValueError('foreign_or_invalid_path')
    if not root or not Path(root).is_absolute():
        raise ValueError('invalid_project_root')
    root = Path(root).resolve(strict=True)
    original = Path(path)
    original = original if original.is_absolute() else root / original
    source = original.resolve(strict=True)
    if not source.is_relative_to(root):
        raise ValueError('outside_project_or_symlink_escape')
    if source.suffix.lower() == '.ipynb' or not (
            source.suffix.lower() in TEXT_EXT or source.name.lower() in TEXT_NAMES):
        raise ValueError('unsupported_format')
    before = source.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('not_regular_file')
    if before.st_size > maximum:
        raise ValueError('size_limit')
    fd = os.open(source, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(fd, 'rb') as f:
        opened = os.fstat(f.fileno())
        if not _same_file_binding(before, opened):
            raise ValueError('source_changed_during_read')
        raw = f.read(maximum)
        if len(raw) != before.st_size:
            raise ValueError('source_changed_during_read')
        after = os.fstat(f.fileno())
    if (_identity(after) != _identity(opened) or _identity(source.stat()) != _identity(before)
            or original.resolve(strict=True) != source):
        raise ValueError('source_changed_during_read')
    if b'\x00' in raw:
        raise ValueError('binary_source')
    try:
        text = raw.decode('utf-8').replace('\r\n', '\n')
    except UnicodeDecodeError:
        raise ValueError('non_utf8_source') from None
    return raw, text, hashlib.sha1(raw).hexdigest()


def _identity_matches(store, s):
    from .source_library import excluded_paths
    if s['file_path'] in excluded_paths(store.path):
        return False
    with closing(_ro(store.path)) as c:
        r = c.execute('SELECT f.path,f.hash,p.id,p.name,p.path FROM files f JOIN projects p '
                      'ON p.id=f.project_id WHERE f.id=?', (s['file_id'],)).fetchone()
        return bool(r and tuple(r) == (s['file_path'], s['base_hash'], s['project_id'],
                                      s['project'], s['project_path'])
                    and r[2] not in Store._protected_projects(c))


def _freshness(store, s, *, max_bytes=MAX_BYTES):
    result = {'state': 'unverified', 'stored_hash': s['source_hash'], 'current_hash': None,
              'hash_algorithm': 'sha1', 'provenance': 'source_snapshot',
              'semantic_freshness': 'not_indexed', 'checked_bytes': 0, 'read_budget_used': 0}
    if not _identity_matches(store, s):
        return dict(result, reason='graph_identity_changed')
    try:
        raw, _, digest = _read(s['file_path'], s['project_path'], max_bytes)
    except (OSError, ValueError, RuntimeError) as exc:
        return dict(result, state='unavailable' if isinstance(exc, OSError) else 'unverified', reason=str(exc)[:160], read_budget_used=max_bytes)
    return dict(result, state='current' if digest == s['source_hash'] else 'changed',
                current_hash=digest, checked_bytes=len(raw), read_budget_used=len(raw), reason='source_hash_matches' if digest == s['source_hash'] else 'source_hash_differs')


def repair_sources(store, *, project: str, apply: bool = False, limit: int = 200,
                   max_bytes: int = MAX_BYTES) -> dict:
    if not isinstance(project, str) or not project.strip():
        raise ValueError('An exact project name is required')
    if type(apply) is not bool or type(limit) is not int or type(max_bytes) is not int:
        raise ValueError('apply must be boolean; limits must be integers')
    if not 1 <= limit <= 10000 or not 1 <= max_bytes <= MAX_BYTES:
        raise ValueError('limit must be 1..10000 and max_bytes 1..2097152')
    report = dict(project=project, apply=apply, status='complete', considered=0,
                  counts={'planned': 0, 'created': 0, 'unchanged': 0, 'skipped': 0},
                  reasons={}, changed_files=[], files=[])
    with closing(_ro(store.path)) as c:
        p = c.execute('SELECT * FROM projects WHERE name=?', (project,)).fetchone()
        if p is None:
            raise ValueError('Exact project not found')
        if p['id'] in Store._protected_projects(c):
            report.update(status='protected', reasons={'protected_project': 1})
            return report
        rows = c.execute('SELECT * FROM files WHERE project_id=? ORDER BY id LIMIT ?',
                         (p['id'], limit + 1)).fetchall()
    graph_revision = _revision(store.path)
    if len(rows) > limit:
        report['status'] = 'partial'
    for row in rows[:limit]:
        report['considered'] += 1
        item = dict(file_id=row['id'], file_path=row['path'], base_hash=row['hash'],
                    project_id=p['id'], project=p['name'], project_path=p['path'])
        try:
            if not isinstance(row['hash'], str) or not re.fullmatch('[0-9a-fA-F]{40}', row['hash']):
                raise ValueError('unsupported_hash')
            raw, text, digest = _read(row['path'], p['path'], max_bytes)
            item['source_hash'] = digest
            if digest == row['hash'].lower():
                item['status'] = 'unchanged'
                report['counts']['unchanged'] += 1
            else:
                item['status'] = 'planned'
                if apply:
                    with closing(sqlite3.connect(_path(store))) as side:
                        side.executescript(_SCHEMA)
                        with side:
                            side.execute('BEGIN IMMEDIATE')
                            if _revision(store.path) != graph_revision or not _identity_matches(store, item):
                                raise ValueError('graph_identity_changed')
                            if _read(row['path'], p['path'], max_bytes)[2] != digest:
                                raise ValueError('source_changed_before_publish')
                            existing = side.execute('SELECT id FROM snapshots WHERE file_id=? AND base_hash=? AND source_hash=?',
                                                    (row['id'], row['hash'], digest)).fetchone()
                            if existing:
                                sid = existing[0]
                                saved = side.execute('SELECT project_id,project,project_path,file_path FROM snapshots WHERE id=?', (sid,)).fetchone()
                                if tuple(saved) != (p['id'], p['name'], p['path'], row['path']):
                                    raise ValueError('snapshot_identity_collision')
                                item['status'] = 'unchanged'
                            else:
                                sid = side.execute('INSERT INTO snapshots(file_id,project_id,project,project_path,file_path,base_hash,source_hash,raw) VALUES(?,?,?,?,?,?,?,?)',
                                    (row['id'], p['id'], p['name'], p['path'], row['path'], row['hash'], digest, raw)).lastrowid
                                side.executemany('INSERT INTO snapshot_chunks(snapshot_id,ordinal,text,locator) VALUES(?,?,?,?)',
                                    ((sid, i, t, loc) for i, (t, loc) in enumerate(chunk_sections([text_section(text)]))))
                                item['status'] = 'created'
                            if _revision(store.path) != graph_revision or not _identity_matches(store, item) or _read(row['path'], p['path'], max_bytes)[2] != digest:
                                raise ValueError('identity_changed_before_commit')
                            side.execute('INSERT INTO heads VALUES(?,?) ON CONFLICT(file_id) DO UPDATE SET snapshot_id=excluded.snapshot_id WHERE heads.snapshot_id != excluded.snapshot_id', (row['id'], sid))
                            item['snapshot_id'] = sid
                report['counts'][item['status']] += 1
                report['changed_files'].append({k: item[k] for k in ('file_id', 'base_hash', 'source_hash')})
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            reason = str(exc)[:160]
            item.update(status='skipped', reason=reason)
            report['counts']['skipped'] += 1
            report['reasons'][reason] = report['reasons'].get(reason, 0) + 1
        report['files'].append(item)
    return report


def snapshot_candidates(store, project_id: int, goal: str, limit: int = 20) -> dict:
    result = {'items': [], 'current_file_ids': [], 'considered': 0, 'validated_heads_count': 0, 'read_budget_used': 0,
              'limits': {'max_heads': MAX_HEADS, 'max_read_bytes': MAX_SEARCH_BYTES}}
    if type(project_id) is not int or project_id <= 0 or type(limit) is not int or not 0 <= limit <= 200 or not isinstance(goal, str):
        raise ValueError('Expected positive project_id, string goal and integer limit in 0..200')
    words = re.findall(r'\w+', goal)[:32]
    if not words or not _path(store).exists():
        return result
    try:
        with closing(_ro(_path(store))) as side:
            current = {}
            for s in side.execute('SELECT s.id,s.file_id,s.project_id,s.project,s.project_path,s.file_path,s.base_hash,s.source_hash FROM snapshots s JOIN heads h ON h.snapshot_id=s.id WHERE s.project_id=? ORDER BY s.file_id LIMIT ?', (project_id, MAX_HEADS + 1)):
                if result['validated_heads_count'] >= MAX_HEADS:
                    result.update(partial=True, reason='head_validation_limit')
                    break
                remaining = MAX_SEARCH_BYTES - result['read_budget_used']
                if remaining <= 0:
                    result.update(partial=True, reason='read_budget')
                    break
                result['validated_heads_count'] += 1
                allowance = min(MAX_BYTES, remaining)
                freshness = _freshness(store, s, max_bytes=allowance)
                result['read_budget_used'] += freshness['read_budget_used']
                if allowance < MAX_BYTES and freshness.get('reason') == 'size_limit':
                    result.update(partial=True, reason='read_budget')
                    break
                if freshness['state'] == 'current':
                    current[s['id']] = (dict(s), freshness)
                    result['current_file_ids'].append(s['file_id'])
            if not current:
                return result
            query = ' OR '.join('"' + w.replace('"', '""') + '"' for w in words)
            # Match only current heads in SQL; stale matches cannot exhaust the result budget.
            side.execute('CREATE TEMP TABLE valid_heads(id INTEGER PRIMARY KEY)')
            side.executemany('INSERT INTO valid_heads VALUES(?)', ((x,) for x in current))
            result['considered'] = side.execute('SELECT count(*) FROM snapshot_fts JOIN snapshot_chunks ch ON ch.id=snapshot_fts.rowid JOIN valid_heads v ON v.id=ch.snapshot_id WHERE snapshot_fts MATCH ?', (query,)).fetchone()[0]
            rows = side.execute('SELECT ch.* FROM snapshot_fts JOIN snapshot_chunks ch ON ch.id=snapshot_fts.rowid JOIN valid_heads v ON v.id=ch.snapshot_id WHERE snapshot_fts MATCH ? ORDER BY rank LIMIT ?', (query, limit))
            for ch in rows:
                s, freshness = current[ch['snapshot_id']]
                result['items'].append(dict(snapshot_id=s['id'], ordinal=ch['ordinal'], file_id=s['file_id'],
                    file_path=s['file_path'], project=s['project'], source_hash=s['source_hash'], text=ch['text'],
                    cite=f"{s['file_path']}:{ch['locator']}", locator=ch['locator'], source_freshness=freshness))
    except (sqlite3.Error, OSError, ValueError) as exc:
        return dict(items=[], current_file_ids=[], considered=result['considered'], error=str(exc)[:160])
    return result


def expand_snapshot(store, snapshot_id: int, *, project: str, ordinal: int = 0,
                    before: int = 1, after: int = 1, max_tokens: int = 2000,
                    expected_source_hash: str | None = None) -> dict:
    if not isinstance(project, str) or not project.strip():
        raise ValueError('An exact project name is required')
    for name, value, low, high in (('snapshot_id', snapshot_id, 1, 2**63-1),
                                  ('ordinal', ordinal, 0, 2**63-1), ('before', before, 0, 5),
                                  ('after', after, 0, 5), ('max_tokens', max_tokens, 500, 20000)):
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'{name} must be an integer in {low}..{high}')
    with closing(_ro(_path(store))) as side:
        s = side.execute('SELECT id,file_id,project_id,project,project_path,file_path,base_hash,source_hash,created_at FROM snapshots WHERE id=? AND project=?', (snapshot_id, project)).fetchone()
        if s is None:
            raise ValueError('Snapshot not found in exact project scope')
        from .source_library import excluded_paths
        if s['file_path'] in excluded_paths(store.path):
            raise ValueError('Source excluded from assistant context')
        if expected_source_hash is not None and expected_source_hash != s['source_hash']:
            raise ValueError('Snapshot source hash mismatch')
        if not side.execute('SELECT 1 FROM snapshot_chunks WHERE snapshot_id=? AND ordinal=?', (snapshot_id, ordinal)).fetchone():
            raise ValueError('Snapshot anchor ordinal not found')
        window = side.execute('SELECT ordinal,substr(text,1,?) AS text,length(text) AS text_chars,locator FROM snapshot_chunks WHERE snapshot_id=? AND ordinal BETWEEN ? AND ? ORDER BY ordinal',
                              (max_tokens*4, snapshot_id, max(0, ordinal-before), ordinal+after)).fetchall()
        total = side.execute('SELECT count(*) FROM snapshot_chunks WHERE snapshot_id=?', (snapshot_id,)).fetchone()[0]
    original_chars = {r['ordinal']: r['text_chars'] for r in window}
    chunks = [dict(ordinal=r['ordinal'], text=r['text'], locator=r['locator'],
                   cite=f"{s['file_path']}:{r['locator']}",
                   text_truncated=len(r['text']) < r['text_chars'],
                   omitted_chars=r['text_chars']-len(r['text'])) for r in window]
    result = dict(source_snapshot_id=s['id'], file_id=s['file_id'], project=s['project'],
                  file_path=s['file_path'], source_hash=s['source_hash'], base_hash=s['base_hash'],
                  created_at=s['created_at'], anchor_ordinal=ordinal,
                  text_origin='source_snapshot', semantic_freshness='not_indexed',
                  source_freshness=_freshness(store, s), chunks=chunks, receipt={},
                  token_estimator='characters/4', estimated_tokens=0)
    while True:
        omitted = len(window)-len(chunks)
        truncated = any(c['text_truncated'] for c in chunks)
        result['receipt'] = dict(scope='file_window', requested_before=before, requested_after=after,
                                requested_window_count=len(window), returned_count=len(chunks),
                                omitted_count=omitted, text_truncated=truncated,
                                omitted_chars=sum(original_chars.values())-sum(len(c['text']) for c in chunks),
                                complete_within_requested_window=not omitted and not truncated,
                                covers_entire_file=len(window)==total and not omitted and not truncated)
        while True:
            estimate = (len(json.dumps(result))+3)//4
            if result['estimated_tokens'] == estimate:
                break
            result['estimated_tokens'] = estimate
        if estimate <= max_tokens:
            return result
        neighbors = [c for c in chunks if c['ordinal'] != ordinal]
        if neighbors:
            chunks.remove(max(neighbors, key=lambda c: (abs(c['ordinal']-ordinal), c['ordinal'])))
        elif chunks[0]['text']:
            c = chunks[0]
            c['text'] = c['text'][:len(c['text'])//2]
            c.update(text_truncated=True, omitted_chars=original_chars[ordinal]-len(c['text']))
        else:
            raise ValueError('Budget too small for fixed snapshot metadata; increase max_tokens')
