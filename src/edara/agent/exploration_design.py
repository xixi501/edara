"""Joint-design rules and linked revisions for API research."""
from __future__ import annotations

import json
from typing import Mapping

from edara.errors import ArtifactValidationError
from .skill_contracts import canonical_sha256
from .research_memory import context_query
from .store_v2 import ObjectRef, StateStoreError
from .task_state import read_task_root


REVISION_SCHEMA = 'edara.proposal-linked-revision/v2'
PACKAGE_SCHEMA = 'edara.agent-proposal-package/v2'


def frozen_resources(view):
    config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
    return config.get('exploration', {}).get('resource_summary')


def linked_repair_inputs(inputs, previous):
    """Keep one complete body per artifact when correcting a failed revision.

    Only a complete replacement can stand in for the old scientific body.
    Null/incomplete replacements still need the original; original identities
    and source metadata always remain bound. This is a prompt projection only.
    """
    from .proposal_skills import (
        _HYPOTHESIS_MODEL_FIELDS,
        _METHOD_MODEL_FIELDS,
        _EXPERIMENT_MODEL_FIELDS,
    )
    projected = dict(inputs)
    if not isinstance(previous, dict):
        return projected
    for name, output, fields in (
            ('candidate', 'hypothesis', _HYPOTHESIS_MODEL_FIELDS),
            ('method', 'method', _METHOD_MODEL_FIELDS),
            ('experiment', 'experiment', _EXPERIMENT_MODEL_FIELDS)):
        replacement = previous.get(output)
        if _complete_revision_body(output, replacement, fields):
            original = inputs[name]
            projected[name] = dict(original_sha256=canonical_sha256(original),
                binding={k:v for k,v in original.items() if k not in fields},
                scientific_body_from='output_correction.previous_output.' + output)
    return projected


def _complete_revision_body(name, value, fields):
    """Return whether a proposed replacement is complete enough to bind once.

    The experiment contract has two optional routing fields that are a pair.
    A replacement with only one of them is incomplete and retains the original
    input. The response is still validated later; this predicate only controls
    prompt projection.
    """
    optional = {'execution_target', 'subject_api'} if name == 'experiment' else set()
    required = set(fields) - optional
    if not isinstance(value, Mapping) or not required <= set(value):
        return False
    actual = set(value)
    if name != 'experiment':
        # Source-bound candidate/method inputs must remain byte-for-byte stable;
        # only the exact model-field replacement can be linked safely.
        return actual == set(fields)
    present = actual & optional
    return actual <= required | optional and (not present or present == optional)


def linked_repair_output_projection(inputs, previous):
    """Keep repair deltas while avoiding a second copy of invalid full bodies."""
    if not isinstance(previous, dict):
        return previous
    projected = dict(previous)
    from .proposal_skills import (
        _HYPOTHESIS_MODEL_FIELDS, _METHOD_MODEL_FIELDS, _EXPERIMENT_MODEL_FIELDS,
    )
    for name, output, fields in (
            ('candidate', 'hypothesis', _HYPOTHESIS_MODEL_FIELDS),
            ('method', 'method', _METHOD_MODEL_FIELDS),
            ('experiment', 'experiment', _EXPERIMENT_MODEL_FIELDS)):
        replacement = previous.get(output)
        if _complete_revision_body(output, replacement, fields):
            continue
        original = inputs.get(name, {})
        if replacement is None:
            continue
        if not isinstance(replacement, Mapping) or not isinstance(original, Mapping):
            projected[output] = {'status': 'invalid_or_missing', 'value': _compact_revision_value(replacement, mapping_limit=2000)}
            continue
        changed = {
            key: _compact_revision_value(value, mapping_limit=2000)
            for key, value in replacement.items()
            if original.get(key) != value
        }
        projected[output] = {
            'status': 'incomplete_output',
            'present_fields': sorted(replacement),
            'missing_fields': sorted(set(fields) - set(replacement)),
            'changed_fields': changed,
        }
    return projected


def _compact_revision_value(value: object, *, mapping_limit: int | None = None) -> object:
    """Bound a model-input projection without changing the authoritative body."""
    if isinstance(value, str):
        if len(value) <= 4000:
            return value
        return {
            "type": "string",
            "length": len(value),
            "sha256": canonical_sha256(value),
            "head": value[:2000],
            "tail": value[-2000:],
            "truncated": True,
        }
    if isinstance(value, list):
        if len(value) <= 24:
            return [_compact_revision_value(item, mapping_limit=mapping_limit) for item in value]
        return {
            "type": "list",
            "length": len(value),
            "sha256": canonical_sha256(value),
            "head": [_compact_revision_value(item, mapping_limit=mapping_limit) for item in value[:8]],
            "tail": [_compact_revision_value(item, mapping_limit=mapping_limit) for item in value[-8:]],
            "truncated": True,
        }
    if isinstance(value, Mapping):
        compact = {
            str(key): _compact_revision_value(item, mapping_limit=mapping_limit)
            for key, item in value.items()
        }
        if mapping_limit is None or len(json.dumps(compact, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) <= mapping_limit:
            return compact
        return {
            'type': 'mapping',
            'length': len(value),
            'keys': sorted(str(key) for key in value),
            'sha256': canonical_sha256(value),
            'truncated': True,
        }
    return value


def linked_revision_projection(
    *,
    candidate: Mapping[str, object],
    method: Mapping[str, object],
    experiment: Mapping[str, object],
    issues,
    strategy,
) -> dict[str, object]:
    """Give the model the issue surface plus bounded previews of long bodies."""
    return {
        "candidate": _compact_revision_value(candidate),
        "method": _compact_revision_value(method),
        "experiment": _compact_revision_value(experiment),
        "issues": list(issues),
        "strategy": strategy,
    }


def native_policy_messages(state, policy_view):
    from .policy import policy_messages
    from .contracts import canonical_json_bytes
    system, prompt = policy_messages(policy_view)
    body = json.loads(prompt)
    from .condition_aware_proposal import composition_enabled
    if composition_enabled(state):
        body['targeted_evidence_instruction'] = (
            'For supplementation, identify the concrete atom or reviewed evidence need and the admission, '
            'candidate, or method decision new evidence could change. A new relation about another target, '
            'rewritten prose, or another receipt is not progress on that need. Missing counterevidence does '
            'not refute a direction; unresolved premises may enter the Proposal as explicit unknowns with '
            'discriminating validation. Use only offered checkpoints and bounded actions; returned evidence '
            'does not automatically close a review issue.')
    if any(a.get('evidence_need_schema') for a in policy_view['legal_actions']):
        from .policy_evidence_need import INSTRUCTION as need_instruction
        from .policy_evidence_need import INSTRUCTION_V2, SCHEMA_V2
        if any(a.get('evidence_need_schema') == SCHEMA_V2 for a in policy_view['legal_actions']):
            need_instruction = INSTRUCTION_V2
        body['evidence_need_instruction'] = need_instruction
    from .policy_evidence_need import feedback as request_feedback
    returns = request_feedback(state)
    if returns:
        body['research_request_returns'] = returns
    if any(a.get('result_action_intent_schema') for a in policy_view['legal_actions']):
        from .result_action_intent import INSTRUCTION as result_instruction
        body['result_action_intent_instruction'] = result_instruction
    if any(a.get('experiment_commitment_schema') for a in policy_view['legal_actions']):
        from .experiment_commitment import INSTRUCTION
        body['experiment_commitment_instruction'] = INSTRUCTION
    if any(a.get('direction_assessment_schema') for a in policy_view['legal_actions']):
        from .direction_feedback import INSTRUCTION as assessment_instruction
        body['direction_assessment_instruction'] = assessment_instruction
    from .direction_feedback import history
    feedback = history(state)
    if feedback:
        body['direction_feedback'] = feedback
    from .execution_preflight import current_preflight
    preflight = current_preflight(state)
    if preflight is not None:
        body['execution_preflight'] = preflight
    resources = frozen_resources(state)
    if resources is not None:
        body['available_resources'] = resources
    # Preserve user supplied references as leads in the Policy context. They
    # are explicitly unverified and never become Evidence merely by being
    # supplied; the research route must fetch and review them.
    leads = []
    for _, ref in state.references('inputs'):
        try:
            value = state.read_object(ref)
        except (ArtifactValidationError, StateStoreError, KeyError, TypeError, OSError):
            continue
        if isinstance(value, dict) and value.get('schema_version') == 'edara.research-topic-input/v3':
            leads.extend(value.get('references', []))
    if leads:
        body['user_reference_leads'] = leads
        body['reference_instruction'] = ('Treat these as unverified leads: choose whether to investigate them, '
            'but do not cite or promote them to evidence without an independent source receipt and review.')
    return system, canonical_json_bytes(body).decode().strip()


def validate_linked_revision(value):
    fields = {'schema_version', 'revision_id', 'base', 'revised', 'changes', 'responses', 'reason'}
    if not isinstance(value, Mapping) or set(value) != fields or value['schema_version'] != REVISION_SCHEMA:
        raise ArtifactValidationError('Linked design revision fields differ.')
    from .proposal_contracts import _sha, _text
    for group in ('base', 'revised'):
        if not isinstance(value[group], Mapping) or set(value[group]) != {'hypothesis', 'method', 'experiment'}:
            raise ArtifactValidationError('Linked revision must bind the whole design.')
        for digest in value[group].values():
            _sha(digest, 'Linked design reference')
    changes = value['changes']
    if (not isinstance(changes, list) or not changes or len(set(changes)) != len(changes)
            or any(x not in value['base'] for x in changes)
            or any(value['base'][x] == value['revised'][x] for x in changes)):
        raise ArtifactValidationError('Linked design changes are empty or inconsistent.')
    responses = value['responses']
    if not isinstance(responses, list) or not responses:
        raise ArtifactValidationError('Linked revision must respond to its review issues.')
    for row in responses:
        if not isinstance(row, Mapping) or set(row) != {'issue_id', 'response'}:
            raise ArtifactValidationError('Linked revision response fields differ.')
        _text(row['issue_id'], 'Original issue ID')
        _text(row['response'], 'Revision response')
    if len({r['issue_id'] for r in responses}) != len(responses):
        raise ArtifactValidationError('Linked revision repeats an issue response.')
    _text(value['reason'], 'Linked revision reason')
    body = {k: v for k, v in value.items() if k != 'revision_id'}
    if value['revision_id'] != 'proposal-linked-revision-' + canonical_sha256(body):
        raise ArtifactValidationError('Linked revision identity differs from its content.')
    return dict(value)


def revise_linked_design(*, candidate, method, experiment, payload, issues):
    """Validate every changed body and bind the entire chain before writing any part."""
    from .proposal_skills import (
        _HYPOTHESIS_MODEL_FIELDS,
        _METHOD_MODEL_FIELDS,
        _EXPERIMENT_MODEL_FIELDS,
        _EXPERIMENT_MODEL_OPTIONAL_FIELDS,
    )
    from .proposal_contracts import build_hypothesis_candidate, build_method_design, build_complete_experiment_plan, build_experiment_plan, EXPERIMENT_PLAN_SCHEMA
    if (not isinstance(payload, Mapping)
            or set(payload) != {'hypothesis', 'method', 'experiment', 'responses', 'reason'}):
        raise ArtifactValidationError('Linked revision requires complete changed scientific bodies.')
    base = {'hypothesis': candidate, 'method': method, 'experiment': experiment}
    fields = {'hypothesis': _HYPOTHESIS_MODEL_FIELDS, 'method': _METHOD_MODEL_FIELDS,
              'experiment': _EXPERIMENT_MODEL_FIELDS}
    for name in ('method','experiment'):
        if 'preparation_requirements' in base[name]:fields[name]=fields[name] | {'preparation_requirements'}
    changed = []
    replacements = {}
    for name, keys in fields.items():
        replacement = payload[name]
        if replacement is not None:
            if not isinstance(replacement, Mapping):
                raise ArtifactValidationError(f'Linked revision {name} scientific fields differ.')
            expected = keys
            # A linked revision may return only the scientific fields it
            # actually changes. Merge them onto the frozen base body so a
            # partial but valid revision is not rejected as malformed.
            provided = set(replacement)
            if not provided or provided - expected:
                raise ArtifactValidationError(
                    f'Linked revision {name} scientific fields differ; '
                    f'extra={sorted(provided - expected)}.'
                )
            original = {k: base[name][k] for k in keys if k in base[name]}
            normalized = {**original, **dict(replacement)}
            if normalized != original:
                changed.append(name)
            replacements[name] = normalized
    if not changed:
        raise ArtifactValidationError('Linked revision has no scientific changes.')
    responses = payload['responses']
    if (not isinstance(responses, list) or any(not isinstance(r, Mapping) or not isinstance(r.get('issue_id'),str) for r in responses)
            or {r.get('issue_id') for r in responses} != {i['issue_id'] for i in issues}):
        raise ArtifactValidationError('Linked revision must address the original issue set without inventing IDs.')
    revised = dict(base)
    if 'hypothesis' in changed:
        body = {k:v for k,v in candidate.items() if k not in {'candidate_id', 'schema_version'}}
        body.update(replacements['hypothesis'])
        body.update(revision=candidate['revision'] + 1, parent_candidate_id=candidate['candidate_id'],
                    trigger_reason='issue_bound_revision', status='revised')
        revised['hypothesis'] = build_hypothesis_candidate(**body)
    if 'method' in changed or 'hypothesis' in changed:
        body = {k:v for k,v in method.items() if k not in {'method_id', 'schema_version'}}
        if 'method' in changed:
            body.update(replacements['method'])
        body['candidate_sha256'] = canonical_sha256(revised['hypothesis'])
        revised['method'] = build_method_design(schema_version=method['schema_version'], **body)
    body = {k:v for k,v in experiment.items() if k not in {'plan_id', 'schema_version'}}
    if 'experiment' in changed:
        body.update(replacements['experiment'])
    if body.get('execution_target') == 'subject_api' and isinstance(body.get('subject_api'), dict):
        body['subject_api'] = {
            **body['subject_api'],
            'metrics': list(body.get('metrics', [])),
            'repetitions': body.get('repetitions'),
            'stop_conditions': list(body.get('stop_conditions', [])),
        }
    body.update(candidate_sha256=canonical_sha256(revised['hypothesis']),
                method_sha256=canonical_sha256(revised['method']))
    revised['experiment'] = (
        build_experiment_plan(**body)
        if experiment.get('schema_version') in {EXPERIMENT_PLAN_SCHEMA,'edara.experiment-plan/v2'}
        else build_complete_experiment_plan(**body)
    )
    body = dict(schema_version=REVISION_SCHEMA, base={k:canonical_sha256(v) for k,v in base.items()},
                revised={k:canonical_sha256(v) for k,v in revised.items()}, changes=changed,
                responses=responses, reason=payload['reason'])
    record = validate_linked_revision(dict(revision_id='proposal-linked-revision-' + canonical_sha256(body), **body))
    return record, revised


def validate_joint_package(value):
    from .proposal_contracts import _sha, _text
    refs = {'anchor_sha256', 'candidate_sha256', 'design_ledger_sha256', 'diagnostic_card_sha256',
            'evidence_view_sha256', 'experiment_plan_sha256', 'method_sha256'}
    if (not isinstance(value, Mapping) or set(value) != refs | {'schema_version', 'package_id', 'projection'}
            or value['schema_version'] != PACKAGE_SCHEMA):
        raise ArtifactValidationError('Joint Proposal package fields differ.')
    for name in refs:
        _sha(value[name], name)
    # Five independently valid 4096-character fields plus display labels.
    _text(value['projection'], 'Joint Proposal projection', limit=32768)
    body = {k:v for k,v in value.items() if k != 'package_id'}
    if value['package_id'] != 'agent-proposal-' + canonical_sha256(body):
        raise ArtifactValidationError('Joint Proposal package identity differs.')
    return dict(value)


def project_joint_package(skill, call):
    from . import proposal_contracts as c
    from .proposal_skills import _validate_design_chain, _validate_bound_reviewer_receipt, _design_review_binding
    inputs = call['inputs']
    def read(key, validator):
        return validator(skill.workspace.read_json(inputs[key]))
    anchor = read('anchor_sha256', c.validate_problem_anchor)
    candidate = read('candidate_sha256', c.validate_hypothesis_candidate)
    method = read('method_sha256', c.validate_method_design)
    experiment = read('experiment_plan_sha256', c.validate_experiment_plan)
    card = read('execution_card_sha256', c.validate_execution_card)
    view = read('evidence_view_sha256', c.validate_proposal_evidence_view)
    ledger = read('design_ledger_sha256', c.validate_proposal_issue_ledger)
    if view['schema_version'] not in {
        c.PROPOSAL_EVIDENCE_VIEW_V2_SCHEMA,
        c.PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA,
        c.PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA, "edara.proposal-evidence-view/v5",
    }:
        raise ArtifactValidationError('Joint package is restricted to exploratory material.')
    _validate_design_chain(candidate=candidate, method=method, experiment=experiment, evidence_view=view)
    c.validate_proposal_role_identities(proposer_identity=ledger['proposer_identity'],
                                       reviewer_identity=ledger['reviewer_identity'])
    _validate_bound_reviewer_receipt(skill.workspace, ledger['reviewer_receipt_sha256'], ledger['reviewer_identity'])
    if (ledger['issues'] or ledger['candidate_sha256'] != canonical_sha256(candidate)
            or ledger['review_sha256'] != _design_review_binding(
                proposer_identity=ledger['proposer_identity'], reviewer_identity=ledger['reviewer_identity'],
                reviewer_receipt_sha256=ledger['reviewer_receipt_sha256'], issues=ledger['issues'],
                candidate=candidate, method=method, experiment=experiment, evidence_view=view)
            or anchor['evidence_view_sha256'] != canonical_sha256(view)):
        raise ArtifactValidationError('Joint package lacks a clean review of its complete current design.')
    for key in ('candidate_sha256', 'method_sha256', 'experiment_plan_sha256', 'evidence_view_sha256'):
        if card[key] != inputs[key]:
            raise ArtifactValidationError('Joint package card and reviewed design differ.')
    body = dict(schema_version=PACKAGE_SCHEMA,
        **{k:v for k,v in inputs.items() if k != 'execution_card_sha256'},
        diagnostic_card_sha256=inputs['execution_card_sha256'],
        projection='\n'.join((f"Question: {anchor['research_question']}",
            f"Local hypothesis: {candidate['mechanism']}", f"Method: {method['mechanism']}",
            f"Diagnostic: {experiment['claim']}", f"Decision: {card['decision_rules']['supports']}")))
    package = validate_joint_package(dict(package_id='agent-proposal-' + canonical_sha256(body), **body))
    ref = skill.workspace.write_json(package)
    return skill._complete(call, reason='jointly_reviewed_proposal_projected',
        outputs={'proposal_package_sha256': ref['sha256']}, artifacts=[ref['sha256']], outcome='positive')


def validate_linked_execution(view, execution, batch):
    """Derive committed linked outputs again from the saved Proposer response."""
    from .proposal_skills import DESIGN_REVISE_CAPABILITY
    from .research_workspace_v2 import ResearchArtifactReadView
    from .model_transport import read_provider_delivery, provider_response_content
    from .model_budget_state import read_model_authorization
    from edara.llm.client import parse_json_response
    from .store_v2 import StateStoreError
    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
    call, result = prepared['invocation'], execution['skill_result']
    if (call['capability_id'] != DESIGN_REVISE_CAPABILITY or prepared['skill_spec']['skill_version'] != 'v2'
            or result['status'] != 'completed'):
        return
    workspace = ResearchArtifactReadView(view, staged_refs=tuple(r for r in batch.audit_refs if r.kind == 'research_artifact'))
    inputs = call['inputs']
    originals = {name:workspace.read_json(inputs[key]) for name,key in (
        ('candidate','candidate_sha256'), ('method','method_sha256'), ('experiment','experiment_plan_sha256'))}
    ledger = workspace.read_json(inputs['ledger_sha256'])
    issues = [i for i in ledger['issues'] if i['status'] == 'open']
    calls = []
    from .output_context import consumed_calls, scientific_prompt
    managed = consumed_calls(view)
    from .model_recovery import active_calls
    for key, record in active_calls(view):
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        if request['operation_id'].startswith(call['invocation_id'] + ':model:') and key not in managed:
            calls.append((record, request))
    if len(calls) != 1 or calls[0][0]['phase'] != 'received':
        raise StateStoreError('Linked revision requires one unconsumed saved Proposer response.')
    record, request = calls[0]
    if request['model_identity'] != read_model_authorization(view)['roles']['proposer']['identity']:
        raise StateStoreError('Linked revision belongs to another model role.')
    prompt = json.loads(scientific_prompt(view, request).split('\n<output_correction>\n',1)[0])
    strategy = {0:'narrow_hypothesis',1:'revise_method',2:'revise_experiment'}[inputs['strategy_code']]
    expected_inputs = linked_revision_projection(
        candidate=originals['candidate'],
        method=originals['method'],
        experiment=originals['experiment'],
        issues=issues,
        strategy=strategy,
    )
    from .output_feedback import repair_feedback, previous_output
    feedback = repair_feedback(view, call)
    if feedback is not None and feedback['field'] is None:
        expected_inputs = linked_repair_inputs(expected_inputs, previous_output(view, feedback))
    if (prompt['operation'] != 'revise_linked_design'
            or prompt['inputs'] != expected_inputs
            or prompt.get('resource_summary') != frozen_resources(view)):
        raise StateStoreError('Linked revision request differs from its original materials and issues.')
    response, _ = read_provider_delivery(view.read_blob(ObjectRef.parse(record['response_ref'])),
        model_id=request['model_identity']['model_id'], usage=record['usage'], view=view)
    payload, _ = parse_json_response(provider_response_content(response))
    revision, revised = revise_linked_design(**originals, payload=payload, issues=issues)
    expected = dict(revision_sha256=canonical_sha256(revision), ledger_sha256=inputs['ledger_sha256'],
        revised_candidate_sha256=canonical_sha256(revised['hypothesis']),
        revised_method_sha256=canonical_sha256(revised['method']),
        revised_experiment_sha256=canonical_sha256(revised['experiment']))
    if result['outputs'] != expected:
        raise StateStoreError('Linked design outputs differ from the saved Proposer response.')
