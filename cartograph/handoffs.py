"""Immutable agent reports bound to internally retrieved task evidence.

Only the handoff sidecar is writable. Ready refers to selected evidence, never
agent correctness, semantic freshness, exhaustive coverage, or passing tests.
"""
from __future__ import annotations
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import uuid

from .config import index_dir, load_config
from .evidence import expand_evidence
from .graph_queries import _revision
from .lineage_store import lineage_revision
from .lineage_queries import lineage_evidence
from .skill_catalog import catalog_path, read_skill
from .source_snapshots import expand_snapshot, snapshot_revision
from .storage import Store

MAX_BYTES = 2 * 1024 * 1024
_ERRORS = (ValueError, OSError, sqlite3.Error, RuntimeError)
_SCHEMA = '''CREATE TABLE IF NOT EXISTS handoffs (
 handoff_id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS handoffs_no_update BEFORE UPDATE ON handoffs
 BEGIN SELECT RAISE(ABORT, 'handoffs are immutable'); END;
CREATE TRIGGER IF NOT EXISTS handoffs_no_delete BEFORE DELETE ON handoffs
 BEGIN SELECT RAISE(ABORT, 'handoffs are immutable'); END;'''


def handoff_path(store) -> Path:
    graph = Path(store.path).absolute()
    side = graph.with_name(graph.name + '.handoffs.sqlite')
    protected = [graph, graph.with_name(graph.name + '.sources.sqlite'),
                 graph.with_name(graph.name + '.lineage.sqlite'), catalog_path()]
    for target in (side, Path(str(side) + '-journal'), Path(str(side) + '-wal'), Path(str(side) + '-shm')):
        if target.is_symlink():
            raise ValueError('Unsafe handoff sidecar symlink')
        if target.exists():
            if not stat.S_ISREG(target.stat().st_mode):
                raise ValueError('Handoff sidecar must be a regular file')
            for other in protected:
                if target.resolve() == other.resolve() or (other.exists() and os.path.samefile(target, other)):
                    raise ValueError('Handoff sidecar aliases protected storage')
    return side


def _ro(path):
    return sqlite3.connect(Path(path).absolute().as_uri() + '?mode=ro', uri=True)


def _text(value, label, maximum=16384):
    if not isinstance(value, str) or not value.strip() or '\x00' in value or len(value) > maximum:
        raise ValueError(f'{label} must be nonempty text of at most {maximum} characters')
    return value.strip()


def _json(value):
    raw = json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True)
    if len(raw.encode()) > MAX_BYTES:
        raise ValueError('Handoff exceeds the 2 MiB total bound')
    return raw


def _reported_list(value, label):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError(f'{label} must be a list of at most 100 strings')
    return [_text(item, label) for item in value]


def _replay(saved, fingerprint):
    if saved['request_fingerprint'] != fingerprint:
        raise ValueError('request_id already belongs to a different handoff request')
    return saved


def _lookup(path, column, key):
    if not path.exists():
        return None
    with closing(_ro(path)) as db:
        try:
            row = db.execute(f'SELECT substr(payload,1,?) FROM handoffs WHERE {column}=?',
                             (MAX_BYTES + 1, key)).fetchone()
        except sqlite3.OperationalError as exc:
            # Another creator may have exclusively created the file but not yet
            # committed its schema. The final unique insert resolves that race.
            if str(exc) == 'no such table: handoffs':
                return None
            raise
    if not row:
        return None
    if len(row[0].encode()) > MAX_BYTES:
        raise ValueError('Stored handoff exceeds the 2 MiB bound')
    result = json.loads(row[0])
    if not isinstance(result, dict) or result.get('schema_version') != 1:
        raise ValueError('Invalid handoff record')
    return result


def _project(store, project):
    with store.cursor() as db:
        row = db.execute('SELECT id,name,path FROM projects WHERE name=?', (project,)).fetchone()
    if row is None:
        raise ValueError('Project not found in exact project scope')
    return dict(row)


def _file_state(path):
    try:
        s = path.stat()
        return dict(path=str(path.absolute()), device=s.st_dev, inode=s.st_ino,
                    size=s.st_size, mtime_ns=s.st_mtime_ns, ctime_ns=s.st_ctime_ns)
    except FileNotFoundError:
        return dict(path=str(path.absolute()), state='absent')


def _state(store, project):
    from .coverage import _FILES
    from .embed import building_dir, _complete
    info = store.path.stat()
    state = dict(graph_identity=dict(path=str(store.path.resolve()), device=info.st_dev, inode=info.st_ino),
                 project=_project(store, project), graph_revision=_revision(store.path))
    for key, fn in [('source_snapshot_revision', snapshot_revision), ('lineage_revision', lineage_revision)]:
        try:
            state[key] = fn(store)
        except _ERRORS:
            state[key] = 'unavailable'
    published = index_dir()
    # Match Index's serving choice. An unrelated active rebuild must not
    # invalidate a packet served by an unchanged published index.
    directories = (published,) if _complete(published) else (published, building_dir())
    names = (*_FILES, 'progress.json', 'build-manifest.json', 'ann.json',
             'ann/centroids.npy', 'ann/codebooks.npy', 'ann/rows.npy',
             'ann/codes.npy', 'ann/offsets.npy')
    state['index_state'] = [_file_state(d / name) for d in directories for name in names]
    state['index_revision'] = hashlib.sha256(_json(state['index_state']).encode()).hexdigest()
    return state


def _expand(store, handle):
    args = {key: value for key, value in handle.items() if key != 'tool'}
    args.update(before=0, after=0, max_tokens=2000)
    if handle.get('tool') == 'expand_evidence':
        if not handle.get('expected_file_hash'):
            raise ValueError('Missing captured file hash')
        return expand_evidence(store, **args)
    if handle.get('tool') == 'expand_source_snapshot':
        if not handle.get('expected_source_hash'):
            raise ValueError('Missing captured snapshot hash')
        return expand_snapshot(store, **args)
    raise ValueError('Unsupported evidence handle')


def _lineage_current(record):
    provenance = record.get('provenance_status', {})
    return (not record.get('historical', True) and provenance.get('graph_identity') == 'current'
            and all(provenance.get(key, {}).get('state') == 'current'
                    for key in ('source_freshness', 'target_freshness')))


def create_handoff(store, *, project, goal, summary, open_questions=None,
                   test_results=None, skills=None, lineage_ids=None, request_id, max_tokens=4000) -> dict:
    """Capture authentic task_context and pin full, exact saved skill instructions."""
    from .retrieve import task_context
    request_id = _text(request_id, 'request_id', 200)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]*', request_id):
        raise ValueError('Invalid request_id; use letters, numbers, dot, underscore, colon or hyphen')
    side = handoff_path(store)
    project = _text(project, 'project', 4096)
    goal = _text(goal, 'goal')
    summary = _text(summary, 'summary', 65536)
    if type(max_tokens) is not int or not 200 <= max_tokens <= 50000:
        raise ValueError('max_tokens must be an integer in 200..50000')
    if skills is None:
        skills = []
    if not isinstance(skills, list) or len(skills) > 32:
        raise ValueError('skills must be a list of at most 32 exact skill_id/version selections')
    normalized_skills = []
    for selection in skills:
        if not isinstance(selection, dict) or set(selection) != {'skill_id', 'version'}:
            raise ValueError('Each skill requires exactly skill_id and version')
        normalized_skills.append(dict(skill_id=_text(selection['skill_id'], 'skill_id'),
                                      version=_text(selection['version'], 'version')))
    skills = normalized_skills
    if lineage_ids is None:
        lineage_ids = []
    if (not isinstance(lineage_ids, list) or len(lineage_ids) > 20
            or any(type(value) is not int or not 1 <= value < 2**63 for value in lineage_ids)):
        raise ValueError('lineage_ids must be a list of at most 20 positive assertion IDs')
    lineage_ids = sorted(set(lineage_ids))
    open_questions = _reported_list(open_questions, 'open_questions')
    test_results = _reported_list(test_results, 'test_results')
    request = dict(project=project, goal=goal, summary=summary, open_questions=open_questions,
                   test_results=test_results, skills=skills, lineage_ids=lineage_ids, max_tokens=max_tokens)
    fingerprint = hashlib.sha256(_json(request).encode()).hexdigest()
    prior = _lookup(side, 'request_id', request_id)
    if prior is not None:
        return _replay(prior, fingerprint)
    report = dict(summary=summary, open_questions=open_questions, test_results=test_results,
                  semantics='agent_reported_not_independently_verified; never passing-test proof')
    _json(report)
    readonly = Store(store.path, read_only=True)
    initial = _state(readonly, project)
    catalog_before = _file_state(catalog_path())
    packet = task_context(goal, readonly, load_config(), project=project, max_tokens=max_tokens)
    if packet.get('corpus_revision') != initial['graph_revision']:
        raise ValueError('Graph changed during handoff capture; retry')
    # The evidence API binds each ID to the exact recorded source or target
    # project. Unknown/out-of-scope IDs fail closed rather than becoming queries.
    lineage = [lineage_evidence(readonly, assertion_id, project=project, max_tokens=4000)
               for assertion_id in lineage_ids]
    pinned = []
    for selection in skills:
        selected = read_skill(_text(selection['skill_id'], 'skill_id'), _text(selection['version'], 'version'))
        if selected['source']['current_hash'] != selected['version']:
            raise ValueError('Pin the current saved skill version')
        if (selected['source_observation']['status'] != 'current'
                or selected['source_observation']['selected_version_matches_source'] is not True):
            raise ValueError('Pinned skill source is not current; sync and select its current version')
        pinned.append(selected)
    handles = [chunk['expand_with'] for chunk in packet.get('chunks', []) if 'expand_with' in chunk]
    observations = []
    for handle in handles:
        try:
            observations.append(_expand(readonly, handle)['source_freshness'])
        except _ERRORS as exc:
            observations.append(dict(state='unavailable', error=type(exc).__name__))
    selected_chunks = [c for c in packet.get('chunks', []) if 'expand_with' in c]
    for chunk, observation in zip(selected_chunks, observations):
        earlier = chunk.get('source_freshness', {})
        if any(earlier.get(key) != observation.get(key) for key in ('state', 'current_hash')):
            raise ValueError('Source changed during handoff capture; retry')
    if initial != _state(readonly, project) or catalog_before != _file_state(catalog_path()):
        raise ValueError('Evidence changed during handoff capture; retry')
    for selected in pinned:
        if read_skill(selected['id'], selected['version']) != selected:
            raise ValueError('Skill changed during handoff capture; retry')
    for original in lineage:
        if lineage_evidence(readonly, original['assertion_id'], project=project, max_tokens=4000) != original:
            raise ValueError('Lineage source changed during handoff capture; retry')
    now = datetime.now(timezone.utc).isoformat()
    result = dict(schema_version=1, handoff_id=uuid.uuid4().hex, request_id=request_id,
                  request_fingerprint=fingerprint,
                  created_at=now, goal=goal, **initial, task_packet=packet,
                  evidence_handles=handles, source_observations=observations, skills=pinned,
                  lineage_ids=lineage_ids, lineage_evidence=lineage,
                  agent_reported=report, capture_receipt=dict(captured_at=now, packet_origin='internal_task_context',
                  revision_consistent=True, semantics='selected_evidence_only_not_exhaustive_or_test_verification'))
    payload = _json(result)
    if not side.exists():
        try:
            fd = os.open(side, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except FileExistsError:
            pass
    handoff_path(readonly)
    with closing(sqlite3.connect(side)) as db:
        db.executescript(_SCHEMA)
        with db:
            db.execute('INSERT OR IGNORE INTO handoffs VALUES(?,?,?)', (result['handoff_id'], request_id, payload))
    return _replay(_lookup(side, 'request_id', request_id), fingerprint)


def read_handoff(store, handoff_id) -> dict:
    result = _lookup(handoff_path(store), 'handoff_id', _text(handoff_id, 'handoff_id', 200))
    if result is None:
        raise ValueError('Unknown handoff ID')
    return result


def resume_handoff(store, handoff_id) -> dict:
    """Revalidate saved handles, returning original evidence and skill instructions."""
    saved = read_handoff(store, handoff_id)
    readonly = Store(store.path, read_only=True)
    checks = []

    def check(name, okay, detail=None):
        checks.append(dict(check=name, state='current' if okay else 'needs_refresh', detail=detail))

    try:
        current = _state(readonly, saved['project']['name'])
        for key, value in current.items():
            check(key, value == saved.get(key) and value != 'unavailable')
    except _ERRORS as exc:
        current = None
        check('graph_or_project', False, type(exc).__name__)
    handles = saved.get('evidence_handles', [])
    check('selected_evidence', bool(handles or saved.get('lineage_evidence')))
    for i, handle in enumerate(handles):
        try:
            expanded = _expand(readonly, handle)
            check(f'evidence:{i}', expanded['source_freshness']['state'] == 'current', expanded['source_freshness'])
        except _ERRORS as exc:
            check(f'evidence:{i}', False, type(exc).__name__)
    for original in saved.get('lineage_evidence', []):
        assertion_id = original['assertion_id']
        try:
            observed = lineage_evidence(readonly, assertion_id, project=saved['project']['name'], max_tokens=4000)
            okay = (_lineage_current(original) and _lineage_current(observed)
                    and observed['manifest_revision'] == original['manifest_revision']
                    and all(observed[key] == original[key] for key in ('source', 'target', 'evidence', 'historical')))
            check(f'lineage:{assertion_id}', okay, observed['provenance_status'])
        except _ERRORS as exc:
            check(f'lineage:{assertion_id}', False, type(exc).__name__)
    for i, selected in enumerate(saved.get('skills', [])):
        try:
            observed = read_skill(selected['id'], selected['version'])
            okay = (observed['version'] == selected['version'] and observed['text'] == selected['text']
                    and observed['source'] == selected['source']
                    and observed['source_observation']['status'] == 'current'
                    and observed['source']['current_hash'] == selected['version'])
            check(f'skill:{i}', okay, observed['source_observation'])
        except _ERRORS as exc:
            check(f'skill:{i}', False, type(exc).__name__)
    packet = saved['task_packet']
    check('capture_availability', not any(packet.get(key) for key in
          ('source_snapshot_partial', 'source_snapshot_error', 'skill_catalog_status'))
          and all(o.get('state') == 'current' for o in saved.get('source_observations', []))
          and all(s['source_observation']['status'] == 'current' for s in saved.get('skills', [])))
    if packet.get('lineage_context'):
        check('lineage_context', current is not None and
              packet['lineage_context']['revision'] == current['lineage_revision'] != 'unavailable')
    try:
        check('stable_resume_revision', current is not None and current == _state(readonly, saved['project']['name']))
    except _ERRORS:
        check('stable_resume_revision', False)
    reasons = [c['check'] for c in checks if c['state'] != 'current']
    return dict(state='needs_refresh' if reasons else 'ready', checks=checks, reasons=reasons,
                handoff=saved, checked_at=datetime.now(timezone.utc).isoformat(),
                semantics='ready_only_for_saved_selected_evidence; agent_reports_are_not_test_proof')
