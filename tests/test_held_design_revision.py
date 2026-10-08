"""An explicit scientific revision needs no experiment release."""
import pytest
import api_research_fixture as api
from test_api_analysis import native_plan
from test_agent_stage_boundary import design_fixture,ready_design,open_copy
from edara.agent import stage_boundary as boundary
from edara.agent.native_proposal_state import derive_proposal_completion
from edara.agent.research_revision import apply


def test_held_design_can_be_revised_without_releasing_subject(ready_design,tmp_path,monkeypatch):
    with open_copy(ready_design,tmp_path/'held-revision') as store:
        original=boundary.status(store.view())['design']
        target=derive_proposal_completion(store.view())['material_refs']['experiment_plan']['sha256']
        submitted=apply(store,expected=store.head(),target=target,
            instructions='Clarify the sample uncertainty without changing collection or the metric.',created_at=api.NOW)
        monkeypatch.setattr(api,'plan',native_plan)
        loop,policy,subject,transports=api.setup(store,tmp_path/'unused-compiler',initialize=False)
        try:
            transports[0].delegate.experiment_extra['inconclusive_interpretation']='These observations provide a descriptive result without population inference.'
            policy.transport.preferred_prefix='node-'+submitted['request']['request_id']
            assert boundary.status(store.view())['state']=='awaiting_release'
            with pytest.raises(boundary.StageBoundaryReached):
                boundary.assert_subject_allowed(store.view(),original['execution_card_sha256'])
            assert loop.resume(created_at=api.NOW,verify=False)['status']=='running'
            for _ in range(24):
                state=loop.step(created_at=api.NOW,policy_model=policy)
                assert not subject.calls and not store.view().references('subject_calls')
                if state['status']=='paused':
                    assert state['reason_code']=='stage_boundary_reached',state
                    break
            else:
                pytest.fail('Revision did not return to the durable design boundary.')
            current=boundary.status(store.view())['design']
            assert current['execution_card_sha256']!=original['execution_card_sha256']
            assert store.view().get('revision_outcomes',submitted['request']['request_id']) is not None
            with pytest.raises(boundary.StageBoundaryReached):
                boundary.assert_subject_allowed(store.view(),current['execution_card_sha256'])
            before=store.head()
            assert loop.resume(created_at=api.NOW,verify=False)['status']=='paused'
            assert store.head()==before
            assert store.verify()['verdict']=='passed'
        finally:
            loop.research_context.close()
