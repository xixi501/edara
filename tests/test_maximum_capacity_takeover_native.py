"""Native old-window takeover keeps failed/unsent requests and their allowance."""
from copy import deepcopy
import json
import base64
import pytest


def test_native_capacity_takeover_keeps_old_window_and_unsent_call(tmp_path, monkeypatch):
    import test_response_recovery_native as recovery
    from test_condition_aware_native import test_native_conditioned_proposal_review_delivery_and_replay
    original = recovery.exercise_response_recovery
    outcomes=[]
    def tail(*args):
        result=exercise_capacity_takeover(*args)
        outcomes.append(result)
        return result
    monkeypatch.setattr(recovery, 'exercise_response_recovery',
        lambda *args: original(*args, capacity_takeover=tail))
    test_native_conditioned_proposal_review_delivery_and_replay(tmp_path, monkeypatch, response_recovery=True)
    assert len(outcomes)==1
    import os
    if os.environ.get('EDARA_CAPACITY_TAKEOVER_EVIDENCE'):
        from pathlib import Path
        from shutil import copytree
        target=Path(os.environ['EDARA_CAPACITY_TAKEOVER_EVIDENCE'])
        copytree(tmp_path,target/'case')
        (target/'result.json').write_text(json.dumps(outcomes[0],indent=2))


def exercise_capacity_takeover(store, loop, policy, tmp_path, monkeypatch):
    import native_proposal_fixture as f
    from edara.agent import engineering_repair as repair, runtime, stage_checkpoints as cp
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.campaign_budget import CampaignLedger
    from edara.agent.context_management import pending_plans
    from edara.agent.model_budget_state import read_model_authorization
    from edara.agent.output_context import scientific_prompt
    from edara.agent.proposal_delivery_admission import response_body
    from edara.agent.proposal_response_protocol import DELIVERY_V2, delivery_version
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.task_state import read_task_root
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.model_transport import DELIVERY_SCHEMA, provider_response_content
    from edara.agent.turn_state import pending_turn

    sources = dict(runtime.package_sources(), fixture='a'*64)
    specs = [s.skill_spec for _,s in sorted(loop.registry._skills.items())]
    ensure_implementation_binding(store, sources=sources, skill_specs=specs, created_at=f.NOW)
    assert delivery_version(store.view()) == DELIVERY_V2
    assert repair.pending_repair(store.view()) is not None
    assert pending_turn(store.view()) is None
    model = loop.registry.resolve('proposal.hypothesis.select').reviewer.model
    auth = read_model_authorization(store.view())
    role = auth['roles']['scientific_reviewer']
    journal=ModelCallJournal(store)
    config=json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['config_capsule'])))
    with CampaignLedger(config['campaign'],scope_id=cp.execution_scope(store.view()),ancestor_scopes=cp.ancestor_scopes(store.view())) as ledger:
        repair.assert_active_scope(store,ledger)
    class SavedLengthTransport:
        identity=role['identity']
        ledger=None
        def __init__(self): self.journal=journal
        def obtain(self,call_id):
            record=journal.record(call_id)
            assert record['phase']=='prepared'
            request=journal.dispatch(call_id)
            body=response_body(scientific_prompt(store.view(),request))
            task=body['response_task']['task_id'];sent.append(task)
            assert task in {'full','h1'}
            count=request['parameters']['max_tokens']
            raw=canonical_json_bytes(dict(model=role['identity']['model_id'],
                choices=[dict(finish_reason='length',message=dict(content=''))],
                usage=dict(prompt_tokens=5,completion_tokens=count,total_tokens=5+count,
                    completion_tokens_details=dict(reasoning_tokens=count))))
            usage=dict(input_tokens=5,output_tokens=count,total_tokens=5+count)
            journal.save_response(call_id,canonical_json_bytes(dict(schema_version=DELIVERY_SCHEMA,
                provider_response_base64=base64.b64encode(raw).decode(),budget_attempt=None)),usage=usage)
            return provider_response_content(json.loads(raw)),usage
    model.transport=SavedLengthTransport()
    previews=[]; sent=[]; held=[]
    original=model.call
    def preview_call(**kwargs):
        previews.append(model.preview_call(**kwargs))
        return original(**kwargs)
    monkeypatch.setattr(model,'call',preview_call)
    dispatch=journal.dispatch
    def hold_h2(identifier):
        call=journal.record(identifier);request=store.read_object(ObjectRef.parse(call['request_ref']))
        body=response_body(scientific_prompt(store.view(),request))
        if body and body.get('response_task',{}).get('task_id')=='h2':
            held.append(identifier)
            raise InterruptedError('Synthetic H2 preserved before dispatch.')
        return dispatch(identifier)
    monkeypatch.setattr(journal,'dispatch',hold_h2)
    loop.step(created_at=f.NOW,policy_model=policy)
    assert len(pending_plans(store.view()))==1 and sent==['full']
    loop.step(created_at=f.NOW,policy_model=policy)
    with pytest.raises(InterruptedError,match='before dispatch'):
        loop.step(created_at=f.NOW,policy_model=policy)
    assert sent==['full','h1'] and len(held)==1
    loop.pause(created_at=f.NOW,reason_code='user_paused')
    return assert_capacity_takeover(store, loop, tmp_path, monkeypatch, simulated_deliveries=sent)


def assert_capacity_takeover(store, loop, tmp_path, monkeypatch, *, simulated_deliveries):
    """Verify only the saved H1/H2 frontier; do not generate any new model request."""
    import native_proposal_fixture as f
    from edara.agent import engineering_repair as repair, runtime, stage_checkpoints as cp
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.campaign_budget import CampaignLedger
    from edara.agent.model_budget_state import read_model_authorization
    from edara.agent.model_capacity import PROFILE_V3, MAX_AVAILABLE, SCIENTIFIC_STAGES
    from edara.agent.model_recovery import active_calls
    from edara.agent.output_context import scientific_prompt
    from edara.agent.proposal_delivery_admission import response_body, response_allowance
    from edara.agent.proposal_response_protocol import DELIVERY_V3, delivery_version
    from edara.agent.resume_state import ensure_implementation_binding
    from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, StateStoreError
    from edara.agent.task_state import read_task_root

    sources = dict(runtime.package_sources(), fixture='a'*64)
    specs = [s.skill_spec for _,s in sorted(loop.registry._skills.items())]
    auth = read_model_authorization(store.view())
    before = store.head()
    active = dict(active_calls(store.view()))
    tasks = []
    for key, call in active.items():
        request = store.read_object(ObjectRef.parse(call['request_ref']))
        body = response_body(scientific_prompt(store.view(), request))
        if body and 'response_task' in body:
            tasks.append((key, call, body))
    h1 = [(key, call) for key, call, body in tasks if body['response_task']['task_id'] == 'h1']
    h2 = [(key, call, body) for key, call, body in tasks if body['response_task']['task_id'] == 'h2']
    assert len(h1) == len(h2) == 1
    assert h1[0][1]['phase'] == 'received' and h2[0][1]['phase'] == 'prepared'
    original_refs = {key:store.view().reference('model_calls', key) for key in active}
    previous = deepcopy(repair.active_repair(store.view()))
    progress = deepcopy(h2[0][2]['response_delivery'])
    allowance = response_allowance(store.view(), progress)
    profile=dict(schema_version=PROFILE_V3,selection_policy=MAX_AVAILABLE,stages=list(SCIENTIFIC_STAGES),
        roles={name:dict(identity=deepcopy(auth['roles'][name]['identity']),base_url=auth['roles'][name]['base_url'],
            max_output_tokens=393216,model_context_window=1048576,safety_margin=2048,reasoning_in_output=True,
            verification='endpoint_verified',source_url='https://provider.test/capacity',source_checked_on='2026-10-13')
            for name in ('proposer','scientific_reviewer')})
    monkeypatch.setattr(runtime,'package_sources',lambda:sources)
    monkeypatch.setattr(runtime,'skill_specs',lambda config:specs)
    changes=cp.change_template(cp.effective_sources(store.view()),sources)
    for change in changes['changes']:
        change.update(invalidates_from='design_ready',reason='Use explicit maximum capacity for future requests only.')
    report=repair.preview(store,changes,sources,reason='Retain old H1 delivery and unsent H2 under one response window.',capacity_profile=profile)
    assert report['repair']['schema_version']==repair.CAPACITY_REPAIR
    assert report['repair']['response_window']==previous['response_window']
    assert report['repair']['seed']==previous['seed']
    destination=tmp_path/'maximum-successor'
    result=repair.apply(store,report,destination,created_at=f.NOW)
    assert store.head()==before and result['new_model_calls']==0
    config=json.loads(store.read_blob(ObjectRef.parse(read_task_root(store.view())['config_capsule'])))
    with CampaignLedger(config['campaign'],scope_id=report['source_scope'],ancestor_scopes=cp.ancestor_scopes(store.view())) as ledger:
        with pytest.raises(StateStoreError,match='transferred'):
            repair.assert_active_scope(store,ledger)
    with AgentStateStoreV2.open(destination,codecs=tuple(store._codecs.values()),validators=store._validators,
            writable=True,audit_on_open=False,allow_codec_superset=True) as child:
        for key,ref in original_refs.items():assert child.view().reference('model_calls',key)==ref
        restored=repair.active_repair(child.view())
        assert restored['response_window']==previous['response_window']
        assert response_allowance(child.view(),progress)==allowance
        ensure_implementation_binding(child,sources=sources,skill_specs=specs,created_at=f.NOW)
        assert delivery_version(child.view())==DELIVERY_V3
        with pytest.raises(StateStoreError,match='superseded|transferred|inactive|repair'):
            ModelCallJournal(child).dispatch(h2[0][0])
        with CampaignLedger(config['campaign'],scope_id=result['branch_id'],ancestor_scopes=cp.ancestor_scopes(child.view())) as ledger:
            repair.assert_active_scope(child,ledger)
            summary=ledger.scope_budget_summary()
            assert summary['allocations'][0]['limit_microusd']==24000000
            assert summary['allocations'][0]['charged_cost_microusd']==300
        return dict(source_head=before.as_dict(),child_head=child.head().as_dict(),
            source=str(store.run_dir),destination=str(destination),window_id=progress['window_id'],
            allowance=allowance,phases={key:row['phase'] for key,row in active.items()},
            simulated_deliveries=simulated_deliveries,new_profile_sends=0,source_authority_transferred=True,old_h2_dispatch_rejected=True,
            scope_budget=summary)
