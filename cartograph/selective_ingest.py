"""Bounded, explicit file intake that never replaces or prunes graph records."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path

from . import ingest
from .storage import Store
from .platform_support import require_secure_file_ops

MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_CHARS = 2_000_000
MAX_CHUNKS = 2000


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def _opened(root, relative, root_identity):
    descriptors = []
    try:
        directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
        descriptors.append(directory)
        for component in root.parts[1:]:
            directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            descriptors.append(directory)
        info = os.fstat(directory)
        if (info.st_dev, info.st_ino) != root_identity:
            raise ValueError('Root identity changed during selective intake')
        for component in relative.parts[:-1]:
            directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            descriptors.append(directory)
        fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        descriptors.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Selected files must be regular, unaliased files')
        yield fd, info
    except OSError as exc:
        raise ValueError(f'Selected file unavailable or unsafe: {relative}') from exc
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def _bytes(fd, maximum):
    os.lseek(fd, 0, os.SEEK_SET)
    parts, total = [], 0
    while total <= maximum:
        block = os.read(fd, min(1024 * 1024, maximum + 1 - total))
        if not block:
            break
        parts.append(block)
        total += len(block)
    if total > maximum:
        raise ValueError('Selected file exceeds max_file_bytes')
    return b''.join(parts)


def _observe(root, relative, root_identity, maximum, extract=False):
    with _opened(root, relative, root_identity) as (fd, before):
        if before.st_size > maximum:
            raise ValueError('Selected file exceeds max_file_bytes')
        raw = _bytes(fd, maximum)
        digest = hashlib.sha1(raw).hexdigest()
        pairs = []
        if extract:
            if relative.suffix.lower() not in ingest.DOC_EXT:
                try:
                    text = raw.decode('utf-8')
                except UnicodeDecodeError as exc:
                    raise ValueError('Selected text must be valid UTF-8, not binary data') from exc
                if any(ord(char) < 32 and char not in '\t\r\n\f' for char in text):
                    raise ValueError('Selected text contains binary control characters')
                if len(text) > MAX_CHARS:
                    raise ValueError('Selected file exceeds extracted character bound')
            elif relative.suffix.lower() == '.pdf' and not raw.startswith(b'%PDF-'):
                raise ValueError('Selected PDF has no PDF header')
            sections = ingest._sections(root / relative, ocr=False)
            observed = _observe(root, relative, root_identity, maximum)
            if observed['sha1'] != digest or observed['identity'] != _identity(before):
                raise ValueError('Selected file changed during extraction')
            if sum(len(section.text) for section in sections) > MAX_CHARS:
                raise ValueError('Selected file exceeds extracted character bound')
            pairs = ingest.chunk_sections(sections)
            if not pairs:
                raise ValueError(f'No extractable text in selected file: {relative}')
            if len(pairs) > MAX_CHUNKS:
                raise ValueError('Selected intake exceeds chunk bound')
        if hashlib.sha1(_bytes(fd, maximum)).hexdigest() != digest or _identity(os.fstat(fd)) != _identity(before):
            raise ValueError('Selected file changed during observation')
        return dict(path=str(root / relative), relative_path=str(relative), sha1=digest,
                    size=before.st_size, mtime=before.st_mtime, identity=_identity(before), pairs=pairs)


def _schema(db):
    required = {'projects': {'id', 'name', 'path', 'field'},
                'project_retention': {'project_id', 'origin'},
                'files': {'id', 'project_id', 'path', 'ext', 'hash', 'size', 'mtime'},
                'chunks': {'id', 'file_id', 'chunk_text', 'ordinal', 'locator'}}
    for table, columns in required.items():
        if not columns.issubset({row[1] for row in db.execute(f'PRAGMA table_info({table})')}):
            raise ValueError('Selective intake requires an initialized current Store schema')
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='chunks_ai'").fetchone():
        raise ValueError('Selective intake requires the existing FTS insertion trigger')


def _plan(db, project, root, items):
    _schema(db)
    row = db.execute('SELECT id,path FROM projects WHERE name=?', (project,)).fetchone()
    if row is not None and row['path'] != str(root):
        raise ValueError('Existing project name has a different root; refusing to reroot')
    collision = db.execute('SELECT id FROM projects WHERE path=? AND name<>?', (str(root), project)).fetchone()
    if collision:
        raise ValueError('Root already belongs to a differently named project')
    pid = row['id'] if row else None
    selected = []
    for item in items:
        existing = db.execute('SELECT id,hash FROM files WHERE project_id=? AND path=?',
                              (pid, item['path'])).fetchone() if pid is not None else None
        if existing and existing['hash'] != item['sha1']:
            raise ValueError('Selected file already exists with a different hash; replacement is forbidden')
        selected.append(dict(item, action='skip' if existing else 'insert', file_id=existing['id'] if existing else None))
    if pid is not None and pid in Store._protected_projects(db):
        origin = db.execute('SELECT origin FROM project_retention WHERE project_id=?', (pid,)).fetchone()
        selective = (origin and origin[0] == 'selective-external'
                     and not project.startswith(('SP Laptop |', 'SP Laptop Recovery |')))
        if not selective:
            raise ValueError('Cannot append to a protected project')
    return pid, selected


def _external_root(root):
    return root == Path('/Volumes') or Path('/Volumes') in root.parents


def ingest_selected(store, *, project, root, paths, apply=False, max_file_bytes=5 * 1024 * 1024):
    """Plan or atomically append explicit files. Never crawl, execute, migrate, or prune.

    Existing file hashes must match; changed files reject the entire batch.
    A dry run opens the graph read-only and creates no temporary files.
    """
    require_secure_file_ops('Selective intake')
    if not isinstance(project, str) or not project.strip() or project != project.strip() or len(project) > 256 or '\x00' in project:
        raise ValueError('project must be an explicit nonempty name of at most 256 characters')
    if project.startswith(('SP Laptop |', 'SP Laptop Recovery |')):
        raise ValueError('Cannot ingest into a protected imported project name')
    if type(apply) is not bool:
        raise ValueError('apply must be a boolean')
    if type(max_file_bytes) is not int or not 1 <= max_file_bytes <= MAX_TOTAL_BYTES:
        raise ValueError('max_file_bytes must be 1..20 MiB')
    root = Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('root must be an existing absolute directory')
    root = root.resolve(strict=True)
    root_info = root.stat()
    root_identity = (root_info.st_dev, root_info.st_ino)
    if not isinstance(paths, list) or not 1 <= len(paths) <= 20:
        raise ValueError('paths must contain 1..20 canonical relative files')
    allowed = ingest.TEXT_EXT | ingest.DOC_EXT
    for name in paths:
        if not isinstance(name, str) or not name or len(name) > 4096 or '\x00' in name:
            raise ValueError('Selected paths must be bounded nonempty strings')
        path = Path(name)
        if path.is_absolute() or '..' in path.parts or str(path) != name or not path.parts:
            raise ValueError('Selected paths must be canonical relative files')
        if path.suffix.lower() not in allowed and path.name.lower() not in ingest.TEXT_NAMES:
            raise ValueError('Only supported documents, source/text and notebooks are allowed; no raw data or arbitrary archives')
    if len(set(paths)) != len(paths):
        raise ValueError('Selected paths must be distinct')
    db_path = Path(store.path).absolute()
    if not db_path.is_file():
        raise ValueError('Selective intake requires an existing initialized graph')
    if apply and store.read_only:
        raise ValueError('Cannot apply selective intake through a read-only Store')
    from .source_library import excluded_paths
    blocked = excluded_paths(store.path)
    if any(str(root / name) in blocked for name in paths):
        raise ValueError("Selected file excluded from assistant context; re-enable it before intake")
    items, total_bytes, total_chunks = [], 0, 0
    for name in paths:
        item = _observe(root, Path(name), root_identity, max_file_bytes, extract=True)
        total_bytes += item['size']
        total_chunks += len(item['pairs'])
        if total_bytes > MAX_TOTAL_BYTES or total_chunks > MAX_CHUNKS:
            raise ValueError('Selected batch exceeds 20 MiB or 2000 chunks')
        items.append(item)
    with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        pid, selected = _plan(db, project, root, items)
    new_project_id = None
    if apply:
        db = sqlite3.connect(db_path.as_uri() + '?mode=rw', uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE')
            pid, selected = _plan(db, project, root, items)
            if pid is None:
                pid = db.execute('INSERT INTO projects(name,path,field) VALUES(?,?,?)', (project, str(root), '')).lastrowid
                new_project_id = pid
                if _external_root(root):
                    db.execute('INSERT INTO project_retention(project_id,origin) VALUES(?,?)', (pid, 'selective-external'))
            for item in selected:
                if item['action'] == 'skip':
                    continue
                fid = db.execute('INSERT INTO files(project_id,path,ext,hash,size,mtime) VALUES(?,?,?,?,?,?)',
                                 (pid, item['path'], Path(item['path']).suffix.lower(), item['sha1'], item['size'], item['mtime'])).lastrowid
                item['file_id'] = fid
                db.executemany('INSERT INTO chunks(file_id,chunk_text,ordinal,locator) VALUES(?,?,?,?)',
                               [(fid, text, ordinal, locator) for ordinal, (text, locator) in enumerate(item['pairs'])])
            for item in items:
                now = _observe(root, Path(item['relative_path']), root_identity, max_file_bytes)
                if now['sha1'] != item['sha1'] or now['identity'] != item['identity']:
                    raise ValueError('Selected file changed before commit')
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
    return dict(project=project, root=str(root), dry_run=not apply, project_id=pid,
                new_project_id=new_project_id, planned_new_project=pid is None if not apply else new_project_id is not None,
                new_file_ids=[item['file_id'] for item in selected if apply and item['action'] == 'insert'],
                files_planned=sum(item['action'] == 'insert' for item in selected),
                files_skipped=sum(item['action'] == 'skip' for item in selected),
                chunks_planned=sum(len(item['pairs']) for item in selected if item['action'] == 'insert'),
                chunks_added=sum(len(item['pairs']) for item in selected if apply and item['action'] == 'insert'),
                bytes_observed=total_bytes,
                files=[{key: item[key] for key in ('path', 'relative_path', 'sha1', 'size', 'mtime', 'action', 'file_id')} |
                       {'chunks': len(item['pairs'])} for item in selected])
