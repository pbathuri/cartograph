"""Explicit real-task journal; retrieval stays read-only and outcomes stay agent-reported."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import skill_outcomes as skills
from .config import home


def tasks_path():
    return home() / 'skills' / 'tasks.sqlite'


def _connect(write=False):
    path = skills._safe_path(tasks_path()).absolute()
    if not write and not path.exists():
        return None
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path.as_uri() + ('?mode=rwc' if write else '?mode=ro'), uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    if write:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS tasks(task_id TEXT PRIMARY KEY,snapshot TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY,task_id TEXT NOT NULL,event TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS requests(request_id TEXT PRIMARY KEY,payload TEXT NOT NULL,response TEXT NOT NULL)')
        db.execute('CREATE INDEX IF NOT EXISTS task_events_by_task ON events(task_id,seq)')
        for table in ('tasks', 'events', 'requests'):
            for operation in ('UPDATE', 'DELETE'):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{operation.lower()}_{table} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'append-only journal'); END")
    return db


def _key(request_id, payload):
    return skills._json([payload['operation'], payload.get('task_id'), request_id])


def _replay(db, request_id, payload):
    if db is None:
        return None
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='requests'").fetchone():
        return None  # A concurrent first writer has not published its schema yet.
    row = db.execute('SELECT payload,response FROM requests WHERE request_id=?', (_key(request_id, payload),)).fetchone()
    if row:
        if row['payload'] != skills._json(payload):
            raise ValueError('request_id already used with a different payload')
        return json.loads(row['response'])
    return None


def _save(db, request_id, payload, response):
    db.execute('INSERT INTO requests VALUES(?,?,?)', (_key(request_id, payload), skills._json(payload), skills._json(response)))


def _event(db, task_id, stage, **fields):
    event = dict(stage=stage, observed_at=datetime.now(timezone.utc).isoformat(), assessment='agent_reported', **fields)
    db.execute('INSERT INTO events(task_id,event) VALUES(?,?)', (task_id, skills._json(event)))


def _linked(run_id):
    try:
        run = skills.read_skill_run(run_id)
        return {k: run[k] for k in ('run_id', 'skill_id', 'version', 'stage', 'outcome')}
    except (OSError, ValueError, sqlite3.Error) as exc:
        return dict(run_id=run_id, stage='unavailable', outcome=None, error=str(exc)[:300])


def _task(db, task_id):
    row = db.execute('SELECT snapshot FROM tasks WHERE task_id=?', (task_id,)).fetchone()
    if row is None:
        raise ValueError('Unknown task')
    task = json.loads(row['snapshot'])
    events = [json.loads(r[0]) for r in db.execute('SELECT event FROM events WHERE task_id=? ORDER BY seq', (task_id,))]
    task['events'] = events
    task['linked_skills'] = [_linked(e['run_id']) for e in events if e['stage'] == 'skill_linked']
    task['state'] = 'finished' if events[-1]['stage'] == 'finished' else 'open'
    task['outcome'] = events[-1].get('outcome')
    task['assessment'] = 'agent_reported_not_execution_verification'
    task['next_action'] = ('Task closed; reports and artifact hashes are not independent verification.' if task['state'] == 'finished'
                           else 'Read relevant exact skill versions, skill_begin with this goal/workspace, task_link_skill; report applied/outcome honestly, then task_finish. No suitable skill requires an explicit reason at finish.')
    if not task['catalog_refresh'].get('ok', False):
        task['next_action'] = 'Catalog refresh degraded (' + str(task['catalog_refresh'].get('state', 'unknown')) + '); inspect source freshness, do not assume current skills. ' + task['next_action']
    return task


def _workspace(workspace):
    skills._string(workspace, 'workspace')
    root = Path(workspace)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError('workspace must be an existing absolute directory')
    root = root.resolve(strict=True)
    info = root.stat()
    return str(root), dict(device=info.st_dev, inode=info.st_ino)


def begin_task(store, cfg, *, goal, workspace, request_id, cwd=None, project=None, max_tokens=3000, required_evidence=None):
    """Retrieve scoped evidence and record the actual recommendation, never implied skill use."""
    skills._string(goal, 'goal')
    skills._string(request_id, 'request_id', 256)
    skills._string(workspace, 'workspace')
    for key, value in (('cwd', cwd), ('project', project)):
        if value is not None:
            skills._string(value, key)
    if type(max_tokens) is not int or not 500 <= max_tokens <= 12000:
        raise ValueError('max_tokens must be 500..12000')
    if required_evidence is not None:
        if (not isinstance(required_evidence, list) or len(required_evidence) > 3
                or any(value not in ('source', 'implementation', 'tests') for value in required_evidence)):
            raise ValueError('required_evidence must contain at most three allowed candidate types')
        if len(set(required_evidence)) != len(required_evidence):
            raise ValueError('required_evidence candidate types must be distinct')
    payload = dict(operation='begin', goal=goal, workspace=workspace, cwd=cwd, project=project,
                   max_tokens=max_tokens, required_evidence=required_evidence)
    db = _connect()
    try:
        replay = _replay(db, request_id, payload)
        if replay is not None:
            return replay
    finally:
        if db is not None:
            db.close()
    root, identity = _workspace(workspace)
    from .skill_catalog import ensure_catalog_refresh
    from .retrieve import task_context
    from .capabilities import packet_issues
    refresh = ensure_catalog_refresh(allow_write=True)
    refresh = {key: value for key, value in refresh.items() if key in {'state', 'ok', 'local_only', 'reason', 'checked_at', 'observed_at', 'changed', 'sources_added', 'versions_added'}}
    packet = task_context(goal, store, cfg, cwd=cwd or root, project=project, max_tokens=max_tokens,
                          required_evidence=required_evidence)
    issues = packet_issues(packet)
    if issues:
        raise ValueError('Invalid task context: ' + ', '.join(issues))
    if len(skills._json(packet).encode()) > 512 * 1024:
        raise ValueError('Task packet exceeds 512 KiB')
    db = _connect(True)
    try:
        replay = _replay(db, request_id, payload)
        if replay is not None:
            db.rollback()
            return replay
        if _workspace(workspace) != (root, identity):
            raise ValueError('Workspace identity changed while starting task')
        task_id = uuid.uuid4().hex
        snapshot = dict(task_id=task_id, goal=goal, workspace=root, workspace_identity=identity,
                        created_at=datetime.now(timezone.utc).isoformat(), context=packet,
                        catalog_refresh=refresh, recommendation_authority='none',
                        context_revalidation='captured_at_begin_not_revalidated_at_finish')
        db.execute('INSERT INTO tasks VALUES(?,?)', (task_id, skills._json(snapshot)))
        _event(db, task_id, 'started', observation='Scoped context and skill recommendations recorded; no skill activated or applied',
               skill_selection=packet.get('skill_selection'), candidate_count=len(packet.get('skill_candidates') or []))
        response = _task(db, task_id)
        _save(db, request_id, payload, response)
        db.commit()
        return response
    finally:
        db.close()


def link_skill(task_id, *, run_id, reason, request_id):
    for key, value, limit in (('task_id', task_id, 128), ('run_id', run_id, 128), ('reason', reason, 4096), ('request_id', request_id, 256)):
        skills._string(value, key, limit)
    payload = dict(operation='link', task_id=task_id, run_id=run_id, reason=reason)
    if not tasks_path().exists():
        raise ValueError('Unknown task')
    db = _connect(True)
    try:
        replay = _replay(db, request_id, payload)
        if replay is not None:
            db.rollback()
            return replay
        task = _task(db, task_id)
        if task['state'] != 'open':
            raise ValueError('Task is finished')
        if len(task['linked_skills']) >= 20:
            raise ValueError('At most twenty skill runs may be linked to a task')
        if any(e.get('run_id') == run_id for e in task['events'] if e['stage'] == 'skill_linked'):
            raise ValueError('Skill run already linked; retry the original request_id')
        if db.execute("SELECT 1 FROM events WHERE json_extract(event,'$.stage')='skill_linked' AND json_extract(event,'$.run_id')=?", (run_id,)).fetchone():
            raise ValueError('Skill run is already linked to another task')
        run = skills.read_skill_run(run_id)
        if (run['goal'] != task['goal'] or run['workspace'] != task['workspace']
                or run['workspace_identity'] != task['workspace_identity']):
            raise ValueError('Skill run goal/workspace does not match task')
        if run['delivery_receipt']['delivered_at'] < task['created_at']:
            raise ValueError('Skill run predates task; select a fresh exact version')
        if _workspace(task['workspace'])[1] != task['workspace_identity']:
            raise ValueError('Workspace identity changed')
        _event(db, task_id, 'skill_linked', run_id=run_id, skill_id=run['skill_id'], version=run['version'], reason=reason,
               observation='Linked selection/delivery; application and outcome remain separate skill events')
        response = _task(db, task_id)
        _save(db, request_id, payload, response)
        db.commit()
        return response
    finally:
        db.close()


def finish_task(task_id, *, outcome, summary, request_id, evidence=None, no_skill_reason=None):
    for key, value, maximum in (('task_id', task_id, 128), ('summary', summary, 4096), ('request_id', request_id, 256)):
        skills._string(value, key, maximum)
    if outcome not in ('succeeded', 'failed', 'abandoned'):
        raise ValueError('outcome must be succeeded, failed, or abandoned')
    if no_skill_reason is not None:
        skills._string(no_skill_reason, 'no_skill_reason')
    paths = [] if evidence is None else evidence
    if not isinstance(paths, list) or len(paths) > 5:
        raise ValueError('evidence must contain at most five distinct relative paths')
    for path in paths:
        skills._string(path, 'evidence path')
    if len(set(paths)) != len(paths):
        raise ValueError('evidence paths must be distinct')
    payload = dict(operation='finish', task_id=task_id, outcome=outcome, summary=summary, evidence=paths, no_skill_reason=no_skill_reason)
    if not tasks_path().exists():
        raise ValueError('Unknown task')
    db = _connect(True)
    try:
        replay = _replay(db, request_id, payload)
        if replay is not None:
            db.rollback()
            return replay
        task = _task(db, task_id)
        if task['state'] != 'open':
            raise ValueError('Task is finished')
        try:
            current_workspace, current_identity = _workspace(task['workspace'])
            workspace_status = ('current' if current_workspace == task['workspace']
                                and current_identity == task['workspace_identity'] else 'identity_changed')
        except (OSError, ValueError):
            try:
                workspace_status = 'missing' if not Path(task['workspace']).exists() else 'unavailable'
            except OSError:
                workspace_status = 'unavailable'
        # An honest failure/abandonment must remain reportable after a temporary
        # workspace disappears. It cannot certify artifacts or successful work.
        if (outcome == 'succeeded' or paths) and workspace_status != 'current':
            raise ValueError('Workspace identity changed or is unavailable')
        linked = task['linked_skills']
        if not linked and no_skill_reason is None:
            raise ValueError('No linked skills: give an explicit no_skill_reason, not an inferred success')
        if linked and no_skill_reason is not None:
            raise ValueError('no_skill_reason cannot be combined with linked skills')
        unresolved = [run for run in linked if run['stage'] != 'outcome' or run['outcome'] != 'succeeded']
        if outcome == 'succeeded' and unresolved:
            raise ValueError('Succeeded task requires all linked skill runs to have succeeded outcomes')
        artifacts = skills._evidence(task['workspace'], paths, task['workspace_identity'])
        if outcome == 'succeeded' and not artifacts:
            raise ValueError('Succeeded task requires evidence')
        _event(db, task_id, 'finished', outcome=outcome, summary=summary, evidence=artifacts,
               no_skill_reason=no_skill_reason, linked_skill_states=linked, unresolved_skills=unresolved,
               workspace_status=workspace_status, original_workspace_identity=task['workspace_identity'],
               observation='Task outcome is agent-reported; hashes do not prove execution or source freshness')
        response = _task(db, task_id)
        _save(db, request_id, payload, response)
        db.commit()
        return response
    finally:
        db.close()


def read_task(task_id):
    skills._string(task_id, 'task_id', 128)
    db = _connect()
    if db is None:
        raise ValueError('Unknown task')
    try:
        return _task(db, task_id)
    finally:
        db.close()


def list_tasks(*, limit=20, offset=0):
    if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or not 0 <= offset <= 1000000:
        raise ValueError('limit must be 1..50 and offset 0..1000000')
    db = _connect()
    if db is None:
        return dict(tasks=[], total=0, open_tasks=0, assessment='agent_reported')
    try:
        total = db.execute('SELECT count(*) FROM tasks').fetchone()[0]
        open_tasks = db.execute("SELECT count(*) FROM tasks t WHERE NOT EXISTS(SELECT 1 FROM events e WHERE e.task_id=t.task_id AND json_extract(event,'$.stage')='finished')").fetchone()[0]
        result = []
        for row in db.execute('SELECT task_id FROM tasks ORDER BY rowid DESC LIMIT ? OFFSET ?', (limit, offset)):
            task = _task(db, row[0])
            item = {k: task[k] for k in ('task_id', 'goal', 'workspace', 'created_at', 'state', 'outcome', 'linked_skills')}
            item.update(skill_selection=task['context'].get('skill_selection'),
                        no_skill_reason=task['events'][-1].get('no_skill_reason'),
                        unresolved_skill_count=sum(run['stage'] != 'outcome' or run['outcome'] != 'succeeded'
                                                   for run in task['linked_skills']))
            result.append(item)
        return dict(tasks=result, total=total, open_tasks=open_tasks, assessment='agent_reported')
    finally:
        db.close()
