import json
import pytest

import api_research_fixture as fixture
from edara.agent.api_analysis_skills import ANALYSIS_CAPABILITIES
from edara.agent.execution_state import read_skill_executions
from edara.agent.paper_phase import PAPER_EXPORT_SCHEMA, PAPER_MATERIALS_SCHEMA
from edara.agent.plan_state import read_plan
from edara.agent.subject_api import SUBJECT_API_CAPABILITY


@pytest.mark.parametrize('topic,gap_mode,revise', [
    ('correction', 'admit', False), ('concentration', 'supplement', True),
])
def test_two_topics_complete_joint_design_without_experiments(tmp_path, request, topic, gap_mode, revise):
    from edara.agent.native_proposal_state import derive_proposal_completion
    with fixture.open_store(tmp_path/'run') as store:
        loop, policy, subject, transports = fixture.setup(store, tmp_path/'unused-compiler',
            topic=topic, gap_mode=gap_mode, revise=revise, target='proposal-prefix')
        request.addfinalizer(loop.research_context.close)
        assert len(read_plan(store.view())['nodes']) == 1
        assert not store.view().references('executions')
        status = loop.run(clock=lambda: fixture.NOW, policy_model=policy)
        history = read_skill_executions(store.view())
        capabilities = [entry['skill_invocation']['capability_id'] for entry in history]
        assert status['status'] == 'completed', status
        assert capabilities[0] == 'research.topic.frame'
        assert 'proposal.design.review' in capabilities
        assert not subject.calls
        assert not set(capabilities) & {SUBJECT_API_CAPABILITY, *ANALYSIS_CAPABILITIES,
                                       'paper.compose', 'paper.review', 'paper.export'}
        completion = derive_proposal_completion(store.view())
        assert completion['verdict'] == 'proposal_design_completed'
        coverage = [entry['skill_result']['outputs']['open_gap_count'] for entry in history
                    if entry['skill_invocation']['capability_id'] == 'evidence.coverage.inspect']
        assert coverage[0] > 0
        if gap_mode == 'admit':
            assert len(coverage) == 1
        else:
            assert coverage[-1] == 0
            assert 'proposal.design.revise' in capabilities
            assert transports[1].delegate.design_calls == 2
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('topic,revise,reject_code,outcome,gap_mode', [
    ('correction', False, False, 'negative', 'admit'),
    ('concentration', True, True, 'inconclusive', 'supplement'),
])
def test_native_policy_runs_from_topic_to_verified_analysis_and_paper(
        tmp_path, monkeypatch, request, topic, revise, reject_code, outcome, gap_mode):
    compiler, compiler_calls = fixture.fake_compiler(monkeypatch, tmp_path)
    with fixture.open_store(tmp_path/'run') as store:
        loop, policy, subject, transports = fixture.setup(
            store, compiler, topic=topic, revise=revise, reject_code=reject_code, gap_mode=gap_mode)
        request.addfinalizer(loop.research_context.close)
        assert len(read_plan(store.view())['nodes']) == 1
        assert not store.view().references('executions')
        status = loop.run(clock=lambda: fixture.NOW, policy_model=policy)
        history = read_skill_executions(store.view())
        capabilities = [entry['skill_invocation']['capability_id'] for entry in history]
        assert status['status'] == 'completed', {'status': status, 'last_actions': capabilities[-12:]}
        assert capabilities[0] == 'research.topic.frame'
        expected = [SUBJECT_API_CAPABILITY, *ANALYSIS_CAPABILITIES, 'paper.compose', 'paper.review', 'paper.export']
        positions = [capabilities.index(capability) for capability in expected]
        assert positions == sorted(positions)
        assert len(subject.calls) == 2
        assert len(compiler_calls) == 1
        assert all(row['phase'] == 'received' for _, ref in store.view().references('subject_calls')
                   for row in [store.read_object(ref)])
        materials = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
                     if ref.object_schema == PAPER_MATERIALS_SCHEMA]
        assert len(materials) == 1
        assert materials[0]['result_review']['scientifically_valid']
        assert materials[0]['result_review']['outcome'] == outcome
        assert materials[0]['verification']['passed']
        assert materials[0]['primary_execution']['result'] == materials[0]['independent_execution']['result']
        coverage = [entry['skill_result']['outputs']['open_gap_count'] for entry in history
                    if entry['skill_invocation']['capability_id'] == 'evidence.coverage.inspect']
        assert coverage[0] > 0
        if gap_mode == 'admit':
            assert len(coverage) == 1
            assert materials[0]['evidence_view']['open_questions']
            assert materials[0]['evidence_view']['limitations']
        else:
            assert coverage[-1] == 0
            assert any(entry['skill_invocation']['plan_node_id'].startswith('node-evidence-supplement-')
                       for entry in history)
        exports = [store.read_object(ref) for _, ref in store.view().references('research_artifacts')
                   if ref.object_schema == PAPER_EXPORT_SCHEMA]
        assert len(exports) == 1 and exports[0]['pdf_size_bytes'] > 0
        assert set(json.loads(subject.calls[0]['messages'][1]['content'])['item']) == {'item_id', 'prompt'}
        assert 'compose_paper' in transports[0].operations and 'review_paper' in transports[1].operations
        assert transports[1].operations.count('review_primary_analysis_code') == (2 if reject_code else 1)
        if revise:
            assert capabilities.count('proposal.design.revise') == 1
            assert transports[1].delegate.design_calls == 2
            assert materials[0]['experiment_plan']['inconclusive_interpretation'] == (
                'Two synthetic observations permit no population inference.')
        if topic == 'concentration':
            assert 'concentration' in json.dumps(materials[0]['execution_card']).lower()
            assert all('Assay' in source['title'] for source in materials[0]['sources'])
        assert store.verify()['verdict'] == 'passed'


def test_scientific_refusal_revises_analysis_without_repeating_collection(tmp_path, monkeypatch, request):
    from edara.agent.api_analysis_skills import PRIMARY_RUN, INDEPENDENT_RUN, RESULT_REVIEW
    from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY
    compiler, compiler_calls = fixture.fake_compiler(monkeypatch, tmp_path)
    with fixture.open_store(tmp_path/'run') as store:
        loop, policy, subject, transports = fixture.setup(store, compiler, gap_mode='admit')
        request.addfinalizer(loop.research_context.close)
        reviewer = transports[1]
        original_response = reviewer.response
        feedback = []
        refusal = 'The uncertainty plan must explicitly restrict inference to the observed sample.'
        revised_plan = {**fixture.plan(),
            'uncertainty':'Revised after collection: describe these observations without population inference.'}
        rejected = False

        def reviewed_response(prompt_text):
            nonlocal rejected
            prompt = json.loads(prompt_text.split('\n<output_correction>', 1)[0])
            if prompt['operation'] == 'review_design' and 'research_feedback' in prompt['inputs']:
                feedback.append(prompt['inputs']['research_feedback'])
            payload = original_response(prompt_text)
            if prompt['operation'] == 'review_scientific_results' and not rejected:
                rejected = True
                reviewer.delegate.design_findings = [dict(rule_id='experiment_unidentifiable',
                    evidence_ids=[], message=refusal)]
                return {**payload, 'scientifically_valid':False, 'issues':[refusal]}
            return payload

        def revise_analysis(**kwargs):
            assert [issue['message'] for issue in kwargs['issues']] == [refusal]
            reviewer.delegate.design_findings = []
            return (dict(hypothesis=None, method=None, experiment=dict(analysis_plan=revised_plan),
                responses=[dict(issue_id=issue['issue_id'], response='Restricted the uncertainty interpretation.')
                    for issue in kwargs['issues']], reason='Revise only the analysis of the collected observations.'), None, {})

        reviewer.response = reviewed_response
        transports[0].delegate.revise_linked_design = revise_analysis
        status = loop.run(clock=lambda:fixture.NOW, policy_model=policy)
        history = read_skill_executions(store.view())
        capabilities = [entry['skill_invocation']['capability_id'] for entry in history]
        assert status['status'] == 'completed', {'status':status, 'last_actions':capabilities[-12:]}
        assert capabilities.count(SUBJECT_API_CAPABILITY) == 1
        assert len(subject.calls) == 2
        assert capabilities.count(PRIMARY_RUN) == capabilities.count(INDEPENDENT_RUN) == 2
        assert capabilities.count(DESIGN_REVISE_CAPABILITY) == 1
        assert capabilities.count(DESIGN_REVIEW_CAPABILITY) == 3
        reviews = [entry for entry in history if entry['skill_invocation']['capability_id'] == RESULT_REVIEW]
        assert [entry['skill_result']['outputs']['scientifically_valid'] for entry in reviews] == [False, True]
        original_inputs, revised_inputs = (entry['skill_invocation']['inputs'] for entry in reviews)
        assert revised_inputs['collection_sha256'] == original_inputs['collection_sha256']
        assert revised_inputs['execution_card_sha256'] != original_inputs['execution_card_sha256']
        assert revised_inputs['analysis_plan_sha256'] != original_inputs['analysis_plan_sha256']
        assert len(feedback) == 1 and feedback[0]['review']['issues'] == [refusal]
        assert feedback[0]['review_sha256'] == reviews[0]['skill_result']['outputs']['result_review_sha256']
        materials = [store.read_object(ref) for _,ref in store.view().references('research_artifacts')
                     if ref.object_schema == PAPER_MATERIALS_SCHEMA]
        assert len(materials) == 1
        assert materials[0]['analysis_plan'] == revised_plan
        assert materials[0]['collection_card']['analysis_plan'] == fixture.plan()
        assert materials[0]['bindings']['collection_card_sha256'] == original_inputs['execution_card_sha256']
        assert materials[0]['bindings']['execution_card_sha256'] == revised_inputs['execution_card_sha256']
        assert materials[0]['verification']['passed']
        assert materials[0]['result_review']['scientifically_valid']
        assert capabilities[-1] == 'paper.export' and len(compiler_calls) == 1
        assert store.verify()['verdict'] == 'passed'
