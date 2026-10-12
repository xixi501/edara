"""Bind scientific Proposal verdicts to the actual independent model response."""
import json
from edara.llm.client import parse_json_response
from . import proposal_contracts as contracts
from .model_transport import read_provider_delivery, provider_response_content
from .model_budget_state import read_model_authorization
from .proposal_model_ports import _REVIEWER_SYSTEM
from .proposal_skills import DESIGN_REVIEW_CAPABILITY
from .research_workspace_v2 import ResearchArtifactReadView
from .research_memory import context_query
from .store_v2 import ObjectRef, StateStoreError
from .output_feedback import ModelOutputError


def design_review_feedback(workspace, inputs, *, cycle_view=None, intent_before_sequence=None):
    from .api_analysis import REVIEW_SCHEMA, validate_review, validate_execution
    from .paper_phase import (PAPER_REVIEW_SCHEMA, validate_paper_review,
        validate_paper_manuscript, validate_paper_materials)
    from .research_revision import review_scientific_feedback
    escalation=None if cycle_view is None else review_scientific_feedback(cycle_view,inputs)
    def bind_feedback(value):
        return value if escalation is None else dict(value or {},generation_scientific_escalation=escalation)
    reference = inputs['research_review_sha256']
    if reference == contracts.ZERO_SHA256:
        if cycle_view is not None:
            from .result_action_intent import experiment_followup, revised_design_feedback
            inherited = revised_design_feedback(cycle_view, inputs, before_sequence=intent_before_sequence)
            if inherited is not None:
                return bind_feedback(dict(revised_from_feedback=inherited))
            experiment = workspace.read_json(inputs['experiment_plan_sha256'])
            followup = experiment_followup(cycle_view, experiment)
            if followup is not None:
                return bind_feedback(dict(expansion_followup=followup))
        return bind_feedback(None)
    review = workspace.read_json(reference)
    if review.get('schema_version') == REVIEW_SCHEMA:
        review = validate_review(review)
        card_sha = review['execution_card_sha256']
        context = dict(analysis=validate_execution(workspace.read_json(review['primary_execution_sha256'])))
    elif review.get('schema_version') == PAPER_REVIEW_SCHEMA:
        review = validate_paper_review(review)
        if review['verdict'] == 'accepted' or not any(
                issue['kind'] == 'scientific_revision' for issue in review['issues']):
            raise StateStoreError('Design feedback requires a scientific paper rejection.')
        manuscript = validate_paper_manuscript(workspace.read_json(review['manuscript_sha256']))
        materials = validate_paper_materials(workspace.read_json(manuscript['materials_sha256']))
        card_sha = materials['bindings']['execution_card_sha256']
        context = dict(manuscript=manuscript, paper_materials=materials)
    else:
        raise StateStoreError('Unsupported scientific design feedback.')
    card = contracts.validate_complete_execution_card(workspace.read_json(card_sha))
    for key in ('candidate_sha256', 'method_sha256', 'experiment_plan_sha256', 'evidence_view_sha256'):
        if card[key] != inputs[key]:
            raise StateStoreError('Scientific feedback belongs to another design.')
    feedback = dict(review_sha256=reference, review=review, **context)
    if cycle_view is not None:
        from .research_cycle import review_followup_intent
        intent = review_followup_intent(cycle_view, reference, before_sequence=intent_before_sequence)
        if intent is not None:
            feedback['followup_intent'] = intent
    return bind_feedback(feedback)


def validate_proposal_review_response(view, execution, batch):
    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
    call,result = prepared['invocation'],execution['skill_result']
    if call['capability_id'] != DESIGN_REVIEW_CAPABILITY:
        return
    if result['status'] != 'completed':
        return
    workspace = ResearchArtifactReadView(view,staged_refs=tuple(r for r in batch.audit_refs if r.kind=='research_artifact'))
    if prepared['skill_spec']['skill_version'] in {'v3', 'v4', 'v5', 'v6'}:
        from .proposal_review_v3 import audit_review
        rebuilt = audit_review(view, batch, prepared, result)
        actual = workspace.read_json(result['outputs']['ledger_sha256'])
        inputs = rebuilt.dossier['frozen_inputs']
        roles = read_model_authorization(view)['roles']
        proposer, reviewer = roles['proposer']['identity'], roles['scientific_reviewer']['identity']
        receipt_sha = rebuilt.dossier['final_receipt_sha256']
        issues = [contracts.build_proposal_issue_from_finding(finding,
            candidate_sha256=call['inputs']['candidate_sha256']) for finding in rebuilt.issues]
        review_sha = contracts.build_proposal_design_review_binding(proposer_identity=proposer,
            reviewer_identity=reviewer, reviewer_receipt_sha256=receipt_sha, issues=issues,
            candidate=inputs['candidate'], method=inputs['method'], experiment_plan=inputs['experiment'],
            evidence_view=inputs['evidence_view'])
        builder, extra = contracts.build_proposal_issue_ledger, {}
        if prepared['skill_spec']['skill_version'] == 'v6':
            from .proposal_rubrics_review import build_ledger
            from .proposal_rubrics_native import final_assessment
            builder = build_ledger
            extra['assessment'] = final_assessment(inputs, receipt_sha, rebuilt.dossier['final_response']['ratings'])
        expected = builder(candidate_sha256=call['inputs']['candidate_sha256'],
            review_sha256=review_sha, proposer_identity=proposer, reviewer_identity=reviewer,
            reviewer_receipt_sha256=receipt_sha, issues=issues, **extra)
        if (actual != expected or result['outputs']['accepted'] != (not issues)
                or result['outputs']['issue_count'] != len(issues)):
            raise StateStoreError('Proposal verdict differs from its final whole-design scientific response.')
        return
    calls=[]
    from .output_context import consumed_calls, scientific_prompt
    managed = consumed_calls(view)
    from .model_recovery import active_calls
    for key,record in active_calls(view):
        request=view.read_object(ObjectRef.parse(record['request_ref']))
        if request['operation_id'].startswith(call['invocation_id']+':model:') and key not in managed:
            calls.append((record,request))
    if len(calls)!=1 or calls[0][0]['phase']!='received':
        raise StateStoreError('Proposal review lacks one saved independent response.')
    record,request=calls[0]
    response,_=read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
        model_id=request['model_identity']['model_id'],usage=record['usage'], view=view)
    payload,_=parse_json_response(provider_response_content(response))
    query=scientific_prompt(view, request)
    prompt=json.loads(query.split('\n<output_correction>\n',1)[0])
    inputs={'candidate':workspace.read_json(call['inputs']['candidate_sha256']),
            'evidence_view':workspace.read_json(call['inputs']['evidence_view_sha256'])}
    inputs.update(method=workspace.read_json(call['inputs']['method_sha256']),
                  experiment=workspace.read_json(call['inputs']['experiment_plan_sha256']))
    if prepared['skill_spec']['skill_version'] in {'research-proposal-v1', 'research-proposal-review-v2'}:
        from .proposal_delivery import read_selection
        from .proposal_rubrics import effective
        inputs['comparison'] = read_selection(workspace.read_json, call['inputs']['comparison_sha256'],
            candidate=inputs['candidate'], evidence_view=inputs['evidence_view'], rubrics=effective(view)['specification'])
    feedback = design_review_feedback(workspace, call['inputs'],
        cycle_view=view if prepared['skill_spec']['skill_version'] == 'v2' else None)
    if feedback is not None:
        inputs['research_feedback'] = feedback
    if prepared['skill_spec']['skill_version'] == 'v2':
        from .experiment_commitment import commitment_for_inputs
        from .execution_preflight import execution_preflight, frozen_subject_config
        from .effective_budget import budget_arguments
        inputs['execution_preflight'] = execution_preflight(inputs['experiment'],
            subject_config=frozen_subject_config(view),
            experiment_commitment=commitment_for_inputs(view, inputs['experiment']),
            **budget_arguments(view, inputs['experiment'], at_state_ref=call['source_state_ref']))
    model_inputs = dict(inputs)
    model_inputs['evidence_view'] = contracts.build_proposal_model_input(inputs['evidence_view'])
    proposal_delivery = prepared['skill_spec']['skill_version'] in {'research-proposal-v1', 'research-proposal-review-v2'}
    operation = 'review_research_proposal' if proposal_delivery else 'review_design'
    if proposal_delivery:
        from .proposal_rubrics import effective, stage_view
        from .proposal_delivery import enabled, bind_plan
        if not enabled(view) or prompt.get('proposal_rubrics') != stage_view(effective(view), 'review'):
            raise StateStoreError('Research proposal Review lost its frozen stage rules.')
        bind_plan(inputs['experiment'], candidate=inputs['candidate'], method=inputs['method'], evidence_view=inputs['evidence_view'],
                  comparison=inputs['comparison'])
    if (request['messages'][0]['content']!=_REVIEWER_SYSTEM or prompt['inputs']!=model_inputs
            or prompt['operation'] != operation):
        raise StateStoreError('Proposal review request differs from its bound candidate and sources.')
    from .direction_feedback import history
    if prompt.get('direction_feedback', []) != history(view):
        raise StateStoreError('Design review direction feedback differs from committed history.')
    from .policy_evidence_need import feedback as evidence_feedback
    if prompt.get('evidence_feedback', []) != evidence_feedback(view):
        raise StateStoreError('Design review evidence returns differ from committed requests.')
    roles=read_model_authorization(view)['roles']
    reviewer=roles['scientific_reviewer']['identity'];proposer=roles['proposer']['identity']
    if request['model_identity']!=reviewer:
        raise StateStoreError('Proposal reviewer differs from its frozen role.')
    actual=workspace.read_json(result['outputs']['ledger_sha256'])
    from .design_context_coverage import validate as validate_coverage, goal_context, manifest
    if (prompt.get('research_goal') != goal_context(view)
            or prompt.get('coverage_manifest') != manifest(prompt)):
        raise StateStoreError('Joint review changed the original goal or its complete input coverage.')
    try:
        validate_coverage(payload, prompt)
    except ModelOutputError as error:
        raise StateStoreError(str(error)) from error
    if (set(payload) != {'issues', 'coverage'}
            or not isinstance(payload['issues'],list)):
        raise StateStoreError('Proposal raw review has an invalid response shape.')
    issues=[contracts.build_proposal_issue_from_finding(finding,
        candidate_sha256=call['inputs']['candidate_sha256'])
        for finding in payload['issues']]
    receipt_sha=actual['reviewer_receipt_sha256']
    if receipt_sha not in result['output_artifact_sha256']:
        raise StateStoreError('Proposal reviewer receipt is not its own execution output.')
    review_sha=contracts.build_proposal_design_review_binding(proposer_identity=proposer,reviewer_identity=reviewer,
        reviewer_receipt_sha256=receipt_sha,issues=issues,candidate=inputs['candidate'],method=inputs['method'],
        experiment_plan=inputs['experiment'],evidence_view=inputs['evidence_view'])
    expected=contracts.build_proposal_issue_ledger(candidate_sha256=call['inputs']['candidate_sha256'],
        review_sha256=review_sha,proposer_identity=proposer,reviewer_identity=reviewer,
        reviewer_receipt_sha256=receipt_sha,issues=issues)
    if actual!=expected:
        raise StateStoreError('Proposal verdict differs from its original independent response.')
    accepted = not issues
    if result['outputs']['accepted']!=accepted or result['outputs']['issue_count']!=len(issues):
        raise StateStoreError('Proposal review outcome differs from the saved response.')
