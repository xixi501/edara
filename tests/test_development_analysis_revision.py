"""Latest native scientific revisions preserve only applicable synthetic data."""
from copy import deepcopy
import json
import os
from pathlib import Path
import pytest
import api_research_fixture as base
import development_loop_fixture as fixture
from edara.agent.api_analysis_skills import PRIMARY_RUN, INDEPENDENT_RUN, RESULT_REVIEW
from edara.agent.execution_state import read_skill_executions
from edara.agent.proposal_parts_v5 import decode_inputs
from edara.agent.subject_api import SUBJECT_API_CAPABILITY


@pytest.mark.parametrize('change_collection', [False, True])
def test_latest_analysis_revision_reuses_only_unchanged_collection(tmp_path, monkeypatch, request, change_collection):
    captured = []
    owned_factory = fixture.owned_fixture
    def capture_owned():
        result = owned_factory()
        captured.append(result[2])
        return result
    monkeypatch.setattr(fixture, 'owned_fixture', capture_owned)
    with base.open_store(tmp_path/'run') as store:
        loop, policy, subject, transports = fixture.setup(store, tmp_path/'unused', monkeypatch,
            target='exploratory-experiment')
        request.addfinalizer(loop.research_context.close)
        docker_settings=os.environ.get('EDARA_TEST_DOCKER_CONFIG')
        if docker_settings:
            from edara.agent.container_execution import DockerExperimentExecutor
            executor=DockerExperimentExecutor(**json.loads(Path(docker_settings).read_bytes()))
            for capability in (PRIMARY_RUN,INDEPENDENT_RUN):
                loop.registry.resolve(capability).executor=executor
        response_body=json.loads(subject.raw)
        content=json.loads(response_body['choices'][0]['message']['content'])
        assert set(content)=={'error'}
        response_body['choices'][0]['message']['content']=json.dumps(dict(judgment=content['error']))
        subject.raw=json.dumps(response_body).encode('utf-8')
        proposer, reviewer = transports
        previous_proposer, previous_reviewer = proposer.response, reviewer.response
        refusal = 'Require the explicit skewed-observation validation case before interpreting these results.'
        rejected = False
        def review_response(prompt_text):
            nonlocal rejected
            body = json.loads(prompt_text.split('\n<output_correction>', 1)[0])
            result = previous_reviewer(prompt_text)
            if body['operation']=='review_scientific_results' and not rejected:
                rejected = True
                reviewer.delegate.design_findings = [dict(rule_id='experiment_unidentifiable',
                    evidence_ids=[], message=refusal)]
                return {**result, 'scientifically_valid':False, 'issues':[refusal]}
            return result
        def proposer_response(prompt_text):
            body = json.loads(prompt_text.split('\n<output_correction>', 1)[0])
            if body['operation']=='proposal.composition.revision_manifest':
                logical = decode_inputs(body['inputs'])
                originals = logical['original_inputs']
                owned = captured[0]
                owned.experiment = deepcopy(originals['experiment'])
                plan = owned.experiment['analysis_plan']
                plan['external_validation_cases'].append(dict(name='scientific-review-skewed-case',
                    observations=[dict(model_content=json.dumps(dict(judgment=value)))
                        for value in (0.03, 0.07, 0.99)]))
                plan['uncertainty'] += ' Interpret only the observed sample after the added validation.'
                fields = ['analysis_plan', 'measurements']
                if change_collection:
                    owned.experiment['subject_api']['items'][0]['prompt'] += ' Use the newly specified observation condition.'
                    fields += ['subject_api']
                owned.manifest = dict(changed_fields=dict(hypothesis=[], method=[], experiment=fields),
                    responses=[dict(issue_id=row['issue_id'], response='Added the requested source-bound validation case.')
                        for row in originals['issues']], reason='Resolve the independent result review finding.')
                reviewer.delegate.design_findings = []
                return owned.call_proposal_part(system='fixture',prompt=prompt_text,max_tokens=32768)[0]
            return previous_proposer(prompt_text)
        monkeypatch.setattr(proposer, 'response', proposer_response)
        monkeypatch.setattr(reviewer, 'response', review_response)
        previous_choice = policy.transport.choose_action
        def choose_stop(view, default):
            default = previous_choice(view, default) if previous_choice else default
            return next((row for row in view['legal_actions'] if row.get('cycle_action')=='stop'
                and row.get('control_kind')=='finish_exploration'), default)
        policy.transport.choose_action = choose_stop
        loop.initialize_direction(created_at=base.NOW)
        status = loop.run(clock=lambda:base.NOW, policy_model=policy)
        assert status['status']=='completed' and status['reason_code']=='direction_control_finish_exploration',status
        history = read_skill_executions(store.view())
        capabilities = [row['skill_invocation']['capability_id'] for row in history]
        assert capabilities.count(SUBJECT_API_CAPABILITY)==(2 if change_collection else 1)
        assert len(subject.calls)==(4 if change_collection else 2)
        assert capabilities.count(PRIMARY_RUN)==capabilities.count(INDEPENDENT_RUN)==2
        if docker_settings:
            for row in history:
                role=({PRIMARY_RUN:'primary',INDEPENDENT_RUN:'independent'}).get(row['skill_invocation']['capability_id'])
                if role is not None:
                    execution=store.view().get('research_artifacts',row['skill_result']['outputs'][role+'_execution_sha256'])
                    assert execution['passed'] and execution['environment_image']==executor.image
        reviews = [row for row in history if row['skill_invocation']['capability_id']==RESULT_REVIEW]
        assert [row['skill_result']['outputs']['scientifically_valid'] for row in reviews]==[False, True]
        old, new = [row['skill_invocation']['inputs'] for row in reviews]
        assert (old['collection_sha256']!=new['collection_sha256'])==change_collection
        assert old['analysis_plan_sha256']!=new['analysis_plan_sha256']
        assert any(ref.object_schema=='edara.proposal-review-dossier/v2'
            for _,ref in store.view().references('research_artifacts'))
        generated = [row for row in history if row['skill_invocation']['capability_id']=='analysis.primary.generate']
        assert len(generated)==2
        for row in generated:
            prepared=store.view().get('skill_invocations',row['skill_invocation']['invocation_id'])
            assert prepared['skill_spec']['skill_version']=='v3'
        assert store.verify()['verdict']=='passed'
