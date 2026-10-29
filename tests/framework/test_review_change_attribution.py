from copy import deepcopy
import json
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.research.review_changes import changed_paths, review_context, classify_finding
from edara.framework.research.reviews import _validate_output
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.execution.output_contract import decode_output
from edara.framework.experiments.definition_refs import apply_definition_moves
from tests.framework.test_research_versions import research
from tests.framework.test_preparation_loop import prepare_authority


def test_unchanged_comparison_is_not_reported_as_revision_regression():
    before={'hypothesis':'Compare with the matched reference','conditions':['peer versus neutral'],
            'analysis':{'estimand':'A prospective contrast','interpretation_rules':['Use the interval']}}
    after=deepcopy(before);after['analysis']['interpretation_rules']=['Use a fixed numerical equivalence margin']
    previous={'version_id':'old','payload':before};version={'version_id':'new','payload':after}
    ctx=review_context(version,previous,set())
    assert set(ctx)=={'protocol','base_version_id','target_version_id','source_changed_paths','resolved_changed_paths','interpretation'}
    assert classify_finding({'artifact_refs':['packet:/target/payload/hypothesis','packet:/target/payload/conditions']},ctx)=='new_finding_on_unchanged_content'
    assert classify_finding({'artifact_refs':['packet:/target/payload/analysis/interpretation_rules/0']},ctx)=='change_related'
    assert classify_finding({},ctx)=='unclassified'
    assert 'verdict' not in json.dumps(ctx) and 'prior_review' not in ctx


def test_new_review_requires_real_field_refs_but_old_frozen_output_stays_valid():
    packet={'target':{'kind':'experiment_plan','payload':{'objective':'A prospective design'}},'required_criteria':['experimental_design'],
            'topic':{},'evidence':[]}
    raw={'items':{'experimental_design':{'verdict':'partial','reason':'Definition is missing','required_changes':['Define the target'], 'evidence_ids':[]}}}
    assert _validate_output(raw,['experimental_design'],packet,arbiter=False)==raw
    packet['change_context']=review_context({'version_id':'new','payload':packet['target']['payload']},
                                         {'version_id':'old','payload':packet['target']['payload']},set())
    with pytest.raises(FrameworkError):_validate_output(raw,['experimental_design'],packet,arbiter=False)
    value=deepcopy(raw);value['items']['experimental_design']['artifact_refs']=['packet:/target/payload/objective']
    assert _validate_output(value,['experimental_design'],packet,arbiter=False)==value
    contract=contract_for_call('research_reviewer',json.dumps({'role':'reviewer','stage':'experiment_plan','packet':packet}))
    assert decode_output(value,contract)['payload']==value
    value['items']['experimental_design']['artifact_refs']=['packet:/target/payload/private-answer']
    with pytest.raises(FrameworkError):_validate_output(value,['experimental_design'],packet,arbiter=False)


def test_reference_source_is_stored_once_and_all_readers_get_one_expanded_value(research):
    db,svc,contract=research
    _,base,mandate=prepare_authority(research,models=True)
    payload=deepcopy(base['payload']);payload.update(design_contract='plan-design/v2',mandate_version=mandate['mandate_version'])
    literal='Preserve this single prospective scientific rule.'
    payload['decision_rules']=[literal];payload['limitations']=[literal]
    source=apply_definition_moves(payload,[{'source':'/decision_rules/0','target':'/analysis/interpretation_rules/-','uses':['/limitations/0']}])
    result=svc.create_version({'artifact_id':base['artifact_id'],'kind':'experiment_plan','payload':source,
        'expected_head':base['version_id'],'topic_contract_version':contract['version_id'],
        'dependency_version_ids':[base['payload']['proposal_version_id']],'idempotency_key':'source-definition-version',
        'reason':'Explicitly relocate an exact definition during a necessary revision','execution_context':{'source':'test','actor':'designer'}})
    stored=db.fetchone('SELECT payload_json FROM research_versions WHERE version_id=?',(result['version_id'],))['payload_json']
    assert stored.count(literal)==1 and '$plan_ref' in stored
    assert result['source_payload']==json.loads(stored)
    assert result['payload']['decision_rules'][0]==result['payload']['limitations'][0]==literal
    assert svc.get_version(base['version_id'])['payload']==base['payload']
    packet=svc.review_packet(result['version_id'])
    assert packet['target']['payload']['decision_rules'][0]==literal
    assert packet['change_context']['base_version_id']==base['version_id']
    assert not any('verdict' in key for key in packet['change_context'])
