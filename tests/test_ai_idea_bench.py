"""Synthetic fixtures only; the real benchmark data must never enter Git."""
from copy import deepcopy
import hashlib
import json
import sys
from types import SimpleNamespace

import pytest

from edara.agent.store_v2 import StateStoreError, digest
from evaluation import ai_idea_bench as bench
from evaluation import ai_idea_bench_judging as judging


@pytest.fixture
def case(tmp_path, monkeypatch):
    row = dict(index=13, find_cite=dict(top_references=[dict(title='Synthetic inspiration', paper_local_path='PRIVATE_PATH')]),
        summary=dict(topic='ANSWER_NAME', revised_topic='Study a general research problem', motivation='ANSWER_MOTIVATION',
            method=dict(targeted_designs_details=[dict(design_name='ANSWER_DESIGN', description='ANSWER_DESCRIPTION')],
                datasets='ANSWER_DATASET')), target_paper='ANSWER_PAPER')
    path = tmp_path/'source.json'
    raw = json.dumps([row, dict(row, index=0)]).encode()
    path.write_bytes(raw)
    monkeypatch.setattr(bench, 'SOURCE_SHA256', hashlib.sha256(raw).hexdigest())
    return path


def test_prepare_fixed_physical_row_and_answer_isolation(case, tmp_path):
    public, private = bench.save_case(case, tmp_path/'generation', tmp_path/'evaluation')
    assert private['source_index'] == 13 and private['row_offset'] == 0
    assert private['public_sha256'] == digest(public)
    assert public['split'] == private['split'] == 'development'
    assert all(s not in json.dumps(public) for s in ('ANSWER_', 'PRIVATE_PATH', 'summary'))
    assert (tmp_path/'evaluation'/'answer.json').exists()
    assert list((tmp_path/'generation').iterdir()) == [tmp_path/'generation'/'case.json']
    assert bench.save_case(case, tmp_path/'generation', tmp_path/'evaluation') == (public, private)
    with pytest.raises(StateStoreError):
        bench.save_case(case, tmp_path/'generation', tmp_path/'generation'/'answers')


def test_no_unsafe_topic_fallback_or_unpinned_dataset(case, monkeypatch):
    rows = json.loads(case.read_bytes())
    del rows[0]['summary']['revised_topic']
    raw = json.dumps(rows).encode(); case.write_bytes(raw)
    with pytest.raises(StateStoreError, match='pinned'):
        bench.prepare_case(case)
    monkeypatch.setattr(bench, 'SOURCE_SHA256', hashlib.sha256(raw).hexdigest())
    with pytest.raises(StateStoreError, match='revised_topic'):
        bench.prepare_case(case)


def test_fulltext_set_is_closed(case, tmp_path):
    public, _ = bench.prepare_case(case)
    pdf = tmp_path/'paper.pdf'; pdf.write_bytes(b'%PDF synthetic')
    material = dict(reference_id='inspiration-01', title='Synthetic inspiration', path=str(pdf), source_url='https://example.test/paper')
    bound = bench.bind_fulltexts(public, [material])
    assert bound['references'][0]['sha256'] == hashlib.sha256(pdf.read_bytes()).hexdigest()
    for materials in ([], [material, material], [dict(material, title='Different paper')]):
        with pytest.raises(StateStoreError):
            bench.bind_fulltexts(public, materials)


def packet():
    return dict(state_ref=dict(run_id='fixture', sequence=7, sha256='a'*64),
        completion=dict(schema_version='edara.research-proposal-completion/v1', verdict='research_proposal_reviewed',
            review_status='open_issues', experiment_status='not_run', material_refs={}),
        materials=dict(anchor=dict(research_question='Question', gap={'limitation':'Known limitation'}),
            candidate=dict(candidate_id='selected', mechanism='Mechanism', assumptions=['Condition']),
            candidates=dict(candidates=[dict(candidate_id='selected'), dict(candidate_id='rival', mechanism='RIVAL_ONLY')]),
            method=dict(formalism='Algorithm', baseline_difference='Change'),
            experiment_plan=dict(claim='Claim', metrics=['Metric'], source_state_ref='HIDDEN_STATE'),
            comparison=dict(selected_candidate_id='selected', rationale='INTERNAL_SELECTION'),
            issue_ledger={'message':'INTERNAL_REVIEW'}, evidence_view={}))


def test_submission_requires_native_loader_and_no_review_or_rival_in_prompts(case, monkeypatch):
    p = packet()
    seen = []
    def load(view):
        seen.append(view)
        return p
    monkeypatch.setitem(sys.modules, 'edara.agent.proposal_delivery', SimpleNamespace(load_packet=load))
    submission = bench.build_submission('verified_view')
    assert seen == ['verified_view'] and submission['review_status'] == 'open_issues'
    assert submission['candidate_count'] == 2 and submission['best_of_two'] is False
    assert bench.project_packet_unchecked(p)['validation'] == 'unchecked_projection'
    public, private = bench.prepare_case(case)
    for metric in judging.METRICS:
        prompt = json.dumps(judging.judge_messages(public, private, submission, metric))
        assert all(s not in prompt for s in ('INTERNAL_REVIEW', 'INTERNAL_SELECTION', 'RIVAL_ONLY', 'HIDDEN_STATE', 'open_issues'))
    p['completion']['experiment_status'] = 'completed'
    with pytest.raises(StateStoreError):
        bench.build_submission('verified_view')


def test_score_dimensions_do_not_repeat_official_swapped_igi_labels():
    motivation = dict(motivation_similarity=dict(rating=2, explanation='motivation'))
    experiment = dict(experiment_plan_similarity=dict(rating=4, explanation='method'))
    assert judging.validate_score(motivation, 'motivation_similarity') == motivation
    assert judging.validate_score(experiment, 'experiment_plan_similarity') == experiment
    with pytest.raises(StateStoreError):
        judging.validate_score(experiment, 'motivation_similarity')
    for invalid in (True, 0, 6, 1.5):
        with pytest.raises(StateStoreError):
            judging.validate_score(dict(motivation_similarity=dict(rating=invalid, explanation='x')), 'motivation_similarity')
