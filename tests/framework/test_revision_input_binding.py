"""An old draft is editable input, never a qualified parent of new science."""
import json
from unittest.mock import patch

import pytest

from edara.framework.execution.service import RuntimeService
from edara.framework.policy.route_continuation import preview_scientific
from edara.framework.policy.offers import OfferSelection
from edara.framework.research.fake import FakeStageClient
from tests.framework.test_round_contract_amendment import fixture, amend
from tests.framework.test_research_rounds import research
from tests.framework.test_policy_research_loop import ObservingPolicy, TracingDispatcher
from tests.framework.policy_test_control import ControlledPolicyLoop


def revise(research, *, fault=None):
    db, service, old, science, parent, answer, idea = fixture(research, policy_protocol='research/offers-v2', activate_idea=True)
    new = amend(db, service, old)
    preview = preview_scientific(db.conn, parent['execution_id'],
        changes={'policy_guidance_version':'goal-context/v2'}, response_ids=[answer['response_id']])
    runtime = RuntimeService(db.conn)
    successor = runtime.submit(preview['command'], source='cli', idempotency_key='revision-successor',
        budget_microusd=preview['budget_microusd'], config=preview['config'])
    runtime.control(successor['execution_id'], 'resume', expected_control_revision=successor['control_revision'],
        idempotency_key='revision-resume')
    seen=[]

    class RevisePolicy(ObservingPolicy):
        def select(self, offers, observation, **kwargs):
            matching=[o for o in offers if o['action']=='author_artifact'
                and o.get('operation')=='revise' and o.get('target_version')==idea['version_id'] and o['enabled']]
            assert matching, [(o['action'],o.get('operation'),o.get('target_ref'),o.get('enabled'),o.get('blocking_reasons')) for o in offers]
            offer=matching[0]
            return OfferSelection(offer_id=offer['offer_id'],reason='Revise the earliest draft under the authorized scope.',
                research_task={'problem_refs':[k for k,v in offer['catalog'].items() if v['kind']=='problem'],
                    'evidence_refs':[k for k,v in offer['catalog'].items() if v['kind']=='evidence'],
                    'change':'Align the prospective prediction with the retained research question.',
                    'approach':'Preserve unresolved prior questions as limitations.',
                    'expected_information':'A newly bound draft for independent Review.'})

    class Author(FakeStageClient):
        def complete_json(self, system, user, *, job_id, **kwargs):
            root=db.fetchone('SELECT parent_job_id FROM jobs WHERE job_id=?',(job_id,))[0]
            if fault=='missing_admission':
                # An otherwise identical action under a different job identity
                # cannot borrow immutable admission history from the real one.
                payload=db.fetchone('SELECT payload FROM jobs WHERE job_id=?',(root,))[0]
                db.execute("UPDATE jobs SET kind='policy_author_artifact',parent_job_id=NULL,payload=? WHERE job_id=?",
                    (payload,job_id))
            elif fault=='wrong_action':
                db.execute("UPDATE jobs SET kind='policy_review_version' WHERE job_id=?",(root,))
            elif fault=='foreign_input':
                row=db.fetchone('SELECT input_bindings_json FROM jobs WHERE job_id=?',(job_id,))
                binding=json.loads(row[0]);binding['version_ids'].append('not-an-admitted-target')
                db.execute('UPDATE jobs SET input_bindings_json=? WHERE job_id=?',(json.dumps(binding),job_id))
            if fault:
                db.conn.commit()
            if fault == 'legacy_guard':
                from langchain_core.messages import HumanMessage, SystemMessage
                from edara.framework.execution.operations import OperationService
                from edara.framework.providers.live import prepare_call
                from tests.framework.test_p1a_live_ledger import _profile
                profile = _profile()
                prepared = prepare_call(profile, [SystemMessage(content=system),HumanMessage(content=user)], [], output_limit=4096)
                operations = OperationService(db.conn)
                operations.prepare('blocked-author', job_id=job_id, kind=kwargs['kind'], profile=profile,
                    prepared=prepared, request={'system':system,'user':user,'prepared':prepared.model_dump(mode='json')})
                with patch.object(RuntimeService, '_admitted_revision_input', return_value=False):
                    operations.claim('blocked-author')
            RuntimeService(db.conn).check_job_dependencies(job_id)
            seen.append(job_id)
            return super().complete_json(system,user,job_id=job_id,**kwargs)

        def response(self, request):
            return {**idea['payload'],'prediction':'A revised prospective contrast answers the retained question.',
                'rq_ids':['rq-1']}

    policy=RevisePolicy(lambda _:None)
    dispatcher=TracingDispatcher(db.path.parent,mode='fake',p2_clients={'idea':Author(db)})
    loop=ControlledPolicyLoop(db.path.parent,policy,dispatcher,mode='fake',execute=True,audit_model=policy,
        config=preview['config'],execution_id=successor['execution_id'],run_id=preview['command']['policy_run_id'],
        resume=True,budget_microusd=preview['budget_microusd'],max_steps=1)
    result=loop.run()
    return db,service,idea,new,result,seen


def test_amended_revision_reaches_author_and_saves_current_contract_draft(research):
    db,service,old,new,result,seen=revise(research)
    assert seen, result
    head=service.head(old['artifact_id'])
    assert head['version_id']!=old['version_id']
    assert head['topic_contract_version']==new['version_id']
    assert service.eligibility(old['version_id'])['qualification']!='eligible'
    assert not service.eligibility(head['version_id'])['review_completed']


@pytest.mark.parametrize('fault',['missing_admission','wrong_action','foreign_input'])
def test_stale_input_requires_exact_admitted_author_target(research,fault):
    db,service,old,new,result,seen=revise(research,fault=fault)
    assert not seen and result['status']=='paused', result
    assert service.head(old['artifact_id'])['version_id']==old['version_id']


def test_unclaimed_author_recovery_preserves_original_request_and_selection(research):
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.technical_recovery import preview,apply,repaired_source_authorized
    from tests.framework.test_execution_operations import _raw
    db,service,old,new,result,seen=revise(research,fault='legacy_guard')
    assert not seen and result['status']=='paused'
    rt=RuntimeService(db.conn)
    eid=db.fetchone('SELECT execution_id FROM policy_runs ORDER BY rowid DESC LIMIT 1')[0]
    original=OperationService(db.conn).get('blocked-author')
    assert original['attempts']==[]
    before=dict(db.fetchone('SELECT decision_json,selection_json FROM policy_steps ORDER BY rowid DESC LIMIT 1'))
    budget=rt.budget()
    proposed=preview(db.conn,eid)
    assert proposed['applicable'],proposed
    assert proposed['recovery_kind']=='unclaimed_scientific_input'
    saved=apply(db.conn,eid,expected_preview_id=proposed['preview_id'],expected_control_revision=proposed['control_revision'],
        idempotency_key='recover-original-author',reason='Repair the proven pre-send dependency guard')
    assert rt.budget()==budget and repaired_source_authorized(db.conn,eid)
    with patch('edara.framework.version.source_version',return_value='other-source'):
        assert not repaired_source_authorized(db.conn,eid)
    rt.control(eid,'resume',expected_control_revision=saved['control_revision'],idempotency_key='resume-original-author')
    state=rt.get_execution(eid)
    sends=[]
    class ResumeAuthor(FakeStageClient):
        def complete_json(self,system,user,*,job_id,**kwargs):
            ops=OperationService(db.conn)
            op=ops.get('blocked-author')
            assert op['job_id']==job_id and op['request']['system']==system and op['request']['user']==user
            attempt=ops.claim('blocked-author')
            value={**old['payload'],'prediction':'The repaired author emits a new bounded prospective prediction.','rq_ids':['rq-1']}
            from edara.framework.domain.live import PreparedModelCall
            ops.capture_raw('blocked-author',1,_raw(PreparedModelCall.model_validate(op['prepared']),content=json.dumps(value)))
            ops.process_saved('blocked-author')
            sends.append(attempt)
            return value
    policy=ObservingPolicy(lambda _:pytest.fail('The paid Policy decision must be reused'))
    dispatcher=TracingDispatcher(db.path.parent,mode='fake',p2_clients={'idea':ResumeAuthor(db)})
    loop=ControlledPolicyLoop(db.path.parent,policy,dispatcher,mode='fake',execute=True,audit_model=policy,
        config=state['config'],execution_id=eid,run_id=state['command']['policy_run_id'],resume=True,
        budget_microusd=state['budget']['limit_microusd'],max_steps=1)
    loop.run()
    assert len(sends)==1
    assert dict(db.fetchone('SELECT decision_json,selection_json FROM policy_steps ORDER BY rowid DESC LIMIT 1'))==before
    assert OperationService(db.conn).get('blocked-author')['request']==original['request']
    assert service.head(old['artifact_id'])['topic_contract_version']==new['version_id']
    assert not service.eligibility(service.head(old['artifact_id'])['version_id'])['review_completed']


@pytest.mark.parametrize('phase',['unknown','dispatching','received_raw'])
def test_zero_cost_unsettled_call_is_not_an_unclaimed_recovery(research,phase):
    from edara.framework.policy.technical_recovery import preview
    db,_,_,_,_,_=revise(research,fault='legacy_guard')
    db.execute('UPDATE calls SET phase=? WHERE call_id=?',(phase,'blocked-author'))
    db.conn.commit()
    eid=db.fetchone('SELECT execution_id FROM policy_runs ORDER BY rowid DESC LIMIT 1')[0]
    value=preview(db.conn,eid)
    assert not value['applicable']
    assert value['blocking_reasons'][0]['code']=='technical_recovery_integrity'
