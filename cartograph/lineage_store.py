"""Explicit lineage declarations and immutable evidence in an isolated sidecar.

Byte freshness is deliberately separate from whether an assertion is true.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import sqlite3
import stat
import subprocess

from .source_snapshots import MAX_BYTES, _read, _revision, _ro
from .source_freshness import _identity, _same_file_binding
from .storage import Store

MAX_MANIFEST_BYTES = 8 * 1024 * 1024
_SCHEMA = """
CREATE TABLE IF NOT EXISTS manifest_versions (
 id INTEGER PRIMARY KEY, manifest_id TEXT NOT NULL, content_hash TEXT UNIQUE NOT NULL,
 created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS manifest_heads (
 manifest_id TEXT PRIMARY KEY, version_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS assertions (
 id INTEGER PRIMARY KEY, version_id INTEGER NOT NULL, assertion_key TEXT NOT NULL,
 relation TEXT NOT NULL, source_project TEXT NOT NULL, target_project TEXT NOT NULL,
 target_path TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(version_id, assertion_key));
CREATE TABLE IF NOT EXISTS sources (sha256 TEXT PRIMARY KEY, raw BLOB NOT NULL);
"""
_RELATIONS = {'PRODUCES_ARTIFACT': {'artifact', 'schema'},
              'CONSUMES_SCHEMA': {'schema'}, 'TESTS_SYMBOL': {'symbol'}}


def lineage_path(store) -> Path:
    graph = Path(store.path)
    side = graph.with_name(graph.name + '.lineage.sqlite')
    for protected in (graph, graph.with_name(graph.name + '.sources.sqlite')):
        if side.is_symlink() or side.resolve() == protected.resolve():
            raise ValueError('Unsafe lineage sidecar path')
        if side.exists() and protected.exists() and os.path.samefile(side, protected):
            raise ValueError('Lineage sidecar aliases protected database')
    return side


def lineage_revision(store) -> str:
    return _revision(lineage_path(store))


def _shape(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f'Invalid {label} fields')


def _string(value, label, maximum=256):
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > maximum or any(ord(c) < 32 for c in value)):
        raise ValueError(f'Invalid {label}')
    return value


def _relative(value):
    _string(value, 'relative path', 4096)
    path = PurePosixPath(value)
    if (path.is_absolute() or str(path) != value or '..' in path.parts
            or value == '.' or '\\' in value or PureWindowsPath(value).drive):
        raise ValueError('Path must be canonical and project relative')
    return value


def _resolve(root, relative):
    root = Path(root)
    if not root.is_absolute():
        raise ValueError('invalid_project_root')
    root = root.resolve(strict=True)
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError('outside_project_or_symlink_escape')
    return resolved


def _project(connection, name):
    _string(name, 'project')
    rows = connection.execute('SELECT id,name,path FROM projects WHERE name=?', (name,)).fetchall()
    if len(rows) != 1:
        raise ValueError('Exact project not found or ambiguous')
    p = rows[0]
    if p['id'] in Store._protected_projects(connection):
        raise ValueError('protected_project')
    return {'project': p['name'], 'project_id': p['id'], 'project_path': p['path']}


def _repository(root):
    """Discover a bounded, actual Git ancestor; never accept caller-supplied roots."""
    project_root = Path(root)
    if not project_root.is_absolute():
        raise ValueError('invalid_project_root')
    project_root = project_root.resolve(strict=True)
    for candidate in (project_root, *list(project_root.parents)[:8]):
        if candidate == Path(candidate.anchor) or candidate == Path.home().resolve():
            break
        marker = candidate / '.git'
        if marker.is_symlink():
            raise ValueError('repository_marker_symlink')
        if not marker.exists():
            continue
        before = marker.stat()
        if not (stat.S_ISDIR(before.st_mode) or stat.S_ISREG(before.st_mode)):
            raise ValueError('invalid_repository_marker')
        marker_hash = None
        if stat.S_ISREG(before.st_mode):
            if before.st_size > 4096:
                raise ValueError('repository_marker_size_limit')
            with marker.open('rb') as handle:
                marker_raw = handle.read(4097)
            if len(marker_raw) != before.st_size:
                raise ValueError('repository_changed_during_validation')
            marker_hash = hashlib.sha256(marker_raw).hexdigest()
        # Ignore ambient Git overrides: the marker must identify this exact ancestor.
        environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        environment.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS='0')
        try:
            checked = subprocess.run(['git', '-C', str(candidate), 'rev-parse', '--show-toplevel'],
                                     capture_output=True, text=True, timeout=3, env=environment, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('repository_validation_unavailable') from exc
        if checked.returncode or Path(checked.stdout.strip()).resolve() != candidate:
            raise ValueError('invalid_repository_marker')
        after = marker.stat()
        # Child activity changes directory timestamps without replacing the repo.
        # Worktree marker files must instead remain byte-stable during validation.
        stable = (_identity(before) == _identity(after) if stat.S_ISREG(before.st_mode) else
                  (before.st_dev, before.st_ino, stat.S_IFMT(before.st_mode)) ==
                  (after.st_dev, after.st_ino, stat.S_IFMT(after.st_mode)))
        if marker.is_symlink() or not stable:
            raise ValueError('repository_changed_during_validation')
        return str(candidate), {'marker': str(marker), 'device': before.st_dev,
                                'inode': before.st_ino, 'sha256': marker_hash}
    raise ValueError('repository_root_not_found_within_8_parents')


def _capture(info, *, required, max_bytes=MAX_BYTES):
    resource_root = info.get('resource_root', info['project_path'])
    resolved = _resolve(resource_root, info['path'])
    if not resolved.exists():
        if required:
            raise ValueError('Required source or target file is missing')
        return None, None, str(resolved)
    if 'kind' not in info:
        raw, text, _ = _read(info['path'], info['project_path'], max_bytes)
        return raw, text, str(resolved)
    before = resolved.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('target_not_regular_file')
    if before.st_size > max_bytes:
        raise ValueError('target_size_limit')
    fd = os.open(resolved, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(fd, 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if not _same_file_binding(before, opened):
            raise ValueError('target_changed_during_read')
        raw = handle.read(max_bytes)
        after = os.fstat(handle.fileno())
    if (len(raw) != before.st_size or _identity(after) != _identity(opened)
            or _identity(resolved.stat()) != _identity(before)
            or _resolve(resource_root, info['path']) != resolved):
        raise ValueError('target_changed_during_read')
    text = None
    return raw, text, str(resolved)


def _digest(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def _identities_match(store, payloads):
    graph_stat = Path(store.path).stat()
    repositories = {}
    with closing(_ro(store.path)) as graph:
        for payload in payloads:
            if payload.get('graph_identity') != {
                    'path': str(Path(store.path).resolve()),
                    'device': graph_stat.st_dev, 'inode': graph_stat.st_ino}:
                return False
            for key in ('source', 'target'):
                info = payload[key]
                try:
                    current = _project(graph, info['project'])
                except ValueError:
                    return False
                if any(current[k] != info[k] for k in current):
                    return False
                if key == 'target' and info.get('scope') == 'repository':
                    try:
                        root = current['project_path']
                        if root not in repositories:
                            repositories[root] = _repository(root)
                        resource_root, repository_identity = repositories[root]
                    except (OSError, ValueError, RuntimeError):
                        return False
                    if (resource_root != info.get('resource_root')
                            or repository_identity != info.get('repository_identity')):
                        return False
    return True


def _recheck(store, payloads, graph_revision):
    if _revision(store.path) != graph_revision or not _identities_match(store, payloads):
        raise ValueError('graph_identity_changed')
    for payload in payloads:
        for key in ('source', 'target'):
            info = payload[key]
            raw, _, resolved = _capture(info, required=key == 'source' or info['kind'] != 'artifact')
            if _digest(raw) != info['sha256'] or resolved != info['resolved_path']:
                raise ValueError(f'{key}_changed_before_publish')
    if _revision(store.path) != graph_revision:
        raise ValueError('graph_identity_changed')


def import_lineage(store, manifest: dict, *, apply=False) -> dict:
    """Validate all declarations before publishing one manifest's atomic head.

    Errors raise ValueError (or filesystem/SQLite errors); no assertions are
    published on failure. Dry runs do not create any sidecar.
    """
    if type(apply) is not bool:
        raise ValueError('apply must be boolean')
    _shape(manifest, ('schema_version', 'manifest_id', 'assertions'), 'manifest')
    if type(manifest['schema_version']) is not int or manifest['schema_version'] != 1:
        raise ValueError('schema_version must be 1')
    _string(manifest['manifest_id'], 'manifest_id')
    assertions = manifest['assertions']
    if not isinstance(assertions, list) or not 0 <= len(assertions) <= 100:
        raise ValueError('Expected 0..100 assertions; an empty version retires the manifest head')
    try:
        canonical = json.dumps(manifest, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError('Manifest must be UTF-8 JSON') from exc
    if len(canonical) > MAX_MANIFEST_BYTES:
        raise ValueError('manifest_size_limit')
    sidepath = lineage_path(store)
    payloads, sources, keys = [], {}, set()
    observed = datetime.now(timezone.utc).isoformat()
    with closing(_ro(store.path)) as graph:
        # SQLite may materialize an empty WAL on the first read connection.
        graph.execute('SELECT name FROM sqlite_master LIMIT 1').fetchone()
        graph_revision = _revision(store.path)
        graph_stat = Path(store.path).stat()
        graph_identity = {'path': str(Path(store.path).resolve()),
                          'device': graph_stat.st_dev, 'inode': graph_stat.st_ino}
        for assertion in assertions:
            _shape(assertion, ('id', 'relation', 'source', 'target', 'evidence'), 'assertion')
            key = _string(assertion['id'], 'assertion id')
            if key in keys:
                raise ValueError('Duplicate assertion id')
            keys.add(key)
            relation = _string(assertion['relation'], 'relation')
            if relation not in _RELATIONS:
                raise ValueError('Unsupported relation')
            _shape(assertion['source'], ('project', 'path'), 'source')
            target = assertion['target']
            if not isinstance(target, dict):
                raise ValueError('Invalid target')
            target_keys = {'project', 'path', 'kind'}
            if target.get('kind') == 'symbol':
                target_keys.add('symbol')
            if 'scope' in target:
                target_keys.add('scope')
            _shape(target, target_keys, 'target')
            scope = target.get('scope', 'project')
            if not isinstance(scope, str) or scope not in ('project', 'repository'):
                raise ValueError('Invalid target scope')
            kind = _string(target['kind'], 'target kind')
            if kind not in _RELATIONS[relation]:
                raise ValueError('Relation and target kind are incompatible')
            infos = {}
            source_text = None
            for label, descriptor in (('source', assertion['source']), ('target', target)):
                info = dict(_project(graph, descriptor['project']), path=_relative(descriptor['path']))
                if label == 'target':
                    info['kind'] = kind
                    info['scope'] = scope
                    if scope == 'repository':
                        info['resource_root'], info['repository_identity'] = _repository(info['project_path'])
                    else:
                        info['resource_root'] = str(Path(info['project_path']).resolve(strict=True))
                    if kind == 'symbol':
                        info['symbol'] = _string(descriptor['symbol'], 'symbol', 1024)
                raw, text, resolved = _capture(info, required=label == 'source' or kind != 'artifact')
                info.update(sha256=_digest(raw), resolved_path=resolved)
                if raw is not None:
                    sources[info['sha256']] = raw
                    if sum(map(len, sources.values())) > MAX_MANIFEST_BYTES:
                        raise ValueError('manifest_source_size_limit')
                if label == 'source':
                    source_text = text
                infos[label] = info
            evidence = assertion['evidence']
            if not isinstance(evidence, list) or not 1 <= len(evidence) <= 4:
                raise ValueError('Expected 1..4 evidence ranges')
            lines, excerpts, count = source_text.splitlines(), [], 0
            for item in evidence:
                _shape(item, ('start_line', 'end_line', 'sha256', 'quote'), 'evidence')
                start, end = item['start_line'], item['end_line']
                if (type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines)
                        or end - start + 1 > 100):
                    raise ValueError('Invalid evidence line range')
                if (not isinstance(item['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', item['sha256'])
                        or item['sha256'] != infos['source']['sha256']):
                    raise ValueError('Evidence full-source sha256 mismatch')
                quote = '\n'.join(lines[start - 1:end])
                if not isinstance(item['quote'], str) or item['quote'] != quote:
                    raise ValueError('Evidence quote mismatch')
                count += len(quote)
                if count > 12000:
                    raise ValueError('Evidence excerpt size limit')
                excerpts.append(dict(item, cite=f"{infos['source']['project']}:{infos['source']['path']}#L{start}-L{end}"))
            payloads.append(dict(infos, assertion_key=key, relation=relation, evidence=excerpts,
                                 assertion_status='declared', basis='explicit_manifest', runtime_status='unverified',
                                 extractor_version='lineage_manifest_v1', observed_at=observed,
                                 graph_identity=graph_identity))
    _recheck(store, payloads, graph_revision)
    # Include resolved identities so reindexing/re-rooting cannot reuse old provenance.
    identity = [{k: p[k] for k in ('source', 'target', 'graph_identity')} for p in payloads]
    digest = hashlib.sha256(canonical + json.dumps(identity, sort_keys=True).encode()).hexdigest()
    report = dict(status='planned', apply=apply, manifest_id=manifest['manifest_id'],
                  content_hash=digest, assertion_count=len(payloads), version_id=None)
    if sidepath.exists():
        with closing(_ro(sidepath)) as side:
            head = side.execute('SELECT v.id,v.content_hash FROM manifest_heads h JOIN manifest_versions v ON v.id=h.version_id WHERE h.manifest_id=?', (manifest['manifest_id'],)).fetchone()
            if head and head['content_hash'] == digest:
                return dict(report, status='unchanged', version_id=head['id'])
    if not apply:
        return report
    # Revalidate before even opening a writable sidecar.
    _recheck(store, payloads, graph_revision)
    with closing(sqlite3.connect(lineage_path(store))) as side:
        side.executescript(_SCHEMA)
        with side:
            side.execute('BEGIN IMMEDIATE')
            _recheck(store, payloads, graph_revision)
            existing = side.execute('SELECT id FROM manifest_versions WHERE content_hash=?', (digest,)).fetchone()
            if existing:
                version = existing[0]
            else:
                version = side.execute('INSERT INTO manifest_versions(manifest_id,content_hash,created_at) VALUES(?,?,?)',
                                       (manifest['manifest_id'], digest, observed)).lastrowid
                side.executemany('INSERT OR IGNORE INTO sources(sha256,raw) VALUES(?,?)', sources.items())
                for payload in payloads:
                    side.execute('INSERT INTO assertions(version_id,assertion_key,relation,source_project,target_project,target_path,payload) VALUES(?,?,?,?,?,?,?)',
                                 (version, payload['assertion_key'], payload['relation'], payload['source']['project'],
                                  payload['target']['project'], payload['target']['path'], json.dumps(payload, sort_keys=True)))
            _recheck(store, payloads, graph_revision)
            side.execute('INSERT INTO manifest_heads(manifest_id,version_id) VALUES(?,?) ON CONFLICT(manifest_id) DO UPDATE SET version_id=excluded.version_id WHERE manifest_heads.version_id != excluded.version_id',
                         (manifest['manifest_id'], version))
    return dict(report, status='created', version_id=version)


def read_assertions(store) -> list[dict]:
    """Read active manifest versions only, without creating storage."""
    path = lineage_path(store)
    if not path.exists():
        return []
    with closing(_ro(path)) as side:
        rows = side.execute('SELECT a.id,a.version_id,h.manifest_id,a.payload FROM assertions a JOIN manifest_heads h ON h.version_id=a.version_id ORDER BY a.id')
        return [dict(json.loads(r['payload']), id=r['id'], version_id=r['version_id'], manifest_id=r['manifest_id']) for r in rows]


def provenance_status(store, payload, *, max_bytes=MAX_MANIFEST_BYTES) -> dict:
    """Report current bytes/identity, never promote declarations to proven facts."""
    if type(max_bytes) is not int or not 0 <= max_bytes <= MAX_MANIFEST_BYTES:
        raise ValueError('Invalid freshness read budget')
    try:
        matches = _identities_match(store, [payload])
    except (OSError, ValueError, sqlite3.Error):
        matches = False
    result = {'graph_identity': 'current' if matches else 'changed', 'statement_truth': 'unverified', 'checked_bytes': 0}
    for label in ('source', 'target'):
        info = payload[label]
        status = dict(state='unknown', stored_hash=info['sha256'], current_hash=None, hash_algorithm='sha256')
        if not matches:
            status['reason'] = 'graph_identity_changed'
        elif result['checked_bytes'] >= max_bytes:
            status['reason'] = 'read_budget_exhausted'
        else:
            allowance = min(MAX_BYTES, max_bytes - result['checked_bytes'])
            try:
                raw, _, resolved = _capture(info, required=label == 'source' or info['kind'] != 'artifact', max_bytes=allowance)
                result['checked_bytes'] += len(raw) if raw is not None else 0
                current = _digest(raw)
                status.update(current_hash=current)
                if resolved != info['resolved_path']:
                    status.update(state='changed', reason='resolved_path_changed')
                elif current is None:
                    status['reason'] = 'target_not_present'
                else:
                    status.update(state='current' if current == info['sha256'] else 'changed',
                                  reason='hash_matches' if current == info['sha256'] else 'hash_differs')
            except (OSError, ValueError, RuntimeError) as exc:
                result['checked_bytes'] += allowance
                status['reason'] = str(exc)[:160]
        result[label + '_freshness'] = status
    return result
