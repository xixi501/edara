"""Read-only, exact source binding for formally authorized Proposal repair."""
from __future__ import annotations

from copy import deepcopy
import json

from .store_v2 import ObjectRef, StateStoreError
from .skill_contracts import canonical_sha256 as digest

SCHEMA = 'edara.proposal-repair-seed/v1'
SCHEMA_V2 = 'edara.proposal-repair-seed/v2'
SCHEMA_V3 = 'edara.proposal-repair-seed/v3'
SCHEMA_V4 = 'edara.proposal-repair-seed/v4'
SCHEMA_V5 = 'edara.proposal-repair-seed/v5'
RESPONSE_SEED = 'edara.proposal-repair-seed/v6'


def build_response_seed(view, invocation_id, recovery):
    """Bind a complete prior draft to the unfinished four-stage responsibility."""
    from .output_composition import normalized_output
    from .output_context import scientific_prompt
    operations = {'proposal.hypothesis.select': 'compare_hypotheses',
        'proposal.method.design': 'design_method', 'proposal.experiment.design': 'design_research_plan',
        'proposal.design.review': 'review_research_proposal'}
    if not isinstance(recovery, dict) or set(recovery) != {'source_call_id', 'diagnostic_questions'}:
        raise StateStoreError('Response recovery requires an explicit saved call and diagnostic questions.')
    prepared = view.get('skill_invocations', invocation_id)
    current = prepared['invocation']
    operation = operations.get(current['capability_id'])
    if operation is None:
        raise StateStoreError('Response recovery is outside the four registered stages.')
    call = view.get('model_calls', recovery['source_call_id'])
    if call is None or call['phase'] not in {'received', 'committed'}:
        raise StateStoreError('Response recovery requires a complete received source call.')
    request = view.read_object(ObjectRef.parse(call['request_ref']))
    original_id = request['operation_id'].split(':model:', 1)[0]
    original = view.get('skill_invocations', original_id)
    if (original is None or original['invocation']['inputs'] != current['inputs']
            or original['invocation']['capability_id'] != current['capability_id']):
        raise StateStoreError('Saved response is from different scientific inputs or responsibility.')
    body = json.loads(scientific_prompt(view, request).split('\n<output_correction>', 1)[0])
    if body.get('operation') != operation:
        raise StateStoreError('Saved response operation differs from its recovery.')
    payload, normalization = normalized_output(view, recovery['source_call_id'], operation)
    if not isinstance(payload, dict):
        raise StateStoreError('Response recovery has no complete object draft.')
    questions = recovery['diagnostic_questions']
    if not isinstance(questions, list) or not questions or len(questions) > 12:
        raise StateStoreError('Response recovery needs one bounded set of diagnostic questions.')
    for question in questions:
        if (not isinstance(question, dict) or set(question) != {'question', 'source_refs'}
                or not isinstance(question['question'], str) or not question['question'].strip()
                or not isinstance(question['source_refs'], list) or not question['source_refs']):
            raise StateStoreError('Diagnostic questions need concrete text and allowed source references.')
        for source in question['source_refs']:
            ref = ObjectRef.parse(source)
            if ref.sha256 not in current['inputs'].values():
                raise StateStoreError('Diagnostic question refers outside the original scientific inputs.')
            view.read_object(ref)
    return dict(schema_version=RESPONSE_SEED, source_invocation_id=invocation_id,
        source_invocation_ref=view.reference('skill_invocations', invocation_id).as_dict(),
        operation=operation, original_inputs_sha256=digest(current['inputs']),
        source_call_id=recovery['source_call_id'], request_ref=call['request_ref'],
        response_ref=call['response_ref'], payload_sha256=digest(payload),
        normalization=normalization, diagnostic_questions=deepcopy(questions))


def response_seed_input(view, seed):
    from .output_composition import raw_payload, verify_normalization
    if seed.get('schema_version') != RESPONSE_SEED:
        raise StateStoreError('This is not an explicit response draft seed.')
    payload = (raw_payload(view, seed['source_call_id']) if seed['normalization'] is None
        else verify_normalization(view, seed['normalization']))
    if digest(payload) != seed['payload_sha256']:
        raise StateStoreError('Saved unvalidated draft changed.')
    return dict(draft=payload, diagnostic_questions=deepcopy(seed['diagnostic_questions']),
        instruction='This is an UNVALIDATED historical draft and development feedback, not Evidence or an accepted verdict. '
        'Reassess the complete original materials independently. Check each question against its sources; '
        'do not assume the question is correct or preserve a predetermined winner.')


def validate_seed(seed):
    readable = isinstance(seed, dict) and seed.get('schema_version') == SCHEMA_V5
    full = readable or isinstance(seed, dict) and seed.get('schema_version') == SCHEMA_V4
    normalized = full or isinstance(seed, dict) and seed.get('schema_version') == SCHEMA_V3
    development = normalized or isinstance(seed, dict) and seed.get('schema_version') == SCHEMA_V2
    fields = {'schema_version', 'source_invocation_id', 'source_invocation_ref',
        'source_skill_version', 'target_skill_version', 'operation', 'original_inputs_sha256',
        'source_root_sha256', 'entries', 'counts', 'extra_attempts'}
    if normalized:
        fields.add('normalizations')
    if development:
        from .research_work_policy import validate, validate_progress
        fields.add('work_policy')
        validate(seed['work_policy'])
    if not isinstance(seed, dict) or set(seed) != fields or seed['schema_version'] != (SCHEMA_V5 if readable else SCHEMA_V4 if full else SCHEMA_V3 if normalized else SCHEMA_V2 if development else SCHEMA):
        raise StateStoreError('Proposal repair seed fields differ.')
    if not isinstance(seed['entries'], list) or not seed['entries']:
        raise StateStoreError('Proposal repair seed has no preserved actual calls.')
    ObjectRef.parse(seed['source_invocation_ref'])
    counts, coverage_counts, ids, extra = {}, {}, set(), 0
    for ordinal, entry in enumerate(seed['entries']):
        row = entry['row']
        if development and 'work_progress' in row:
            validate_progress(row['work_progress'])
        if (row['ordinal'] != ordinal or row['call_id'] in ids or type(row['attempt']) is not int
                or row['attempt'] < 1 or ('work_progress' not in row or not development) and row['attempt'] > 3):
            raise StateStoreError('Proposal repair seed repeats or reorders a call.')
        ids.add(row['call_id'])
        node = row.get('accounting_owner', row['node_id'])
        purpose = row.get('purpose', 'part')
        role = row.get('role', 'proposer')
        if (purpose not in {'part', 'dependency_declaration', 'dependency_coverage'}
                or role != ('scientific_reviewer' if purpose == 'dependency_coverage' else 'proposer')
                or node != (row['node_id'] if purpose == 'part' else 'execution')):
            raise StateStoreError('Proposal repair seed changes a role or accounting owner.')
        if purpose == 'dependency_coverage':
            if row['attempt'] != coverage_counts.get(row['node_id'], 0) + 1:
                raise StateStoreError('Proposal repair seed resets a coverage counter.')
            coverage_counts[row['node_id']] = row['attempt']
        if role == 'proposer':
            if row['attempt'] != counts.get(node, 0) + 1:
                raise StateStoreError('Proposal repair seed resets a leaf counter.')
            counts[node] = row['attempt']
        expected_extra = row.get('purpose', 'part') != 'part' or row['attempt'] > 1 or row['parent_id'] is not None
        if row['extra'] != expected_extra or row['receipt_sha256'] != digest(entry['receipt']):
            raise StateStoreError('Proposal repair seed changes a receipt or recovery counter.')
        extra += int(expected_extra)
        for name in ('draft_ref', 'request_ref', 'response_ref'):
            ObjectRef.parse(entry[name])
    if counts != seed['counts'] or extra != seed['extra_attempts'] or (not development and extra > 12):
        raise StateStoreError('Proposal repair seed recovery totals differ.')
    if normalized:
        from .proposal_dependency_format import validate_adaptations
        validate_adaptations(seed)
    return seed


def build_repair_seed(view, invocation_id, *, target_spec):
    """Derive a seed from the original journal, never from externally supplied rows."""
    from .output_context import scientific_prompt
    from .proposal_drafts import validate as validate_draft, validate_v2, validate_v3, SCHEMA_V3 as DRAFT_SCHEMA_V3
    from .proposal_part_contract import validate_part, VERSION_V2, PartContractError
    from .proposal_parts_v5 import decode_inputs
    from .model_transport import read_provider_delivery, provider_response_content, research_request_sha256
    from edara.llm.client import parse_json_response
    import hashlib

    prepared = view.get('skill_invocations', invocation_id)
    ref = view.reference('skill_invocations', invocation_id)
    if prepared is None or ref is None:
        raise StateStoreError('Proposal repair source invocation is unavailable.')
    call = prepared['invocation']
    source_version = prepared['skill_spec']['skill_version']
    target_version = target_spec['skill_version']
    capability = call['capability_id']
    readable_target = (capability, target_version) in {('proposal.experiment.design','v16'), ('proposal.design.revise','v12')}
    full_target = readable_target or (capability, target_version) in {('proposal.experiment.design','v15'), ('proposal.design.revise','v11')}
    normalized_target = full_target or (capability, target_version) in {('proposal.experiment.design','v14'), ('proposal.design.revise','v10')}
    normalized_source = (capability, source_version) in {('proposal.experiment.design','v14'), ('proposal.design.revise','v10'), ('proposal.experiment.design','v15'), ('proposal.design.revise','v11')}
    development = normalized_target or target_version in {'v13', 'v9'}
    v6_target = development or target_version in {'v12', 'v8'}
    modern_source = normalized_source or source_version in {'v12', 'v8', 'v13', 'v9'}
    owned_source = modern_source or source_version in {'v11', 'v7'}
    allowed = {'proposal.experiment.design': ({'v10', 'v11', 'v12'} if v6_target else {'v10', 'v11'}, 'v12' if v6_target else 'v11', 'design_experiment'),
        'proposal.design.revise': ({'v6', 'v7', 'v8'} if v6_target else {'v6', 'v7'}, 'v8' if v6_target else 'v7', 'revise_linked_design')}
    if development:
        allowed = {'proposal.experiment.design': ({'v10','v11','v12','v13'}, 'v13', 'design_experiment'),
            'proposal.design.revise': ({'v6','v7','v8','v9'}, 'v9', 'revise_linked_design')}
    if normalized_target:
        allowed = {'proposal.experiment.design': ({'v10','v11','v12','v13','v14'}, 'v14', 'design_experiment'),
            'proposal.design.revise': ({'v6','v7','v8','v9','v10'}, 'v10', 'revise_linked_design')}
    if full_target:
        allowed = {'proposal.experiment.design': ({'v10','v11','v12','v13','v14','v15'}, 'v15', 'design_experiment'),
            'proposal.design.revise': ({'v6','v7','v8','v9','v10','v11'}, 'v11', 'revise_linked_design')}
    if readable_target:
        allowed = {'proposal.experiment.design': ({'v10','v11','v12','v13','v14','v15'}, 'v16', 'design_experiment'),
            'proposal.design.revise': ({'v6','v7','v8','v9','v10','v11'}, 'v12', 'revise_linked_design')}
    if capability not in allowed or target_spec['capability_id'] != capability:
        raise StateStoreError('Proposal repair target capability differs.')
    old, current, operation = allowed[capability]
    if source_version not in old or target_version != current:
        raise StateStoreError('Proposal repair source/target versions are not compatible.')
    entries = []
    if owned_source:
        from .engineering_repair import seed_for_invocation
        inherited = seed_for_invocation(view, call)
        if inherited is not None:
            entries = deepcopy(validate_seed(inherited)['entries'])
    drafts = {}
    for key, draft_ref in view.references('proposal_drafts'):
        draft = view.read_object(draft_ref)
        if draft['invocation_id'] == invocation_id:
            (validate_v3 if draft['schema_version'] in {DRAFT_SCHEMA_V3, 'edara.proposal-local-draft/v4', 'edara.proposal-local-draft/v5', 'edara.proposal-local-draft/v6'} else validate_v2 if draft['schema_version'].endswith('/v2') else validate_draft)(draft)
            drafts.setdefault(draft['call_id'], []).append((draft_ref, draft))
    calls = []
    prefix = invocation_id + (':model:' if modern_source else ':model:proposer:')
    for key, call_ref in view.references('model_calls'):
        record = view.read_object(call_ref)
        request = view.read_object(ObjectRef.parse(record['request_ref']))
        op = request['operation_id']
        if op.startswith(prefix):
            suffix = op[len(prefix):].rsplit(':', 1)[-1]
            if not suffix.isdigit() or record['phase'] not in {'received', 'committed'}:
                raise StateStoreError('Proposal repair source has an unknown or incomplete call.')
            calls.append((int(suffix), key, record, request))
    if modern_source:
        calls.sort(key=lambda x: json.loads(scientific_prompt(view, x[3]))['inputs']['composition']['compound_ordinal'])
    else:
        calls.sort()
    if not modern_source and [x[0] for x in calls] != list(range(len(calls))):
        raise StateStoreError('Proposal repair source calls have missing ordinals.')
    original_hash = source_root = None
    for model_ordinal, call_id, record, request in calls:
        rows = drafts.get(call_id, [])
        base = [(r,d) for r,d in rows if d['status'] != 'invalidated']
        if len(base) != 1:
            raise StateStoreError('Proposal repair source lacks its unique original draft.')
        draft_ref, draft = base[0]
        invalidations = [(r,d) for r,d in rows if d['status'] == 'invalidated']
        if len(invalidations) > 1:
            raise StateStoreError('Proposal repair source has ambiguous invalidations.')
        latest_ref, latest = invalidations[0] if invalidations else (draft_ref, draft)
        body = json.loads(scientific_prompt(view, request))
        inputs = deepcopy(draft['authority_inputs']) if draft['schema_version'] in {DRAFT_SCHEMA_V3, 'edara.proposal-local-draft/v4', 'edara.proposal-local-draft/v5', 'edara.proposal-local-draft/v6'} else decode_inputs(body['inputs'])
        if draft['schema_version'] in {DRAFT_SCHEMA_V3, 'edara.proposal-local-draft/v4', 'edara.proposal-local-draft/v5', 'edara.proposal-local-draft/v6'}:
            from .proposal_parts_v6 import projected_inputs
            if projected_inputs(inputs) != body['inputs']:
                raise StateStoreError('Proposal repair authority projection changed.')
        source = inputs['composition']
        expected_original = digest(inputs['original_inputs'])
        if original_hash not in {None, expected_original} or source_root not in {None, source['root_sha256']}:
            raise StateStoreError('Proposal repair source mixes scientific inputs or roots.')
        original_hash, source_root = expected_original, source['root_sha256']
        if digest(inputs['dependencies']) != draft['dependencies_sha256'] or digest(inputs.get('work')) != draft['work_sha256']:
            raise StateStoreError('Proposal repair source dependencies differ from its draft.')
        response_ref = ObjectRef.parse(record['response_ref'])
        raw, _ = read_provider_delivery(view.read_blob(response_ref),
            model_id=request['model_identity']['model_id'], usage=record['usage'], view=view)
        content = provider_response_content(raw, allow_incomplete=True)
        try:
            parsed, _ = parse_json_response(content)
            parsed = parsed if isinstance(parsed, dict) else None
        except ValueError:
            parsed = None
        truncated = raw['choices'][0].get('finish_reason') == 'length'
        if truncated:
            parsed = None
        receipt = view.read_linked_object(draft_ref, 'receipt_ref')
        if (receipt['request_sha256'] != research_request_sha256(request['model_identity'], request['messages'])
                or receipt['response_sha256'] != hashlib.sha256(content.encode()).hexdigest()):
            raise StateStoreError('Proposal repair source receipt differs from its actual delivery.')
        if (capability, source_version) in {('proposal.experiment.design','v10'), ('proposal.design.revise','v6')}:
            if parsed != draft['candidate']:
                raise StateStoreError('Proposal repair source candidate differs from its complete response.')
            diagnostic = None
            if parsed is not None:
                try:
                    validate_part(draft['node_id'], parsed, inputs['dependencies'], work=inputs.get('work'),
                        contract_version=VERSION_V2)
                except PartContractError as exc:
                    diagnostic = str(exc)
                    if any(issue not in draft['diagnostics'] for issue in exc.issues):
                        raise StateStoreError('Proposal repair source omitted a field diagnostic.')
            status = 'truncated' if truncated else 'completed' if draft['status'] == 'validated' else 'invalid'
            prior = next((e for e in reversed(entries) if e['row']['node_id'] == draft['node_id']), None)
            requested = 32768
            if prior:
                requested = prior['row']['requested_max_tokens']
                if prior['row']['status'] == 'truncated':
                    requested = min(requested * 2, 131072)
            row = dict(ordinal=len(entries), node_id=draft['node_id'], attempt=draft['attempt'],
                parent_id=source['parent_id'], dependencies_sha256=draft['dependencies_sha256'],
                requested_max_tokens=requested, actual_max_tokens=request['parameters']['max_tokens'],
                call_id=call_id, receipt_sha256=digest(receipt),
                payload_sha256=draft['candidate_sha256'], status=status,
                error='provider_output_truncated' if truncated else diagnostic if status == 'invalid' else None,
                extra=draft['attempt'] > 1 or source['parent_id'] is not None)
        else:
            if parsed != draft['raw_output']:
                raise StateStoreError('Proposal repair source raw output differs.')
            if draft['schema_version'] in {DRAFT_SCHEMA_V3, 'edara.proposal-local-draft/v4', 'edara.proposal-local-draft/v5', 'edara.proposal-local-draft/v6'}:
                from .proposal_parts_v6 import materialize_response
            else:
                from .proposal_parts_v5 import materialize_response
            if draft['status'] == 'validated':
                authored, payload = materialize_response(draft['node_id'], parsed, inputs)
                if authored != draft['authored_candidate'] or payload != draft['candidate']:
                    raise StateStoreError('Proposal repair source assembly differs.')
            row = deepcopy(draft['attempt_row'])
            if row['ordinal'] != len(entries) or row['model_ordinal'] != model_ordinal:
                raise StateStoreError('Proposal repair source compound ordinal differs.')
        candidate = latest['candidate'] if latest['candidate'] is not None else (
            inputs['field_repair']['base_candidate'] if inputs.get('field_repair') else parsed)
        entries.append(dict(draft_ref=latest_ref.as_dict(), request_ref=record['request_ref'],
            response_ref=response_ref.as_dict(), row=row, receipt=receipt,
            dependencies=inputs['dependencies'], work=inputs.get('work'), candidate=candidate,
            reusable=latest['status'] == 'validated', source_contract_version=latest['contract_version'], diagnostics=deepcopy(latest['diagnostics']),
            error_history=deepcopy(latest['error_history']), field_repair=deepcopy(inputs.get('field_repair')),
            **({'authority_inputs': deepcopy(inputs)} if draft['schema_version'] in {DRAFT_SCHEMA_V3, 'edara.proposal-local-draft/v4', 'edara.proposal-local-draft/v5', 'edara.proposal-local-draft/v6'} else {})))
    if not calls:
        if not development or not entries:
            raise StateStoreError('Proposal repair source has no actual calls to inherit.')
        original_hash = inherited['original_inputs_sha256']
        source_root = inherited['source_root_sha256']
    counts = {}
    for entry in entries:
        if entry['row'].get('role', 'proposer') == 'proposer':
            counts[entry['row'].get('accounting_owner', entry['row']['node_id'])] = entry['row']['attempt']
    from .research_work_policy import POLICY, FULL_POLICY
    from .proposal_dependency_format import adaptations
    return validate_adaptation(dict(schema_version=SCHEMA_V5 if readable_target else SCHEMA_V4 if full_target else SCHEMA_V3 if normalized_target else SCHEMA_V2 if development else SCHEMA,
        **({'normalizations': adaptations(entries)} if normalized_target else {}),
        **({'work_policy': deepcopy(FULL_POLICY if full_target else POLICY)} if development else {}), source_invocation_id=invocation_id,
        source_invocation_ref=ref.as_dict(), source_skill_version=source_version,
        target_skill_version=target_version, operation=operation, original_inputs_sha256=original_hash,
        source_root_sha256=source_root, entries=entries, counts=counts,
        extra_attempts=sum(int(e['row']['extra']) for e in entries)))


def inherited_receipt_hashes(seed):
    return {entry['row']['receipt_sha256'] for entry in validate_seed(seed)['entries']}


def dependency_rebinding(entry):
    """Return the recorded new dependency identity for a stale accepted part."""
    issues = entry['diagnostics']
    if entry['reusable'] or not any(issue.get('kind') == 'dependency' for issue in issues):
        return None
    if (len(issues) != 1 or issues[0].get('code') != 'dependency_changed'
            or issues[0].get('path') != '/'
            or issues[0].get('owner') != entry['row']['node_id'].split('/')[0]
            or entry['row']['status'] != 'completed' or entry['candidate'] is None):
        raise StateStoreError('Inherited dependency invalidation is not source bound.')
    target = issues[0].get('new_dependencies_sha256')
    if (not isinstance(target, str) or len(target) != 64
            or any(c not in '0123456789abcdef' for c in target)
            or target == digest(entry['dependencies'])):
        raise StateStoreError('Inherited dependency invalidation lacks its distinct new binding.')
    return target


def validate_adaptation(seed):
    """Prove target compatibility before publication; invalid parts stay invalid."""
    from .proposal_part_contract import (authoring_projection, materialize_part, field_repair_plan)
    validate_seed(seed)
    for entry in seed['entries']:
        row, candidate = entry['row'], entry['candidate']
        node = row['node_id']
        if any(issue.get('kind') == 'scientific_revision' for issue in entry['diagnostics']):
            raise StateStoreError('Scientific revision cannot be resumed as an engineering repair.')
        if row.get('purpose', 'part') != 'part':
            if entry['reusable']:
                from .proposal_parts_v6 import materialize_response
                _, rebuilt = materialize_response(node, candidate, entry['authority_inputs'])
                if rebuilt != candidate:
                    raise StateStoreError('Inherited dependency evidence changed.')
            continue
        if entry['reusable'] or dependency_rebinding(entry):
            authored = authoring_projection(node, candidate)
            materialized = materialize_part(node, authored, entry['dependencies'], work=entry['work'])
            if materialized != candidate:
                raise StateStoreError('Inherited part changes under the new authoring representation.')
        elif candidate is not None and not entry.get('field_repair'):
            legacy = entry['source_contract_version'] == 'edara.proposal-part-contract/v2'
            confirmation = (legacy and node.split('/')[0] == 'analysis'
                and any(i['code'] == 'frozen_binding' for i in entry['diagnostics']))
            if confirmation and (
                    candidate.get('analysis_plan', {}).get('schema_version') != 'edara.api-analysis-plan/v2'
                    or not entry['diagnostics']
                    or any(i['code'] != 'frozen_binding'
                        or i['path'] not in {'/analysis_plan/unit_of_analysis', '/measurements'}
                        or i['owner'] != 'analysis' or i['kind'] != 'structural'
                        for i in entry['diagnostics'])):
                raise StateStoreError('Legacy analysis requires a compatible explicit frozen-binding repair.')
            field_repair_plan(node, candidate, entry['diagnostics'], source_call_id=row['call_id'],
                dependencies=entry['dependencies'], work=entry['work'],
                inherited_confirmation=confirmation, materialized_base=legacy or row['status'] == 'completed')
    return seed
