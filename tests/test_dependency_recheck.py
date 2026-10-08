"""Partial repairs cannot be blocked by unchanged covered neighbors."""
from copy import deepcopy
import json
import pytest
from edara.agent.proposal_parts_v8 import OwnedRunner
from edara.agent.proposal_parts_v5 import decode_inputs
from edara.agent.proposal_composition import PartCapacityUnavailable, validate_composition
from edara.agent.research_work_policy import admit
from edara.agent.proposal_parts_v7 import authority_progress
from edara.agent.proposal_dependency_recheck import build
from edara.agent.store_v2 import digest
from test_research_work_policy import development_parts


def repaired_parts():
    experiment,model,port,args,calls=development_parts()
    port.parts_version='v8'
    generate=model.call_proposal_part
    review=port.dependency_reviewer.model.call_proposal_part
    def changed(**kwargs):
        result=generate(**kwargs)
        request=json.loads(kwargs['prompt']);logical=decode_inputs(request['inputs'])
        if request['operation'].endswith('dependency_declaration') and logical.get('coverage_feedback'):
            result[0]['bindings'][0]['requires']=[result[0]['bindings'][1]['source_id']]
            result[1]['response_sha256']=digest(result[0])
        return result
    def inspected(**kwargs):
        result=review(**kwargs)
        logical=decode_inputs(json.loads(kwargs['prompt'])['inputs'])
        if not logical['candidate_declaration']['bindings'][0]['requires']:
            result[0]['issues']=[dict(source_id=result[0]['checked_ids'][0],reason='Include the required source.')]
            result[1]['response_sha256']=digest(result[0])
        return result
    model.call_proposal_part=changed
    port.dependency_reviewer.model.call_proposal_part=inspected
    return experiment,model,port,args,calls


def recheck_authority():
    _,model,port,args,_=repaired_parts()
    result=port.design_experiment_parts(**args)
    records=[r for r,_ in model.drafts if r.get('purpose')=='dependency_coverage']
    return records[0],records[-1],result


def test_partial_dependency_correction_rechecks_complete_packet():
    previous,current,result=recheck_authority()
    assert previous['candidate']['issues'] and not current['candidate']['issues']
    assert current['candidate']['checked_ids']==previous['candidate']['checked_ids']
    assert len(current['attempt_row']['work_progress']['work_ids'])==1
    assert current['authority_inputs']['dependency_recheck']['source_call_id']==previous['call_id']
    validate_composition(result.composition)


def test_unchanged_rejected_duty_cannot_be_hidden_by_another_edit():
    previous,current,_=recheck_authority()
    authority=deepcopy(current['authority_inputs'])
    authority['candidate_declaration']=deepcopy(previous['authority_inputs']['candidate_declaration'])
    rows=authority['candidate_declaration']['bindings']
    rows[1]['requires']=[rows[2]['source_id']]
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(authority_progress(authority,'design_experiment'),[previous['attempt_row']])


def test_reordered_binding_is_not_new_material():
    previous,current,_=recheck_authority()
    authority=deepcopy(current['authority_inputs'])
    baseline=authority['dependency_recheck']['declaration']['bindings'][0]
    baseline['requires']=[r['source_id'] for r in authority['candidate_declaration']['bindings'][1:3]]
    authority['candidate_declaration']=deepcopy(authority['dependency_recheck']['declaration'])
    authority['candidate_declaration']['bindings'][0]['requires'].reverse()
    old=deepcopy(authority);old.pop('dependency_recheck')
    old['candidate_declaration']=deepcopy(authority['dependency_recheck']['declaration'])
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        admit(authority_progress(authority,'design_experiment'),[dict(work_progress=authority_progress(old,'design_experiment'))])


def test_stale_coverage_does_not_replace_new_declaration(monkeypatch):
    _,model,port,args,_=repaired_parts()
    runner=None
    original=OwnedRunner.prepare_procedures
    def capture(self,*args,**kwargs):
        nonlocal runner
        runner=self
        return original(self,*args,**kwargs)
    monkeypatch.setattr(OwnedRunner,'prepare_procedures',capture)
    port.design_experiment_parts(**args)
    reviews=[r for r,_ in model.drafts if r.get('purpose')=='dependency_coverage']
    prior=reviews[0]
    runner.auxiliary_cache[prior['node_id']]=dict(row=prior['attempt_row'],candidate=prior['candidate'],
        authority_inputs=prior['authority_inputs'],reusable=True,draft_ref={'sha256':digest(prior)})
    # Model the actual saved stop: corrected declaration exists, but its review has not run.
    runner.attempts=[row for row in runner.attempts if row['ordinal']<reviews[-1]['ordinal']]
    before=len(model.drafts)
    declaration=runner.auxiliary_cache['execution_dependencies/0']
    dependencies=declaration['authority_inputs']['dependencies']
    runner.prepare_procedures(dependencies['execution_manifest'],dependencies)
    added=[r for r,_ in model.drafts[before:]]
    assert len(added)==1 and added[0]['purpose']=='dependency_coverage'
    assert not added[0]['candidate']['issues']


def test_legacy_saved_request_does_not_gain_a_recheck_envelope(monkeypatch):
    _,model,port,args,_=repaired_parts()
    port.dependency_reviewer.model.dependency_recheck_enabled=lambda:False
    with pytest.raises(PartCapacityUnavailable,match='development_no_progress'):
        port.design_experiment_parts(**args)
    assert all('dependency_recheck' not in row['authority_inputs'] for row,_ in model.drafts
        if row.get('purpose')=='dependency_coverage')


def test_saved_replay_uses_actual_versioned_envelope(monkeypatch):
    from types import SimpleNamespace
    from edara.agent.proposal_composition_audit import SavedPartsModel
    import edara.agent.output_context as context
    model=SavedPartsModel.__new__(SavedPartsModel)
    model.index=0;model.rows={0:('call',{},'request')};model.view=None
    for value in ({},{'dependency_recheck':{'schema_version':'edara.proposal-dependency-recheck/v1'}}):
        monkeypatch.setattr(context,'scientific_prompt',lambda *args:json.dumps({'inputs':value}))
        assert model.dependency_recheck_enabled()==bool(value)
    model.index=1
    assert not model.dependency_recheck_enabled()


def test_truncated_recheck_repair_preserves_last_valid_independent_findings(monkeypatch):
    _,model,port,args,_=repaired_parts()
    captured=[]
    original=OwnedRunner.prepare_procedures
    def capture(self,*args,**kwargs):
        captured.append(self)
        return original(self,*args,**kwargs)
    monkeypatch.setattr(OwnedRunner,'prepare_procedures',capture)
    port.design_experiment_parts(**args)
    runner=captured[0]
    earlier=next(r for r,_ in model.drafts if r.get('purpose')=='dependency_coverage')
    entry=dict(row=earlier['attempt_row'],candidate=earlier['candidate'],reusable=True,
        authority_inputs=earlier['authority_inputs'],draft_ref={'sha256':digest(earlier)})
    runner.seed={'entries':[entry]}
    runner.auxiliary_cache[earlier['node_id']]=dict(entry,reusable=False,candidate=None)
    current=runner.auxiliary_cache['execution_dependencies/0']
    request=runner._aux_request(current['authority_inputs']['dependencies'],earlier['authority_inputs']['source_ids'],
        coverage=True,declaration=current['candidate'])
    assert request['authority']['dependency_recheck']==build(entry)
