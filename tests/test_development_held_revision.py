"""Latest batched design can consume a formal revision without releasing collection."""
import pytest
import json
import api_research_fixture as base
import development_loop_fixture as fixture
from edara.agent import stage_boundary as boundary
from edara.agent.native_proposal_state import derive_proposal_completion
from edara.agent.research_revision import apply
from edara.agent.execution_state import read_skill_executions


def test_latest_held_design_revision_returns_to_unreleased_boundary(tmp_path,monkeypatch,request):
    with base.open_store(tmp_path/'latest-held') as store:
        loop,policy,subject,transports=fixture.setup(store,tmp_path/'unused',monkeypatch)
        request.addfinalizer(loop.research_context.close)
        boundary.arm(store,created_at=base.NOW)
        status=loop.run(clock=lambda:base.NOW,policy_model=policy)
        assert status['reason_code']=='stage_boundary_reached',status
        original=boundary.status(store.view())['design']
        target=derive_proposal_completion(store.view())['material_refs']['experiment_plan']['sha256']
        submitted=apply(store,expected=store.head(),target=target,
            instructions='Make the uncertainty limitation explicit while preserving the question and collection conditions.',
            created_at=base.NOW)
        revised_limitation='The frozen observations permit descriptive comparison only, without a population effect claim.'
        original_response=transports[0].response
        def clarified_response(prompt):
            value=original_response(prompt)
            operation=json.loads(prompt.split('\n<output_correction>',1)[0])['operation']
            if operation=='proposal.composition.core':
                value['inconclusive_interpretation']=revised_limitation
            return value
        monkeypatch.setattr(transports[0],'response',clarified_response)
        policy.transport.preferred_prefix='node-'+submitted['request']['request_id']
        assert loop.resume(created_at=base.NOW,verify=False)['status']=='running'
        for _ in range(32):
            status=loop.step(created_at=base.NOW,policy_model=policy)
            assert not subject.calls and not store.view().references('subject_calls')
            if status['status']=='paused':
                assert status['reason_code']=='stage_boundary_reached',status
                break
        else:
            pytest.fail('Latest revision failed to return to design_ready.')
        current=boundary.status(store.view())['design']
        assert current['execution_card_sha256']!=original['execution_card_sha256']
        assert store.view().get('revision_outcomes',submitted['request']['request_id']) is not None
        with pytest.raises(boundary.StageBoundaryReached):
            boundary.assert_subject_allowed(store.view(),current['execution_card_sha256'])
        revised=[row for row in read_skill_executions(store.view())
            if row['skill_invocation']['plan_node_id']=='node-'+submitted['request']['request_id']]
        assert len(revised)==1
        call=revised[0]['skill_invocation']
        assert call['capability_id']=='proposal.experiment.design'
        assert store.view().get('skill_invocations',call['invocation_id'])['skill_spec']['skill_version']=='v14'
        completion=derive_proposal_completion(store.view())
        plan=store.view().get('research_artifacts',completion['material_refs']['experiment_plan']['sha256'])
        assert plan['inconclusive_interpretation']==revised_limitation
        dossiers=[ref for _,ref in store.view().references('research_artifacts')
            if ref.object_schema=='edara.proposal-review-dossier/v2']
        assert len(dossiers)>=2
        head=store.head()
        assert loop.resume(created_at=base.NOW,verify=False)['status']=='paused'
        assert store.head()==head
        assert store.verify()['verdict']=='passed'
