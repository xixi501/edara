"""Bind scientific Proposal verdicts to the actual independent model response."""
import json
from edara.llm.client import parse_json_response
from . import proposal_contracts as contracts
from .model_transport import read_provider_delivery, provider_response_content
from .model_budget_state import read_model_authorization
from .proposal_model_ports import _REVIEWER_SYSTEM, proposal_review_evidence_view
from .proposal_skills import HYPOTHESIS_REVIEW_CAPABILITY, DESIGN_REVIEW_CAPABILITY
from .research_workspace_v2 import ResearchArtifactReadView
from .research_memory import context_query
from .store_v2 import ObjectRef, StateStoreError


def validate_proposal_review_response(view, execution, batch):
    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
    call,result = prepared['invocation'],execution['skill_result']
    hypothesis = call['capability_id']==HYPOTHESIS_REVIEW_CAPABILITY
    if call['capability_id'] not in {HYPOTHESIS_REVIEW_CAPABILITY,DESIGN_REVIEW_CAPABILITY}:
        return
    if result['status'] != 'completed':
        return
    workspace = ResearchArtifactReadView(view,staged_refs=tuple(r for r in batch.audit_refs if r.kind=='research_artifact'))
    calls=[]
    for _,ref in view.references('model_calls'):
        record=view.read_object(ref)
        request=view.read_object(ObjectRef.parse(record['request_ref']))
        if request['operation_id'].startswith(call['invocation_id']+':model:'):
            calls.append((record,request))
    if len(calls)!=1 or calls[0][0]['phase']!='received':
        raise StateStoreError('Proposal review lacks one saved independent response.')
    record,request=calls[0]
    response,_=read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
        model_id=request['model_identity']['model_id'],usage=record['usage'], view=view)
    payload,_=parse_json_response(provider_response_content(response))
    query=context_query(request)
    prompt=json.loads(query.split('\n<output_correction>\n',1)[0])
    inputs={'candidate':workspace.read_json(call['inputs']['candidate_sha256']),
            'evidence_view':workspace.read_json(call['inputs']['evidence_view_sha256'])}
    if not hypothesis:
        inputs.update(method=workspace.read_json(call['inputs']['method_sha256']),
                      experiment=workspace.read_json(call['inputs']['experiment_plan_sha256']))
    request_inputs = dict(inputs, evidence_view=proposal_review_evidence_view(
        inputs['evidence_view'], design=not hypothesis))
    if (request['messages'][0]['content']!=_REVIEWER_SYSTEM or prompt['inputs']!=request_inputs
            or prompt['operation']!=('review_hypothesis' if hypothesis else 'review_design')):
        raise StateStoreError('Proposal review request differs from its bound candidate and sources.')
    roles=read_model_authorization(view)['roles']
    reviewer=roles['scientific_reviewer']['identity'];proposer=roles['proposer']['identity']
    if request['model_identity']!=reviewer:
        raise StateStoreError('Proposal reviewer differs from its frozen role.')
    output_name='review_sha256' if hypothesis else 'ledger_sha256'
    actual=workspace.read_json(result['outputs'][output_name])
    if (set(payload)!=({'verdict','issues'} if hypothesis else {'issues'})
            or not isinstance(payload['issues'],list)):
        raise StateStoreError('Proposal raw review has an invalid response shape.')
    issues=[contracts.build_proposal_issue_from_finding(finding,
        candidate_sha256=call['inputs']['candidate_sha256'],
        allowed_rules=sorted(contracts.PROPOSAL_HYPOTHESIS_REVIEW_RULES) if hypothesis else None)
        for finding in payload['issues']]
    receipt_sha=actual['reviewer_receipt_sha256']
    if receipt_sha not in result['output_artifact_sha256']:
        raise StateStoreError('Proposal reviewer receipt is not its own execution output.')
    if hypothesis:
        issues=[{k:issue[k] for k in ('rule_id','failure_class','target_paths','evidence_ids','message')} for issue in issues]
        expected=contracts.build_hypothesis_review(candidate_sha256=call['inputs']['candidate_sha256'],
            evidence_view_sha256=call['inputs']['evidence_view_sha256'],proposer_identity=proposer,
            reviewer_identity=reviewer,reviewer_receipt_sha256=receipt_sha,verdict=payload['verdict'],issues=issues)
    else:
        review_sha=contracts.build_proposal_design_review_binding(proposer_identity=proposer,reviewer_identity=reviewer,
            reviewer_receipt_sha256=receipt_sha,issues=issues,candidate=inputs['candidate'],method=inputs['method'],
            experiment_plan=inputs['experiment'],evidence_view=inputs['evidence_view'])
        expected=contracts.build_proposal_issue_ledger(candidate_sha256=call['inputs']['candidate_sha256'],
            review_sha256=review_sha,proposer_identity=proposer,reviewer_identity=reviewer,
            reviewer_receipt_sha256=receipt_sha,issues=issues)
    if actual!=expected:
        raise StateStoreError('Proposal verdict differs from its original independent response.')
    accepted=payload['verdict']=='accepted' if hypothesis else not issues
    if result['outputs']['accepted']!=accepted or result['outputs']['issue_count']!=len(issues):
        raise StateStoreError('Proposal review outcome differs from the saved response.')
