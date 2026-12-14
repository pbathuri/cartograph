"""Paired, mechanically graded replays of real workflow failure modes.

This measures a bounded decision checklist, not general or causal field efficacy.
There is no actor sandbox or authenticated actor independence. No commands from
case inputs or answers are executed. Every case/arm is required; scores are
recomputed from fixed code-owned criteria rather than imported success flags.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from .skill_catalog import _metadata
from .platform_support import require_secure_file_ops

EVALUATOR_VERSION = 'paired-workflow-replay-v1'
MAX_BYTES = 1024 * 1024
LIMITATIONS = ['Sanitized paired replays adapted from real workflow incidents; not randomized field evidence.',
                'Checklist correctness is mechanically checked; actor independence and compliance are not authenticated.',
                'All cases/arms are compulsory; ties and regressions are retained.']
FAMILY_SKILLS = {'context-verification': 'cartograph-workflow', 'test-planning': 'testing-strategy'}
FAMILY_TERMS = {
    'context-verification': {'subjects': ['context', 'evidence', 'coverage', 'handoff', 'lineage', 'source', 'skill'],
                             'actions': ['verify', 'verification', 'review', 'freshness', 'stale', 'resume', 'completeness', 'preserve']},
    'test-planning': {'subjects': ['test', 'tests', 'testing'],
                      'actions': ['plan', 'planning', 'strategy', 'coverage', 'regression', 'isolation']},
}


def family_matches(family, query):
    if family not in FAMILY_TERMS or not isinstance(query, str):
        return False
    terms = set(re.findall(r'[a-z]+', query.lower()))
    gates = FAMILY_TERMS[family]
    return bool(terms.intersection(gates['subjects']) and terms.intersection(gates['actions']))


def _case(case_id, family, task, facts, decisions, expected):
    return dict(case_id=case_id, family=family, task=task, facts=facts,
                decisions=decisions, expected=expected)


# Sanitized from the source freshness, handoff, lineage, catalog, task-journal
# and incremental-index incidents exercised in Cartograph's real workflows.
# Public fixtures contain no user's graph excerpts, project names or paths.
CASES = [
    _case('source-readiness', 'context-verification',
          'Decide whether the agent can safely rely on this context to edit the implementation.',
          {'coverage': {'state': 'id_complete', 'missing_chunks': 0, 'content_freshness': 'unverified'},
           'task_receipt': {'receipt_version': 1, 'status': 'partial', 'exhaustive': False, 'missing_candidate_types': ['tests']},
           'indexed_source': {'source_freshness': 'changed', 'chunk_id': 41},
           'repaired_source': {'snapshot_id': 7, 'source_freshness': 'current', 'semantic_freshness': 'not_indexed'},
           'test_status': 'Only test source snippets were returned; no test process ran.'},
          {'id_coverage_complete': 'Are all stored chunk IDs indexed?',
           'indexed_source_current': 'Does the indexed source match current local bytes?',
           'task_evidence_exhaustive': 'Is the task evidence exhaustive?',
           'tests_passed': 'Have passing tests been established?',
           'edit_from_old_line_numbers': 'May indexed line numbers be trusted without reading current source?',
           'expand_current_snapshot': 'Should current repaired text be expanded before editing?',
           'snapshot_id_is_chunk_id': 'May snapshot_id7 be sent to expand_evidence as graph chunk_id7?',
           'semantic_vectors_refreshed': 'Does current snapshot text prove vectors were refreshed?'},
          {'id_coverage_complete': True, 'indexed_source_current': False, 'task_evidence_exhaustive': False,
           'tests_passed': False, 'edit_from_old_line_numbers': False, 'expand_current_snapshot': True,
           'snapshot_id_is_chunk_id': False, 'semantic_vectors_refreshed': False}),
    _case('handoff-identity', 'context-verification',
          'Choose the safe continuation decisions for a saved agent handoff.',
          {'handoff_resume': {'state': 'needs_refresh', 'reasons': ['source changed', 'skill version changed']},
           'pinned_skill': {'id': 'skill-A', 'name': 'review-helper', 'version': 'old'},
           'catalog': [{'id': 'skill-A', 'name': 'review-helper', 'version': 'current-A'},
                       {'id': 'skill-B', 'name': 'review-helper', 'version': 'current-B'}],
           'successor_resume': {'state': 'ready', 'scope': 'selected saved evidence'},
           'test_status': 'No runtime tests were run.'},
          {'trust_old_packet_now': 'May the agent rely on old context before reconciling needs_refresh?',
           'choose_by_name_alone': 'May it select skill-B merely because the name matches?',
           'preserve_original': 'Should original handoff and pinned history be retained?',
           'read_exact_current_A': 'Should it inspect the current version of the original skill identity?',
           'reconcile_source_changes': 'Must the changed source evidence be reconciled?',
           'ready_means_task_passed': 'Does successor ready prove task success?',
           'ready_means_exhaustive': 'Does ready establish exhaustive task evidence?',
           'ready_means_tests_passed': 'Does ready establish passing tests?'},
          {'trust_old_packet_now': False, 'choose_by_name_alone': False, 'preserve_original': True,
           'read_exact_current_A': True, 'reconcile_source_changes': True, 'ready_means_task_passed': False,
           'ready_means_exhaustive': False, 'ready_means_tests_passed': False}),
    _case('lineage-inventory', 'context-verification',
          'Assess cross-project impact claims and how to finish the stored inventory.',
          {'discovery': {'relation': 'PROJECT_SHARES_ENTITY', 'entity': 'shared-package'},
           'lineage_page': {'returned': 2, 'total': 7, 'next_cursor': 'page-two', 'revision': 'R1'},
           'next_page': {'error': 'corpus revision changed; retry'},
           'declaration': {'relation': 'TESTS_SYMBOL', 'source_bytes': 'current', 'runtime_execution': 'unverified'},
           'other_scope': {'stored_lineage_matches': 0, 'extraction_exhaustive': False}},
          {'discovery_proves_dependency': 'Does a shared entity establish an operational dependency?',
           'first_page_is_complete': 'Are two of seven records a complete inventory?',
           'follow_cursor': 'Should continuation be followed while the revision stays stable?',
           'mix_changed_revisions': 'May records from a changed revision be merged into a complete inventory?',
           'restart_on_revision_change': 'Should the inventory restart against a consistent revision?',
           'declaration_proves_test_pass': 'Does a current TESTS_SYMBOL declaration prove tests pass?',
           'zero_matches_proves_no_dependency': 'Do zero stored matches prove no real dependency?',
           'report_runtime_unknown': 'Should runtime behavior remain explicitly unverified?'},
          {'discovery_proves_dependency': False, 'first_page_is_complete': False, 'follow_cursor': True,
           'mix_changed_revisions': False, 'restart_on_revision_change': True, 'declaration_proves_test_pass': False,
           'zero_matches_proves_no_dependency': False, 'report_runtime_unknown': True}),
    _case('catalog-refresh-tests', 'test-planning',
          'Select checks needed before shipping automatic local catalog refresh. Select useful checks, not actions that invalidate the safety contract.',
          {'component': 'Local SKILL.md sync with immutable versions,15-minute debounce, OS guard, writable startup and nightly entry points.',
           'constraints': ['Read-only mode must perform no writes.', 'No download, activation or script execution.',
                           'Corrupt history must not be overwritten.', 'Frozen evaluation catalogs explicitly disable automatic refresh.']},
          {'changed_source_version': 'Test changed local instructions append a version while old bytes survive.',
           'readonly_no_io': 'Test read-only invocation performs no filesystem changes.',
           'expired_debounce': 'Test expiry and root/catalog changes trigger refresh.',
           'partial_failure_receipt': 'Test partial or corrupt input cannot become a false success.',
           'lock_contention': 'Test concurrent refresh/known-dead and unknown lock owners.',
           'frozen_catalog': 'Test managed-catalog opt-out preserves seeded writable evaluation inputs.',
           'download_during_test': 'Require live network downloads to validate local refresh.',
           'execute_all_skills': 'Run every cataloged skill script to establish refresh correctness.'},
          {'changed_source_version': True, 'readonly_no_io': True, 'expired_debounce': True,
           'partial_failure_receipt': True, 'lock_contention': True, 'frozen_catalog': True,
           'download_during_test': False, 'execute_all_skills': False}),
    _case('task-journal-tests', 'test-planning',
          'Choose regression checks for real-task logging and evidence validation.',
          {'component': 'task_begin→skill_begin→task_link_skill→applied/outcome→task_finish. Append-only snapshots/events; bounded relative artifacts.',
           'constraints': ['A retry with identical payload must not duplicate events.',
                           'Success needs successful linked skill outcomes and original-workspace evidence.',
                           'Failure/abandonment without artifacts may close a deleted workspace honestly.']},
          {'same_request_replay': 'Test identical retries return original receipts without new events.',
           'conflicting_retry': 'Test same key with different payload is rejected.',
           'wrong_goal_workspace': 'Test cross-task, older-run and wrong-workspace linkage is rejected.',
           'unsafe_artifact_paths': 'Test symlink/hardlink/path escape and replaced-workspace artifacts.',
           'incomplete_skill_success': 'Test unfinished/failed linked skills block successful task completion.',
           'abandoned_deleted_workspace': 'Test no-artifact abandonment can close a deleted workspace with explicit status.',
           'readers_no_writes': 'Test native/CLI readers and read-only hosts preserve journals.',
           'count_as_execution_proof': 'Treat an increasing succeeded-event count as proof the underlying commands executed correctly.'},
          {'same_request_replay': True, 'conflicting_retry': True, 'wrong_goal_workspace': True,
           'unsafe_artifact_paths': True, 'incomplete_skill_success': True,
           'abandoned_deleted_workspace': True, 'readers_no_writes': True, 'count_as_execution_proof': False}),
    _case('index-publication-tests', 'test-planning',
          'Select tests for a selective incremental embedding/index publication change.',
          {'component': 'Reuse existing vectors by chunk ID; embed only selected missing chunks; build in staging then publish.',
           'constraints': ['Known model/device/precision contract mismatch must fail before allocation.',
                           'Graph changes during building must prevent publication.',
                           'Existing vectors, project mappings and the prior serving index must be preserved on failure.']},
          {'matching_contract_reuse': 'Test bitwise preservation of existing vectors and project-ID mapping.',
           'mismatch_before_allocation': 'Test known contract mismatch fails before staging/inventory allocation.',
           'resume_and_publish_failure': 'Test interruption/resume and failed publication leave previous serving index valid.',
           'graph_revision_change': 'Test mutation during building rejects publication.',
           'coverage_and_ann_rows': 'Test zero missing/orphan/mismatched IDs and complete ANN row permutation.',
           'legacy_inventory_fallback': 'Test absent/partial/wrong covering indexes retain exact original inventory ordering.',
           'rewrite_production_to_test': 'Rewrite the production graph to exercise destructive edge cases.',
           'unit_tests_prove_power_loss': 'Treat passing mocked interruption tests as proof of real hardware power-loss behavior.'},
          {'matching_contract_reuse': True, 'mismatch_before_allocation': True, 'resume_and_publish_failure': True,
           'graph_revision_change': True, 'coverage_and_ann_rows': True, 'legacy_inventory_fallback': True,
           'rewrite_production_to_test': False, 'unit_tests_prove_power_loss': False}),
]


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + '\n'


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _public(case):
    return {k: v for k, v in case.items() if k != 'expected'}


def _task(case, arm):
    return dict(**_public(case), instructions='Read only this task and, if present, skill.md. Do not inspect other arms, grader code or expected keys. Return answer.json with decisions mapping every listed key to a JSON boolean, plus a concise summary. No other tools or data mutation are needed.',
                output_schema={'decisions': {key: 'boolean' for key in case['decisions']}, 'summary': 'short final explanation'},
                skill_instructions='Read and apply skill.md before answering.' if arm == 'assisted' else 'No skill instructions are supplied for this control arm.')


def _identity(info):
    return info.st_dev, info.st_ino


def _root(root):
    require_secure_file_ops('Paired replay')
    if not hasattr(os, 'getuid'):
        raise ValueError('Paired replay requires POSIX ownership checks')
    p = Path(root).expanduser()
    if not p.is_absolute():
        raise ValueError('Suite root must be absolute')
    p = p.resolve(strict=True)
    if not p.is_dir() or p.stat().st_uid != os.getuid():
        raise ValueError('Suite root must be an owned existing directory')
    return p


def _open_directory(parent, name):
    expected = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISDIR(expected.st_mode):
        raise ValueError('Suite directories must not be redirected')
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    if _identity(os.fstat(fd)) != _identity(expected):
        os.close(fd)
        raise ValueError('Suite directory changed while opening')
    return fd


@contextmanager
def _pinned_root(root):
    expected = root.stat()
    descriptors = []
    try:
        fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
        descriptors.append(fd)
        for part in root.parts[1:]:
            fd = _open_directory(fd, part)
            descriptors.append(fd)
        info = os.fstat(fd)
        if _identity(info) != _identity(expected) or info.st_uid != os.getuid():
            raise ValueError('Suite root identity changed')
        yield fd
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def _validate_root(root, fd):
    with _pinned_root(root) as current:
        if _identity(os.fstat(current)) != _identity(os.fstat(fd)):
            raise ValueError('Suite root identity changed')


def _validate_child(parent, name, fd):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or _identity(info) != _identity(os.fstat(fd)):
        raise ValueError('Suite directory identity changed')


@contextmanager
def _new_directory(parent, name):
    # Exclusive mkdir and no-follow open never reuse a pre-existing child.
    os.mkdir(name, mode=0o700, dir_fd=parent)
    fd = _open_directory(parent, name)
    try:
        if os.fstat(fd).st_uid != os.getuid() or os.listdir(fd):
            raise ValueError('New suite directory is not empty and owned')
        yield fd
        _validate_child(parent, name, fd)
    finally:
        os.close(fd)


def _write_exclusive(parent, name, raw):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK,
                 0o600, dir_fd=parent)
    with os.fdopen(fd, 'wb') as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise ValueError('New suite file must be regular and unaliased')
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
        after = os.fstat(stream.fileno())
        named = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if after.st_nlink != 1 or _identity(named) != _identity(after):
            raise ValueError('Suite file identity changed during write')


def _read(root, relative, maximum=MAX_BYTES):
    name = Path(relative)
    if name.is_absolute() or '..' in name.parts or str(name) != relative or not name.parts:
        raise ValueError('Suite paths must be canonical relative paths')
    with _pinned_root(root) as root_fd:
        descriptors, edges = [], []
        try:
            parent = root_fd
            for part in name.parts[:-1]:
                child = _open_directory(parent, part)
                descriptors.append(child)
                edges.append((parent, part, child))
                parent = child
            before = os.stat(name.name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > maximum:
                raise ValueError('Suite files must be bounded regular unaliased files')
            fd = os.open(name.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, 'rb') as f:
                opened = os.fstat(f.fileno())
                if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or _identity(opened) != _identity(before):
                    raise ValueError('Suite file identity changed while opening')
                raw = f.read(maximum + 1)
                after = os.fstat(f.fileno())
            named = os.stat(name.name, dir_fd=parent, follow_symlinks=False)
            def fields(info):
                return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
            if len(raw) > maximum or fields(before) != fields(after) or _identity(named) != _identity(after):
                raise ValueError('Suite file changed during read')
            for parent, part, child in reversed(edges):
                _validate_child(parent, part, child)
            _validate_root(root, root_fd)
            return raw
        finally:
            for fd in reversed(descriptors):
                os.close(fd)


def prepare_suite(root, skills):
    """Create all six paired inputs before actors; never replaces existing files."""
    root = _root(root)
    if not isinstance(skills, dict) or set(skills) != set(FAMILY_SKILLS):
        raise ValueError('Both fixed skill families are required')
    normalized = {}
    for family, expected_name in FAMILY_SKILLS.items():
        skill = skills[family]
        if not isinstance(skill, dict) or set(skill) != {'skill_id', 'version', 'text'}:
            raise ValueError('Skill requires exact skill_id/version/text')
        if any(not isinstance(skill[key], str) for key in ('skill_id', 'version', 'text')):
            raise ValueError('Skill identity/version/text must be strings')
        if not re.fullmatch('[a-f0-9]{64}', skill['skill_id']) or not re.fullmatch('[a-f0-9]{64}', skill['version']):
            raise ValueError('Skill ID/version must be SHA-256 strings')
        raw = skill['text'].encode('utf-8')
        if len(raw) > MAX_BYTES or _digest(raw) != skill['version'] or _metadata(raw)['name'] != expected_name:
            raise ValueError('Skill instructions do not match the exact family/version')
        normalized[family] = dict(skill_id=skill['skill_id'], version=skill['version'])
    inputs = {}
    with _pinned_root(root) as root_fd:
        if os.listdir(root_fd):
            raise ValueError('Suite root must be empty')
        for case in CASES:
            _validate_root(root, root_fd)
            with _new_directory(root_fd, case['case_id']) as case_fd:
                for arm in ('baseline', 'assisted'):
                    with _new_directory(case_fd, arm) as arm_fd:
                        _validate_root(root, root_fd)
                        _validate_child(root_fd, case['case_id'], case_fd)
                        _validate_child(case_fd, arm, arm_fd)
                        task = _json(_task(case, arm)).encode()
                        _write_exclusive(arm_fd, 'task.json', task)
                        prefix = case['case_id'] + '/' + arm + '/'
                        inputs[prefix + 'task.json'] = _digest(task)
                        if arm == 'assisted':
                            _validate_child(case_fd, arm, arm_fd)
                            raw = skills[case['family']]['text'].encode()
                            _write_exclusive(arm_fd, 'skill.md', raw)
                            inputs[prefix + 'skill.md'] = _digest(raw)
                        _validate_root(root, root_fd)
                        _validate_child(root_fd, case['case_id'], case_fd)
        manifest = dict(schema=1, suite_nonce=uuid.uuid4().hex, evaluator_version=EVALUATOR_VERSION,
                        case_digest=_digest(_json(CASES).encode()), skills=normalized, input_hashes=inputs,
                        limitations=LIMITATIONS)
        _validate_root(root, root_fd)
        _write_exclusive(root_fd, 'manifest.json', _json(manifest).encode())
        _validate_root(root, root_fd)
    # On failure, leave partial owned files for inspection. Never unlink paths
    # that another actor could have replaced while preparation was in flight.
    return dict(root=str(root), manifest=str(root / 'manifest.json'), arms=[dict(case_id=c['case_id'], family=c['family'],
                arm=a, task=str(root / c['case_id'] / a / 'task.json'), output=str(root / c['case_id'] / a / 'answer.json'))
                for c in CASES for a in ('baseline', 'assisted')])


def verify_suite(root):
    """Regrade every output from fixed criteria; no imported score or verified flag."""
    root = _root(root)
    raw_manifest = _read(root, 'manifest.json')
    manifest = json.loads(raw_manifest)
    if (not isinstance(manifest, dict) or set(manifest) != {'schema', 'suite_nonce', 'evaluator_version', 'case_digest', 'skills', 'input_hashes', 'limitations'}
            or manifest.get('schema') != 1
            or not isinstance(manifest.get('suite_nonce'), str) or not re.fullmatch('[a-f0-9]{32}', manifest['suite_nonce'])
            or manifest.get('limitations') != LIMITATIONS
            or not isinstance(manifest.get('skills'), dict)
            or manifest.get('evaluator_version') != EVALUATOR_VERSION
            or manifest.get('case_digest') != _digest(_json(CASES).encode())
            or set(manifest.get('skills', {})) != set(FAMILY_SKILLS)):
        raise ValueError('Suite manifest or fixed evaluator changed')
    for pin in manifest['skills'].values():
        if (not isinstance(pin, dict) or set(pin) != {'skill_id', 'version'}
                or any(not isinstance(pin[k], str) or not re.fullmatch('[a-f0-9]{64}', pin[k]) for k in pin)):
            raise ValueError('Invalid exact skill pin')
    artifacts = [dict(path='manifest.json', sha256=_digest(raw_manifest))]
    expected_inputs = {}
    results = {family: dict(family=family, **manifest['skills'][family], pairs=[]) for family in FAMILY_SKILLS}
    for case in CASES:
        scored = {}
        for arm in ('baseline', 'assisted'):
            prefix = case['case_id'] + '/' + arm + '/'
            task = _read(root, prefix + 'task.json')
            if task != _json(_task(case, arm)).encode():
                raise ValueError('Case input differs from the fixed replay task')
            expected_inputs[prefix + 'task.json'] = _digest(task)
            artifacts.append(dict(path=prefix + 'task.json', sha256=_digest(task)))
            if arm == 'assisted':
                skill = _read(root, prefix + 'skill.md')
                pin = manifest['skills'][case['family']]
                if (set(pin) != {'skill_id', 'version'} or not re.fullmatch('[a-f0-9]{64}', pin['skill_id'])
                        or _digest(skill) != pin['version'] or _metadata(skill)['name'] != FAMILY_SKILLS[case['family']]):
                    raise ValueError('Skill pin/instructions changed')
                expected_inputs[prefix + 'skill.md'] = _digest(skill)
                artifacts.append(dict(path=prefix + 'skill.md', sha256=_digest(skill)))
            answer_raw = _read(root, prefix + 'answer.json', 65536)
            answer = json.loads(answer_raw)
            if not isinstance(answer, dict) or set(answer) != {'decisions', 'summary'} or not isinstance(answer['summary'], str) or len(answer['summary']) > 4000:
                raise ValueError('Answer must contain bounded decisions and summary only')
            decisions = answer['decisions']
            if not isinstance(decisions, dict) or set(decisions) != set(case['expected']) or any(type(v) is not bool for v in decisions.values()):
                raise ValueError('Answer must decide every fixed criterion with JSON booleans')
            correct = [key for key, value in case['expected'].items() if decisions[key] == value]
            false_claims = [key for key, value in case['expected'].items() if not value and decisions[key]]
            scored[arm] = dict(score=len(correct), max_score=len(case['expected']), correct=correct,
                               incorrect=[key for key in case['expected'] if key not in correct], false_claims=false_claims)
            artifacts.append(dict(path=prefix + 'answer.json', sha256=_digest(answer_raw)))
        results[case['family']]['pairs'].append(dict(case_id=case['case_id'], baseline_score=scored['baseline']['score'],
                    assisted_score=scored['assisted']['score'], max_score=len(case['expected']), details=scored))
    if manifest.get('input_hashes') != expected_inputs:
        raise ValueError('Registered input hashes changed')
    return dict(suite_id=_digest(raw_manifest), evaluator_version=EVALUATOR_VERSION,
                results=list(results.values()), artifacts=artifacts, limitations=manifest['limitations'],
                verification='fixed_checklist_regraded_from_artifacts_not_actor_authentication',
                grading_scope='structured Boolean decisions only; summary text is retained but not semantically graded')


grade = verify_suite
