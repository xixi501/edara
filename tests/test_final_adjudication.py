from copy import deepcopy
import json
from types import SimpleNamespace
import pytest
from edara.agent import proposal_final_adjudication as adjudication, review_cycle as cycle
from edara.agent import proposal_review_staged as staged, review_semantics as previous
from edara.agent.output_feedback import ModelOutputError
from edara.agent.skill_contracts import canonical_sha256 as digest
from test_staged_review import inputs, all_units, final
from test_review_cycle import grant


def context(**changes):
    return dict(schema_version=adjudication.CONTEXT_SCHEMA,max_rounds=3,mode='initial',
        completed_rounds=0,reason='independent whole review',issues=[],exchanges=[],
        early_adjudications=[],**changes)


def fixture():
    frozen=inputs()
    units={q:dict(u,limitations=[],comments=[]) for q,u in all_units(frozen).items()}
    result=dict(final(units),limitation_dispositions=[],comment_dispositions=[],final_limitations=[])
    return frozen,units,result


def test_independent_new_limitation_requires_sources_and_explicit_claim_scope():
    frozen,units,result=fixture()
    result['final_limitations']=[dict(finding_id=None,statement='Only the specified units are assessed.',
        source_refs=['/method/unit','/experiment/unit'],allowed_claims=['Descriptive comparison for these units.'])]
    assert adjudication.validate_final(result,frozen,units)==result
    for change in [{'source_refs':['/method']},{'source_refs':['/missing']},{'allowed_claims':[]}]:
        broken=deepcopy(result);broken['final_limitations'][0].update(change)
        with pytest.raises(ModelOutputError):adjudication.validate_final(broken,frozen,units)
    with pytest.raises(ModelOutputError):previous.validate_final(result,frozen,units)


def test_old_blocker_cannot_be_hidden_in_final_limitations():
    frozen,units,result=fixture()
    issue=dict(rule_id='method_error',evidence_ids=['e1'],message='Conflicting units.')
    units['cross_material']['issues']=[issue]
    units['cross_material']['assessment'].update(status='blocking',issue_indexes=[0],source_refs=['/method/unit','/experiment/unit'])
    result['issues']=[issue]
    result['stage_dispositions']=[dict(finding_id='cross_material:0',status='retained',issue_indexes=[0],
        source_refs=['/method/unit','/experiment/unit'],reason='Unresolved units conflict.')]
    result['final_limitations']=[dict(finding_id='cross_material:0',statement='Only bounded inference.',
        source_refs=['/method/unit','/experiment/unit'],allowed_claims=['Specified descriptive unit comparison.'])]
    with pytest.raises(ModelOutputError,match='unresolved'):
        adjudication.validate_final(result,frozen,units)
    result['issues']=[]
    result['assessments']=deepcopy(result['assessments'])
    next(a for a in result['assessments'] if a['question_id']=='cross_material').update(
        status='no_blocker',issue_indexes=[])
    result['stage_dispositions'][0].update(status='resolved',issue_indexes=[],
        reason='The quoted method and experiment explicitly define the same common unit.')
    adjudication.validate_final(result,frozen,units)
    result['final_limitations'][0]['finding_id']='invented'
    with pytest.raises(ModelOutputError,match='unknown'):
        adjudication.validate_final(result,frozen,units)


def test_final_limitations_never_waive_deterministic_preflight():
    frozen,units,result=fixture()
    frozen['execution_preflight']={'issues':[{'kind':'budget','blocks':'design'}]}
    units={q:dict(u,limitations=[],comments=[]) for q,u in all_units(frozen).items()}
    result=dict(final(units),limitation_dispositions=[],comment_dispositions=[],final_limitations=[])
    with pytest.raises(ModelOutputError,match='deterministic'):
        adjudication.validate_final(result,frozen,units)


def test_new_contract_has_one_fresh_final_phase_and_formal_dialogue_only():
    frozen,units,_=fixture();ctx=context()
    ctx.update(mode='adjudication',completed_rounds=3,reason='three_completed_exchanges',
        exchanges=[{'responses':[{'response':'Formal author explanation.'}]}])
    body=json.loads(adjudication.messages(frozen,'final',units,dialogue_context=ctx)['prompt'])
    assert body['output_contract_version']==adjudication.CONTRACT
    assert body['inputs']['scientific_dialogue']==ctx
    assert body['inputs']['materials']==frozen
    assert body['inputs']['question_reviews']==units
    assert 'final_limitations' in body['output_schema']['required']
    assert 'terminal scientific adjudication' in body['instruction']
    assert 'reasoning_content' not in json.dumps(body)
    assert cycle.dialogue_spec(grant())['final_parameters']['max_tokens']==32768
    assert cycle.dialogue_spec(grant())['unit_parameters']['max_tokens']==16384
    assert cycle.semantic_spec(grant())['output_contract']==previous.CONTRACT


class History:
    def __init__(self):
        self.objects={};self.executions=[];self.inputs={}
    def get(self,collection,key):
        return self.objects.get(key) if collection=='research_artifacts' else None
    def reference(self,collection,key):
        obj=self.objects.get(key)
        return None if obj is None else SimpleNamespace(sha256=key,object_schema=obj.get('schema_version'))
    def read_object(self,ref):return self.objects[ref.sha256]
    def material(self,name,value):
        self.objects[name]={'science':value,'candidate_id':name,'plan_id':name,'revision':len(self.objects),
            'derivation':{'kind':'rival_of','source_candidate_id':name+'-parent','source_candidate_sha256':digest(name)}}
        self.objects['evidence']={'facts':['fixed source fact']}
        return dict(candidate_sha256=name,method_sha256=name,experiment_plan_sha256=name,evidence_view_sha256='evidence')
    def review(self,name,bindings,*,terminal=False):
        ledger=name+'-ledger'
        self.objects[ledger]={'issues':[{'status':'open','issue_id':'stable-units','rule_id':'method_error'}]}
        artifacts=[]
        if terminal:
            dossier=name+'-dossier'
            self.objects[dossier]=dict(schema_version=adjudication.SCHEMA,
                dialogue_context={'mode':'adjudication'},final_response={'issues':[{'rule_id':'method_error'}]})
            artifacts=[dossier]
        execution={'skill_invocation':dict(invocation_id=name,capability_id='proposal.design.review',
            inputs=bindings,source_state_ref={'sequence':len(self.executions)}),
            'skill_result':dict(status='completed',outputs={'ledger_sha256':ledger,'accepted':False},
                output_artifact_sha256=artifacts)}
        self.executions.append(execution)
        return ledger
    def respond(self,name,ledger,bindings,revised,*,status='completed'):
        revision=name+'-revision'
        self.objects[revision]={'responses':[{'issue_id':'stable-units','response':'Formal response.'}]}
        self.executions.append({'skill_invocation':dict(invocation_id=name,capability_id='proposal.design.revise',
            inputs=dict(bindings,ledger_sha256=ledger,strategy_code='method'),
            source_state_ref={'sequence':len(self.executions)}),
            'skill_result':dict(status=status,outputs=dict(revision_sha256=revision,
                revised_candidate_sha256=revised['candidate_sha256'],revised_method_sha256=revised['method_sha256'],
                revised_experiment_sha256=revised['experiment_plan_sha256']))})


def history(monkeypatch):
    from edara.agent import proposal_w06
    view=History()
    monkeypatch.setattr(adjudication,'_history',lambda v:v.executions)
    monkeypatch.setattr(proposal_w06,'_evidence_facts',lambda v,sha:set(v.objects[sha]['facts']))
    return view


def test_rounds_use_completed_pairs_not_format_retries_and_survive_material_hash_changes(monkeypatch):
    view=history(monkeypatch);current=view.material('v0',0)
    for i in range(3):
        ledger=view.review('review-'+str(i),current)
        revised=view.material('v'+str(i+1),i+1)
        view.respond('invalid-'+str(i),ledger,current,revised,status='failed')
        view.respond('author-'+str(i),ledger,current,revised)
        # Duplicate response for one Reviewer never increases the dialogue count.
        view.respond('duplicate-'+str(i),ledger,current,revised)
        current=revised
    state=adjudication.dialogue_state(view,current)
    assert state['completed_rounds']==3 and state['mode']=='adjudication'
    assert len(state['exchanges'])==3 and all(not e['author_invocation_id'].startswith('invalid') for e in state['exchanges'])


def test_no_progress_gets_one_real_final_review_and_terminal_rejection_is_durable(monkeypatch):
    view=history(monkeypatch);before=view.material('original',1)
    ledger=view.review('review',before)
    wrapped=view.material('different-wrapper',1)
    view.respond('author',ledger,before,wrapped)
    assert adjudication.dialogue_state(view,wrapped)['reason']=='no_scientific_progress'
    assert adjudication.allowed_terminal_review(view,wrapped)
    view.review('terminal',wrapped,terminal=True)
    assert adjudication.terminal_review(view,before)['source_invocation_id']=='terminal'
    assert not adjudication.allowed_terminal_review(view,wrapped)
    revise=dict(wrapped,ledger_sha256=ledger,strategy_code='experiment')
    assert adjudication.terminal_review(view,revise) is not None
    changed=view.material('real-scientific-change',2)
    assert adjudication.terminal_review(view,changed) is None
    state=adjudication.dialogue_state(view,changed)
    assert 'prior_terminal=terminal' in state['reason']


def test_new_evidence_reopens_after_terminal_without_erasing_terminal_history(monkeypatch):
    view=history(monkeypatch);current=view.material('original',1)
    view.review('terminal',current,terminal=True)
    view.objects['new-evidence']={'facts':['fixed source fact','new verified observation']}
    current=dict(current,evidence_view_sha256='new-evidence')
    assert adjudication.terminal_review(view,current) is None
    state=adjudication.dialogue_state(view,current)
    assert 'prior_terminal=terminal' in state['reason']
    assert state['exchanges'][0]['kind']=='prior_terminal'
    assert state['exchanges'][0]['final_response']['issues']==[{'rule_id':'method_error'}]
    assert state['completed_rounds']==0
    proof=state['exchanges'][0]['reopening']
    assert proof['scientific_material_changed']
    assert proof['prior_material_signature']!=proof['current_material_signature']


def test_independent_verdict_disables_policy_acceptance(monkeypatch):
    from edara.agent import proposal_w06,scientific_dialogue
    monkeypatch.setattr(scientific_dialogue,'enabled',lambda v:True)
    assert proposal_w06.adjudication_available(object()) is None
    from edara.agent.store_v2 import StateStoreError
    with pytest.raises(StateStoreError,match='independent final Reviewer'):
        proposal_w06.prepare_adjudication_batch(SimpleNamespace(view=lambda:object()),turn=1,created_at='unused')


def test_round_v5_dossier_keeps_final_limitations_and_exact_frozen_context():
    frozen,units,result=fixture();ctx=context()
    receipts=[{'phase':q} for q in [*units,'final']]
    attempts=[dict(phase=q,variant='default',call_id='call-'+q,receipt_sha256=digest(receipts[i]),
        payload_sha256=digest(result if q=='final' else units[q]),status='answer') for i,q in enumerate([*units,'final'])]
    from edara.agent.store_v2 import ObjectRef
    ref=ObjectRef('fake-run','review_cycle_round',cycle.DIALOGUE_ROUND_SCHEMA,'a'*64,1).as_dict()
    built=staged.make_result(frozen,units,result,attempts,receipts,[{} for _ in receipts],ref,dialogue_context=ctx)
    assert built.dossier['schema_version']==adjudication.SCHEMA
    assert built.dossier['dialogue_context']==ctx
    assert built.dossier['final_response']['final_limitations']==[]
    changed=deepcopy(built.dossier);changed['dialogue_context']['max_rounds']=4
    with pytest.raises(Exception,match='context differs'):staged.validate_dossier(changed)


def test_prospective_authority_requires_original_invocation_permission_and_capacity(monkeypatch):
    from edara.agent import scientific_dialogue,model_budget_state,work_continuation
    from edara.agent.store_v2 import StateRef,ObjectRef,StateStoreError
    state=StateRef('fake-run',1,'a'*64)
    prepared=dict(skill_spec={'skill_version':'v5'},invocation=dict(
        capability_id='proposal.design.review',invocation_id='inv',source_state_ref=state.as_dict()))
    authorized={'now':True,'then':True};ceiling={'request_output_token_bound':32768,'identity':{'model_id':'fake'}}
    source=object()
    objects={('skill_invocations','inv'):prepared,('task','root'):{'permission_ceiling':{'model_calls':True}}}
    view=SimpleNamespace(get=lambda c,k:objects.get((c,k)),references=lambda c:[],
        at=lambda ref:source,reference=lambda c,k:ObjectRef('fake-run','skill_invocation','fake/v1','b'*64,1)
            if c=='skill_invocations' else None)
    monkeypatch.setattr(scientific_dialogue,'enabled',lambda v:authorized['then' if v is source else 'now'])
    monkeypatch.setattr(model_budget_state,'read_model_authorization',lambda v:{'roles':{'scientific_reviewer':ceiling}})
    monkeypatch.setattr(work_continuation,'_config',lambda v:{'campaign':{'bucket':'fixture'},'roles':{'scientific_reviewer':{'parameters':grant()['original_parameters']}}})
    value=cycle.prospective_facts(view,'inv')
    assert value['closure_refs']==[] and value['invocation_id']=='inv'
    authorized['then']=False
    with pytest.raises(StateStoreError,match='prospective'):cycle.prospective_facts(view,'inv')
    authorized['then']=True;objects[('task','root')]['permission_ceiling']['model_calls']=False
    with pytest.raises(StateStoreError,match='permission'):cycle.prospective_facts(view,'inv')
    objects[('task','root')]['permission_ceiling']['model_calls']=True;ceiling['request_output_token_bound']=100
    with pytest.raises(StateStoreError,match='envelope'):cycle.prospective_facts(view,'inv')


def test_final_literal_context_binds_exact_dialogue_and_invocation(monkeypatch):
    from edara.agent import context_wire_policy,research_memory
    from edara.agent.context_encoding import LITERAL_WIRE
    from edara.agent.store_v2 import StateStoreError
    frozen,units,_=fixture();ctx=context()
    query=json.loads(adjudication.messages(frozen,'goal',dialogue_context=ctx)['prompt'])
    row=dict(schema_version=cycle.DIALOGUE_ROUND_SCHEMA,frozen_inputs_sha256=digest(frozen),
        dialogue_context=ctx,semantics=cycle.dialogue_spec(grant()))
    view=SimpleNamespace(get=lambda c,k:row if c==cycle.ROUNDS and k=='inv' else None)
    monkeypatch.setattr(cycle,'current',lambda v:{'schema_version':cycle.DIALOGUE_SCHEMA})
    monkeypatch.setattr(research_memory,'context_query',lambda cap:json.dumps(query))
    capsule=dict(wire_encoding=LITERAL_WIRE,role='scientific_reviewer')
    context_wire_policy.validate_capture(view,capsule,invocation_id='inv')
    with pytest.raises(StateStoreError,match='exact invocation'):
        context_wire_policy.validate_capture(view,capsule,invocation_id='other')
    query['inputs']['scientific_dialogue']['reason']='changed after freeze'
    with pytest.raises(StateStoreError,match='formal history'):
        context_wire_policy.validate_capture(view,capsule,invocation_id='inv')

def test_final_limitations_cannot_invent_or_silently_narrow_author_claims():
    frozen,units,result=fixture()
    frozen['scientific_definitions']=[{'definition':{'allowed_claims':['Author-approved descriptive comparison.']}}]
    result['final_limitations']=[dict(finding_id=None,statement='Limited to these units.',
        source_refs=['/method/unit','/experiment/unit'],allowed_claims=['Only a smaller unapproved subset.'])]
    with pytest.raises(ModelOutputError,match='author-defined'):
        adjudication.validate_final(result,frozen,units)
    result['final_limitations'][0]['allowed_claims']=['Author-approved descriptive comparison.']
    adjudication.validate_final(result,frozen,units)
