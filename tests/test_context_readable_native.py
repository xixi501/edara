"""New native design chain on distinct topics including refusal and revision."""
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from edara.agent.stage_boundary import arm
from edara.agent.execution_state import read_skill_executions


@pytest.mark.parametrize('topic,revise',[('correction',False),('concentration',True)])
def test_native_readable_design_review_and_historical_audit(tmp_path,monkeypatch,request,topic,revise):
    from edara.agent.context_wire_policy import READABLE_FIRST as WIRE_ENCODING
    from edara.agent.context_encoding import LITERAL_WIRE
    from edara.agent.store_v2 import ObjectRef
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    import json
    initialize=base.initialize_task
    def configured(store,root):
        config=json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['context_wire_encoding']=WIRE_ENCODING
        root['config_capsule']=store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        initialize(store,root)
    monkeypatch.setattr(base,'initialize_task',configured)
    with base.open_store(tmp_path/'run') as store:
        loop,policy,subject,transports = fixture.setup(store,tmp_path/'unused',monkeypatch,topic=topic,revise=revise)
        request.addfinalizer(loop.research_context.close)
        arm(store,created_at=base.NOW)
        status = loop.run(clock=lambda:base.NOW,policy_model=policy)
        assert status['status'] == 'paused' and status['reason_code'] == 'stage_boundary_reached' and status['stage_boundary']['until'] == 'design_ready', status
        assert not subject.calls
        history = read_skill_executions(store.view())
        assert any(e['skill_invocation']['capability_id'] == 'proposal.execution_card.compile' for e in history)
        dossiers = [store.read_object(ref) for _,ref in sorted(
            store.view().references('research_artifacts'),
            key=lambda pair: store.view().version_sequence('research_artifacts',pair[0]))
            if ref.object_schema == 'edara.proposal-review-dossier/v2']
        assert len(dossiers) == (2 if revise else 1)
        assert not dossiers[-1]['final_response']['issues']
        assert any('/evidence_view/' in r['path'] for r in dossiers[-1]['sources'])
        if revise:
            assert dossiers[0]['final_response']['issues']
            assert dossiers[-1]['final_response']['finding_dispositions']
            assert any(e['skill_invocation']['capability_id'] == 'proposal.design.revise' for e in history)
            # Source-bound history is verified before dispatch as well as when
            # the whole dossier is consumed; changing an old objection fails.
            import json
            from copy import deepcopy
            from edara.agent.store_v2 import ObjectRef,StateRef,StateStoreError
            from edara.agent.research_memory import context_query
            from edara.agent.proposal_review_v3 import validate_request_sources
            checked = False
            for _,ref in store.view().references('model_requests'):
                row = store.read_object(ref)
                context = store.read_object(ObjectRef.parse(row['context_ref']))
                prompt = json.loads(context_query(context))
                sources = prompt.get('inputs',{}).get('sources',[])
                prior = next((r for r in sources if r['path'].startswith('/review_history/')),None)
                if prompt.get('operation') != 'proposal.review.read' or prior is None:
                    continue
                view = store.view(StateRef.parse(context['state_ref']))
                prepared = view.get('skill_invocations',row['operation_id'].split(':model:')[0])
                validate_request_sources(view,prepared,prompt)
                altered = deepcopy(prompt)
                next(r for r in altered['inputs']['sources'] if r['source_id']==prior['source_id'])['value'] = {}
                with pytest.raises(StateStoreError,match='catalog or original'):
                    validate_request_sources(view,prepared,altered)
                checked = True
                break
            assert checked
        # Inspect actual saved model requests, including Policy and independent Reviewer.
        contexts=[store.read_object(ObjectRef.parse(store.read_object(ref)['context_ref']))
            for _,ref in store.view().references('model_requests') if store.read_object(ref).get('context_ref')]
        assert any(row.get('wire_encoding')==LITERAL_WIRE for row in contexts)
        assert all(row.get('wire_encoding') in {LITERAL_WIRE,'utf8-structured/v1'} for row in contexts)
        assert store.verify()['verdict'] == 'passed'
