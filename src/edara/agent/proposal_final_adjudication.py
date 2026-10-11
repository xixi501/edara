"""Prospective finite dialogue and independent source-bound final adjudication."""
from copy import deepcopy
import json
from . import review_semantics as previous, proposal_review_staged as staged
from . import proposal_review_readable as readable
from .output_feedback import ModelOutputError
from .proposal_review_v3 import _exact, _text
from .skill_contracts import canonical_sha256 as digest

CONTRACT = 'edara.staged-review-output/v3'
SCHEMA = 'edara.proposal-review-dossier/v12'
IMPLEMENTATION = 'proposal-review/v14'
CONTEXT_SCHEMA = 'edara.scientific-dialogue-context/v1'
MAX_ROUNDS = 3


def validate_context(value):
    from .store_v2 import StateStoreError
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'max_rounds', 'mode',
            'completed_rounds', 'reason', 'issues', 'exchanges', 'early_adjudications'}
            or value['schema_version'] != CONTEXT_SCHEMA or value['max_rounds'] != MAX_ROUNDS
            or value['mode'] not in {'initial', 'adjudication'}
            or type(value['completed_rounds']) is not int or value['completed_rounds'] < 0
            or not isinstance(value['reason'], str) or not value['reason'].strip()
            or any(not isinstance(value[k], list) for k in ('issues', 'exchanges', 'early_adjudications'))):
        raise StateStoreError('Final Review dialogue context differs from its versioned contract.')
    return deepcopy(value)


def validate_unit(payload, inputs, phase):
    return previous.validate_unit(payload, inputs, phase)


def findings(inputs, units):
    rows = {r['finding_id']: dict(source_refs=r['source_refs'], issue=r['issue'],
        disposition='stage_dispositions') for r in staged.stage_findings(units)}
    for r in readable.packet(inputs)[0]['previous_findings']:
        rows[r['finding_id']] = dict(source_refs=r['source_ids'], issue=r['finding'],
            disposition='finding_dispositions')
    for field, disposition in [('limitations', 'limitation_dispositions'), ('comments', 'comment_dispositions')]:
        for r in previous.limitation_findings(units, field):
            rows[r['finding_id']] = dict(source_refs=r['source_refs'], issue=None, disposition=disposition)
    return rows


def validate_final(payload, inputs, units):
    fields = ('assessments', 'issues', 'finding_dispositions', 'stage_dispositions',
        'limitation_dispositions', 'comment_dispositions', 'final_limitations')
    _exact(payload, fields, 'Final Review requires its explicit sourced limitations and all dispositions.')
    previous.validate_final({k: v for k, v in payload.items() if k != 'final_limitations'}, inputs, units)
    rows = payload['final_limitations']; originals = findings(inputs, units); seen = set()
    definitions=inputs.get('scientific_definitions')
    author_claims=None if definitions is None else {claim for row in definitions
        for claim in row['definition']['allowed_claims']}
    if not isinstance(rows, list):
        raise ModelOutputError('final_limitations must be a list.')
    for row in rows:
        _exact(row, ('finding_id', 'statement', 'source_refs', 'allowed_claims'), 'Invalid independent final limitation.')
        _text(row['statement']); readable._references(row['source_refs'], inputs)
        if not any(readable._specific_reference(inputs, p) for p in row['source_refs']):
            raise ModelOutputError('A final limitation needs concrete scientific source fields.')
        claims = row['allowed_claims']
        if not isinstance(claims, list) or not claims or any(not isinstance(c, str) or not c.strip() for c in claims):
            raise ModelOutputError('A final limitation must specify the nonempty allowed claims.')
        if author_claims is not None and not set(claims)<=author_claims:
            raise ModelOutputError('Final limitations must reference the author-defined allowed claims; they cannot invent or silently narrow a claim.')
        if len(set(claims)) != len(claims):
            raise ModelOutputError('Duplicate allowed claims.')
        for claim in claims: _text(claim)
        key = row['finding_id']
        if key is not None:
            if not isinstance(key, str) or key not in originals:
                raise ModelOutputError('A final limitation refers to an unknown original finding.')
            original = originals[key]
            if not set(original['source_refs']) <= set(row['source_refs']):
                raise ModelOutputError('A final limitation lost the original finding sources.')
            if original['issue'] is not None and original['issue'].get('rule_id') == 'hard_blocker':
                raise ModelOutputError('A hard blocker cannot become a nonblocking limitation.')
            disposition = next(d for d in payload[original['disposition']] if d['finding_id'] == key)
            if disposition['status'] != 'resolved' or disposition['issue_indexes']:
                raise ModelOutputError('A limitation cannot silently discharge an unresolved original finding.')
        identity = digest(row)
        if identity in seen: raise ModelOutputError('Duplicate final limitation.')
        seen.add(identity)
    preflight = inputs.get('execution_preflight')
    if not payload['issues'] and isinstance(preflight, dict) and preflight.get('issues'):
        raise ModelOutputError('Final Review cannot waive deterministic execution or budget blockers.')
    return deepcopy(payload)


def messages(inputs, phase, units=None, feedback=None, *, dialogue_context):
    validate_context(dialogue_context)
    message = previous.messages(inputs, phase, units, feedback)
    body = json.loads(message['prompt'])
    body['output_contract_version'] = CONTRACT
    body['inputs']['review_composition']['implementation'] = IMPLEMENTATION
    body['inputs']['review_composition']['root_sha256'] = digest(dict(
        implementation=IMPLEMENTATION, frozen_inputs=inputs, dialogue_context=dialogue_context))
    # Fresh requests contain original materials and formal records, never another model's private reasoning.
    body['inputs']['scientific_dialogue'] = deepcopy(dialogue_context)
    if phase == 'final':
        text = dict(type='string', minLength=1)
        row = dict(finding_id=dict(anyOf=[text, dict(type='null')]), statement=text,
            source_refs=dict(type='array', items=dict(type='string', pattern='^/'), minItems=1, uniqueItems=True),
            allowed_claims=dict(type='array', items=text, minItems=1, uniqueItems=True))
        shape = dict(type='array', items=dict(type='object', properties=row, required=list(row),
            additionalProperties=False))
        body['output_schema']['properties']['final_limitations'] = shape
        body['output_schema']['required'].append('final_limitations')
        body['contract']['final_limitations'] = shape
        body['inputs']['limitation_finding_catalog'] = findings(inputs, units)
        body['instruction'] = body['instruction'].replace(
            'stage_dispositions, limitation_dispositions, comment_dispositions.',
            'stage_dispositions, limitation_dispositions, comment_dispositions, final_limitations.')
        body['instruction'] += (
            ' Return final_limitations even when empty. Independently discovered nonblocking limitations may '
            'use finding_id=null, with concrete sources and explicit allowed_claims. A limitation involving '
            'an existing finding must cite its finding_id and all original sources, with a justified resolved '
            'disposition. It cannot remove or disguise a blocker. Numerical, source, budget and execution '
            'validation remain mandatory. The final whole Review remains your independent scientific decision; '
            'Policy choices, elapsed rounds and an author explanation are not approval. When scientific_definitions '
            'are present, allowed_claims must quote its exact author-defined claims. Approval must support every '
            'retained author claim; a limitation appendix cannot silently replace or narrow those claims. '
            'If narrowing is scientifically necessary, keep the required author revision in issues.')
        if dialogue_context['mode'] == 'adjudication':
            body['instruction'] += (
                ' This is the terminal scientific adjudication for the supplied dialogue. Reach a final '
                'source-grounded disposition now: retain unresolved blockers in issues, or resolve them with '
                'specific grounds and only genuinely nonblocking allowed-claim limitations. Do not approve '
                'because the dialogue budget is exhausted. A rejection stops this unchanged design.')
    message['prompt'] = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return message


def material_signature(view, inputs):
    from .scientific_action_progress import signature
    bindings = {k: inputs[k] for k in ('candidate_sha256', 'method_sha256', 'experiment_plan_sha256', 'evidence_view_sha256') if k in inputs}
    value = signature(view, 'proposal.design.review', bindings)
    for key in ('candidate_sha256', 'method_sha256', 'experiment_plan_sha256'):
        row = value['materials'].get(key)
        if isinstance(row, dict):
            for field in ('parent_candidate_id', 'revision', 'trigger_reason', 'status', 'plan_id', 'derivation'):
                row.pop(field, None)
    return digest(value)


def _history(view):
    from .execution_state import read_skill_executions
    return read_skill_executions(view)


def _dossier(view, execution):
    result = execution['skill_result']
    for sha in result.get('output_artifact_sha256', []):
        ref = view.reference('research_artifacts', sha)
        if ref is not None and ref.object_schema in {SCHEMA, 'edara.proposal-review-dossier/v13'}:
            return view.read_object(ref)
    return None


def terminal_review(view, inputs, *, history=None):
    """A final rejection is durable; a different wrapper never reopens the same science."""
    current = material_signature(view, inputs)
    for execution in reversed(_history(view) if history is None else history):
        call, result = execution['skill_invocation'], execution['skill_result']
        if call['capability_id'] != 'proposal.design.review' or result['status'] != 'completed':
            continue
        dossier = _dossier(view, execution)
        if (dossier is not None and dossier['dialogue_context']['mode'] == 'adjudication'
                and dossier['final_response']['issues']
                and material_signature(view, call['inputs']) == current):
            return dict(source_invocation_id=call['invocation_id'], action_signature_sha256=current,
                reason='The independent final Reviewer rejected this unchanged scientific design.')
    return None


def dialogue_state(view, inputs):
    """Count actual completed Reviewer/author pairs; delivery failures never count."""
    history = _history(view); by_ledger = {}; exchanges = []; used = set(); last_terminal = None
    for execution in history:
        call, result = execution['skill_invocation'], execution['skill_result']
        if result['status'] != 'completed': continue
        if call['capability_id'] == 'proposal.design.review':
            by_ledger[result['outputs']['ledger_sha256']] = execution
            dossier = _dossier(view, execution)
            if dossier is not None and dossier['dialogue_context']['mode'] == 'adjudication':
                last_terminal = execution
        if call['capability_id'] != 'proposal.design.revise': continue
        ledger_sha = call['inputs']['ledger_sha256']; review = by_ledger.get(ledger_sha)
        if review is None or review['skill_invocation']['invocation_id'] in used: continue
        ledger = view.get('research_artifacts', ledger_sha)
        revision = view.get('research_artifacts', result['outputs']['revision_sha256'])
        issues = [i for i in ledger['issues'] if i['status'] == 'open']
        if not issues: continue
        if not set(i['issue_id'] for i in issues) <= {r['issue_id'] for r in revision['responses']}:
            continue
        used.add(review['skill_invocation']['invocation_id'])
        revised = dict(candidate_sha256=result['outputs']['revised_candidate_sha256'],
            method_sha256=result['outputs']['revised_method_sha256'],
            experiment_plan_sha256=result['outputs']['revised_experiment_sha256'],
            evidence_view_sha256=call['inputs']['evidence_view_sha256'])
        exchanges.append(dict(review_invocation_id=review['skill_invocation']['invocation_id'],
            author_invocation_id=call['invocation_id'], source_state_ref=call['source_state_ref'],
            ledger_sha256=ledger_sha, revision_sha256=result['outputs']['revision_sha256'],
            issues=deepcopy(issues), responses=deepcopy(revision['responses']),
            material_signature_before=material_signature(view, review['skill_invocation']['inputs']),
            material_signature_after=material_signature(view, revised)))
    # New scientific material after a terminal judgment may open a new dialogue, retaining its origin.
    if last_terminal is not None:
        boundary = last_terminal['skill_invocation']['source_state_ref']['sequence']
        exchanges = [e for e in exchanges if e['source_state_ref']['sequence'] > boundary]
    count = len(exchanges)
    no_progress = bool(exchanges) and exchanges[-1]['material_signature_before'] == exchanges[-1]['material_signature_after']
    terminal = terminal_review(view, inputs, history=history)
    mode = 'adjudication' if terminal or no_progress or count >= MAX_ROUNDS else 'initial'
    reason = ('unchanged_terminal_rejection' if terminal else 'no_scientific_progress' if no_progress
        else 'three_completed_exchanges' if count >= MAX_ROUNDS else 'independent_review_after_author_response')
    issues=deepcopy(exchanges[-1]['issues']) if exchanges else []
    if last_terminal is not None:
        prior=last_terminal['skill_invocation'];dossier=_dossier(view,last_terminal)
        reason += '; prior_terminal=' + prior['invocation_id']
        if not issues:
            issues=deepcopy(dossier['final_response']['issues'])
        exchanges.insert(0,dict(kind='prior_terminal',review_invocation_id=prior['invocation_id'],
            source_state_ref=prior['source_state_ref'],inputs=deepcopy(prior['inputs']),
            final_response=deepcopy(dossier['final_response']),reopening=dict(
                prior_material_signature=material_signature(view,prior['inputs']),
                current_material_signature=material_signature(view,inputs),
                scientific_material_changed=material_signature(view,prior['inputs'])!=material_signature(view,inputs))))
    return dict(completed_rounds=count, mode=mode, reason=reason,issues=issues,exchanges=exchanges)


def allowed_terminal_review(view, inputs):
    """One final Review may reconsider a no-progress response; its rejection cannot loop."""
    state=dialogue_state(view, inputs)
    return state['mode']=='adjudication' and not state['reason'].startswith('unchanged_terminal_rejection')
