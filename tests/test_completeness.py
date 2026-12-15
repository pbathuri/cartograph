import json

import pytest

from cartograph import retrieve as R
from cartograph.completeness import requirements, task_receipt
from cartograph.config import Config, db_path
from cartograph.storage import Store


def test_receipt_counts_omissions_and_never_implies_exhaustiveness():
    packet = {"chunks":[{"evidence_role":"test", "text_truncated":True}]}
    r = task_receipt(packet, {"chunks":4,"facts":2}, ["implementation","tests"])
    assert r["omitted_candidates"] == 5
    assert r["omitted"] == {"chunks":3,"facts":2}
    assert r["missing_candidate_types"] == ["implementation"]
    assert r["text_truncated"] and not r["exhaustive"]
    assert r["requirements_check"] == "types_only_not_relevance_or_test_execution"


def test_all_candidate_types_is_not_a_proof_of_complete_task_evidence():
    packet = {"chunks":[{"evidence_role":"implementation"},{"evidence_role":"test"}]}
    r = task_receipt(packet,{"chunks":2},["implementation","tests"])
    assert r["status"] == "bounded_candidates"
    assert not r["exhaustive"] and r["missing_candidate_types"] == []


def test_explicit_requirements_override_conservative_inference():
    assert requirements("Find implementation and its tests") == ["implementation","tests"]
    assert requirements("Review implementation", ["source"]) == ["source"]
    assert requirements("Review implementation", []) == []
    with pytest.raises(ValueError):
        requirements("goal", ["tests_passed"])
    with pytest.raises(ValueError):
        requirements("goal", "source")


@pytest.mark.parametrize("budget", [200,500,2000])
def test_packet_receipt_survives_budget_and_missing_types(tmp_path,monkeypatch,budget):
    monkeypatch.setattr(R,"_semantic_chunk_ids",lambda *a,**k:[])
    monkeypatch.setattr(R,"_semantic_in_projects",lambda *a,**k:[])
    s=Store(db_path())
    root=tmp_path/'repo'
    root.mkdir()
    pid=s.upsert_project('repo',str(root))
    fid=s.upsert_file(pid,str(root/'notes.md'),'.md','unknown-hash')
    s.add_chunks(fid,['alpha documentation '+('Detailed discussion. '*400)],['L1-40'])
    out=R.task_context('Review alpha implementation',Store(db_path(),read_only=True),Config(),
                       project='repo',max_tokens=budget)
    receipt=out['completeness']
    assert not receipt['exhaustive']
    assert receipt['missing_candidate_types']==['implementation','tests']
    assert out['estimated_tokens']==R.tokens(json.dumps(out))<=budget
    if out['chunks']:
        handle=out['chunks'][0]['expand_with']
        assert handle['chunk_id']>0 and handle['project']=='repo'
        assert handle['expected_file_hash']=='unknown-hash'


def test_context_selection_is_internal_opt_in(tmp_path,monkeypatch):
    monkeypatch.setattr(R,"_semantic_chunk_ids",lambda *a,**k:[])
    s=Store(db_path())
    p=s.upsert_project('p',str(tmp_path))
    f=s.upsert_file(p,str(tmp_path/'source.md'),'.md','h')
    s.add_chunks(f,['alpha beta gamma'])
    assert '_selection' not in R.context('alpha',s,Config())
    assert R.context('alpha',s,Config(),with_selection=True)['_selection']['candidate_counts']['chunks']==1


def test_ellipsis_does_not_hide_truncation(monkeypatch):
    s=Store(db_path())
    chunk={"chunk_id":1,"file_path":"/x.py","project_name":"p","score":1,
           "chunk_text":"x"*401,"cite":"/x.py:L1"}
    monkeypatch.setattr(R,"retrieve",lambda *a,**k:R.RetrieveResult('needle','fts',chunks=[chunk]))
    out=R.context('needle',s,Config(),mode='chunks',max_tokens=200)
    assert out['chunks'][0]['text_truncated']


def test_explicit_test_requirement_drives_candidate_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(R,"_semantic_chunk_ids",lambda *a,**k:[])
    monkeypatch.setattr(R,"_semantic_in_projects",lambda *a,**k:[])
    s=Store(db_path())
    pid=s.upsert_project('p',str(tmp_path))
    f=s.upsert_file(pid,str(tmp_path/'tests/test_alpha.py'),'.py','h')
    s.add_chunks(f,['alpha behavior regression assertion'],['L1-2'])
    out=R.task_context('alpha behavior',s,Config(),project='p',required_evidence=['tests'],max_tokens=2000)
    assert any(c.get('evidence_role')=='test' for c in out['chunks'])
    assert out['completeness']['missing_candidate_types']==[]


def test_implementation_requirement_finds_code_even_when_main_ranker_misses_it(tmp_path, monkeypatch):
    s=Store(db_path())
    pid=s.upsert_project('p',str(tmp_path))
    other=s.upsert_project('other','/other')
    for project,path in ((pid,str(tmp_path/'logic.py')),(pid,str(tmp_path/'tests/test_logic.py')),
                         (other,'/other/logic.py')):
        f=s.upsert_file(project,path,'.py','h')
        s.add_chunks(f,['alpha behavior implementation'],['L1'])
    monkeypatch.setattr(R,'retrieve',lambda *a,**k:R.RetrieveResult('alpha','fts',chunks=[]))
    out=R.task_context('alpha behavior',s,Config(),project='p',required_evidence=['implementation'])
    assert out['chunks'][0]['evidence_role']=='implementation'
    assert out['chunks'][0]['cite']==str(tmp_path/'logic.py')+':L1'
    assert out['completeness']['missing_candidate_types']==[]


def test_follow_up_preserves_exact_snapshot_handle_and_does_not_invent_dependency():
    handle = {'tool': 'expand_source_snapshot', 'snapshot_id': 7, 'ordinal': 2,
              'project': 'alpha', 'expected_source_hash': 'pinned-hash'}
    packet = {'chunks': [{'evidence_role': 'document', 'text_truncated': True,
                          'source_freshness': {'state': 'changed'}, 'expand_with': handle}]}
    r = task_receipt(packet, {'chunks': 1}, ['implementation', 'tests'])
    actions = r['follow_up']['actions']
    assert len(actions) == 3
    assert actions[0]['required_evidence'] == ['implementation', 'tests']
    assert actions[1]['reason'] == 'source_needs_validation'
    assert actions[2]['expand_with'] == handle
    assert actions[2]['expand_with'] is not handle
    assert not r['follow_up']['automatic_execution']
    assert 'follow_up' not in task_receipt(packet, {'chunks': 1}, ['tests'], compact=True)


def test_follow_up_does_not_execute_or_forward_unrecognized_tool_handles():
    from cartograph.completeness import follow_up
    for handle in ({'tool': 'shell', 'command': 'unsafe'},
                   {'tool': 'expand_evidence', 'project': 'x' * 3000}, None):
        result = follow_up({'chunks': [{'text_truncated': True, 'expand_with': handle}]}, [])
        assert result['actions'] == []
    assert follow_up({'chunks': []}, [])['actions'] == []


def test_missing_type_follow_up_requests_additional_search_or_budget():
    r = task_receipt({'chunks': []}, {'chunks': 10}, ['tests'])
    action = r['follow_up']['actions'][0]
    assert action['tool'] == 'task_context'
    assert action['required_evidence'] == ['tests']
    assert 'larger context budget' in action['instruction']
    assert 'bounded targeted query' in action['instruction']


def test_follow_up_does_not_displace_small_budget_evidence():
    packet = {"max_tokens": 250, "chunks": [{"evidence_role": "implementation",
              "text": "x" * 450, "text_truncated": True,
              "expand_with": {"tool": "expand_evidence", "chunk_id": 7, "project": "p", "expected_file_hash": "h"}}]}
    receipt = task_receipt(packet, {"chunks": 1}, ["implementation", "tests"])
    assert "follow_up" not in receipt
    assert receipt["missing_candidate_types"] == ["tests"]
    assert packet["chunks"][0]["expand_with"]["expected_file_hash"] == "h"
