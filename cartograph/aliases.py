"""Append-only explicit associations; never merge identities or modify the graph."""
from __future__ import annotations
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

from .source_snapshots import _ro
from .skill_catalog import catalog_path

KINDS = ('project', 'package', 'paper', 'repo', 'model', 'dataset', 'person', 'topic')
MAX_CHAIN = 32
_SCHEMA = """
CREATE TABLE IF NOT EXISTS alias_events (
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL, alias TEXT NOT NULL,
 action TEXT NOT NULL, request_id TEXT NOT NULL, request TEXT NOT NULL,
 payload TEXT NOT NULL, UNIQUE(kind,alias,request_id));
CREATE INDEX IF NOT EXISTS alias_events_head ON alias_events(kind,alias,id);
CREATE TRIGGER IF NOT EXISTS alias_events_no_update BEFORE UPDATE ON alias_events
 BEGIN SELECT RAISE(ABORT, 'alias events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS alias_events_no_delete BEFORE DELETE ON alias_events
 BEGIN SELECT RAISE(ABORT, 'alias events are append-only'); END;
"""


def alias_path(store):
    graph = Path(store.path)
    side = graph.with_name(graph.name + '.aliases.sqlite')
    protected = [graph, catalog_path()]
    protected += [graph.with_name(graph.name + suffix) for suffix in
                  ('.sources.sqlite', '.lineage.sqlite', '.catalog.sqlite', '.handoffs.sqlite')]
    for candidate in (side, *(Path(str(side) + suffix) for suffix in ('-journal', '-wal', '-shm'))):
        for target in protected:
            if (candidate.is_symlink() or candidate.resolve() == target.resolve()
                    or (candidate.exists() and target.exists() and os.path.samefile(candidate, target))):
                raise ValueError('Unsafe aliases sidecar path')
    return side


def _text(value, label, maximum=512):
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > maximum or any(ord(c) < 32 for c in value)):
        raise ValueError(f'Invalid {label}')
    return value


def _kind(kind):
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError('Invalid alias kind')


def _identity(graph, kind, name):
    if kind == 'project':
        rows = graph.execute('SELECT id,name,path FROM projects WHERE name=?', (name,)).fetchmany(2)
    else:
        rows = graph.execute('SELECT id,kind,name FROM entities WHERE kind=? AND name=?', (kind, name)).fetchmany(2)
    if len(rows) != 1:
        raise ValueError('Exact graph identity not found or ambiguous')
    return dict(rows[0])


def _graph_identity(store):
    path = Path(store.path)
    stat = path.stat()
    return dict(path=str(path.resolve()), device=stat.st_dev, inode=stat.st_ino)


def _head(side, kind, alias):
    row = side.execute('SELECT payload FROM alias_events WHERE kind=? AND alias=? ORDER BY id DESC LIMIT 1',
                       (kind, alias)).fetchone()
    event = json.loads(row[0]) if row else None
    return event if event and event['action'] == 'set' else None


def _matches(store, graph, event):
    try:
        return (event['graph_identity'] == _graph_identity(store)
                and all(_identity(graph, event['kind'], event[key]['name']) == event[key]
                        for key in ('source', 'target')))
    except (OSError, ValueError, sqlite3.Error):
        return False


def _walk(store, graph, side, kind, name):
    chain, ids, seen = [name], [], {name}
    for depth in range(MAX_CHAIN + 1):
        event = _head(side, kind, chain[-1]) if side else None
        if event is None:
            if not ids:
                try:
                    ids.append(_identity(graph, kind, name)['id'])
                except ValueError:
                    pass
            return dict(state='declared' if len(chain) > 1 else 'not_linked', canonical=chain[-1],
                        chain=chain, graph_ids=ids, chain_count=len(chain) - 1)
        if not _matches(store, graph, event):
            return dict(state='identity_changed', canonical=None, chain=chain, graph_ids=ids,
                        chain_count=len(chain) - 1)
        if depth == MAX_CHAIN:
            raise ValueError('Alias chain exceeds bounded depth')
        if not ids:
            ids.append(event['source']['id'])
        target = event['target']['name']
        if target in seen:
            raise ValueError('Alias cycle detected')
        seen.add(target)
        chain.append(target)
        ids.append(event['target']['id'])


def _write(store, *, kind, alias, action, reason, request_id, canonical=None, evidence=None):
    _kind(kind)
    _text(alias, 'alias')
    _text(reason, 'reason', 2048)
    _text(request_id, 'request_id', 128)
    request = dict(kind=kind, alias=alias, action=action, reason=reason, canonical=canonical, evidence=evidence)
    serialized = json.dumps(request, sort_keys=True)
    sidepath = alias_path(store)
    with closing(_ro(store.path)) as graph:
        source = _identity(graph, kind, alias) if action == 'set' else None
        target = _identity(graph, kind, canonical) if action == 'set' else None
        identity = _graph_identity(store)
        if action == 'retire' and not sidepath.exists():
            raise ValueError('Alias is not active')
        with closing(sqlite3.connect(sidepath)) as side:
            side.executescript(_SCHEMA)
            with side:
                side.execute('BEGIN IMMEDIATE')
                replay = side.execute('SELECT request,payload FROM alias_events WHERE kind=? AND alias=? AND request_id=?',
                                      (kind, alias, request_id)).fetchone()
                if replay:
                    if replay[0] != serialized:
                        raise ValueError('request_id conflicts with an earlier request')
                    return dict(json.loads(replay[1]), status='unchanged')
                active = _head(side, kind, alias)
                if action == 'set':
                    if active:
                        raise ValueError('Alias already active; retire it before replacement')
                    walk = _walk(store, graph, side, kind, canonical)
                    if walk['state'] == 'identity_changed':
                        raise ValueError('Canonical chain identity_changed')
                    if alias in walk['chain']:
                        raise ValueError('Alias cycle detected')
                    if walk['chain_count'] + 1 > MAX_CHAIN:
                        raise ValueError('Alias chain exceeds bounded depth')
                elif active is None:
                    raise ValueError('Alias is not active')
                event_id = side.execute('SELECT COALESCE(MAX(id),0)+1 FROM alias_events').fetchone()[0]
                event = dict(request, event_id=event_id, graph_identity=identity, source=source, target=target,
                             observed_at=datetime.now(timezone.utc).isoformat(),
                             statement_truth='unverified', basis='explicit_association',
                             retired_event_id=active['event_id'] if action == 'retire' else None)
                if action == 'set' and not _matches(store, graph, event):
                    raise ValueError('graph_identity_changed')
                side.execute('INSERT INTO alias_events(id,kind,alias,action,request_id,request,payload) VALUES(?,?,?,?,?,?,?)',
                             (event_id, kind, alias, action, request_id, serialized, json.dumps(event, sort_keys=True)))
                if action == 'set' and not _matches(store, graph, event):
                    raise ValueError('graph_identity_changed')
                return dict(event, status='created')


def set_alias(store, *, kind, alias, canonical, reason, evidence, request_id):
    """Declare an association between two existing names, with unverified evidence."""
    _text(canonical, 'canonical')
    if alias == canonical:
        raise ValueError('Alias and canonical must differ')
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 5:
        raise ValueError('Expected 1..5 evidence descriptions or citations')
    for item in evidence:
        _text(item, 'evidence', 2048)
    return _write(store, kind=kind, alias=alias, canonical=canonical, action='set', reason=reason,
                  evidence=evidence, request_id=request_id)


def retire_alias(store, *, kind, alias, reason, request_id):
    """Append a retirement, preserving the original association and evidence."""
    return _write(store, kind=kind, alias=alias, action='retire', reason=reason, request_id=request_id)


def resolve_alias(store, *, kind, name):
    _kind(kind)
    _text(name, 'name')
    path = alias_path(store)
    with closing(_ro(store.path)) as graph:
        if path.exists():
            with closing(_ro(path)) as side:
                result = _walk(store, graph, side, kind, name)
        else:
            result = _walk(store, graph, None, kind, name)
    return dict(result, kind=kind, name=name, statement_truth='unverified', basis='explicit_association')


def list_aliases(store, *, kind=None, limit=20, offset=0, history=False):
    if kind is not None:
        _kind(kind)
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 100000:
        raise ValueError('Invalid pagination bounds')
    if type(history) is not bool:
        raise ValueError('history must be boolean')
    result = dict(aliases=[], total=0, limit=limit, offset=offset, history=history)
    path = alias_path(store)
    if not path.exists():
        return result
    clause = 'WHERE 1=1'
    params = []
    if kind is not None:
        clause += ' AND e.kind=?'
        params.append(kind)
    if not history:
        clause += " AND e.action='set' AND e.id=(SELECT MAX(h.id) FROM alias_events h WHERE h.kind=e.kind AND h.alias=e.alias)"
    with closing(_ro(path)) as side:
        result['total'] = side.execute('SELECT COUNT(*) FROM alias_events e ' + clause, params).fetchone()[0]
        rows = side.execute('SELECT payload FROM alias_events e ' + clause + ' ORDER BY e.id DESC LIMIT ? OFFSET ?',
                            (*params, limit, offset)).fetchall()
    result['aliases'] = [json.loads(row[0]) for row in rows]
    return result
