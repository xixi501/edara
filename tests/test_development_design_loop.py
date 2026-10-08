"""New native design chain on distinct topics including refusal and revision."""
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from edara.agent.stage_boundary import arm
from edara.agent.execution_state import read_skill_executions


@pytest.mark.parametrize('topic,revise',[('correction',False),('concentration',True)])
def test_two_topics_latest_design_review_revision_and_durable_stop(tmp_path,monkeypatch,request,topic,revise):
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
        assert store.verify()['verdict'] == 'passed'
