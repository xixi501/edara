from copy import deepcopy
from types import SimpleNamespace
import pytest
from edara.agent import scientific_dialogue as d
from edara.agent.store_v2 import StateStoreError


def issue():return dict(code='contrast',owner='method',source='method',path='/formalism',message='Explain the contrast.')
def sources():return dict(method={'formalism':'Finite contrast'},definition={'allowed_claims':['finite comparison']})
def citation():return [dict(source='method',path='/formalism')]
def response(action='clarify'):
    return dict(responses=[dict(issue_id=d.issue_id(issue()),action=action,reason='Which field conflicts?',citations=citation())])
def verdict(outcome='accept_limited'):
    return dict(outcome=outcome,issues=[],rationale='The cited finite contrast supports only the stated comparison.',
        answers=[dict(issue_id=d.issue_id(issue()),answer='The objection need not block this finite contrast.',citations=citation(),minimum_resolution='No change required for this exact allowed claim.')],
        limitations=[dict(issue_id=d.issue_id(issue()),statement='No population inference.',citations=citation())],
        allowed_claims=['finite comparison'],no_progress=False)
def state(rounds=0,cap=None,payload=None):
    last=None if cap is None else (None,dict(capability=cap,payload=payload),{}, {})
    return dict(rounds=rounds,last=last,terminal=None)


def test_issue_identity_does_not_refresh_with_rewording():
    a=issue();b=dict(a,message='Different prose for the same obligation.')
    assert d.issue_id(a)==d.issue_id(b)
    assert d.issue_id(a)!=d.issue_id(dict(a,path='/controls'))


def test_three_effective_exchanges_force_independent_terminal():
    assert d.next_capability(state())=='science.respond'
    assert d.next_capability(state(1,'science.respond',response()))=='science.clarify'
    assert d.next_capability(state(2,'science.clarify',dict(outcome='continue',no_progress=False)))=='science.respond'
    assert d.next_capability(state(3,'science.clarify',dict(outcome='continue',no_progress=False)))=='science.adjudicate'
    assert d.next_capability(state(1,'science.clarify',dict(outcome='continue',no_progress=True)))=='science.adjudicate'
    closed=state(3);closed['terminal']=object()
    assert d.next_capability(closed) is None


def test_upstream_revision_is_requested_not_fabricated():
    original=deepcopy(sources())
    d.validate_payload('science.respond',response('revise'),original,original['definition'],[issue()])
    assert d.revision_ready(state(1,'science.respond',response('revise')))
    assert original==sources()
    assert d.next_capability(state(1,'science.respond',response('revise'))) is None


def test_limited_terminal_acceptance_requires_sources_and_exact_claims():
    inputs=sources();good=verdict()
    d.validate_payload('science.adjudicate',good,inputs,inputs['definition'],[issue()])
    wrong=deepcopy(good);wrong['allowed_claims']=['population inference']
    with pytest.raises(StateStoreError,match='claims'):d.validate_payload('science.adjudicate',wrong,inputs,inputs['definition'],[issue()])
    wrong=deepcopy(good);wrong['issues']=[issue()]
    with pytest.raises(StateStoreError,match='no blockers'):d.validate_payload('science.adjudicate',wrong,inputs,inputs['definition'],[issue()])
    wrong=deepcopy(good);wrong['answers'][0]['citations'][0]['path']='/missing'
    with pytest.raises(StateStoreError,match='resolve'):d.validate_payload('science.adjudicate',wrong,inputs,inputs['definition'],[issue()])


def test_clarification_is_not_an_approval():
    inputs=sources()
    with pytest.raises(StateStoreError,match='disposition'):
        d.validate_payload('science.clarify',verdict('pass'),inputs,inputs['definition'],[issue()])


def test_duplicate_or_missing_responses_are_rejected():
    inputs=sources();bad=response();bad['responses']*=2
    with pytest.raises(StateStoreError,match='exactly once'):
        d.validate_payload('science.respond',bad,inputs,inputs['definition'],[issue()])


def test_scientific_evidence_issue_ids_preserve_original_fields():
    from edara.agent.evidence_need_context import open_issues
    original=dict(schema_version='edara.scientific-feasibility-review/v1',issues=[issue()])
    before=deepcopy(original);rows=open_issues(original)
    assert rows[0]['issue_id']==d.issue_id(issue()) and rows[0]['status']=='open'
    assert original==before


def test_dialogue_skill_specs_keep_role_separation():
    assert {s['capability_id'] for s in d.specs()}==set(d.CAPABILITIES)
    assert all(s['idempotency']=='content_hash' for s in d.specs())


@pytest.mark.parametrize('bad',[None,'malformed',7])
def test_malformed_rows_stay_in_format_recovery(bad):
    data=sources()
    for cap,payload,field in [('science.respond',response(),'responses'),('science.adjudicate',verdict(),'answers')]:
        payload[field]=[bad]
        with pytest.raises(StateStoreError,match='exactly once'):
            d.validate_payload(cap,payload,data,data['definition'],[issue()])


def test_remaining_issue_retains_rounds_when_other_issue_is_removed(monkeypatch):
    from edara.agent.store_v2 import ObjectRef,digest
    objects={}
    def save(value):
        ref=ObjectRef('fixture','research_artifact','fixture/v1',digest(value),1)
        objects[ref.sha256]=value
        return ref.as_dict()
    goal=save({'question':'original'})
    refs=dict(goal=goal)
    other=dict(issue(),code='second',path='/other')
    basis=save({'sources':refs});both=save({'issues':[issue(),other]});one=save({'issues':[issue()]})
    rows=[]
    for review in (both,both,one):
        rows.append((None,dict(capability='science.respond'),dict(scientific_input_ref=basis,review_ref=review),{}))
    monkeypatch.setattr(d,'history',lambda _:rows)
    view=SimpleNamespace(read_object=lambda ref:objects[ref.sha256])
    chain,count=d.related_history(view,refs,[dict(issue(),message='Reworded')])
    assert chain==rows and count==3
    assert d.related_history(view,refs,[other])[1]==2


def test_repeated_author_answer_enters_terminal_after_clarification():
    current=state(2,'science.clarify',dict(outcome='continue',no_progress=False))
    row=(None,dict(capability='science.respond',payload=response()),{}, {})
    current['chain']=[row,row]
    assert d.next_capability(current)=='science.adjudicate'


def test_resource_disposition_retains_the_correct_owner():
    data=sources();payload=verdict('missing_evidence');payload['issues']=[issue()]
    with pytest.raises(StateStoreError,match='responsibility'):
        d.validate_payload('science.adjudicate',payload,data,data['definition'],[issue()])


def test_scientific_signature_ignores_format_receipts_but_keeps_threshold():
    from edara.agent.store_v2 import ObjectRef,digest
    original={'formalism':'Mean difference','threshold':.01}
    ref=ObjectRef('fixture','research_artifact','fixture/v1',digest(original),1)
    view=SimpleNamespace(read_object=lambda _:original)
    definition={'allowed_claims':['finite'],'input_sha256':'a'*64,'model_receipt_sha256':'b'*64}
    same=dict(definition,input_sha256='c'*64,model_receipt_sha256='d'*64)
    assert d.science_signature(view,{'method':ref.as_dict()},definition)==d.science_signature(view,{'method':ref.as_dict()},same)
    changed=dict(definition,threshold=.02)
    assert d.science_signature(view,{'method':ref.as_dict()},definition)!=d.science_signature(view,{'method':ref.as_dict()},changed)


@pytest.mark.parametrize('delays,expected',[(None,12),([5,30],36)])
def test_discussion_budget_covers_format_compact_and_transfer_combinations(monkeypatch,delays,expected):
    from edara.agent import scientific_dialogue_admission as admission,model_recovery,model_budget_state,scientific_admission
    monkeypatch.setattr(model_recovery,'policy',lambda _:None if delays is None else {'retry_delays_seconds':delays})
    monkeypatch.setattr(model_budget_state,'read_model_authorization',lambda _:{'roles':{'proposer':{'request_output_token_bound':131072},'scientific_reviewer':{'request_output_token_bound':131072}}})
    seen=[]
    def unit(view,role,tokens):
        seen.append((role,tokens));return 100
    monkeypatch.setattr(scientific_admission,'unit_upper',unit)
    assert admission.delivery_upper(None,'proposer',32768)==expected*100
    assert seen==[('proposer',32768),('proposer',65536),('proposer',131072),('proposer',131072)]
    assert admission.delivery_upper(None,'scientific_reviewer',16384)==expected*100
    assert seen[-1]==('scientific_reviewer',16384)


def test_author_and_reviewer_share_the_same_scientific_round():
    assert d.round_index(state(0),'science.respond')==1
    assert d.round_index(state(1),'science.clarify')==1
    assert d.round_index(state(2),'science.respond')==3
    assert d.round_index(state(3),'science.adjudicate')==3


def test_scientific_signature_does_not_reopen_on_revision_wrappers():
    from edara.agent.store_v2 import ObjectRef,digest
    old={'hypothesis':'Finite fixed comparison','falsification_rule':'delta > 0',
         'revision':1,'parent_candidate_id':'old','trigger_reason':'review','status':'proposed','derivation':{'request':'old'}}
    new=dict(old,revision=2,parent_candidate_id='new',trigger_reason='format',status='selected',derivation={'request':'new'})
    objects={digest(v):v for v in (old,new)}
    view=SimpleNamespace(read_object=lambda r:objects[r.sha256])
    refs=[ObjectRef('fixture','research_artifact','fixture/v1',digest(v),1).as_dict() for v in (old,new)]
    definition={'allowed_claims':['Finite fixed comparison']}
    assert d.science_signature(view,{'hypothesis':refs[0]},definition)==d.science_signature(view,{'hypothesis':refs[1]},definition)
    assert old['revision']==1 and new['revision']==2


@pytest.mark.parametrize('initial_issues', ['empty', 'renamed'])
def test_terminal_rejection_survives_new_review_identity_and_blocks_preparation(monkeypatch, initial_issues):
    from edara.agent import scientific_feasibility as feasibility
    from edara.agent.store_v2 import ObjectRef, digest
    from edara.agent.preparation import artifact_sha256
    objects={}
    def save(value):
        ref=ObjectRef('fixture','research_artifact','fixture/v1',digest(value),1)
        objects[ref.sha256]=value
        return ref.as_dict()
    goal=save({'question':'Original research goal'})
    old_method={'formalism':'Same finite contrast','controls':'Same paired control','revision':1}
    new_method=dict(old_method,revision=2)
    old_sources=dict(goal=goal,method=save(old_method))
    new_sources=dict(goal=goal,method=save(new_method))
    old_basis=save({'sources':old_sources})
    new_basis=save({'sources':new_sources})
    old_definition=dict(allowed_claims=['finite comparison'],input_sha256=old_basis['sha256'],model_receipt_sha256='a'*64)
    new_definition=dict(old_definition,input_sha256=new_basis['sha256'],model_receipt_sha256='b'*64)
    old_review={'issues':[issue()]}
    old_data=dict(scientific_input_ref=old_basis,definition_ref=save(old_definition),review_ref=save(old_review))
    terminal=dict(capability='science.adjudicate',payload=dict(outcome='reject',issues=[issue()]))
    row=(ObjectRef.parse(save(terminal)),terminal,old_data,{})
    new_review=dict(input_sha256=new_definition['input_sha256'],definition_sha256=artifact_sha256(new_definition),
        issues=[] if initial_issues=='empty' else [dict(issue(),code='different_label',path='/controls')])
    view=SimpleNamespace(read_object=lambda ref:objects[ref.sha256])
    monkeypatch.setattr(d,'enabled',lambda _:True)
    monkeypatch.setattr(d,'history',lambda _:[row])
    monkeypatch.setattr(feasibility,'records',lambda *_:{'science.define':(new_definition,{},objects[new_basis['sha256']]),
        'science.review':(new_review,{},objects[new_basis['sha256']])})
    # This check isolates the terminal gate; the fixed inputs have no cheap diagnostics.
    monkeypatch.setattr(feasibility.contract,'diagnostics',lambda *_:[])
    assert d.science_signature(view,old_sources,old_definition)==d.science_signature(view,new_sources,new_definition)
    current=d.current(view,new_sources,new_definition,new_review)
    assert current['terminal']==row and current['reopens'] is None
    assert d.next_capability(current) is None and d.approval(view,new_sources) is None
    assert feasibility.issues_for(view,new_sources)==[issue()]
    assert new_review['issues']==([] if initial_issues=='empty' else [dict(issue(),code='different_label',path='/controls')])