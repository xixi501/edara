"""Source-only obligations and exact local moves; fixtures establish no science."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.experiments.definition_refs import (
    REF, apply_definition_moves, definition_sources, has_definition_refs, resolve_plan_definitions,
    retain_plan_definition_sources,
)
from edara.framework.policy.author_contract import plan_output_schema
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import decode_output
from edara.framework.policy.authoring import validate_author_payload
from edara.framework.policy.plan_revision import configure_plan_packet, assemble_plan
from edara.framework.research.obligations import classify_source_requirement, plan_requirements
from edara.framework.research.service import scientific_payload
from tests.framework.test_plan_design_binding import draft
from tests.framework.test_research_versions import research


def source():
    return {'requirement_id':'req-source','text':'Define distinct measures. Verify their computation.',
            'source_ref':'human:original','required_by':'plan_to_execution'}


def packet():
    target=scientific_payload('experiment_plan',draft())
    target['resource_requirements']={'legacy_science':'Do not migrate this untouched definition.'}
    return configure_plan_packet({'topic':{'scope_rq_ids':['rq-1']},'task':{},'target':target,
        'upstream':[{'kind':'proposal','version_id':'proposal'}],'mandate_version':'mandate',
        'evidence':[],'materials':[],'problems':[],'plan_requirements':[source()],
        'experimental_materials':{'target_rq_ids':['rq-1'],'resources':[],'resource_inventory':{'entries':[]}}},base_version_id='base')


def edit(**replacements):
    return {'base_version_id':'base','replacements':replacements,'reason':'Resolve only the explicitly delegated scientific defect.'}


def test_complete_source_classification_cannot_rewrite_original_words():
    original=source();before=deepcopy(original)
    declared={'requirement_id':'req-source','verification_stage':'design','reason':'The complete clause specifies design content.'}
    result=classify_source_requirement(original,declared)
    assert result['parts'][0]['text']==original['text'] and original==before
    assert result['parts'][0]['classification_kind']=='verbatim_source/v1'
    with pytest.raises(ValueError):
        classify_source_requirement(original,{**declared,'text':'Require distinct prompts and metrics.'})


def test_exact_parts_cover_the_complete_source_without_new_authority():
    result=classify_source_requirement(source(),{'requirement_id':'req-source','reason':'Classify both original clauses.',
        'parts':[{'verification_stage':'design','quote':'Define distinct measures.'},
                 {'verification_stage':'preparation','quote':'Verify their computation.'}]})
    assert [p['text'] for p in result['parts']]==['Define distinct measures.','Verify their computation.']
    assert all(p['original_requirement_id']=='req-source' and p['source_ref']=='human:original' for p in result['parts'])
    assert result['original_requirement']==source()


@pytest.mark.parametrize('parts',[
    [{'verification_stage':'design','quote':'Define distinct prompts.'}],
    [{'verification_stage':'design','quote':'Define distinct measures.'}],
    [{'verification_stage':'design','quote':'Define distinct measures.'},{'verification_stage':'preparation','quote':source()['text']}],
])
def test_paraphrase_missing_words_and_overlap_are_rejected(parts):
    with pytest.raises(FrameworkError):
        classify_source_requirement(source(),{'requirement_id':'req-source','reason':'Classify the retained source.', 'parts':parts})


def test_legacy_paraphrases_stay_historical_in_new_contract():
    original=source();old={'requirement_id':original['requirement_id'],'reason':'Historical author interpretation.',
        'parts':[{'verification_stage':'design','text':'Use distinct prompts.'}]}
    version={'payload':{'design_contract':'plan-design/v1','requirement_interpretations':[old]},'requirements':[original]}
    assert plan_requirements(version)['design_requirements'][0]['text']=='Use distinct prompts.'
    new=deepcopy(version);new['payload']['design_contract']='plan-design/v2'
    projected=plan_requirements(new)
    assert projected['design_requirements']==[original] and projected['unclassified_requirements']==[original]
    assert projected['historical_interpretations'][0]['authority']=='historical_author_paraphrase'
    assert new['payload']['requirement_interpretations']==[old]


def test_v4_changes_do_not_force_legacy_resource_migration_or_paraphrase_requirement():
    p=packet();v=edit(objective='Specify a revised prospective comparison.')
    result=validate_author_payload('experiment_plan',v,p)
    assert result['design_contract']=='plan-design/v2'
    assert result['resource_requirements']==p['target']['resource_requirements']
    assert not list(Draft202012Validator(plan_output_schema(p)).iter_errors(v))
    with pytest.raises(FrameworkError):
        assemble_plan(edit(requirement_interpretations=[]),p)


def test_v4_classification_uses_only_supplied_source_ids_and_quotes():
    p=packet();value=edit(requirement_classifications=[{'requirement_id':'req-source','verification_stage':'design',
                                                     'reason':'Preserve the complete original requirement.'}])
    result=validate_author_payload('experiment_plan',value,p)
    assert result['requirement_classifications'][0]['requirement_id']=='req-source'
    for bad in [dict(value['replacements']['requirement_classifications'][0],requirement_id='foreign'),
                {'requirement_id':'req-source','reason':'Add an extra gate.','parts':[{'verification_stage':'design','quote':'Use distinct prompts.'}]}]:
        with pytest.raises((FrameworkError,ValueError)):
            validate_author_payload('experiment_plan',edit(requirement_classifications=[bad]),p)


@pytest.mark.parametrize('split',[False,True])
def test_source_classification_passes_actual_frozen_output_contract(split):
    p=packet()
    classification={'requirement_id':'req-source','reason':'Retain every original word and classify its verification stage.'}
    if split:
        classification['parts']=[{'verification_stage':'design','quote':'Define distinct measures.'},
                                 {'verification_stage':'preparation','quote':'Verify their computation.'}]
    else:classification['verification_stage']='design'
    value=edit(requirement_classifications=[classification])
    contract=contract_for_call('policy_author_experiment_plan',json.dumps(p))
    assert decode_output(value,contract)['payload']==value
    assembled=validate_author_payload('experiment_plan',decode_output(value,contract)['payload'],p)
    assert assembled['requirement_classifications'][0]['requirement_id']=='req-source'
    bad=deepcopy(value);bad['replacements']['requirement_classifications'][0]['extra']='new obligation'
    with pytest.raises(FrameworkError):decode_output(bad,contract)


def test_exact_move_stores_one_literal_and_resolves_without_changing_it():
    payload={'analysis':{'metrics':['existing metric']},'decision_rules':['Exact prospective scoring definition.'],
             'limitations':['Exact prospective scoring definition.']}
    before=deepcopy(payload)
    moved=apply_definition_moves(payload,[{'source':'/decision_rules/0','target':'/analysis/metrics/-','uses':['/limitations/0']}])
    assert payload==before and json.dumps(moved).count('Exact prospective scoring definition.')==1
    assert moved['decision_rules'][0]=={REF:'/analysis/metrics/1'}
    expanded=resolve_plan_definitions(moved)
    assert expanded['decision_rules']==before['decision_rules'] and expanded['limitations']==before['limitations']
    assert len(definition_sources(moved))==2
    assert retain_plan_definition_sources(expanded,moved)==moved


def test_v4_move_only_response_uses_program_references_and_original_schema_types():
    p=packet();original=deepcopy(p['target'])
    value={**edit(),'definition_moves':[{'source':'/decision_rules/0','target':'/analysis/interpretation_rules/-','uses':[]}]}
    assert not list(Draft202012Validator(plan_output_schema(p)).iter_errors(value))
    result=validate_author_payload('experiment_plan',value,p)
    assert has_definition_refs(result) and result['design_contract']=='plan-design/v2'
    assert resolve_plan_definitions(result)['decision_rules']==original['decision_rules']
    assert p['target']==original
    invalid=edit()
    assert list(Draft202012Validator(plan_output_schema(p)).iter_errors({**invalid,'definition_moves':[]}))
    with pytest.raises(FrameworkError):assemble_plan(invalid,p)


@pytest.mark.parametrize('move',[
    {'source':'/decision_rules/0','target':'/analysis/metrics/0','uses':[]},
    {'source':'/decision_rules/0','target':'/analysis/metrics/-','uses':['/limitations/0']},
    {'source':'/mandate_version','target':'/analysis/metrics/-','uses':[]},
    {'source':'/decision_rules/0','target':'/data/-','uses':[]},
    {'source':'/analysis/metrics/0','target':'/decision_rules/-','uses':[]},
])
def test_move_rejects_overwrite_nonidentical_use_and_authority_paths(move):
    payload={'analysis':{'metrics':['occupied']},'decision_rules':['original'],'limitations':['different'],
             'mandate_version':'identity','data':[]}
    with pytest.raises(FrameworkError):apply_definition_moves(payload,[move])


@pytest.mark.parametrize('payload',[
    {'analysis':{'metrics':[{REF:'/analysis/missing'}]}},
    {'analysis':{'aggregation':{REF:'/analysis/estimand'},'estimand':{REF:'/analysis/aggregation'}}},
    {'analysis':{'aggregation':{REF:'/analysis/estimand','literal':'bad'},'estimand':'actual'}},
    {'mandate_version':{REF:'/analysis/estimand'},'analysis':{'estimand':'secret'}},
])
def test_invalid_stale_cycles_or_locked_references_fail_closed(payload):
    with pytest.raises(FrameworkError):resolve_plan_definitions(payload)


def test_subject_projection_cannot_read_scoring_answers_or_another_node():
    base={'analysis':{'estimand':'Score after outputs.'},'protocol':[{'node_id':'subject','kind':'model','system':'Task rules','user':'Give a record'}],
          'data':[{'resource_id':'subject-material','consumer':'subject'},{'resource_id':'answer','consumer':'evaluator'}]}
    view=resolve_plan_definitions(base,consumer='subject',subject_node_id='subject')
    assert set(view)=={'node_id','system','user','data'} and [x['resource_id'] for x in view['data']]==['subject-material']
    bad=deepcopy(base);bad['protocol'][0]['user']={REF:'/analysis/estimand'}
    with pytest.raises(FrameworkError):resolve_plan_definitions(bad)
    bad=deepcopy(base);bad['protocol'].append({'node_id':'other','kind':'model','user':'Another subject context'})
    bad['protocol'][0]['user']={REF:'/protocol/1/user'}
    with pytest.raises(FrameworkError):resolve_plan_definitions(bad)
    with pytest.raises(FrameworkError):resolve_plan_definitions(base,consumer='subject')


def test_move_cannot_hide_a_scientific_edit_or_inject_a_reference():
    p=packet();p['target']['decision_rules']=['Original definition.'];p['target']['analysis']['metrics']=[]
    move={'source':'/decision_rules/0','target':'/analysis/metrics/-','uses':[]}
    value={**edit(decision_rules=['Changed definition.']),'definition_moves':[move]}
    with pytest.raises(FrameworkError):assemble_plan(value,p)
    with pytest.raises(FrameworkError):assemble_plan(edit(decision_rules=[{REF:'/analysis/estimand'}]),p)


def test_v2_v3_schema_do_not_acquire_source_only_fields():
    p=packet()
    for version in ['experiment-plan-design/v2','experiment-plan-design/v3']:
        old=deepcopy(p);old['author_contract_version']=version
        schema=plan_output_schema(old);text=json.dumps(schema)
        assert 'requirement_classifications' not in text and 'definition_moves' not in text
        assert ('requirement_interpretations' in text)==version.endswith('/v3')


def test_stored_version_keeps_reference_source_and_consumer_view(research):
    from tests.framework.test_preparation_loop import prepare_authority
    db,svc,contract=research
    _,base,mandate=prepare_authority(research)
    payload=deepcopy(base['payload']);payload['design_contract']='plan-design/v2'
    payload['mandate_version']=mandate['mandate_version']
    literal=payload['decision_rules'][0]
    payload=apply_definition_moves(payload,[{'source':'/decision_rules/0','target':'/analysis/metrics/-','uses':[]}])
    version=svc.create_version({'artifact_id':base['artifact_id'],'kind':'experiment_plan','payload':payload,
        'expected_head':base['version_id'],'topic_contract_version':contract['version_id'],
        'dependency_version_ids':[d['version_id'] for d in base['dependencies']], 'idempotency_key':'source-definition-version',
        'reason':'Preserve the definition through an explicit move.','execution_context':{'source':'test','actor':'fixture'}})
    raw=json.loads(db.fetchone('SELECT payload_json FROM research_versions WHERE version_id=?',(version['version_id'],))['payload_json'])
    assert has_definition_refs(raw)
    loaded=svc.get_version(version['version_id'])
    assert loaded['source_payload']==raw and loaded['payload']['decision_rules'][0]==literal
    assert loaded['content_hash']==version['content_hash']
    assert svc.get_version(base['version_id'])['payload']==base['payload']
