"""Explicit pointer-root delivery preserves old prompts and scientific validators."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.agent import proposal_rubrics as rubrics
from edara.agent.output_correction_context import RUBRIC_PATH_ROOT,replay_version
from edara.agent.store_v2 import ObjectRef,StateStoreError


def test_metadata_preview_uses_the_same_opt_in_versions_as_live():
    from edara.agent.runtime_config import template
    from edara.agent.runtime import skill_specs
    config=template('exploratory-experiment',proposal_rubrics=True,preparation_workspace=True,resource_discovery=True,prepared_subject_data=True)
    from resource_discovery_fixture import configuration
    offline=configuration()
    for key in ('roles','network','memory','analysis'):config[key]=offline[key]
    current={s['capability_id']:s['skill_version'] for s in skill_specs(config)}
    assert current['proposal.hypothesis.compose']==current['proposal.hypothesis.rival.expand']=='v3'
    assert current['preparation.environment']=='v3'
    assert current['proposal.method.design']=='v5'
    del config['prepared_subject_data']
    legacy={s['capability_id']:s['skill_version'] for s in skill_specs(config)}
    assert legacy['proposal.hypothesis.compose']==legacy['preparation.environment']=='v2'
    assert legacy['proposal.method.design']=='v3'


def test_explicit_hypothesis_contract_rebuilds_both_saved_prompt_versions():
    from test_proposal_rubrics import conditional_sources,rows
    from edara.agent.proposal_evidence_v5 import build
    from edara.agent.proposal_model_ports import ProposalModelProposer
    from edara.agent.proposal_skills import HypothesisComposeSkill
    from proposal_fixture import PROPOSER_IDENTITY
    old=ProposalModelProposer(SimpleNamespace(),PROPOSER_IDENTITY,rubrics=rubrics.configuration())
    new=ProposalModelProposer(SimpleNamespace(),PROPOSER_IDENTITY,rubrics=rubrics.configuration(),explicit_rubric_paths=True)
    args=dict(system='fixture',operation='compose_hypothesis',contract={'scope':'Scientific scope'},
        inputs=dict(evidence_view=build(*conditional_sources()),anchor={},parent=None),instruction='Author the hypothesis.',include_context=False)
    original=old.prepare_call(**args);modern=new.prepare_call(**args)
    assert HypothesisComposeSkill(None,old).skill_spec['skill_version']=='v2'
    assert HypothesisComposeSkill(None,new).skill_spec['skill_version']=='v3'
    assert original!=modern and RUBRIC_PATH_ROOT in json.loads(modern['prompt'])['instruction']
    for saved,other in ((original,new),(modern,old)):
        with replay_version(saved['prompt']):assert other.prepare_call(**args)==saved
    assert json.loads(original['prompt'])['inputs']==json.loads(modern['prompt'])['inputs']
    value=dict(payload={'question':'Same scientific content.'},alignment=rows())
    value['alignment'][0]['paths']=['/payload/question']
    before=deepcopy(value)
    with pytest.raises(StateStoreError):rubrics.unpack_author(value,evidence_ids=[])
    assert value==before
    value['alignment'][0]['paths']=['/question']
    assert rubrics.unpack_author(value,evidence_ids=[])[0]==before['payload']


@pytest.mark.parametrize('defect',[None,'old_installed','already_attempted','not_envelope','unresolved','wrong_old_version'])
def test_new_pointer_contract_recovery_requires_exact_old_error_and_unused_version(monkeypatch,defect):
    from edara.agent.proposal_rubrics_native import explicit_path_recovery
    ref=ObjectRef('run-test','prepared_skill','edara.agent-prepared-skill/v2','a'*64,1)
    cap='proposal.hypothesis.compose'
    prepared=dict(skill_spec=dict(skill_version='v2'),invocation=dict(inputs={'anchor_sha256':'b'*64}))
    value=dict(payload={'scope':'Retain source truth.'},alignment=[])
    feedback=dict(capability_id=cap,prepared_ref=ref.as_dict(),errors={'response':'Source binding does not resolve: /payload/scope'})
    versions=[dict(capability_id=cap,skill_version='v3')];executions=[]
    if defect=='old_installed':versions[0]['skill_version']='v2'
    if defect=='already_attempted':executions.append(dict(skill_spec={'skill_version':'v3'},skill_invocation=dict(capability_id=cap,inputs=prepared['invocation']['inputs'])))
    if defect=='not_envelope':feedback['errors']['response']='Scientific claim rejected.'
    if defect=='unresolved':value['payload']={}
    if defect=='wrong_old_version':prepared['skill_spec']['skill_version']='v3'
    view=SimpleNamespace(read_object=lambda r:prepared)
    monkeypatch.setattr('edara.agent.stage_checkpoints.effective_skill_specs',lambda _:versions)
    monkeypatch.setattr('edara.agent.execution_state.read_skill_executions',lambda _:executions)
    monkeypatch.setattr('edara.agent.output_feedback.previous_output',lambda *_:value)
    before=deepcopy((prepared,feedback,value,executions))
    assert explicit_path_recovery(view,feedback) is (defect is None)
    assert before==(prepared,feedback,value,executions)


def test_method_limits_contract_replays_prior_requests_without_changing_validation():
    from edara.agent import prepared_subject_data as data
    from edara.agent.proposal_model_ports import ProposalModelProposer
    from edara.agent.proposal_skills import MethodDesignSkill
    from edara.agent.contracts import canonical_json_bytes
    from edara.errors import ArtifactValidationError
    from test_proposal_rubrics import conditional_sources
    from edara.agent.proposal_evidence_v5 import build
    from proposal_fixture import PROPOSER_IDENTITY
    model=SimpleNamespace(prepared_subject_config=data.configuration)
    port=ProposalModelProposer(model,PROPOSER_IDENTITY,rubrics=rubrics.configuration(),explicit_rubric_paths=True)
    assert MethodDesignSkill(None,port).skill_spec['skill_version']=='v5'
    args=dict(system='fixture',operation='design_method',contract={},inputs={'candidate':{'mechanism':'Frozen science'},'evidence_view':build(*conditional_sources())},instruction='Author.',include_context=False)
    modern=port.prepare_call(**args)
    body=json.loads(modern['prompt'])
    assert body['prepared_subject_data_contract']['limits']==dict(max_bytes=1048576,max_items=256)
    v4=deepcopy(modern);old=deepcopy(body);del old['method_parameter_binding_contract']
    v4['prompt']=canonical_json_bytes(old).decode('utf8').rstrip('\n')
    legacy=deepcopy(v4);del old['prepared_subject_data_contract']['limits']
    legacy['prompt']=canonical_json_bytes(old).decode('utf8').rstrip('\n')
    for saved in (legacy,v4,modern):
        with replay_version(saved['prompt']):assert port.prepare_call(**args)==saved
    assert data.contract()==old['prepared_subject_data_contract']
    method=dict(preparation_requirements=[dict(required_before='experiment_design',visibility='authors_only',
        outputs=[dict(path='data.json',format='json',max_bytes=4194304)],
        acceptance=[dict(path='data.json',kind='json_equals',pointer=['schema_version'],expected=data.SCHEMA)])])
    before=deepcopy(method)
    with pytest.raises(ArtifactValidationError):data.validate_method(method)
    assert method==before
    method['preparation_requirements'][0]['outputs'][0]['max_bytes']=1048576
    assert data.validate_method(method)==method


@pytest.mark.parametrize('defect',[None,'old_installed','already_attempted','wrong_error','visibility','stage','format','bounded','wrong_old_version'])
def test_method_limit_recovery_requires_only_the_demonstrated_old_byte_error(monkeypatch,defect):
    from edara.agent import prepared_subject_data as data
    ref=ObjectRef('run-test','prepared_skill','edara.agent-prepared-skill/v2','a'*64,1)
    cap='proposal.method.design'
    prepared=dict(skill_spec={'skill_version':'v3'},invocation={'inputs':{'candidate_sha256':'b'*64}})
    requirement=dict(required_before='experiment_design',visibility='authors_only',outputs=[dict(path='data.json',format='json',max_bytes=4194304)],
        acceptance=[dict(path='data.json',kind='json_equals',pointer=['schema_version'],expected=data.SCHEMA)])
    value=dict(payload={'preparation_requirements':[requirement]},alignment=[])
    feedback=dict(capability_id=cap,prepared_ref=ref.as_dict(),errors={'response':'Prepared Subject data must be bounded JSON, authors_only, required before experiment_design.'})
    versions=[dict(capability_id=cap,skill_version='v4')];executions=[]
    if defect=='old_installed':versions[0]['skill_version']='v3'
    if defect=='already_attempted':executions.append(dict(skill_spec={'skill_version':'v4'},skill_invocation=dict(capability_id=cap,inputs=prepared['invocation']['inputs'])))
    if defect=='wrong_error':feedback['errors']['response']='Scientific claim rejected.'
    if defect=='visibility':requirement['visibility']='subjects'
    if defect=='stage':requirement['required_before']='execution'
    if defect=='format':requirement['outputs'][0]['format']='csv'
    if defect=='bounded':requirement['outputs'][0]['max_bytes']=1048576
    if defect=='wrong_old_version':prepared['skill_spec']['skill_version']='v4'
    monkeypatch.setattr('edara.agent.stage_checkpoints.effective_skill_specs',lambda _:versions)
    monkeypatch.setattr('edara.agent.execution_state.read_skill_executions',lambda _:executions)
    monkeypatch.setattr('edara.agent.output_feedback.previous_output',lambda *_:value)
    before=deepcopy((prepared,feedback,value,executions))
    assert data.explicit_limits_recovery(SimpleNamespace(read_object=lambda _:prepared),feedback) is (defect is None)
    assert before==(prepared,feedback,value,executions)
