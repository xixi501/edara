from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import decode_output
from edara.framework.execution.output_wire import wire_messages
from edara.framework.policy.author_contract import PLAN_AUTHOR_CONTRACT, plan_output_schema
from edara.framework.policy.authoring import validate_author_payload
from edara.framework.policy.plan_revision import configure_plan_packet, assemble_plan
from edara.framework.research.service import scientific_payload
from tests.framework.test_plan_design_binding import draft


def packet(*, revision=True, resources=None):
    target = scientific_payload('experiment_plan', draft())
    target['resource_requirements'] = resources if resources is not None else {}
    value = {'topic':{'scope_rq_ids':['rq-1']}, 'task':{}, 'target':target if revision else None,
             'upstream':[{'kind':'proposal','version_id':'proposal'}], 'mandate_version':'mandate',
             'evidence':[], 'materials':[], 'problems':[],
             'experimental_materials':{'target_rq_ids':['rq-1'], 'resources':[],
                                       'resource_inventory':{'entries':[]}}}
    return configure_plan_packet(value, base_version_id='plan-v1' if revision else None,version='experiment-plan-design/v3')


def edit(**replacements):
    return {'base_version_id':'plan-v1', 'replacements':replacements,
            'reason':'Address the supplied independent Review findings.'}


def test_top_level_replacement_preserves_every_unmodified_value_and_emits_full_plan():
    p = packet(); original = deepcopy(p)
    value = edit(objective='Measure the revised, explicitly scoped contrast.')
    result = validate_author_payload('experiment_plan', value, p)
    assert p == original and result['objective'] == value['replacements']['objective']
    assert result['design_contract'] == 'plan-design/v1'
    for key, item in p['target'].items():
        if key not in {'objective','design_contract'}:
            assert result[key] == item
    assert not any(k in result for k in ['base_version_id','replacements','reason'])


@pytest.mark.parametrize('field', ['proposal_version_id','mandate_version','rq_ids','exposed_result_ids',
                                  'result_informed','design_contract','unknown','analysis.metrics'])
def test_identity_unknown_and_nested_replacements_are_rejected(field):
    p = packet(); value = edit(**{field:'forbidden'})
    assert list(Draft202012Validator(p['output_schema']).iter_errors(value))
    with pytest.raises(FrameworkError, match='unknown or locked'):
        assemble_plan(value,p)


def test_stale_base_and_empty_edit_are_rejected():
    p = packet()
    for value in [dict(edit(objective='Changed objective'),base_version_id='other'), edit()]:
        with pytest.raises(FrameworkError, match='exact base'):
            assemble_plan(value,p)


def test_no_change_preserves_legacy_resource_dictionary_without_silent_upgrade():
    p = packet(resources={'legacy_scientific_parameter':'original immutable text'})
    result = validate_author_payload('experiment_plan',edit(objective=p['target']['objective']),p)
    assert result == p['target'] and 'design_contract' not in result
    with pytest.raises(ValidationError):
        assemble_plan(edit(objective='A real scientific modification'),p)
    explicit = assemble_plan(edit(objective='A real scientific modification',resource_requirements={}),p)
    assert explicit['resource_requirements']=={} and p['target']['resource_requirements']


def test_resource_requirements_are_closed_capabilities_and_actual_references():
    p = packet()
    p['experimental_materials']['resource_inventory']['entries']=[{'id':'model-1','kind':'model'}]
    needs={'model_api':[{'need_id':'api','kind':'model','reason':'Evaluate the declared subject role.',
                        'candidate_ids':['model-1'],'minimum':{'context_window':1000}}],
           'access':[{'resource_id':'model-1','purpose':'Access the registered endpoint.'}]}
    assert assemble_plan(edit(resource_requirements=needs),p)['resource_requirements']==needs
    for resources in [{'analysis':{'metric':'invented'}},{'seeds':[1]}, {'synthetic_results':{'passed':True}}]:
        with pytest.raises(ValidationError):assemble_plan(edit(resource_requirements=resources),p)
    bad=deepcopy(needs);bad['model_api'][0]['candidate_ids']=['missing']
    with pytest.raises(FrameworkError,match='actual supplied catalogue'):
        assemble_plan(edit(resource_requirements=bad),p)


def test_new_data_needs_exact_available_resource_and_visibility():
    p=packet(); sha='a'*64
    value={'resource_id':'resource-1','content_hash':sha,'consumer':'subject','purpose':'Prospective subject input.'}
    with pytest.raises(FrameworkError,match='supplied content'):
        assemble_plan(edit(data=[value]),p)
    p['experimental_materials']['resources']=[{'resource_id':'resource-1','sha256':sha,'status':'available','visibility':['executor']}]
    with pytest.raises(FrameworkError,match='declared visibility'):
        assemble_plan(edit(data=[value]),p)
    p['experimental_materials']['resources'][0]['visibility'].append('subject')
    assert assemble_plan(edit(data=[value]),p)['data']==[value]


def test_related_fields_must_be_explicitly_consistent():
    p=packet()
    with pytest.raises(FrameworkError):
        validate_author_payload('experiment_plan',edit(independent_unit='group'),p)
    analysis=deepcopy(p['target']['analysis']);analysis['independent_unit']='group'
    assert validate_author_payload('experiment_plan',edit(independent_unit='group',analysis=analysis),p)['independent_unit']=='group'


def test_creation_is_full_output_and_program_owns_design_marker():
    p=packet(revision=False);v=draft();v['resource_requirements']={}
    assert not list(Draft202012Validator(p['output_schema']).iter_errors(v))
    result=validate_author_payload('experiment_plan',v,p)
    assert result['design_contract']=='plan-design/v1' and 'design_contract' not in v
    assert 'design_contract' not in p['output_schema']['properties']
    with pytest.raises(FrameworkError):assemble_plan({**v,'design_contract':'plan-design/v1'},p)


def test_keep_plan_requires_qualified_exact_base_and_does_not_upgrade_it():
    p=packet();p['retain_plan_version']='plan-v1'
    value={'keep_plan':True,'plan_version_id':'plan-v1','reason':'Retain the independently qualified definition.'}
    with pytest.raises(FrameworkError,match='ineligible'):
        validate_author_payload('experiment_plan',value,p)
    p=configure_plan_packet(p,base_version_id='plan-v1',retain_plan_eligible=True,version='experiment-plan-design/v3')
    assert validate_author_payload('experiment_plan',value,p)==value


def test_new_wire_sends_schema_once_and_rejects_packet_contract_substitution():
    p=packet();user=json.dumps(p)
    contract=contract_for_call('policy_author_experiment_plan',user)
    assert contract.wire_version=='packet-schema/v1'
    request={'system':'Author the declared Plan.','user':user,'output_contract':contract.model_dump(mode='json',by_alias=True)}
    messages=wire_messages(request)
    assert '"properties"' not in messages[0].content
    assert json.loads(messages[1].content)['output_schema']==request['output_contract']['schema']
    changed=deepcopy(p);changed['output_schema']['properties']['reason']={'type':'number'}
    with pytest.raises(FrameworkError,match='differs'):
        wire_messages({**request,'user':json.dumps(changed)})


def test_legacy_v2_full_payload_and_wire_remain_unchanged():
    p=packet();p['author_contract_version']=PLAN_AUTHOR_CONTRACT
    for key in ['base_version_id','field_ownership']:p.pop(key,None)
    p['output_schema']=plan_output_schema(p)
    v=draft()
    contract=contract_for_call('policy_author_experiment_plan',json.dumps(p))
    assert contract.wire_version=='schema-only/v1'
    assert 'design_contract' not in contract.output_schema['properties']
    decoded=decode_output(v,contract)['payload']
    result=validate_author_payload('experiment_plan',decoded,p)
    assert 'design_contract' not in result and result['resource_requirements']==v['resource_requirements']
    messages=wire_messages({'system':'Original system','user':json.dumps(p),'output_contract':contract.model_dump(mode='json',by_alias=True)})
    assert '"properties"' in messages[0].content


def test_incomplete_closure_is_rejected_by_streamlined_parser():
    from edara.framework.execution.correction import parse_and_validate
    text = '{"resource_requirements":{"model":"retained","seeds":[1],"limitations":["retain"]}'
    with pytest.raises(FrameworkError) as error:
        parse_and_validate(text, lambda payload: payload)
    assert error.value.code == 'output_contract_blocked'
    assert error.value.diagnostics['classification'] == 'schema'


@pytest.mark.parametrize('reason', ['scope_change','evidence_needed','scientific_choice','declined'])
def test_policy_handoff_is_a_valid_non_artifact_result(reason):
    p=packet();value={'base_version_id':'plan-v1','needs_policy':reason,'reason':'The scientific branch needs an explicit decision.'}
    assert not list(Draft202012Validator(p['output_schema']).iter_errors(value))
    assert validate_author_payload('experiment_plan',value,p)==value
    with pytest.raises(FrameworkError):
        validate_author_payload('experiment_plan',{**value,'base_version_id':'foreign'},p)
    with pytest.raises(FrameworkError):
        validate_author_payload('experiment_plan',value,packet(revision=False))


def test_changed_plan_uses_frozen_new_authorization_without_rebinding_original():
    p=packet();old=deepcopy(p['target']);p['mandate_version']='preparation-mandate'
    result=validate_author_payload('experiment_plan',edit(objective='Clarify the actual paired comparison.'),p)
    assert result['mandate_version']=='preparation-mandate' and p['target']==old
    assert result['proposal_version_id']=='proposal' and result['rq_ids']==['rq-1']
    unchanged=validate_author_payload('experiment_plan',edit(objective=old['objective']),p)
    assert unchanged==old and unchanged['mandate_version']=='mandate'


def test_requirement_interpretation_is_explicit_scoped_and_keeps_original_text():
    p=packet();source={'requirement_id':'requirement-1','text':'Define the measure, then validate the implementation.'}
    p['plan_requirements']=[source];p=configure_plan_packet(p,base_version_id='plan-v1',version='experiment-plan-design/v3')
    interpretation={'requirement_id':'requirement-1','reason':'Separate design definition from actual verification.',
                    'parts':[{'verification_stage':'design','text':'Define the measure.'},
                             {'verification_stage':'preparation','text':'Validate the implementation.'}]}
    value=edit(requirement_interpretations=[interpretation])
    assert not list(Draft202012Validator(p['output_schema']).iter_errors(value))
    result=validate_author_payload('experiment_plan',value,p)
    assert result['requirement_interpretations']==[interpretation]
    assert p['plan_requirements']==[source]
    for values in [[interpretation,interpretation],[dict(interpretation,requirement_id='foreign')]]:
        with pytest.raises(FrameworkError,match='at most once'):
            validate_author_payload('experiment_plan',edit(requirement_interpretations=values),p)
    legacy=deepcopy(p);legacy['author_contract_version']=PLAN_AUTHOR_CONTRACT
    schema=plan_output_schema(legacy)
    assert 'requirement_interpretations' not in schema['properties']
    assert 'RequirementInterpretation' not in schema.get('$defs',{})
