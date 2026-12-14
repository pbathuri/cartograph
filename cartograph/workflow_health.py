"""Bounded, read-only counts of tracked work; never an agent efficacy score."""
from __future__ import annotations

from datetime import datetime, timezone
import sqlite3
import json

from . import skill_outcomes, task_logging
from .skill_catalog import refresh_status


def _unavailable(result, error):
    result.update(ok=False, task_journal_status='unavailable', task_journal_error=str(error)[:300])
    for key in ('total_tasks', 'sampled_tasks', 'omitted_tasks', 'task_states', 'explicit_no_skill_reasons',
                'recommendation_abstentions', 'captured_context', 'linked_skills'):
        result[key] = None
    return result


def workflow_health(*, limit=50):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('limit must be an integer from 1 to 100')
    result = dict(scope='latest_tracked_tasks', observed_at=datetime.now(timezone.utc).isoformat(),
                  limit=limit, ok=True, task_journal_status='absent', total_tasks=0, sampled_tasks=0, omitted_tasks=0,
                  task_states=dict(open=0, reported_succeeded=0, reported_failed=0, reported_abandoned=0, unknown=0),
                  explicit_no_skill_reasons=0, recommendation_abstentions=0,
                  captured_context=dict(partial=0, bounded_candidates=0, unknown=0),
                  linked_skills=dict(total_links_in_sample=0, sampled_links=0, omitted_links=0,
                                     incomplete=0, unavailable=0, reported_succeeded=0, reported_failed=0, reported_abandoned=0),
                  catalog_refresh=refresh_status(), cross_journal_atomic=False,
                  authority='agent_reported_counts_not_verified_efficacy',
                  limitations=['Only explicitly tracked tasks are counted; untracked-agent coverage is unknown.',
                               'ok indicates readable journal observations, not successful tasks or current catalog sources.',
                               'Counts are observations, not skill efficacy, passing tests or successful execution.',
                               'Partial/bounded candidate receipts are normal retrieval limits, not task failures.',
                               'Context completeness was captured at task start; current source freshness is not revalidated.',
                               'Task and skill journals are read separately; concurrent events can advance between observations.'])
    try:
        db = task_logging._connect()
    except (OSError, ValueError, sqlite3.Error) as exc:
        return _unavailable(result, exc)
    if db is None:
        return result
    skills_db = None
    try:
        db.execute('BEGIN')
        result['task_journal_status'] = 'available'
        result['total_tasks'] = db.execute('SELECT count(*) FROM tasks').fetchone()[0]
        tasks = db.execute("SELECT task_id,json_extract(snapshot,'$.context.completeness.status') context_status,"
                           "json_extract(snapshot,'$.context.skill_selection') skill_selection "
                           "FROM tasks ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        result['sampled_tasks'] = len(tasks)
        result['omitted_tasks'] = result['total_tasks'] - len(tasks)
        for task in tasks:
            status = task['context_status']
            result['captured_context'][status if status in ('partial', 'bounded_candidates') else 'unknown'] += 1
            result['recommendation_abstentions'] += task['skill_selection'] == 'no_suitable_skill'
            last = db.execute("SELECT json_extract(event,'$.stage') stage,json_extract(event,'$.outcome') outcome,"
                              "json_extract(event,'$.no_skill_reason') reason FROM events WHERE task_id=? ORDER BY seq DESC LIMIT 1",
                              (task['task_id'],)).fetchone()
            state = ('open' if last and last['stage'] in ('started', 'skill_linked')
                     else 'reported_' + str(last['outcome']) if last and last['stage'] == 'finished' else 'unknown')
            result['task_states'][state if state in result['task_states'] else 'unknown'] += 1
            result['explicit_no_skill_reasons'] += bool(last and last['reason'])
        if not tasks:
            return result
        marks = ','.join('?' for _ in tasks)
        ids = [task['task_id'] for task in tasks]
        where = f"task_id IN ({marks}) AND json_extract(event,'$.stage')='skill_linked'"
        result['linked_skills']['total_links_in_sample'] = db.execute('SELECT count(*) FROM events WHERE ' + where, ids).fetchone()[0]
        # The writer allows twenty links per task; retain a hard read bound even
        # for an externally altered journal instead of trusting that invariant.
        links = db.execute("SELECT json_extract(event,'$.run_id') FROM events WHERE " + where + ' ORDER BY seq DESC LIMIT ?',
                           (*ids, limit * 20)).fetchall()
        counts = result['linked_skills']
        counts['sampled_links'] = len(links)
        counts['omitted_links'] = counts['total_links_in_sample'] - len(links)
        try:
            skills_db = skill_outcomes._connect()
            if skills_db is not None:
                skills_db.execute('BEGIN')
            # One bounded-ID query avoids rescanning the skill event journal for
            # every link. JSON binding also avoids host parameter-count limits.
            states = {}
            if skills_db is not None and links:
                rows = skills_db.execute(
                    "SELECT e.run_id,json_extract(e.event,'$.stage') stage,json_extract(e.event,'$.outcome') outcome "
                    "FROM events e JOIN (SELECT run_id,max(seq) seq FROM events "
                    "WHERE run_id IN (SELECT value FROM json_each(?)) GROUP BY run_id) latest ON e.seq=latest.seq "
                    "JOIN runs r ON r.run_id=e.run_id", (json.dumps([link[0] for link in links]),)).fetchall()
                states = {row['run_id']: row for row in rows}
            for link in links:
                last = states.get(link[0])
                if last is None:
                    counts['unavailable'] += 1
                elif last['stage'] in ('selected', 'instructions_delivered', 'applied'):
                    counts['incomplete'] += 1
                elif last['stage'] == 'outcome' and last['outcome'] in ('succeeded', 'failed', 'abandoned'):
                    counts['reported_' + last['outcome']] += 1
                else:
                    counts['unavailable'] += 1
        except (OSError, ValueError, sqlite3.Error) as exc:
            # Do not hide broken log access behind zero pending runs.
            observed = sum(counts[k] for k in ('incomplete', 'unavailable', 'reported_succeeded', 'reported_failed', 'reported_abandoned'))
            counts['unavailable'] += len(links) - observed
            result['skill_journal_error'] = str(exc)[:300]
        result['ok'] = counts['unavailable'] == 0
        return result
    except (OSError, ValueError, sqlite3.Error) as exc:
        return _unavailable(result, exc)
    finally:
        if skills_db is not None:
            skills_db.close()
        db.close()
