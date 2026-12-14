"""Conservative utility from regraded paired workflow artifacts, never self-reported success."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import skill_outcomes as outcomes
from .config import home

MAX_RECEIPTS = 20
MAX_RECORD_BYTES = 256 * 1024
MIN_CASES = 3
MAX_BOOST_FRACTION = 0.05
_HEX = re.compile(r'[a-f0-9]{64}\Z')


def effectiveness_path():
    return home() / 'skills' / 'effectiveness.sqlite'


def _connect(write=False):
    path = outcomes._safe_path(effectiveness_path()).absolute()
    if not write and not path.exists():
        return None
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path.as_uri() + ('?mode=rwc' if write else '?mode=ro'), uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    if write:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS suites(seq INTEGER PRIMARY KEY,suite_id TEXT UNIQUE NOT NULL,record TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS requests(request_id TEXT PRIMARY KEY,payload TEXT NOT NULL,response TEXT NOT NULL)')
        for table in ('suites', 'requests'):
            for operation in ('UPDATE', 'DELETE'):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS no_{operation.lower()}_{table} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'append-only journal'); END")
    return db


def _digest(value):
    return hashlib.sha256(outcomes._json(value).encode()).hexdigest()


def _verify(root):
    from .skill_benchmark import verify_suite
    grade = verify_suite(root)
    if not isinstance(grade, dict) or not isinstance(grade.get('suite_id'), str) or not _HEX.fullmatch(grade['suite_id']):
        raise ValueError('Unsupported benchmark receipt')
    if len(outcomes._json(grade).encode()) > MAX_RECORD_BYTES // 2:
        raise ValueError('Benchmark receipt exceeds its size bound')
    results = grade.get('results')
    if not isinstance(results, list) or not 1 <= len(results) <= 8:
        raise ValueError('Benchmark must return bounded per-skill results')
    for item in results:
        if not all(isinstance(item.get(k), str) and _HEX.fullmatch(item[k]) for k in ('skill_id', 'version')):
            raise ValueError('Benchmark needs exact skill identity and version')
        if not isinstance(item.get('family'), str):
            raise ValueError('Benchmark needs a fixed task family')
        pairs = item.get('pairs')
        if not isinstance(pairs, list) or not 1 <= len(pairs) <= 100:
            raise ValueError('Benchmark pair count is invalid')
        seen = set()
        for pair in pairs:
            case = pair.get('case_id')
            if not isinstance(case, str) or not case or case in seen:
                raise ValueError('Benchmark cases must be distinct')
            seen.add(case)
            for key in ('baseline_score', 'assisted_score', 'max_score'):
                if type(pair.get(key)) not in (int, float) or not math.isfinite(pair[key]):
                    raise ValueError('Benchmark scores must be finite numbers')
            if not 0 <= pair['baseline_score'] <= pair['max_score'] or not 0 <= pair['assisted_score'] <= pair['max_score'] or pair['max_score'] <= 0:
                raise ValueError('Benchmark score is outside its rubric')
            details = pair.get('details')
            if not isinstance(details, dict) or set(details) != {'baseline', 'assisted'}:
                raise ValueError('Detailed fixed criteria are required')
            for arm in ('baseline', 'assisted'):
                detail = details[arm]
                if not isinstance(detail, dict):
                    raise ValueError('Detailed fixed criteria are required')
                for field in ('incorrect', 'false_claims'):
                    values = detail.get(field)
                    if (not isinstance(values, list) or len(values) > pair['max_score']
                            or any(not isinstance(x, str) or not x or len(x) > 256 for x in values)
                            or len(set(values)) != len(values)):
                        raise ValueError('Invalid detailed criterion list')
                if not set(detail['false_claims']) <= set(detail['incorrect']):
                    raise ValueError('False claims must be incorrect criteria')
    return grade


def prepare_benchmark(*, root, workflow_skill_id, workflow_version, testing_skill_id, testing_version):
    """Deliver exact current local instructions into a fixed, non-overwriting replay."""
    from .skill_benchmark import prepare_suite
    from .skill_catalog import read_skill
    pins = {}
    for family, sid, version in (("context-verification", workflow_skill_id, workflow_version),
                                 ("test-planning", testing_skill_id, testing_version)):
        if not isinstance(sid, str) or not _HEX.fullmatch(sid) or not isinstance(version, str) or not _HEX.fullmatch(version):
            raise ValueError("Exact skill IDs and version hashes are required")
        skill = read_skill(sid, version)
        if skill['source_observation'].get('selected_version_matches_source') is not True:
            raise ValueError('Preparation requires current source-matching skill versions')
        pins[family] = dict(skill_id=sid, version=version, text=skill['text'])
    return prepare_suite(root, pins)


def record_suite(*, root, request_id):
    """Regrade a recognized fixed suite and append its complete evidence receipt.

    Callers cannot submit scores, a grader, or a verified flag. Repeated suites
    never multiply evidence; changed artifacts invalidate the original receipt.
    """
    outcomes._string(root, 'root')
    outcomes._string(request_id, 'request_id', 256)
    path = Path(root)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError('root must be an existing absolute suite directory')
    path = path.resolve(strict=True)
    grade = _verify(str(path))
    from .skill_catalog import read_skill
    for item in grade['results']:
        skill = read_skill(item['skill_id'], item['version'])
        if skill['source_observation'].get('selected_version_matches_source') is not True:
            raise ValueError('Evaluation skill version no longer matches current local source')
    payload = dict(operation='record_effectiveness', root=str(path), suite_id=grade['suite_id'], grade_sha256=_digest(grade))
    db = _connect(True)
    try:
        replay = outcomes._replay(db, request_id, payload)
        if replay is not None:
            db.rollback()
            return replay
        existing = db.execute('SELECT record FROM suites WHERE suite_id=?', (grade['suite_id'],)).fetchone()
        if existing:
            record = json.loads(existing[0])
            if (record['grade_sha256'] != payload['grade_sha256'] or record['root'] != str(path)
                    or _digest(record['grade']) != record['grade_sha256']):
                raise ValueError('Suite already recorded with different evidence; history is immutable')
        else:
            record = dict(suite_id=grade['suite_id'], root=str(path), grade_sha256=payload['grade_sha256'], grade=grade,
                          observed_at=datetime.now(timezone.utc).isoformat(),
                          verification='fixed_rubric_recomputed', actor_authentication='unverified',
                          scope='paired_real_workflow_replays_not_general_field_efficacy')
            db.execute('INSERT INTO suites(suite_id,record) VALUES(?,?)', (record['suite_id'], outcomes._json(record)))
        outcomes._save_request(db, request_id, payload, record)
        db.commit()
        return record
    finally:
        db.close()


def _records():
    db = _connect()
    if db is None:
        return [], 0
    try:
        db.execute('BEGIN')
        total = db.execute('SELECT count(*) FROM suites').fetchone()[0]
        # A limit overflow disables influence rather than silently ignoring older regressions.
        rows = db.execute('SELECT length(CAST(record AS BLOB)),substr(CAST(record AS BLOB),1,?) FROM suites ORDER BY seq LIMIT ?',
                          (MAX_RECORD_BYTES + 1, MAX_RECEIPTS + 1)).fetchall()
        if any(row[0] > MAX_RECORD_BYTES for row in rows):
            raise ValueError('Oversized utility receipt')
        return [json.loads(row[1]) for row in rows], total
    finally:
        db.close()


def recommendation_evidence(query, candidates):
    """Read-only, fail-closed evidence for already-applicable exact candidates."""
    result = {'state': 'no_evidence', 'profiles': {}, 'suites_checked': 0,
              'authority': 'fixed_rubric_replays_not_general_efficacy'}
    try:
        records, total = _records()
        if not records:
            return result
        from .skill_benchmark import family_matches
        if total > MAX_RECEIPTS:
            return dict(result, state='limit_exceeded', total_suites=total,
                        reason='All retained suites must be considered before influence; no boost applied')
        wanted = {(c['id'], c['version']) for c in candidates}
        groups = {}
        for record in records:
            grade = record['grade']
            relevant = [x for x in grade['results'] if (x['skill_id'], x['version']) in wanted and family_matches(x['family'], query)]
            if not relevant:
                continue
            valid = False
            try:
                observed = _verify(record['root'])
                valid = (observed['suite_id'] == record['suite_id']
                         and _digest(grade) == record['grade_sha256']
                         and _digest(observed) == record['grade_sha256'])
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                pass
            result['suites_checked'] += 1
            for item in relevant:
                key = (item['skill_id'], item['version'], item['family'])
                group = groups.setdefault(key, {'pairs': [], 'invalid': False, 'suites': set(), 'outcomes': set(), 'observed_pairs': 0})
                group['invalid'] |= not valid
                if valid and record['suite_id'] not in group['suites']:
                    group['suites'].add(record['suite_id'])
                    group['observed_pairs'] += len(item['pairs'])
                    for pair in item['pairs']:
                        signature = _digest(pair)
                        if signature not in group['outcomes']:
                            group['outcomes'].add(signature)
                            group['pairs'].append(pair)
        for (sid, version, family), group in groups.items():
            pairs = group['pairs']
            deltas = [(p['assisted_score'] - p['baseline_score']) / p['max_score'] for p in pairs]
            cases = {p['case_id'] for p in pairs}
            mean = sum(deltas) / len(deltas) if deltas else 0.0
            regressions = sum(d < 0 for d in deltas)
            criterion_regressions = sum(len(set(p['details']['assisted']['incorrect'])
                                            - set(p['details']['baseline']['incorrect'])) for p in pairs)
            false_claim_regressions = sum(len(set(p['details']['assisted']['false_claims'])
                                              - set(p['details']['baseline']['false_claims'])) for p in pairs)
            eligible = (not group['invalid'] and len(cases) >= MIN_CASES and mean > 0
                        and regressions == 0 and criterion_regressions == 0)
            profile = dict(family=family, distinct_cases=len(cases), paired_trials=group['observed_pairs'],
                           unique_pair_outcomes=len(pairs), duplicate_outcomes=group['observed_pairs'] - len(pairs),
                           suites=len(group['suites']), normalized_mean_gain=round(mean, 6), regressions=regressions,
                           criterion_regressions=criterion_regressions, false_claim_regressions=false_claim_regressions,
                           eligible=eligible, boost_fraction=min(MAX_BOOST_FRACTION, MAX_BOOST_FRACTION * mean) if eligible else 0,
                           state='eligible' if eligible else 'invalid_evidence' if group['invalid'] else
                           'insufficient_cases' if len(cases) < MIN_CASES else 'regression_observed' if regressions else 'criterion_regression_observed' if criterion_regressions else 'no_measured_gain',
                           source_check='required_before_boost', verification='fixed_rubric_recomputed')
            result['profiles'].setdefault(sid, []).append(profile)
        result['state'] = 'observed' if result['profiles'] else 'no_matching_evidence'
        return result
    except (OSError, ValueError, KeyError, TypeError, ImportError, sqlite3.Error):
        return dict(result, state='unavailable', profiles={}, reason='Evidence unavailable or invalid; no boost applied')


def effectiveness_status():
    """Read stored summaries without treating them as currently revalidated evidence."""
    try:
        records, total = _records()
        return dict(available=bool(records), total_suites=total, limit=MAX_RECEIPTS,
                    influence_enabled=os.environ.get('CARTOGRAPH_SKILL_UTILITY') != '0',
                    truncated=total > MAX_RECEIPTS,
                    suites=[{k: row[k] for k in ('suite_id', 'observed_at', 'verification', 'scope')} for row in records[:MAX_RECEIPTS]],
                    influence_policy=dict(min_distinct_cases=MIN_CASES, max_boost_fraction=MAX_BOOST_FRACTION,
                                          require_positive_gain=True, allow_regressions=False, allow_criterion_regressions=False),
                    observation='Stored summaries only; recommendation reads regrade artifacts and check current source')
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return dict(available=False, state='unavailable',
                    influence_enabled=os.environ.get('CARTOGRAPH_SKILL_UTILITY') != '0',
                    observation='Invalid journal preserved; no influence')


def apply_evidence(query, candidates):
    """Annotate applicable candidates and apply at most a five-percent tie-scale boost."""
    if os.environ.get('CARTOGRAPH_SKILL_UTILITY') == '0':
        return 'disabled'
    evidence = recommendation_evidence(query, candidates)
    if not evidence['profiles']:
        return evidence['state']
    from .skill_catalog import _read_regular
    for item in candidates:
        profiles = evidence['profiles'].get(item['id'])
        if not profiles:
            continue
        profiles = [dict(profile) for profile in profiles]
        fraction = 0.0
        if any(profile['eligible'] for profile in profiles):
            try:
                current = hashlib.sha256(_read_regular(Path(item['path']))).hexdigest() == item['version']
            except (OSError, ValueError):
                current = False
            for profile in profiles:
                profile['source_check'] = 'current' if current else 'changed_or_unavailable'
                if not current:
                    profile.update(eligible=False, boost_fraction=0, state='source_changed_or_unavailable')
            if current and not any(p['state'] in ('invalid_evidence', 'regression_observed', 'criterion_regression_observed') for p in profiles):
                fraction = max((p['boost_fraction'] for p in profiles if p['eligible']), default=0)
        else:
            for profile in profiles:
                profile['source_check'] = 'not_checked_no_boost'
        item['utility_evidence'] = profiles
        item['metadata_score'] = item['score']
        item['utility_boost'] = round(item['score'] * fraction, 4)
        item['score'] = round(item['score'] + item['utility_boost'], 4)
        if fraction:
            item['reasons'] = list(item['reasons']) + ['bounded_paired_workflow_gain']
    return evidence['state']
