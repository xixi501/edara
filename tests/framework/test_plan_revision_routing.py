"""Plan purpose and direct revision use real temporary SQLite and fixed responses."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy.author_review import REVISION_ROUTING, verified_revision_route
from edara.framework.research.models import VersionRequest, ExecutionContext
from edara.framework.research.reviews import _validate_output, _freeze_prompts
from tests.framework.test_research_versions import research
from tests.framework.test_plan_only_loop import prepared_proposal, authorize_plan, make_loop, resume
from tests.framework.test_policy_experiments import PlanAuthor


def test_new_plan_purpose_separates_typed_readiness_without_rewriting_legacy(research, monkeypatch):
    db, service, science, proposal, _ = prepared_proposal(research, monkeypatch)
    authorize_plan(db, service, science, proposal)
    payload = PlanAuthor(db).response({'upstream':[{'kind':'proposal','version_id':proposal['version_id']}],
        'mandate_version':science.mandate()['mandate_version'],'experimental_materials':{'target_rq_ids':['rq-1']}})
    def create(artifact, content, requirements=()):
        return service.create_version(VersionRequest(artifact_id=artifact,kind='experiment_plan',payload=content,
            expected_head=None,topic_contract_version=service.current_contract()['version_id'],
            dependency_version_ids=(proposal['version_id'],),requirements=requirements,idempotency_key=artifact,
            reason='Offline purpose contract verification',execution_context=ExecutionContext(source='test',actor='fixture')))
    old=create('old-plan',payload); old_packet=service.review_packet(old['version_id'])
    old_prompt=_freeze_prompts(service.review_policy(old['version_id'],reviewers=[]))['prompts']
    requirements=[{'requirement_id':name,'text':'Retain this exact obligation: '+name,'required_by':'plan_to_execution',
        'source_ref':'fixture:'+name,**({'verification_stage':stage} if stage else {})}
        for name,stage in [('design','design'),('smoke','preparation'),('release','execution'),('legacy',None)]]
    current=create('new-plan',{**payload,'design_contract':'plan-design/v1'},requirements)
    packet=service.review_packet(current['version_id'])
    assert packet['review_purpose']=='plan_design/v1'
    assert {r['requirement_id'] for r in packet['readiness_requirements']}=={'smoke','release'}
    assert {r['requirement_id'] for r in packet['unclassified_requirements']}=={'legacy'}
    assert {'requirement:design','requirement:legacy'} <= set(packet['required_criteria'])
    assert not {'requirement:smoke','requirement:release'} & set(packet['required_criteria'])
    assert packet['unclassified_requirements'][0]['text']=='Retain this exact obligation: legacy'
    assert service.review_packet(old['version_id'])==old_packet
    assert 'review_purpose' not in old_packet
    assert _freeze_prompts(service.review_policy(old['version_id'],reviewers=[]))['prompts']==old_prompt
    new_prompt=_freeze_prompts(service.review_policy(current['version_id'],reviewers=[]))['prompts']['reviewer']['text']
    assert 'preparation_ready from real receipts' in new_prompt
    # Intrinsic design criterion is still mandatory and partial remains blocking.
    from edara.framework.research.policy import blocking_finding, PLAN_POLICY
    assert blocking_finding('experiment_plan','experimental_design','partial',PLAN_POLICY,packet)
    split_payload={**payload,'design_contract':'plan-design/v1','requirement_interpretations':[{
        'requirement_id':'legacy','reason':'The original legacy obligation has explicit design and preparation parts.',
        'parts':[{'verification_stage':'design','text':'State the declared scoring definition.'},
                 {'verification_stage':'preparation','text':'Verify the declared scoring definition with synthetic input.'}]}]}
    interpreted=create('interpreted-plan',split_payload,requirements)
    split=service.review_packet(interpreted['version_id'])
    assert interpreted['requirements']==current['requirements']
    assert split['unclassified_requirements']==[]
    assert split['requirement_interpretations'][0]['original_requirement']['text']=='Retain this exact obligation: legacy'
    assert 'requirement:legacy' not in split['required_criteria']
    assert any(r.get('original_requirement_id')=='legacy' for r in split['requirements'])
    assert any(r.get('original_requirement_id')=='legacy' for r in split['readiness_requirements'])
    # Classification is a proposal judged under the same independent constraints criterion.
    assert 'constraints' in split['required_criteria']
    assert blocking_finding('experiment_plan','constraints','partial',PLAN_POLICY,split)


def test_typed_future_obligations_keep_exact_text_and_do_not_change_old_review_schema():
    packet={'target':{'kind':'experiment_plan','payload':{'objective':'A prospective observation'}},
            'topic':{'required_rq_ids':[]},'evidence':[],'review_purpose':'plan_design/v1'}
    verdict={'items':{'experimental_design':{'verdict':'partial','reason':'A scoring definition is missing.',
        'evidence_ids':[],'required_changes':['Define the scoring target.']}},
        'carried_limits':[{'text':'Run the declared synthetic check before release.','required_by':'plan_to_execution',
                           'evidence_refs':['packet:/target/payload/objective'],'verification_stage':'preparation'}]}
    assert _validate_output(deepcopy(verdict),['experimental_design'],packet,arbiter=False)==verdict
    without=deepcopy(verdict);without['carried_limits'][0].pop('verification_stage')
    with pytest.raises(FrameworkError):_validate_output(without,['experimental_design'],packet,arbiter=False)
    legacy={k:v for k,v in packet.items() if k!='review_purpose'}
    with pytest.raises(FrameworkError):_validate_output(verdict,['experimental_design'],legacy,arbiter=False)
    without['carried_limits'][0]['required_by']='result_to_synthesis'
    assert _validate_output(without,['experimental_design'],legacy,arbiter=False)==without


def test_explicit_legacy_requirement_split_preserves_source_and_never_claims_completion():
    from edara.framework.research.obligations import plan_requirements
    original={'requirement_id':'mixed','text':'Define the scoring target and verify it with a synthetic run.',
              'required_by':'plan_to_execution','source_ref':'original-review'}
    version={'requirements':[original],'payload':{'requirement_interpretations':[{
        'requirement_id':'mixed','reason':'Separate design definition from its later actual verification.',
        'parts':[{'verification_stage':'design','text':'Define the scoring target.'},
                 {'verification_stage':'preparation','text':'Verify the scoring target with a synthetic run.'}]}]}}
    before=deepcopy(version);out=plan_requirements(version)
    assert version==before and out['unclassified_requirements']==[]
    assert out['interpretations'][0]['original_requirement']==original
    assert out['design_requirements'][0]['original_requirement_id']=='mixed'
    assert out['readiness_requirements'][0]['source_ref']=='original-review'
    assert out['readiness_requirements'][0]['requirement_id']!=out['design_requirements'][0]['requirement_id']
    assert not any('completed' in p or 'satisfied' in p for p in out['readiness_requirements'])
    unknown=deepcopy(version);unknown['payload']['requirement_interpretations'][0]['requirement_id']='unknown'
    with pytest.raises(FrameworkError,match='retained original'):plan_requirements(unknown)
    duplicate=deepcopy(version);duplicate['payload']['requirement_interpretations']*=2
    with pytest.raises(FrameworkError):plan_requirements(duplicate)
    typed=deepcopy(version);typed['requirements'][0]['verification_stage']='design'
    with pytest.raises(FrameworkError,match='explicitly typed'):plan_requirements(typed)
    unclassified=plan_requirements({'requirements':[original],'payload':{}})
    assert unclassified['unclassified_requirements']==[original]
    assert unclassified['design_requirements']==[original]


@pytest.mark.parametrize('unchanged,interruption',[(False,None),(False,'revision_saved'),(True,None),('needs_policy',None),('evidence_needed',None)])
def test_plan_review_continues_designer_without_another_policy_decision(research,monkeypatch,unchanged,interruption):
    db,service,science,proposal,_=prepared_proposal(research,monkeypatch)
    authorize_plan(db,service,science,proposal)
    from edara.framework.research.fake import FakeStageClient
    from edara.framework.policy.loop import PolicyLoop
    base_review=FakeStageClient.response; base_author=PlanAuthor.response
    reviews=[]; authors=[]
    def review(self,packet):
        result=base_review(self,packet)
        if packet.get('role')=='reviewer' and packet['packet']['target']['kind']=='experiment_plan':
            reviews.append(packet['packet']['target']['version_id'])
            if len(reviews)==1:
                result['items']['experimental_design']={'verdict':'partial','reason':'The paired scoring rule needs an explicit formula.',
                    'evidence_ids':[],'required_changes':['Define the paired scoring formula in the analysis.']}
                if packet['packet'].get('change_context'):
                    result['items']['experimental_design']['artifact_refs']=['packet:/target/payload/analysis/aggregation']
        return result
    def author(self,packet):
        result=base_author(self,packet);authors.append(deepcopy(packet))
        if packet.get('author_contract_version') in {'experiment-plan-design/v3','experiment-plan-design/v4'}:
            result['resource_requirements']={}
            if packet.get('target'):
                if unchanged in ('needs_policy', 'evidence_needed'):
                    return {'base_version_id':packet['base_version_id'],'needs_policy':'evidence_needed' if unchanged == 'evidence_needed' else 'scientific_choice',
                            'reason':'The two prospective interpretations require an explicit scientific route choice.'}
                analysis=deepcopy(packet['target']['analysis'])
                if not unchanged:analysis['aggregation']='Sum each paired difference and divide by the fixed case count.'
                return {'base_version_id':packet['base_version_id'],'replacements':{'analysis':analysis},
                        'reason':'Address the exact independent scientific finding.'}
        if packet.get('target'):
            result=deepcopy(packet['target'])
            if not unchanged:result['analysis']['aggregation']='Sum each paired difference and divide by the fixed case count.'
        return result
    monkeypatch.setattr(FakeStageClient,'response',review)
    monkeypatch.setattr(PlanAuthor,'response',author)
    loop,dispatcher,policy,sent,budget=make_loop(db,monkeypatch)
    loop.config['plan_revision_routing']=REVISION_ROUTING
    real_complete=PolicyLoop._complete_research_step
    interrupted=[]
    def complete(instance,science_,step,decision,result,observation,**kwargs):
        value=real_complete(instance,science_,step,decision,result,observation,**kwargs)
        if interruption and not interrupted and decision.action=='author_artifact' and not step.get('decision_job_id'):
            interrupted.append(True)
            state=instance.runtime.get_execution(instance.execution_id)
            instance.runtime.control(instance.execution_id,'pause',expected_control_revision=state['control_revision'],
                                     idempotency_key='pause-after-program-revision',reason='Offline receipt recovery fixture')
        return value
    monkeypatch.setattr(PolicyLoop,'_complete_research_step',complete)
    # In the unchanged case Policy receives the branch after the original review.
    if unchanged:
        original_select=policy.select
        def choose(offers,observation,**kwargs):
            if len(authors)>1:
                if unchanged == 'evidence_needed':
                    waits = observation['author_material_waits']['items']
                    assert len(waits) == 1
                    revisions = [o for o in offers if o['action'] == 'author_artifact'
                                 and o.get('operation') == 'revise' and o.get('target_version') == waits[0]['version_id']]
                    assert revisions and all(not o['enabled'] and 'author_material_required' in o['blocking_reasons'] for o in revisions)
                raise FrameworkError('fixture_policy_handoff','Unchanged scientific output returned to Policy')
            return original_select(offers,observation,**kwargs)
        monkeypatch.setattr(policy,'select',choose)
    result=loop.run()
    if interruption:
        assert result['status']=='paused',result
        before=[dict(r) for r in db.fetchall('SELECT * FROM calls ORDER BY rowid')]
        loop=resume(db,loop,policy,dispatcher,budget)
        result=loop.run()
        assert [dict(db.fetchone('SELECT * FROM calls WHERE call_id=?',(r['call_id'],))) for r in before]==before
    assert len(authors)==2,result
    assert len(reviews)==(1 if unchanged else 2)
    if not unchanged:
        assert result['status']=='plan_reviewed',result
        assert policy.selected==['author_artifact','conclude']
    else:
        assert result['status']!='plan_reviewed'
    routed=db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND action='author_artifact' AND decision_job_id IS NULL",(loop.run_id,))
    assert routed is not None and routed['audit_job_id'] is None
    decision=json.loads(routed['decision_json'])
    assert verified_revision_route(db.conn,dict(routed),decision)
    with pytest.raises(FrameworkError):
        verified_revision_route(db.conn,dict(routed),{**decision,'proposed_change':'A different scientific assignment'})
    assert 'Define the paired scoring formula' in authors[1]['task']['proposed_change']
    assert [s['role'] for s in sent].count('policy_selection')==(1 if unchanged else 2)
