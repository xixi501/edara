"""The v2 profile enables only its committed Review evidence checkpoint."""
import json
from copy import deepcopy
from types import SimpleNamespace
import pytest

from edara.agent import proposal_capability_routing as routing
from edara.agent import condition_aware_proposal as conditions, policy_evidence_need, experiment_commitment, task_control
from edara.agent.proposal_contracts import build_proposal_issue_from_finding, build_proposal_issue_ledger
from edara.agent.store_v2 import ObjectRef, digest
from proposal_fixture import PROPOSER_IDENTITY, REVIEWER_IDENTITY
from test_joint_proposal_control import execution, plan_node


def rubric_ledger(ledger):
    from edara.agent import proposal_rubrics_review as review
    from edara.agent.proposal_rubrics_native import final_assessment
    from test_proposal_rubrics_review import fixture
    frozen,_,final,_ = fixture()
    issues = [review.build_issue(dict(rule_id=i['rule_id'],evidence_ids=i['evidence_ids'],message=i['message'],
        criterion_id='att-01',locations=['/candidate/assumptions'],required_change='Obtain a source observation.'),
        candidate_sha256=ledger['candidate_sha256']) for i in ledger['issues']]
    return review.build_ledger(**{k:v for k,v in ledger.items() if k not in {'schema_version','ledger_id','issues'}},
        issues=issues,assessment=final_assessment(frozen,ledger['reviewer_receipt_sha256'],final['ratings']))


@pytest.mark.parametrize('rubrics',[False,True])
def test_v2_review_checkpoint_binds_actual_issue_without_enabling_other_checkpoints(monkeypatch,rubrics):
    config = dict(condition_aware_proposal=dict(schema_version=conditions.CONFIG_V2,
        delivery='research_proposal', requirements=['Retain unknown conditions.']))
    raw = json.dumps(config).encode()
    ref = ObjectRef('fixture', 'run_capsule', 'fixture.config/v1', 'a'*64, len(raw))
    view = SimpleNamespace(get=lambda *args: dict(config_capsule=ref.as_dict()), read_blob=lambda _: raw)
    assert conditions.composition_enabled(view)
    issue = build_proposal_issue_from_finding(dict(rule_id='hypothesis_evidence_gap', evidence_ids=[],
        message='The target calibration is unknown; obtain a source observation.'), candidate_sha256='b'*64)
    ledger = build_proposal_issue_ledger(candidate_sha256='b'*64, review_sha256='c'*64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='d'*64, issues=[issue])
    if rubrics:
        ledger = rubric_ledger(ledger)
    history, pending, bound, fields = [], [], [], ['issues']
    monkeypatch.setattr(routing, 'execution_history', lambda _: history)
    monkeypatch.setattr(experiment_commitment, 'enabled', lambda _: True)
    monkeypatch.setattr(policy_evidence_need, 'choices', lambda _: (_ for _ in ()).throw(AssertionError('Broad checkpoints opened')))
    monkeypatch.setattr(policy_evidence_need, 'pending', lambda _: pending)
    monkeypatch.setattr(task_control, 'active_direction', lambda _: {'direction_id':'direction'})
    def bind(v, action, sha, *, schema):
        assert schema == policy_evidence_need.SCHEMA
        bound.append((v, action['plan_node_id'], sha))
        return dict(action, evidence_need_schema=schema,
            need_target_sha256=sha, need_fields=list(fields))
    monkeypatch.setattr(policy_evidence_need, 'bind_option', bind)
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator.workspace = SimpleNamespace(read_json=lambda _: ledger)
    context = SimpleNamespace(store=SimpleNamespace(view=view), plan=dict(nodes=[plan_node('compose',routing.HYPOTHESIS_COMPOSE_CAPABILITY)]))
    history.append(execution('compose', routing.HYPOTHESIS_COMPOSE_CAPABILITY, {}))
    assert coordinator.research_request_choices(context) == []
    history.append(execution('review', routing.DESIGN_REVIEW_CAPABILITY, dict(ledger_sha256=digest(ledger))))
    assert coordinator.research_request_choices(context) == []
    node = plan_node('review', routing.DESIGN_REVIEW_CAPABILITY)
    context.plan['nodes'].append(node)
    option, = coordinator.research_request_choices(context)
    assert bound[-1] == (view, 'review', digest(ledger))
    assert option['evidence_need_schema'] == policy_evidence_need.SCHEMA and option['need_fields'] == ['issues']
    assert 'need_issue_ids' not in option
    assert 'does not close' in option['purpose'] and ledger['issues'][0]['status'] == 'open'
    for state in ('invalidated','superseded'):
        node['state'] = state
        assert coordinator.research_request_choices(context) == []
    node['state'] = 'verified'
    history.append(execution('missing-newer-review', routing.DESIGN_REVIEW_CAPABILITY, dict(ledger_sha256=digest(ledger))))
    assert coordinator.research_request_choices(context) == []
    history.pop()
    pending.append({'request_id':'already-pending'})
    assert coordinator.research_request_choices(context) == []
    pending.clear()
    waiting = plan_node('work', routing.METHOD_DESIGN_CAPABILITY); waiting['state'] = 'pending'
    context.plan['nodes'].append(waiting)
    assert coordinator.research_request_choices(context) == []
    context.plan['nodes'].pop()
    fields.clear()
    assert coordinator.research_request_choices(context) == []
    fields.append('issues')
    ledger = build_proposal_issue_ledger(candidate_sha256='b'*64, review_sha256='c'*64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='d'*64, issues=[])
    assert coordinator.research_request_choices(context) == []


def progress_fixture(monkeypatch, *, linked=True, rubrics=False):
    from proposal_fixture import MemoryWorkspace, _base_artifacts
    from edara.agent import evidence_state
    workspace = MemoryWorkspace()
    base = _base_artifacts(workspace)
    issue = build_proposal_issue_from_finding(dict(rule_id='hypothesis_evidence_gap',
        evidence_ids=['evidence-fixture'] if linked else [], message='A source observation is missing.'),
        candidate_sha256=base['candidate_sha'])
    ledger = build_proposal_issue_ledger(candidate_sha256=base['candidate_sha'], review_sha256='c'*64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='d'*64, issues=[issue])
    if rubrics:
        ledger = rubric_ledger(ledger)
    sha = workspace.write_json(ledger)['sha256']
    ref = ObjectRef('fixture','research_artifact',ledger['schema_version'],sha,1)
    statement = dict(document_text_sha256='e'*64,char_start=0,char_end=10,quote_sha256='f'*64)
    statement_ref = ObjectRef('fixture','research_artifact','edara.evidence-statement/v1','1'*64,1)
    relation_ref = ObjectRef('fixture','research_artifact','edara.evidence-relation/v2','2'*64,1)
    workspace.values[statement_ref.sha256] = statement
    workspace.values[relation_ref.sha256] = dict(relation='supports',explanation='Original explanation')
    atom = base['view']['evidence'][0]['target_atom_id']
    rows = [dict(target_atom_id=atom,artifact=relation_ref.as_dict(),bindings=dict(statement=statement_ref.as_dict()))]
    monkeypatch.setattr(evidence_state,'read_evidence',lambda view:deepcopy(rows))
    view = SimpleNamespace(read_object=lambda ref:deepcopy(workspace.values[ref.sha256]),
        get=lambda collection,key:deepcopy(workspace.values.get(key)),
        reference=lambda collection,key:None,
        references=lambda collection:[])
    return view,ref,workspace,rows,atom


@pytest.mark.parametrize('rubrics',[False,True])
def test_review_progress_resolves_original_issue_and_ignores_wrappers_and_other_atoms(monkeypatch,rubrics):
    view,ref,workspace,rows,atom = progress_fixture(monkeypatch,rubrics=rubrics)
    scope = policy_evidence_need.review_progress_scope(view,ref)
    assert scope['review_progress_schema']==policy_evidence_need.REVIEW_PROGRESS_SCHEMA
    assert scope['review_target_atom_ids']==[atom] and len(scope['baseline_review_source_facts'])==1
    baseline = scope['baseline_review_source_facts']
    # A new receipt or rephrased statement is not a new source observation.
    workspace.values['2'*64]['explanation']='Rephrased explanation'
    workspace.values['1'*64]['statement']='Rephrased statement'
    rows.append(deepcopy(rows[0]))
    rows[-1]['target_atom_id']='other-atom'
    assert policy_evidence_need.review_source_facts(view,[atom])==baseline
    workspace.values['1'*64]['document_text_sha256']='3'*64
    rows[0]['target_atom_id']='other-atom'
    assert policy_evidence_need.review_source_facts(view,[atom])==[]
    rows[0]['target_atom_id']=atom
    assert set(policy_evidence_need.review_source_facts(view,[atom]))-set(baseline)
    # No source mapping remains unknown; it never falls back to global evidence.
    view,ref,_,_,_ = progress_fixture(monkeypatch,linked=False,rubrics=rubrics)
    assert policy_evidence_need.review_progress_scope(view,ref)['review_target_atom_ids']==[]


@pytest.mark.parametrize('mapped,new_source,reason',[
    (False,True,'review_target_progress_unknown'),
    (True,False,'review_target_no_new_source_facts'),
    (True,True,'review_target_source_progress')])
def test_review_return_keeps_materials_and_targeted_progress(monkeypatch,mapped,new_source,reason):
    from edara.agent import research_workspace_v2, evidence_planning
    view,ref,workspace,rows,atom = progress_fixture(monkeypatch,linked=mapped)
    scope = dict(schema_version=policy_evidence_need.SCHEMA,semantic_key='semantic',
        baseline_evidence_sha256s=[],baseline_relation_pairs=[],
        **policy_evidence_need.review_progress_scope(view,ref))
    if new_source:
        workspace.values['1'*64]['document_text_sha256']='3'*64
    request = dict(request_id='request',source_state_ref=dict(sequence=1),budget_scope=scope)
    evidence_ref = ObjectRef('fixture','evidence','fixture.evidence/v1','4'*64,1)
    view.references=lambda collection:[('new',evidence_ref)] if collection=='evidence' else []
    monkeypatch.setattr(task_control,'research_request_for_lineage',lambda *args:request)
    monkeypatch.setattr(policy_evidence_need,'exhausted_materials',lambda *args,**kwargs:None)
    monkeypatch.setattr(research_workspace_v2,'ResearchArtifactReadView',lambda *args,**kwargs:SimpleNamespace(read_json=lambda _:{}))
    monkeypatch.setattr(evidence_planning,'_coverage_accepted_pairs',lambda _:{('unrelated','supports')})
    result = policy_evidence_need.terminal_result(view,node_id='coverage',capability='evidence.coverage.inspect',
        result=dict(status='completed',outputs=dict(coverage_sha256='5'*64,open_gap_count=1)))
    assert result['reason_code']==reason and result['status']=='materials_available'
    assert result['material_refs']==['4'*64,'5'*64] and result['evidence_refs']==['4'*64]
    # Both absence of observable progress and an unlocatable issue consume the
    # existing no-progress allowance; neither says the hypothesis is false.
    view.references=lambda collection:[('request','request-ref')] if collection=='research_requests' else []
    view.read_object=lambda _:request
    view.get=lambda collection,key:dict(result_ref='result') if collection=='research_request_parent_returns' else result
    assert policy_evidence_need.no_progress_count(view,'semantic')==(0 if new_source and mapped else 1)


@pytest.mark.parametrize('requests,queries,no_progress',[(3,0,0),(0,3,0),(0,0,2),(0,0,0)])
@pytest.mark.parametrize('rubrics',[False,True])
def test_bounded_review_option_preserves_limits_under_development_profile(monkeypatch,requests,queries,no_progress,rubrics):
    view,ref,workspace,rows,atom = progress_fixture(monkeypatch,rubrics=rubrics)
    monkeypatch.setattr(conditions,'composition_enabled',lambda _:True)
    monkeypatch.setattr(policy_evidence_need,'development_enabled',lambda _:True)
    monkeypatch.setattr(task_control,'active_direction',lambda _:{'direction_id':'direction'})
    monkeypatch.setattr(policy_evidence_need,'query_count',lambda *args:queries)
    monkeypatch.setattr(policy_evidence_need,'no_progress_count',lambda *args:no_progress)
    semantic = digest(dict(direction='direction',kind=ref.object_schema,field='issues'))
    view.reference=lambda collection,key:ref
    view.references=lambda collection:[(str(i),i) for i in range(requests)] if collection=='research_requests' else []
    read = view.read_object
    view.read_object=lambda r:dict(budget_scope=dict(semantic_key=semantic)) if isinstance(r,int) else read(r)
    option=policy_evidence_need.bind_option(view,{},ref.sha256,schema=policy_evidence_need.SCHEMA)
    assert option['evidence_need_schema']==policy_evidence_need.SCHEMA and 'need_issue_ids' not in option
    assert option['need_fields']==([] if requests or queries or no_progress else ['issues'])
