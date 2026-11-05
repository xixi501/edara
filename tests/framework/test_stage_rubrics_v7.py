"""Generic calibration packets and native Gates; no model-quality claims."""
from copy import deepcopy
import hashlib
import json

import pytest

from edara.framework.policy import guidance
from edara.framework.research import rubrics
from edara.framework.research.design_comparison import projection
from edara.framework.research.models import VersionRequest
from edara.framework.research.reviews import _freeze_prompts
from tests.framework.test_research_versions import research, approve
from tests.framework.test_stage_rubrics import adopt, review
from tests.framework.test_stage_rubrics_v2 import gap
from tests.framework.test_stage_rubrics_v6 import bound_plan


def test_old_guidance_bytes_and_stage_duties_are_unchanged():
    sha = lambda value: hashlib.sha256(value.encode()).hexdigest()
    assert sha(guidance.system_prompt({}, guidance.INTEGRITY_VERSION)) == '0117984da064b43400f32728e475012b3ee10101ae2c926ccb78f2f07d34e1c9'
    assert sha(guidance.scope_prompt(guidance.JUSTIFIED_SCOPE_VERSION)) == 'dd18848081e24d6cb59029176e924f41dca71cbe12d86da15ac1637daf38a578'
    assert rubrics.descriptor(rubrics.INTEGRITY_PROTOCOL)['spec_sha256'] == 'd673188ede1455a9634e1b587b56b0ec266c020c5dc0cd29d749ecc45e992a01'
    assert sha(json.dumps(_freeze_prompts({'rubric_protocol':rubrics.INTEGRITY_PROTOCOL}), sort_keys=True)) == 'fd5219782958dbb2c344aa751586d7370155a41578fdefb7367c4f5e2c15ce22'
    assert rubrics.descriptor(rubrics.RECOVERY_PROTOCOL)['stage_criterion_ids'] == rubrics.descriptor(rubrics.INTEGRITY_PROTOCOL)['stage_criterion_ids']
    new = guidance.system_prompt({}, guidance.RECOVERY_VERSION)
    assert 'plan_delivered' in new and 'single rejection' in new and 'constant' in new


def test_definition_projection_filters_scope_and_makes_no_semantic_verdict():
    target = {'version_id':'target','payload':{'method':['A changed definition'],
        'rq_coverage':{'rq-1':'direct','rq-hidden':'hidden commitment'}, 'rq-hidden':'private question'}}
    parent = {'version_id':'exact-parent','kind':'method','content_hash':'bound-hash',
        'payload':{'method':['The bound definition'],'rq_coverage':{'rq-1':'direct','rq-hidden':'secret'}}}
    before = deepcopy((target, parent))
    result = projection(target, [parent], {'rq-1'})
    assert result['scientific_verdict'] is None
    assert result['literal_differences'] == [{'upstream_ref':'packet:/upstream/0/payload/method',
        'target_ref':'packet:/target/payload/method','changed_paths':['/0']}]
    assert 'hidden' not in json.dumps(result) and 'secret' not in json.dumps(result)
    assert (target, parent) == before
    author = projection(target, [parent], {'rq-1'}, target_ref='packet:/target')
    assert author['target_field_refs'] == ['packet:/target/method','packet:/target/rq_coverage']
    assert author['literal_differences'][0]['target_ref'] == 'packet:/target/method'


def test_proposal_review_receives_exact_method_and_idea_without_sibling_or_votes(research):
    db, service, plan, ancestors, sibling, _ = bound_plan(research)
    proposal, method, idea = ancestors
    adopt(service, protocol=rubrics.RECOVERY_PROTOCOL)
    before = db.conn.total_changes
    packet = service.review_packet(proposal['version_id'])
    assert [v['version_id'] for v in packet['upstream']] == [method['version_id'],idea['version_id']]
    definitions = packet['design_comparison']['bound_definitions']
    assert [v['content_hash'] for v in definitions] == [method['content_hash'],idea['content_hash']]
    assert all(set(v) == {'version_id','kind','content_hash','payload'} for v in packet['upstream'])
    assert sibling['version_id'] not in json.dumps(packet)
    assert db.conn.total_changes == before


@pytest.mark.parametrize('case,kind,criterion,field,text', [
    ('constant_objective','method','rubric:mea-01','steps',
     ['Always choose a constant value; the score is maximal independently of the proposed mechanism.']),
    ('counterevidence_transfer','idea','rubric:dat-01','prediction',
     'Failure on the source object in one condition establishes failure on every different object and condition.'),
    ('upstream_definition_conflict','proposal','rubric:prb-01','method',
     ['Replace the bound Method quantity with a different quantity while retaining its label.']),
])
def test_generic_findings_retain_original_independent_gate(research, case, kind, criterion, field, text):
    db, service, _, ancestors, _, _ = bound_plan(research)
    target = next(v for v in ancestors if v['kind'] == kind)
    candidate = service.create_version(VersionRequest(artifact_id=target['artifact_id'],kind=kind,
        payload={**target['payload'],field:text}, expected_head=target['version_id'],
        dependency_version_ids=tuple(d['version_id'] for d in target['dependencies']),
        topic_contract_version=target['topic_contract_version'], idempotency_key=case,
        reason='Exercise one generic scientific defect', execution_context={'source':'test','actor':'author'}))
    old = [dict(r) for r in db.fetchall('SELECT * FROM research_review_bundles')]
    adopt(service, protocol=rubrics.RECOVERY_PROTOCOL)
    # Requalify the unchanged bound parents under the newly adopted rubric.
    previous = []
    cursor = candidate
    while cursor['dependencies']:
        cursor = service.get_version(cursor['dependencies'][0]['version_id']); previous.append(cursor)
    for v in reversed(previous):
        approve(db, service, v, key='parent-'+v['kind'])
    def reject(raw, packet):
        result = gap(raw, packet, criterion)
        result['items'][criterion]['reason'] = 'Current defect: '+case+'; locate and repair the responsible definition.'
        return result
    bundle, outcome, reviewers = review(db, service, candidate, reject)
    assert outcome['status'] == 'blocked' and criterion in outcome['blocking_reasons']
    assert service.eligibility(candidate['version_id'])['qualification'] != 'eligible'
    assert [dict(r) for r in db.fetchall('SELECT * FROM research_review_bundles')][:len(old)] == old
    packet = reviewers[0].client.requests[-1]['packet']
    assert packet['target']['payload'][field] == text
    assert any(isinstance(e,dict) and e.get('case') == case for e in packet['canonical_rubrics']['spec']['stage_policy']['calibration_examples'][kind])
    assert 'not inferred scientific contradictions' in bundle['policy']['prompts']['reviewer']['text']


def test_author_uses_bound_ancestor_projection_and_new_guidance(research):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.dispatch import Dispatcher
    from tests.framework.test_policy_science import _science
    from tests.framework.test_research_dfs import idea as make_idea, method as make_method
    from edara.framework.research.policy import PLAN_POLICY
    db, service, contract, science, mandate = _science(research)
    service.apply_review_policy(service.review_policy_preview(PLAN_POLICY), idempotency_key='stage-policy',
        execution_context={'source':'test','actor':'user'})
    adopt(service, protocol=rubrics.RECOVERY_PROTOCOL)
    idea = make_idea(service, contract, 'author-idea')
    approve(db,service,idea,key='v7-idea')
    method = make_method(service, contract, idea, 'author-method')
    approve(db,service,method,key='v7-method')
    actions = ResearchActions(Dispatcher(db.path.parent,mode='fake'),db)
    packet = actions._author_packet({'action':'author_artifact','artifact_kind':'proposal',
        'contract_version':contract['version_id'], 'target_version':None,
        'parent_versions':[method['version_id']], 'evidence_refs':[], 'problem_ids':[],
        'mandate_version':mandate['version_id'],
        'proposed_change':'Faithfully integrate the exact bound definitions', 'parameters':{}})
    assert [v['version_id'] for v in packet['upstream']] == [method['version_id'],idea['version_id']]
    assert packet['design_comparison']['scientific_verdict'] is None
    assert 'proposed new commitment or conflicting definition' in packet['authoring_guidance']
