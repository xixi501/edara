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


@pytest.fixture(autouse=True)
def legacy_recovery_context(monkeypatch):
    """These projection tests stub the native loader, not a StateReadView."""
    from evaluation import proposal_response_diagnostics as response_diagnostics
    monkeypatch.setattr(response_diagnostics, 'development_context',
        lambda view: dict(response_recoveries=[]))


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
            candidate=dict(candidate_id='selected', mechanism='Mechanism', assumptions=['Condition'],
                material_uses=[dict(use_id='use-main', evidence_ids=['evidence-a'], claim='Mechanism transfers', source_condition='Measured condition')]),
            candidates=dict(candidates=[dict(candidate_id='selected'), dict(candidate_id='rival', mechanism='RIVAL_ONLY')]),
            method=dict(formalism='Algorithm', baseline_difference='Change'),
            experiment_plan=dict(claim='Claim', metrics=['Metric'], source_state_ref='HIDDEN_STATE'),
            comparison=dict(selected_candidate_id='selected', rationale='INTERNAL_SELECTION'),
            issue_ledger={'message':'INTERNAL_REVIEW'}, evidence_view=dict(evidence=[dict(
                evidence_id='evidence-a', target_atom_id='atom-a', relation='supports',
                source_statement='Mechanism works under a condition.', source_quote='Observed under the measured condition.',
                status='INTERNAL_ACCEPTED', source_context=dict(
                    atom=dict(atom_id='atom-a', technical_atom=dict(mechanism='Mechanism', condition='Measured condition',
                        expected_effect='Observed effect', source_quote='Observed under the measured condition.',
                        source_clause='under the measured condition', limitation_notes='Transfer unmeasured',
                        reviewer='INTERNAL_ATOM_REVIEW')),
                    statement=dict(statement_id='statement-a', candidate_id='paper-a', chunk_id='chunk-a',
                        char_start=0, char_end=38, qualifiers=['development-only'], reviewer='INTERNAL_STATEMENT_REVIEW')))],
                evidence_status='INTERNAL_ESTABLISHED', limitations=['INTERNAL_VIEW_CONCLUSION'])))


def projected_submission():
    projected = bench.project_packet_unchecked(packet())
    return dict(output={k:projected[k] for k in ('Motivation', 'Experiment')}, source_evidence=projected['source_evidence'])


def evidence_diagnostics(status='unknown'):
    return {name:dict(status=status, reason='Limited to provided source excerpts', findings=[])
            for name in ('evidence_use', 'unknown_premises')}


def specificity_diagnostics():
    return dict(specificity=dict(status='unknown', reason='Needs assessment', findings=[]))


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
        assert all(s not in prompt for s in ('INTERNAL_', 'RIVAL_ONLY', 'HIDDEN_STATE', 'open_issues'))
    p['completion']['experiment_status'] = 'completed'
    with pytest.raises(StateStoreError):
        bench.build_submission('verified_view')


def test_score_dimensions_do_not_repeat_official_swapped_igi_labels():
    submission = projected_submission()
    motivation = dict(motivation_similarity=dict(rating=2, explanation='motivation'), diagnostics=evidence_diagnostics())
    experiment = dict(experiment_plan_similarity=dict(rating=4, explanation='method'), diagnostics=specificity_diagnostics())
    assert judging.validate_score(motivation, 'motivation_similarity', submission=submission) == motivation
    assert judging.validate_score(experiment, 'experiment_plan_similarity', submission=submission) == experiment
    with pytest.raises(StateStoreError):
        judging.validate_score(experiment, 'motivation_similarity', submission=submission)
    for invalid in (True, 0, 6, 1.5):
        with pytest.raises(StateStoreError):
            judging.validate_score(dict(motivation_similarity=dict(rating=invalid, explanation='x'),
                diagnostics=evidence_diagnostics()), 'motivation_similarity', submission=submission)


def test_actual_v5_source_projection_keeps_conditions_quotes_and_qualifiers():
    from edara.agent.proposal_evidence_v5 import build
    from test_proposal_rubrics import conditional_sources
    base, read = conditional_sources(relation_kind='bounds')
    view = build(base, read)
    row = view['evidence'][0]
    projected = bench.project_source_evidence(view)['entries'][0]
    assert projected['relation'] == 'bounds'
    assert projected['source_quote'] == row['source_quote']
    assert projected['atom']['condition'] == row['source_context']['atom']['technical_atom']['condition']
    assert projected['statement_context']['qualifiers'] == ['development-only']
    assert not {'status', 'evidence_ref', 'artifact_ref'} & projected.keys()


def test_diagnostics_cannot_invent_references_or_claim_no_errors_without_sources():
    submission = projected_submission()
    diagnostics = evidence_diagnostics()
    finding = dict(claim='Mechanism transfers', use_id='use-main', evidence_ids=['evidence-a'], reason='Condition absent')
    diagnostics['evidence_use'].update(status='issues_found', findings=[finding])
    judging.validate_diagnostics(diagnostics, 'motivation_similarity', submission)
    for field, invalid in (('use_id', 'invented-use'), ('evidence_ids', ['invented-evidence'])):
        changed = deepcopy(diagnostics); changed['evidence_use']['findings'][0][field] = invalid
        with pytest.raises(StateStoreError, match='reference'):
            judging.validate_diagnostics(changed, 'motivation_similarity', submission)
    submission['source_evidence']['entries'] = []
    with pytest.raises(StateStoreError, match='No source material'):
        judging.validate_diagnostics(evidence_diagnostics('no_issues_found'), 'motivation_similarity', submission)
    judging.validate_diagnostics(evidence_diagnostics('not_assessable'), 'motivation_similarity', submission)


def test_specificity_diagnostics_locate_existing_plan_containers():
    submission = projected_submission()
    diagnostics = dict(specificity=dict(status='underspecified', reason='Repetition unspecified', findings=[
        dict(path='/experiment_plan', claim='Measure metric', missing_detail='Number of repetitions')]))
    judging.validate_diagnostics(diagnostics, 'experiment_plan_similarity', submission)
    diagnostics['specificity']['findings'][0]['path'] = '/experiment_plan/invented/child'
    with pytest.raises(StateStoreError, match='reference'):
        judging.validate_diagnostics(diagnostics, 'experiment_plan_similarity', submission)


def test_wire_whitelist_strips_extra_source_metadata(case):
    public, private = bench.prepare_case(case)
    submission = projected_submission()
    submission['source_evidence']['reviewer'] = 'INTERNAL_REVIEW'
    submission['source_evidence']['entries'][0]['status'] = 'INTERNAL_ACCEPTED'
    submission['source_evidence']['entries'][0]['atom']['review'] = 'INTERNAL_ATOM_REVIEW'
    wire = judging.judge_messages(public, private, submission, 'motivation_similarity')
    body = json.loads(wire[1]['content'])
    assert 'INTERNAL_' not in json.dumps(body)
    assert body['source_evidence']['entries'][0]['statement_context']['qualifiers'] == ['development-only']
    assert 'diagnostics' in wire[0]['content']


def test_composition_submission_retains_science_and_hides_selection_binding_from_judges(case, monkeypatch):
    from edara.agent.proposal_contracts import _digest as artifact_digest
    p = packet()
    p['completion']['schema_version'] = 'edara.research-proposal-completion/v2'
    materials = p['materials']
    materials['candidate'].update(schema_version='edara.hypothesis-candidate/v3', interactions=[
        dict(from_use_id='use-sharing', to_use_id='use-main', affected_condition='Measured condition',
            effect='Sharing can alter input error dependence.', justification='Check the joint distribution.', evidence_ids=['evidence-a'])])
    materials['comparison']['schema_version'] = 'edara.hypothesis-comparison/v2'
    binding = artifact_digest(materials['comparison'])
    assert binding != digest(materials['comparison'])  # Native artifact bytes differ from evaluation JSON.
    materials['experiment_plan'].update(schema_version='edara.research-proposal-plan/v2', comparison_sha256=binding,
        interaction_tests=[dict(from_use_id='use-sharing', to_use_id='use-main', test='Measure post-sharing covariance.',
            supports='Low covariance.', falsifies='High covariance.', inconclusive='Insufficient observations.')])
    monkeypatch.setitem(sys.modules, 'edara.agent.proposal_delivery', SimpleNamespace(load_packet=lambda view: p))
    submission = bench.build_submission('native-loader-fixture')
    assert submission['schema_version'] == bench.SUBMISSION_V3
    assert submission['comparison_sha256'] == binding
    assert submission['output']['Motivation']['hypothesis']['interactions'] == materials['candidate']['interactions']
    assert submission['output']['Experiment']['experiment_plan']['interaction_tests'] == materials['experiment_plan']['interaction_tests']
    public, private = bench.prepare_case(case)
    for metric in judging.METRICS:
        wire = json.dumps(judging.judge_messages(public, private, submission, metric))
        assert binding not in wire and 'INTERNAL_' not in wire and 'open_issues' not in wire
    materials['experiment_plan']['comparison_sha256'] = digest(materials['comparison'])
    with pytest.raises(StateStoreError, match='comparison binding'):
        bench.build_submission('native-loader-fixture')


def test_received_but_uncommitted_response_cannot_be_exported(monkeypatch):
    from edara.agent.run_control import CompletionMaterialsUnavailable
    calls = []
    def uncommitted(view):
        calls.append(view)
        raise CompletionMaterialsUnavailable('No committed independent Review; compose response is only received.')
    monkeypatch.setitem(sys.modules, 'edara.agent.proposal_delivery', SimpleNamespace(load_packet=uncommitted))
    with pytest.raises(CompletionMaterialsUnavailable):
        bench.build_submission(dict(received_compose_response=packet()))
    assert len(calls) == 1
