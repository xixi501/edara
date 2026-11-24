"""Bounded corrections of unpublished drafts using the existing R2 ledger.

The original operation is never retried or overwritten. A correction is a new
paid child operation, not an equivalent interpretation or a scientific vote.
"""
from __future__ import annotations

import json
from copy import deepcopy

from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from .context import require_job, job_scope
from .operations import OperationService
from .output_contract import AUTHOR_DRAFT_KINDS, OutputContract, OutputIssue, decode_output, strict_equal, _declared, _errors, _project
from .service import RuntimeService
from .read_scope import memoized_read
from .store import canonical, digest, now, row, rows, has_table, transaction

PROTOCOL = "output-correction/v1"
REQUEST_PROTOCOL = "output-correction/v2"
RAW_REQUEST_PROTOCOL = "output-correction/v3"
COMPLETION_REQUEST_PROTOCOL = "output-correction/v4"
DELTA_COMPLETION_PROTOCOL = "output-correction/v5"
REVIEW_COMPLETION_PROTOCOL = "output-correction/v6"
AUTO_REVIEW_PROTOCOL = "output-correction/v7"
REVIEW_PROTOCOLS = {REVIEW_COMPLETION_PROTOCOL, AUTO_REVIEW_PROTOCOL}
REVIEW_COMPLETION_AUTHORITY = "core-review-completion/v1"
REVIEW_COMPLETION_FIELD = "core_review_completion_authorization"
COMPLETION_TRANSPORT_FIELD = "core_completion_transport"
DELTA_COMPLETION_TRANSPORT = "missing-items/v1"
COMPLETION_AUTHORITY = "core-item-completion/v1"
COMPLETION_FIELD = "core_completion_authorization"
COMPLETION_CAPACITY_FIELD = "core_completion_capacity"
COMPLETION_PROFILE_FIELD = "core_completion_model_config"
COMPLETION_CAPACITY_PROTOCOL = "core-completion-output-cap/v1"
SYSTEM = """Correct only the authorized unpublished output identified in this packet.
Return the complete corrected JSON object matching output_schema, without commentary.
Respect locked_fields, the original task, materials, scope and scientific obligations.
For policy_task keep the exact offer_id; correct its task, never change the selected action.
For author_draft complete the original delegated draft, including missing scientific fields,
using only its supplied materials. Do not invent evidence, change the task or approve your draft.
Preserve nonempty unknown content: do not silently discard it to pass validation.
This is a new recorded draft. It is not a Review, permission to publish or scientific acceptance."""
SOURCE_SYSTEM = SYSTEM + "\nFor source_draft correct only the unpublished source relation draft. Each atom_id and statement_id must come from its own typed input list; the earlier draft is untrusted. Do not invent endpoints or treat the correction as source-fidelity or scientific approval."
SOURCE_SELECTION_SYSTEM = SYSTEM + "\nFor source_draft correct only the unpublished source selection. Every hit_id and section_id must come from its own typed input list. Cover exactly the identities required by the schema; read limits do not reduce a screening task's candidate set. The earlier draft is untrusted. Do not invent references or treat the correction as source-fidelity or scientific approval."
COMPARISON_SYSTEM = SYSTEM + "\nCorrect only representation of the original candidate comparison. Preserve existing judgments and their meaning; use only the original candidates and references. Missing information may remain unknown. Do not strengthen novelty claims or grant scientific eligibility."
PREPARATION_SYSTEM = SYSTEM + "\nFor preparation_task preserve a locked action and the exact Plan/tool scope. Correct only the original preparation step; do not run tools, add authority, or invent readiness receipts."
COMPLETION_SYSTEM = SYSTEM + "\nFor item_completion, every prefixItems const is a previously captured scientific item and must be reproduced exactly, in the same order. Add only the missing candidate items at the end. Do not reclassify, reword, remove or reorder existing judgments. Completion does not grant Core or stage acceptance."
DELTA_COMPLETION_SYSTEM = """Complete only the missing candidate judgments identified in this frozen packet.
Return only the missing items, in missing_candidate_ids order, matching output_schema.
The complete original task and candidate materials remain available for scientific context.
Previously captured judgments are immutable and will be merged by the system, not regenerated.
Do not return existing candidate items, invent sources, or claim Core or stage acceptance.
This is one recorded completion, not an independent Review or permission to publish."""
RAW_AUTHOR_SYSTEM = SYSTEM + "\nA captured_text output is the complete received text, not an accepted JSON interpretation. Resolve its field ownership using the original authoring task; preserve its scientific information without inventing evidence. Your answer is a new author draft, never a content-equivalent local recovery."


def _system(contract, protocol=None):
    if protocol in REVIEW_PROTOCOLS:
        from ..policy.core_review_completion import SYSTEM as review_system
        return review_system
    if protocol == DELTA_COMPLETION_PROTOCOL:
        return DELTA_COMPLETION_SYSTEM
    if protocol == COMPLETION_REQUEST_PROTOCOL:
        return COMPLETION_SYSTEM
    if protocol == RAW_REQUEST_PROTOCOL:
        return RAW_AUTHOR_SYSTEM
    if contract.correction_policy and contract.correction_policy.mode == 'candidate_comparison':
        return COMPARISON_SYSTEM
    if contract.correction_policy and contract.correction_policy.mode == 'source_draft':
        return SOURCE_SELECTION_SYSTEM if contract.role in {'atom_evidence_screen', 'atom_evidence_sections'} else SOURCE_SYSTEM
    return PREPARATION_SYSTEM if contract.correction_policy and contract.correction_policy.mode == 'preparation_task' else SYSTEM


def _raw_author(contract, *, conn=None, operation=None):
    from .output_contract import SOURCE_DRAFT_ROLES
    if contract.correction_policy is None:
        return False
    if ((contract.correction_policy.mode == 'author_draft'
         and contract.role in {'policy_author_' + kind for kind in AUTHOR_DRAFT_KINDS})
        or (contract.correction_policy.mode == 'source_draft' and contract.role in SOURCE_DRAFT_ROLES)
        or (contract.correction_policy.mode == 'candidate_comparison' and contract.role == 'research_candidate_comparator')):
        return True
    if contract.correction_policy.mode == 'policy_task' and contract.role == 'policy_selection' and conn is not None and operation is not None:
        from .shape_recovery import prose_adaptation_enabled
        return prose_adaptation_enabled(conn, operation)
    return False


def _captured_text(conn, operation_id):
    """Verify received bytes without selecting any possible JSON interpretation."""
    operations = OperationService(conn)
    operation = operations.get(operation_id)
    captured = operations.captured_response(operation_id)
    processing = operation.get('original_processing')
    if (captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled'
            or not processing or processing['raw_id'] != captured['raw_id']
            or processing['status'] != 'invalid' or processing['error_code'] != 'model_json_shape'):
        raise FrameworkError('output_correction_incomplete', 'Raw author correction requires a settled complete JSON-shape failure')
    return {**{key:value for key,value in captured.items() if key not in {'content','finish_reason'}},
            'result':captured['content'], 'source_format':'captured_text',
            'processing_id':processing['processing_id']}


def _project_source(proof, contract):
    return proof['result'] if proof.get('source_format') == 'captured_text' else _project(proof['result'], contract)[0]


def _previous_output(conn, operation_id, contract, *, protocol=RAW_REQUEST_PROTOCOL):
    if protocol == PROTOCOL:
        return OperationService(conn).saved_result(operation_id)['result']
    try:
        return _payload_projection(conn, operation_id)
    except FrameworkError as error:
        if protocol != RAW_REQUEST_PROTOCOL or not _raw_author(contract, conn=conn, operation=OperationService(conn).get(operation_id)) or error.code != 'operation_not_processed':
            raise
        return _captured_text(conn, operation_id)['result']


def _request_protocol(proof, previous):
    if (proof.get('completion_authority') or {}).get('protocol') == REVIEW_COMPLETION_AUTHORITY:
        return AUTO_REVIEW_PROTOCOL if proof['completion_authority'].get('automatic') else REVIEW_COMPLETION_PROTOCOL
    if proof.get('completion_authority'):
        return (DELTA_COMPLETION_PROTOCOL if proof['completion_authority'].get('transport') == DELTA_COMPLETION_TRANSPORT
                else COMPLETION_REQUEST_PROTOCOL)
    return RAW_REQUEST_PROTOCOL if proof.get('source_format') == 'captured_text' or isinstance(previous, str) else REQUEST_PROTOCOL


def _completion_basis(conn, operation_id):
    """Derive a missing-item obligation from immutable captured evidence only."""
    operations = OperationService(conn)
    op = operations.get(operation_id)
    if not op or not op['request'].get('output_contract'):
        raise FrameworkError('output_completion_unbound','An original frozen output contract is required')
    contract = OutputContract.model_validate(op['request']['output_contract'])
    if contract.role != 'topic_paper_selection' or contract.correction_policy is not None:
        raise FrameworkError('output_completion_forbidden','Explicit completion is limited to unpublished paper-selection items without original correction authority')
    captured = operations.captured_response(operation_id)
    if captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled':
        raise FrameworkError('output_completion_incomplete','Completion requires a complete settled original response')
    proof = operations.saved_result(operation_id)
    value, _, _ = _project(proof['result'], contract)
    if not isinstance(value,dict) or set(value) != {'items'} or not isinstance(value['items'],list):
        raise FrameworkError('output_completion_unbound','Only a known item collection may be completed')
    from ..policy.topic_core_contracts import binding, PaperChoice
    packet = json.loads(op['request']['user'])
    binding(packet)
    if packet.get('kind') != 'paper_selection':
        raise FrameworkError('output_completion_unbound','Completion must retain the exact paper-selection packet')
    candidates = packet['review_packet']['artifact']['candidates']
    expected = [x['candidate_id'] for x in candidates]
    actual = [PaperChoice.model_validate(x).candidate_id for x in value['items']]
    if len(expected) != len(set(expected)) or len(actual) != len(set(actual)) or not set(actual) <= set(expected):
        raise FrameworkError('output_completion_unbound','Unknown or duplicate items cannot acquire missing-item authority')
    missing = [x for x in expected if x not in set(actual)]
    if not missing:
        raise FrameworkError('output_completion_not_needed','A complete judgment must not be resampled')
    original_config = row(conn,'SELECT config_json FROM execution_state WHERE execution_id=?',(op['execution_id'],))
    config = json.loads(original_config['config_json']) if original_config else {}
    if not packet.get('round_id') or packet['round_id'] != config.get('round_id'):
        raise FrameworkError('output_completion_unbound','The original operation must belong to its explicit research round')
    authority = {'protocol':COMPLETION_AUTHORITY,'origin_operation_id':operation_id,
        'request_hash':op['request_hash'],'raw_id':captured['raw_id'],'raw_hash':captured['raw_hash'],
        'original_contract_sha256':digest(op['request']['output_contract']),
        'round_id':packet['round_id'],'preserved_items_sha256':digest(value['items']),
        'missing_candidate_ids':missing,'max_attempts':1}
    return op, contract, proof, value, authority, config


def build_core_completion_authorization(conn, operation_id):
    """Read-only draft of exact authority; no execution, slot or money is created."""
    return _completion_basis(conn,operation_id)[4]


def build_core_review_completion_authorization(conn, operation_id):
    """Read-only authority for missing independent Core Review checks only."""
    from ..policy.core_review_completion import build_authorization
    return build_authorization(conn, operation_id)


def validate_core_review_completion_authorization(conn, command, config, *, source='human', require_active=True):
    from ..policy.core_review_completion import completion_basis
    from ..policy import research_rounds
    authority = config.get(REVIEW_COMPLETION_FIELD)
    if (not isinstance(authority, dict) or command.get('kind') != 'output_correction'
            or source not in {'human', 'cli'} or any(config.get(key) is not None for key in
                (COMPLETION_FIELD, COMPLETION_TRANSPORT_FIELD, COMPLETION_CAPACITY_FIELD, COMPLETION_PROFILE_FIELD))):
        raise FrameworkError('review_completion_authority_invalid', 'Use the dedicated Core Review completion authority without draft permissions')
    operation_id = authority.get('origin_operation_id')
    basis = completion_basis(conn, operation_id)
    expected = basis['authority']
    if (not strict_equal(authority, expected) or command.get('origin_operation_id') != operation_id
            or config.get('round_id') != expected['round_id']
            or config.get('mode') != basis['origin_config'].get('mode')
            or config.get('mode') not in {'fake', 'live'} or research_rounds.get(conn, expected['round_id']) is None):
        raise FrameworkError('review_completion_authority_invalid', 'Core Review completion must bind its exact response, missing checks, round and mode')
    if require_active and research_rounds.active_id(conn) != expected['round_id']:
        raise FrameworkError('research_round_inactive', 'Historical rounds cannot dispatch missing Review checks')
    return expected


def _review_completion_diagnostics(basis):
    return {'stage': 'consumer', 'classification': 'missing_review_checks',
            'missing_check_count': len(basis['missing_checks']),
            'missing_checks_sha256': digest(basis['missing_checks'])}


def core_review_completion_preflight(conn, operation_id, *, authorization=None, completion_execution_id=None, automatic=False):
    """Quote a complete ReviewPacket without creating an execution, slot or request."""
    from ..policy.core_review_completion import completion_basis, AUTOMATIC_AUTHORITY
    basis = completion_basis(conn, operation_id)
    expected = basis['authority']
    if authorization is not None and not strict_equal(authorization, expected):
        raise FrameworkError('review_completion_authority_invalid', 'Preflight must retain the exact missing-check authority')
    if _history(conn, operation_id):
        return correction_preview(conn, operation_id, completion_execution_id=completion_execution_id)
    draft = completion_execution_id is None
    authority = ({'protocol': REVIEW_COMPLETION_AUTHORITY, 'execution_id': 'exec-'+'0'*32,
                  'config_sha256': '0'*64, 'authorization': expected} if draft else
                 core_completion_authority(conn, completion_execution_id, operation_id))
    if draft and automatic:
        from .model_recovery import DEFAULT_REVIEW
        authority.update(automatic=True,recovery_policy_sha256=digest(DEFAULT_REVIEW),
            authorization={**expected,'protocol':AUTOMATIC_AUTHORITY,'max_attempts':2})
    contract = _completion_contract(conn, operation_id, authority)
    proof = {**basis['origin_receipt'], 'completion_authority': authority, 'review_completion_basis': basis}
    quoted = _preview_quote(conn, basis['operation'], contract, proof, {}, [], 0,
                            consumer_diagnostics=_review_completion_diagnostics(basis))
    return {**quoted, 'authorization': authority['authorization'], 'authority_is_draft': draft,
            'execution_or_slot_created': False, 'missing_check_count': len(basis['missing_checks']),
            'scientific_qualification': 'not_granted', 'real_model_calls': 0}


def _completion_profile(operation, capacity=None):
    """A child-only reduction; every other frozen profile field stays exact."""
    from ..domain.live import ModelProfile
    original = ModelProfile.model_validate(operation['profile'])
    if capacity is None:
        return original
    maximum = capacity.get('max_output_tokens') if isinstance(capacity,dict) else None
    if (not isinstance(capacity,dict) or set(capacity) != {'protocol','origin_profile_sha256','max_output_tokens'}
            or capacity.get('protocol') != COMPLETION_CAPACITY_PROTOCOL
            or capacity.get('origin_profile_sha256') != digest(operation['profile'])
            or type(maximum) is not int or type(original.max_output_tokens) is not int
            or not 1 <= maximum <= original.max_output_tokens):
        raise FrameworkError('output_completion_capacity_invalid','Only a positive reduction of the original output ceiling is authorized')
    return original.model_copy(update={'max_output_tokens':maximum})


def captured_capacity_failure(conn, operation):
    """A complete rejection is evidence for a smaller child, never a resend.

    Reuse the original correction slots and child-profile reduction. No token
    estimate, input trimming, new attempt allowance or fee release is implied.
    """
    import base64
    from ..providers.live import _provider_context_rejection
    if not operation or not operation.get('raw'):
        return None
    raw = operation['raw']
    response = json.loads(raw['raw_json'])
    processing = operation.get('original_processing') or operation.get('processing') or {}
    attempt = next((a for a in operation['attempts'] if a['number'] == raw['attempt_number']), {})
    if (response.get('status_code') not in {400, 413, 422}
            or attempt.get('transport_status') != 'response_captured'
            or processing.get('error_code') != 'model_context_exceeded'
            or processing.get('raw_id') != raw['raw_id'] or processing.get('result_json') is not None
            or digest(response) != raw['raw_hash']
            or response.get('request_fingerprint') != operation['prepared']['request_fingerprint']):
        return None
    body = json.loads(base64.b64decode(response['body_base64'], validate=True))
    if (not _provider_context_rejection(body)
            or any(body.get(k) for k in ('choices', 'output', 'content', 'candidates'))):
        return None
    return {'operation_id': operation['operation_id'], 'raw_id': raw['raw_id'], 'raw_hash': raw['raw_hash'],
            'request_hash': operation['request_hash'], 'output_limit': operation['prepared']['output_limit']}


def validate_core_completion_authorization(conn, command, config, *, source='human', require_active=True):
    authority = config.get(COMPLETION_FIELD)
    if config.get(COMPLETION_TRANSPORT_FIELD) not in {None, DELTA_COMPLETION_TRANSPORT}:
        raise FrameworkError('output_completion_authority_invalid','Unknown frozen completion transport')
    if not isinstance(authority,dict) or command.get('kind') != 'output_correction' or source not in {'human','cli'}:
        raise FrameworkError('output_completion_authority_invalid','Use the explicit human-authorized R2 output-correction entrypoint')
    operation_id = authority.get('origin_operation_id')
    op, _, _, _, expected, original_config = _completion_basis(conn,operation_id)
    capacity = config.get(COMPLETION_CAPACITY_FIELD)
    if capacity is not None or config.get(COMPLETION_PROFILE_FIELD) is not None:
        effective = _completion_profile(op,capacity)
        if (capacity is None or config.get(COMPLETION_TRANSPORT_FIELD) != DELTA_COMPLETION_TRANSPORT
                or config.get(COMPLETION_PROFILE_FIELD) != effective.model_dump(mode='json')):
            raise FrameworkError('output_completion_capacity_invalid','Freeze the exact reduced child profile alongside its output-ceiling authority')
    from ..policy import research_rounds
    if (authority != expected or command.get('origin_operation_id') != operation_id
            or config.get('round_id') != expected['round_id'] or config.get('mode') != original_config.get('mode')
            or config.get('mode') not in {'fake','live'} or research_rounds.get(conn,expected['round_id']) is None):
        raise FrameworkError('output_completion_authority_invalid','Completion must retain its exact original response, round and mode')
    if require_active and research_rounds.active_id(conn) != expected['round_id']:
        raise FrameworkError('research_round_inactive','Historical rounds cannot dispatch a completion')
    return expected


def core_completion_authority(conn, execution_id, operation_id):
    saved = row(conn,'SELECT s.config_json,s.config_sha256,s.source,j.payload FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id WHERE s.execution_id=?',(execution_id,))
    if not saved:
        raise FrameworkError('output_completion_authority_invalid','The authorizing execution is missing')
    config = json.loads(saved['config_json']);command = json.loads(saved['payload'])
    if digest(config) != saved['config_sha256']:
        raise FrameworkError('output_completion_authority_invalid','The authorizing frozen configuration changed')
    if config.get(REVIEW_COMPLETION_FIELD) is None and config.get(COMPLETION_FIELD) is None:
        from .model_recovery import execution_policy
        from ..policy.core_review_completion import completion_basis, AUTOMATIC_AUTHORITY
        policy = execution_policy(conn,execution_id,config).get('core_review_completion')
        if command.get('kind') != 'policy' or policy != {'enabled':True,'max_rounds':2}:
            raise FrameworkError('output_correction_forbidden','Automatic Core Review completion needs its frozen Policy authority')
        basis=completion_basis(conn,operation_id)
        if config.get('round_id') != basis['authority']['round_id']:
            raise FrameworkError('review_completion_authority_invalid','Automatic completion belongs to its original research round')
        return {'protocol':REVIEW_COMPLETION_AUTHORITY,'execution_id':execution_id,'config_sha256':saved['config_sha256'],
                'authorization':{**basis['authority'],'protocol':AUTOMATIC_AUTHORITY,'max_attempts':2},
                'automatic':True,'recovery_policy_sha256':digest(policy)}
    review = config.get(REVIEW_COMPLETION_FIELD) is not None
    validate = validate_core_review_completion_authorization if review else validate_core_completion_authorization
    authority = validate(conn,command,config,source=saved['source'],require_active=False)
    if authority['origin_operation_id'] != operation_id:
        raise FrameworkError('output_completion_authority_invalid','The authorization belongs to another output')
    return {'protocol':REVIEW_COMPLETION_AUTHORITY if review else COMPLETION_AUTHORITY,'execution_id':execution_id,
            'config_sha256':saved['config_sha256'],'authorization':authority,
            **({'transport':config[COMPLETION_TRANSPORT_FIELD]} if config.get(COMPLETION_TRANSPORT_FIELD) else {}),
            **({'capacity':config[COMPLETION_CAPACITY_FIELD]} if config.get(COMPLETION_CAPACITY_FIELD) else {})}


def _completion_authority(conn, operation_id, execution_id=None):
    history = _history(conn,operation_id)
    # A field repair consumes a slot, but grants no missing-check authority.
    # Subsequent independent completion keeps its own frozen Policy authority.
    completion_history = []
    for number, command in history:
        calls = _slot_operations(conn, json.loads(command['result_json'])['job_id'])
        material = (json.loads(OperationService(conn).get(calls[0]['operation_id'])['request']['user'])
                    if len(calls) == 1 else {})
        if material.get('mode') != 'schema_repair':
            completion_history.append((number, command))
    history = completion_history
    if history:
        refs = [core_completion_authority(conn,json.loads(command['result_json'])['execution_id'],operation_id)
                for _,command in history]
        if any(value != refs[0] for value in refs):
            raise FrameworkError('output_completion_authority_invalid','Original completion slots must keep one frozen authority')
        return refs[0]
    if execution_id is None:
        from .context import current_context
        execution_id = (current_context(conn) or {}).get('execution_id')
    if not execution_id:
        raise FrameworkError('output_correction_forbidden','No original correction authority or explicit completion execution')
    return core_completion_authority(conn,execution_id,operation_id)


def _completion_contract(conn, operation_id, authority):
    if authority.get('protocol') == REVIEW_COMPLETION_AUTHORITY:
        from ..policy.core_review_completion import completion_basis
        basis = completion_basis(conn, operation_id)
        from ..policy.core_review_completion import AUTOMATIC_AUTHORITY
        expected=({**basis['authority'],'protocol':AUTOMATIC_AUTHORITY,'max_attempts':2}
                  if authority.get('automatic') else basis['authority'])
        if not strict_equal(authority['authorization'], expected):
            raise FrameworkError('review_completion_authority_invalid', 'The original Review or missing-check set changed')
        data = dict(basis['operation']['request']['output_contract'])
        data.update(version='structured-output/v2',
                    correction_policy={'version':'output-correction/v4' if authority.get('automatic') else 'output-correction/v3',
                                       'mode':'review_completion','max_attempts':expected['max_attempts']})
        return OutputContract.model_validate(data)
    _, original, _, value, expected, _ = _completion_basis(conn,operation_id)
    if authority['authorization'] != expected:
        raise FrameworkError('output_completion_authority_invalid','Completion inputs no longer match the frozen authorization')
    schema = original.model_dump(mode='json',by_alias=True)['schema']
    item_schema = deepcopy(schema['properties']['items']['items'])
    prefix = [{'const':deepcopy(item)} for item in value['items']]
    prefix.extend({'allOf':[deepcopy(item_schema),{'properties':{'candidate_id':{'const':identity}},'required':['candidate_id']}]} for identity in expected['missing_candidate_ids'])
    schema['properties']['items']={'type':'array','prefixItems':prefix,'items':False,'minItems':len(prefix),'maxItems':len(prefix)}
    data=original.model_dump(mode='json',by_alias=True)
    data.update(version='structured-output/v2',schema=schema,
                correction_policy={'version':'output-correction/v2','mode':'item_completion','max_attempts':1})
    return OutputContract.model_validate(data)


def _completion_transport_contract(contract):
    """Only missing items cross the wire; the complete const contract stays local."""
    data = contract.model_dump(mode='json', by_alias=True)
    array = data['schema']['properties']['items']
    missing = [deepcopy(item) for item in array['prefixItems'] if 'const' not in item]
    if not missing:
        raise FrameworkError('output_completion_not_needed','No missing scientific items may be resampled')
    data['schema']['properties']['items'] = {**array, 'prefixItems':missing,
                                           'minItems':len(missing),'maxItems':len(missing)}
    return OutputContract.model_validate(data)


def _completion_value(value, contract, proof, protocol):
    if protocol in REVIEW_PROTOCOLS:
        from ..policy.core_review_completion import completion_result
        basis = proof['review_completion_basis']
        combined = completion_result(basis['original_report'], value, basis)
        return combined, {'protocol': REVIEW_COMPLETION_AUTHORITY,
                          'source_raw_id':proof['raw_id'], 'source_raw_hash':proof['raw_hash'],
                          'preserved_report_sha256':basis['original_report_sha256'],
                          'missing_checks_sha256':digest(basis['missing_checks']),
                          'supplement_sha256':digest(value), 'combined_sha256':digest(combined)}
    if protocol != DELTA_COMPLETION_PROTOCOL:
        return value, None
    delta = decode_output(value, _completion_transport_contract(contract))['payload']
    original = _project_source(proof, contract)
    combined = {'items':deepcopy(original['items']) + deepcopy(delta['items'])}
    combined = decode_output(combined, contract)['payload']
    return combined, {'protocol':DELTA_COMPLETION_TRANSPORT,
                      'source_raw_id':proof['raw_id'],'source_raw_hash':proof['raw_hash'],
                      'preserved_items_sha256':digest(original['items']),
                      'delta_sha256':digest(delta),'combined_sha256':digest(combined)}


def _completion_capacity(prepared, profile):
    """A conservative local bound, never a claim of a provider token count."""
    import base64
    wire_bytes = len(base64.b64decode(prepared.wire_base64))
    total = wire_bytes + 1024 + prepared.output_limit + profile.context_margin
    return {'status':'fits_conservative_wire_bound' if total <= profile.context_window else 'unverified_capacity',
            'wire_bytes':wire_bytes,'input_bound_kind':'wire_bytes_plus_1024',
            'output_limit':prepared.output_limit,'context_margin':profile.context_margin,
            'total_bound':total,'context_window':profile.context_window,
            'measured_input_tokens':None,'context_headroom':profile.context_window-total}


def core_completion_preflight(conn, operation_id, *, authorization=None,
                              transport=DELTA_COMPLETION_TRANSPORT, completion_execution_id=None, capacity=None):
    """Pure draft/frozen wire and quote check; never create an execution or slot."""
    op, original, proof, value, expected, _ = _completion_basis(conn,operation_id)
    if authorization is not None and authorization != expected:
        raise FrameworkError('output_completion_authority_invalid','Completion preview must bind the exact original response')
    if transport not in {None,DELTA_COMPLETION_TRANSPORT}:
        raise FrameworkError('output_completion_authority_invalid','Unknown proposed completion transport')
    if _history(conn,operation_id):
        return correction_preview(conn,operation_id,completion_execution_id=completion_execution_id)
    draft = completion_execution_id is None
    authority = ({'protocol':COMPLETION_AUTHORITY,'execution_id':'exec-'+'0'*32,
                  'config_sha256':'0'*64,'authorization':expected,
                  **({'transport':transport} if transport else {}),
                  **({'capacity':capacity} if capacity is not None else {})} if draft else
                 core_completion_authority(conn,completion_execution_id,operation_id))
    _completion_profile(op,authority.get('capacity'))
    if capacity is not None and authority.get('capacity') != capacity:
        raise FrameworkError('output_completion_capacity_invalid','Preview must retain the exact frozen child ceiling')
    if authority.get('transport') != transport:
        raise FrameworkError('output_completion_authority_invalid','The preview transport differs from the frozen execution')
    contract = _completion_contract(conn,operation_id,authority)
    proof = {**proof,'completion_authority':authority}
    quoted = _preview_quote(conn,op,contract,proof,{},[],0,consumer_diagnostics={
        'stage':'consumer','classification':'task_contract','code':'topic_core_contract_invalid',
        'message':'Selection must cover every frozen candidate exactly once','failures':[]})
    return {**quoted,'authorization':expected,'transport':transport,
            'authority_is_draft':draft,'execution_or_slot_created':False,
            'scientific_qualification':'not_granted','real_model_calls':0}


def build_core_completion_capacity(conn, operation_id, *, authorization=None):
    """Freeze a lower child ceiling from the complete final wire; zero sends."""
    op = OperationService(conn).get(operation_id)
    if _history(conn,operation_id):
        raise FrameworkError('output_completion_capacity_frozen','An allocated correction retains its original profile and ceiling')
    original = _completion_profile(op)
    if original.capacity_policy != 'max_available/v2':
        raise FrameworkError('output_completion_capacity_invalid','Use the original provider capacity mechanism for this profile')
    maximum = original.max_output_tokens
    for _ in range(3):
        capacity = {'protocol':COMPLETION_CAPACITY_PROTOCOL,'origin_profile_sha256':digest(op['profile']),
                    'max_output_tokens':maximum}
        preview = core_completion_preflight(conn,operation_id,authorization=authorization,capacity=capacity)
        bound = preview.get('capacity')
        if not bound:
            raise FrameworkError('output_completion_capacity_invalid','A complete wire preview is required before reducing output')
        available = original.context_window - bound['wire_bytes'] - 1024 - original.context_margin
        if available < 1:
            raise FrameworkError('context_capacity','Complete source material leaves no positive output allocation')
        if maximum <= available:
            return {'capacity':capacity,'model_config':_completion_profile(op,capacity).model_dump(mode='json'),
                    'preflight':preview}
        maximum = min(maximum,available)
    raise FrameworkError('context_capacity','The reduced output ceiling did not stabilize under the final complete wire')


def _history(conn, origin):
    if not has_table(conn, "execution_commands"):
        return []
    # Identity is tied to the original logical output, never execution or profile.
    result = []
    for number in (1, 2, 3, 4):
        item = row(conn, "SELECT * FROM execution_commands WHERE idempotency_key=?",
                   (f"output-correction:{origin}:{number}",))
        if item:
            result.append((number, item))
    return result


def _slot_operations(conn, slot_job):
    """An unprepared slot may first be prepared by an explicit continuation."""
    jobs = [slot_job]
    for item in rows(conn, "SELECT job_id,payload FROM jobs WHERE kind='output_correction_continuation'"):
        if json.loads(item["payload"]).get("origin_correction_job") == slot_job:
            jobs.append(item["job_id"])
    return rows(conn, "SELECT DISTINCT operation_id FROM execution_operations WHERE job_id IN (" +
                ",".join("?" for _ in jobs) + ")", tuple(jobs))


def diagnostics(error, *, stage="consumer"):
    value = getattr(error, "diagnostics", None)
    if isinstance(value, dict):
        return {"stage": stage, **value}
    if isinstance(error, ValidationError):
        from ..domain.validation import validation_diagnostics
        return {"stage": stage, **validation_diagnostics(error)}
    failures = []
    return {"stage": stage, "classification": "task_contract", "code": getattr(error, "code", type(error).__name__),
            "message": str(error), "failures": failures}


def _blocked(message, *, original, reason, history=(), classification="correction_blocked"):
    return OutputIssue(message, classification=classification, original_error=original,
                       recovery_attempts=list(history), final_reason=reason)


def _explanations(proof, receipt):
    """Keep parent and child notes, coalescing only identical scoped content."""
    merged = {}
    for operation, items in ((proof.get("operation_id"), proof.get("explanatory_annotations", [])),
                              (receipt.get("operation_id"), receipt.get("metadata", {}).get("explanatory_annotations", []))):
        for item in items:
            value = {key: value for key, value in item.items() if key != "source_operations"}
            key = canonical(value)
            entry = merged.setdefault(key, {**value, "source_operations": []})
            for source in [*item.get("source_operations", []), operation]:
                if source and source not in entry["source_operations"]:
                    entry["source_operations"].append(source)
    return list(merged.values())


def _review_round_proof(conn, proof, number):
    if (proof.get('completion_authority') or {}).get('automatic'):
        from ..policy.core_review_completion import round_basis
        return {**proof,'review_completion_basis':round_basis(conn,proof['review_completion_basis'],number)}
    return proof


def _material(origin, contract, proof, locked, number, previous, issue, *, protocol=REQUEST_PROTOCOL):
    if protocol in REVIEW_PROTOCOLS:
        from ..policy.core_review_completion import completion_schema, model_packet
        basis = proof['review_completion_basis']
        return {'protocol':protocol, 'origin_operation_id':origin['operation_id'], 'correction_number':number,
                'mode':'review_completion', 'completion_authority':proof['completion_authority'],
                'effective_contract_sha256':digest(contract.model_dump(mode='json',by_alias=True)),
                'review_task':model_packet(basis),
                'original_output_sha256':digest(proof['result']), 'previous_output_sha256':digest(proof['result'] if protocol == AUTO_REVIEW_PROTOCOL else previous),
                **({'prior_receipts':basis.get('prior_receipts',[])} if protocol == AUTO_REVIEW_PROTOCOL else {}),
                'source_raw_id':proof['raw_id'], 'source_raw_hash':proof['raw_hash'],
                'diagnostics':_review_completion_diagnostics(basis), 'locked_fields':{},
                'output_schema':completion_schema(basis)}
    detail = issue if isinstance(issue, dict) else diagnostics(issue)
    if contract.wire_version == "selection-catalog/v1" and not isinstance(issue, dict):
        from .output_diagnostics import correction_diagnostic
        detail = correction_diagnostic(issue, previous, contract)
    from .output_diagnostics import schema_leaf_diagnostics
    if protocol == DELTA_COMPLETION_PROTOCOL:
        authority = proof['completion_authority']
        return {"protocol":protocol,"origin_operation_id":origin['operation_id'],"correction_number":number,
                "completion_authority":authority,
                "effective_contract_sha256":digest(contract.model_dump(mode='json',by_alias=True)),
                "mode":contract.correction_policy.mode,
                "original_request":{"system":origin["request"]["system"],
                                    "user_packet":json.loads(origin["request"]["user"]),
                                    "user_sha256":digest(origin["request"]["user"])},
                "original_output_sha256":digest(proof['result']),"previous_output_sha256":digest(previous),
                "source_raw_id":proof['raw_id'],"source_raw_hash":proof['raw_hash'],
                "preserved_items_sha256":authority['authorization']['preserved_items_sha256'],
                "missing_candidate_ids":authority['authorization']['missing_candidate_ids'],
                "diagnostics":detail,"locked_fields":locked,
                "output_schema":_completion_transport_contract(contract).model_dump(mode='json',by_alias=True)['schema']}
    return {"protocol": protocol, "origin_operation_id": origin["operation_id"], "correction_number": number,
            **({'completion_authority':proof['completion_authority'],
                'effective_contract_sha256':digest(contract.model_dump(mode='json',by_alias=True))}
               if protocol == COMPLETION_REQUEST_PROTOCOL else {}),
            "mode": contract.correction_policy.mode,
            **({"contract_evolution": proof["contract_evolution"]} if proof.get("contract_evolution") else {}),
            "original_request": {k: origin["request"][k] for k in ("system", "user")},
            "original_output": proof["result"], "previous_output": previous,
            "diagnostics": detail, "locked_fields": locked,
            **({'schema_failures': schema_leaf_diagnostics(previous, contract)} if isinstance(previous, dict) else {}),
            "output_schema": contract.model_dump(mode="json", by_alias=True)["schema"],
            **({'original_output_kind':proof.get('source_format','parsed_json'),
                'previous_output_kind':'captured_text' if isinstance(previous,str) else 'parsed_json',
                'source_raw_id':proof['raw_id'], 'source_raw_hash':proof['raw_hash'],
                'scientific_content_equal':False} if protocol == RAW_REQUEST_PROTOCOL else {}),
            **({"preserved_explanations": proof["explanatory_annotations"]} if proof.get("explanatory_annotations") else {})}


def _child_contract(contract, origin, number, *, protocol=REQUEST_PROTOCOL, inherit=None, proof=None, conn=None, operation=None):
    if protocol not in {PROTOCOL, REQUEST_PROTOCOL, RAW_REQUEST_PROTOCOL, COMPLETION_REQUEST_PROTOCOL, DELTA_COMPLETION_PROTOCOL, REVIEW_COMPLETION_PROTOCOL, AUTO_REVIEW_PROTOCOL}:
        raise FrameworkError("output_correction_unbound", "Unknown frozen correction protocol")
    if (protocol in REVIEW_PROTOCOLS) != bool(contract.correction_policy and contract.correction_policy.mode == 'review_completion'):
        raise FrameworkError('output_correction_unbound','Core Review completion requires its dedicated v6 authority')
    if (protocol in {COMPLETION_REQUEST_PROTOCOL, DELTA_COMPLETION_PROTOCOL}) != bool(contract.correction_policy and contract.correction_policy.mode == 'item_completion'):
        raise FrameworkError('output_correction_unbound','Item completion must retain its explicit v4 material')
    if protocol == RAW_REQUEST_PROTOCOL and not _raw_author(contract, conn=conn, operation=operation):
        raise FrameworkError('output_correction_forbidden','Captured-text correction is restricted to authorized author drafts')
    inherited = protocol != PROTOCOL if inherit is None else inherit
    metadata = ({key: value for key, value in contract.metadata_echoes.items()
                 if not _declared(key, contract.output_schema, contract.output_schema)} if inherited else {})
    for key, value in {"protocol": protocol, "origin_operation_id": origin, "correction_number": number}.items():
        if inherited and _declared(key, contract.output_schema, contract.output_schema):
            continue  # A declared scientific field never becomes an envelope echo.
        if key in metadata and not strict_equal(metadata[key], value):
            raise FrameworkError("output_correction_metadata_conflict", "Conflicting original and correction metadata: " + key)
        metadata[key] = value
    schema = _completion_transport_contract(contract).output_schema if protocol == DELTA_COMPLETION_PROTOCOL else contract.output_schema
    if protocol in REVIEW_PROTOCOLS:
        from ..policy.core_review_completion import completion_schema
        if not proof or 'review_completion_basis' not in proof:
            raise FrameworkError('review_completion_authority_invalid','Missing original Review proof')
        schema = completion_schema(proof['review_completion_basis'])
    return OutputContract(role="output_correction", schema=schema,
                          semantic_validator="topic_core_review_completion/v1" if protocol in REVIEW_PROTOCOLS else contract.semantic_validator, representation_rules=contract.representation_rules,
                          max_format_repairs=contract.max_format_repairs if inherited else 1,
                          list_note_aliases=contract.list_note_aliases if inherited else {},
                          wire_version=contract.wire_version if inherited else None,
                          reference_aliases=contract.reference_aliases if inherited else {},
                          reference_fields=contract.reference_fields if inherited else (),
                          metadata_echoes=metadata)


def _payload_projection(conn, operation_id):
    """Verify the saved response's own metadata before using its scientific fields.

Schema/consumer errors remain errors. This projection never invents a missing
field or discards nonempty undeclared content.
"""
    operation = OperationService(conn).get(operation_id)
    proof = OperationService(conn).saved_result(operation_id)
    contract = OutputContract.model_validate(operation["request"]["output_contract"])
    return _project(proof["result"], contract)[0]


def _slot_material(conn, origin, contract, proof, locked, number, previous_raw, previous, issue):
    slot = row(conn, "SELECT * FROM execution_commands WHERE idempotency_key=?",
               (f"output-correction:{origin['operation_id']}:{number}",))
    if slot:
        calls = _slot_operations(conn, json.loads(slot["result_json"])["job_id"])
        if len(calls) > 1:
            raise FrameworkError("output_correction_integrity", "A correction slot has multiple operations")
        if calls:
            saved = OperationService(conn).get(calls[0]["operation_id"])
            validate_correction_request(conn, saved["job_id"], saved["request"])
            return json.loads(saved["request"]["user"])
    protocols = ((_request_protocol(proof,previous),) if proof.get('completion_authority') else
                 (_request_protocol(proof,previous), REQUEST_PROTOCOL, PROTOCOL))
    if proof.get('source_format') == 'captured_text' or isinstance(previous,str):
        protocols = (RAW_REQUEST_PROTOCOL,)
    for protocol in dict.fromkeys(protocols):
        material = _material(origin, contract, proof, locked, number,
                             previous_raw if protocol == PROTOCOL else previous, issue, protocol=protocol)
        request = {"origin_operation_id": origin["operation_id"], "request_hash": origin["request_hash"],
                   "raw_hash": origin["raw"]["raw_hash"], "material": material}
        if not slot or slot["request_hash"] == digest(request):
            return material
    raise FrameworkError("output_correction_unbound", "Unsent slot cannot be reconstructed from its frozen request hash")


def _schema_issues(value, contract):
    from .output_diagnostics import schema_issues, unknown_fields
    errors, unknown = schema_issues(value, contract)
    if contract.correction_policy and contract.correction_policy.mode == 'preparation_task' and isinstance(value, dict):
        action = value.get('action')
        branch = next((b['then'] for b in contract.output_schema.get('allOf', [])
                       if b.get('if', {}).get('properties', {}).get('action', {}).get('const') == action), None)
        if branch:
            selected = {**contract.output_schema, 'properties': {**contract.output_schema['properties'], **branch['properties']}}
            unknown = ['.'.join(map(str, path)) for path, _ in unknown_fields(value, selected)]
        elif action not in contract.output_schema.get('properties', {}).get('action', {}).get('enum', []):
            unknown.extend(key for key in ('parameters', 'implementation', 'requirements') if value.get(key))
    return errors, unknown


def validate_preparation_output(value, packet):
    """Validate a preparation response without choosing values or executing tools."""
    from .output_catalog import contract_for_call
    from ..experiments.preparation import step_type
    from ..experiments.preparation_tools import TOOLS
    if packet.get('task_runtime')=='preparation-task/v2':
        from ..experiments.drafts import TOOLS as DRAFT_TOOLS
        TOOLS={**TOOLS,**DRAFT_TOOLS}
    contract = contract_for_call('preparation_step', canonical(packet))
    decoded = decode_output(value, contract)['payload']
    step = step_type(packet).model_validate(decoded)
    if step.action in TOOLS:
        if step.action not in packet['tool_schemas']:
            raise FrameworkError('preparation_tool_invalid', 'Tool is outside the original preparation packet')
        TOOLS[step.action].model_validate(step.parameters)
    if step.implementation and step.implementation.plan_version_id != packet['plan_version_id']:
        raise FrameworkError('preparation_scope_invalid', 'Implementation must preserve the exact original Plan')
    return decoded


def _requires(contract, locked):
    if contract.correction_policy and contract.correction_policy.mode == 'review_completion':
        return ['original_core_review_gate']
    if contract.correction_policy and contract.correction_policy.mode == 'item_completion':
        return ['independent_core_review']
    if contract.correction_policy and contract.correction_policy.mode == 'source_draft':
        return ['source_fidelity_review', 'independent_scientific_review']
    if contract.correction_policy and contract.correction_policy.mode == 'candidate_comparison':
        return ['comparison_reference_validation', 'independent_stage_review']
    if contract.correction_policy and contract.correction_policy.mode == 'preparation_task':
        return ['preparation_tool_validation']
    return ['action_audit'] if contract.correction_policy.mode == 'policy_task' else ['independent_stage_review']


def _rechecks(contract):
    if contract.correction_policy and contract.correction_policy.mode == 'review_completion':
        return ['original_packet', 'locked_original_findings', 'exact_missing_checks', 'original_core_review_gate']
    if contract.correction_policy and contract.correction_policy.mode == 'item_completion':
        return ['schema','original_candidate_set','preserved_item_values','independent_core_review']
    if contract.correction_policy and contract.correction_policy.mode == 'source_draft':
        return ['schema', 'typed_source_endpoints', 'source_fidelity_review', 'independent_scientific_review']
    if contract.correction_policy and contract.correction_policy.mode == 'candidate_comparison':
        return ['schema', 'original_candidates', 'related_work_references', 'independent_stage_review']
    if contract.correction_policy and contract.correction_policy.mode == 'preparation_task':
        return ['schema', 'original_plan', 'tool_scope', 'preparation_authority']
    return ['schema', 'references', 'bindings', 'audit_or_stage_review']


def _origin(conn, operation_id, *, completion_execution_id=None):
    operations = OperationService(conn)
    op = operations.get(operation_id)
    if not op or not op["request"].get("output_contract"):
        raise FrameworkError("output_correction_unbound", "Original frozen output contract is required")
    contract = OutputContract.model_validate(op["request"]["output_contract"])
    from .output_catalog import source_draft_contract
    contract, evolution = source_draft_contract(contract, op["request"]["user"])
    completion = None
    if contract.role == 'topic_core_review' and contract.correction_policy is not None:
        raise FrameworkError('output_correction_forbidden','Independent Review completion requires separate frozen execution authority')
    if not contract.correction_policy:
        if contract.role not in {'topic_paper_selection','topic_core_review'}:
            raise FrameworkError("output_correction_forbidden", "This historical or independent output has no correction authority")
        completion = _completion_authority(conn,operation_id,completion_execution_id)
        expected = REVIEW_COMPLETION_AUTHORITY if contract.role == 'topic_core_review' else COMPLETION_AUTHORITY
        if completion.get('protocol') != expected:
            raise FrameworkError('output_completion_authority_invalid','Draft and independent Review authorities are not interchangeable')
        contract = _completion_contract(conn,operation_id,completion)
    if contract.correction_policy.mode in {"source_draft", "candidate_comparison"}:
        from .output_catalog import contract_for_call
        expected = contract_for_call(contract.role, op["request"]["user"])
        if contract != expected:
            raise FrameworkError("output_correction_unbound", "Source correction requires its exact typed frozen draft")
    captured = operations.captured_response(operation_id)
    if captured["finish_reason"] != "stop":
        raise FrameworkError("output_correction_incomplete", "Truncated responses cannot acquire draft correction authority")
    try:
        original = operations.saved_result(operation_id)
    except FrameworkError as error:
        if error.code != 'operation_not_processed' or not _raw_author(contract, conn=conn, operation=op):
            raise
        original = _captured_text(conn, operation_id)
    if completion:
        original = {**original,'completion_authority':completion}
        if contract.correction_policy.mode == 'review_completion':
            from ..policy.core_review_completion import completion_basis
            original['review_completion_basis'] = completion_basis(conn, operation_id)
    if evolution:
        original = {**original, "contract_evolution": evolution}
    value = original["result"]
    locked = {}
    if original.get('source_format') == 'captured_text':
        locked = {key:field['const'] for key,field in contract.output_schema.get('properties',{}).items()
                  if isinstance(field,dict) and 'const' in field}
        return op, contract, original, locked
    if contract.correction_policy.mode == "policy_task":
        offer = value.get("offer_id")
        packet = json.loads(op["request"]["user"])
        if not offer or not any(o.get("offer_id") == offer and o.get("enabled") for o in packet.get("offers", [])):
            raise FrameworkError("output_correction_unbound", "No unique enabled original Offer to preserve")
        locked["offer_id"] = offer
    elif contract.correction_policy.mode == 'preparation_task':
        packet = json.loads(op['request']['user'])
        if packet.get('protocol') != 'experiment-preparation/v1' or not packet.get('plan_version_id') or not isinstance(packet.get('tool_schemas'), dict):
            raise FrameworkError('output_correction_unbound', 'Preparation correction needs its original Plan and tool scope')
        action = value.get('action')
        if action in contract.output_schema.get('properties', {}).get('action', {}).get('enum', []):
            locked['action'] = action
    from .output_diagnostics import project_explanations, project_undeclared
    value, annotations, _ = project_explanations(value, contract)
    value, undeclared = project_undeclared(value, contract)
    annotations.extend(undeclared)
    if annotations:
        original = {**original, "result": value, "explanatory_annotations": annotations}
    _, unknown = _schema_issues(value, contract)
    if unknown:
        raise FrameworkError("output_correction_unknown_content", "Nonempty undeclared content requires contract handling: " + ", ".join(unknown))
    return op, contract, original, locked


def _correctable(error, value, contract, *, conn=None, operation=None):
    from .output_diagnostics import correction_diagnostic
    if isinstance(value,str):
        return (_raw_author(contract, conn=conn, operation=operation) and isinstance(error,OutputIssue)
                and error.diagnostics.get('classification') in {'representation','json'})
    if contract.correction_policy and contract.correction_policy.mode == 'review_completion':
        return True  # The exact missing-check basis was verified at _origin and dispatch.
    if contract.correction_policy and contract.correction_policy.mode == 'item_completion':
        failures, unknown = _schema_issues(value,contract)
        return bool(failures) and not unknown and all(e.validator=='minItems' and list(e.path)==['items'] for e in failures)
    if contract.correction_policy and contract.correction_policy.mode == 'preparation_task' and _schema_issues(value, contract)[1]:
        return False
    if contract.correction_policy and contract.correction_policy.mode in {"source_draft", "candidate_comparison"}:
        return bool(_schema_issues(value, contract)[0]) and correction_diagnostic(error, value, contract)["correctable"]
    return correction_diagnostic(error, value, contract)["correctable"]


def _append(conn, origin, number, child, payload, *, error=None):
    processor = f"{PROTOCOL}:{number}"
    identity = "process-" + digest([origin["operation_id"], origin["raw"]["raw_id"], processor])[:32]
    result = {"correction_operation_id": child, **payload}
    values = (identity, origin["operation_id"], origin["raw"]["raw_id"], processor,
              "invalid" if error else "valid", canonical(result),
              getattr(error, "code", None) if error else None, canonical(diagnostics(error)) if error else None)
    with transaction(conn):
        old = row(conn, "SELECT * FROM execution_processing WHERE processing_id=?", (identity,))
        if old and tuple(old[key] for key in ("processing_id", "operation_id", "raw_id", "processor_version", "status",
                                              "result_json", "error_code", "error")) != values:
            raise FrameworkError("output_correction_receipt_conflict", "Saved correction interpretation changed")
        conn.execute("INSERT OR IGNORE INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)", (*values, now()))
    return identity


def _revalidation(conn, origin, number, *, failure=None):
    """A later consumer may reject a prior format-valid interpretation.

    Its old success stays immutable. This receipt permits only the remaining
    original correction slot; a restart or a changed message creates no slots.
    """
    version = f'output-revalidation/v1:{number}'
    identity = 'process-' + digest([origin['operation_id'], origin['raw']['raw_id'], version])[:32]
    saved = row(conn, 'SELECT * FROM execution_processing WHERE processing_id=?', (identity,))
    prior = row(conn, 'SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?',
                (origin['operation_id'], f'{PROTOCOL}:{number}'))
    if not prior or prior['status'] != 'valid':
        return None
    basis = {'accepted_processing_id': prior['processing_id'], 'accepted_result_sha256': digest(prior['result_json'])}
    if saved:
        value = json.loads(saved['result_json'])
        if (saved['status'] != 'invalid' or saved['raw_id'] != origin['raw']['raw_id'] or
                any(value.get(k) != v for k, v in basis.items())):
            raise FrameworkError('output_correction_receipt_conflict', 'Late consumer rejection lost its accepted response')
        return saved
    if failure is None:
        return None
    with transaction(conn):
        conn.execute('INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)',
            (identity, origin['operation_id'], origin['raw']['raw_id'], version, 'invalid',
             canonical({**basis, 'diagnostics': diagnostics(failure)}), getattr(failure, 'code', None), str(failure), now()))
    return row(conn, 'SELECT * FROM execution_processing WHERE processing_id=?', (identity,))


def _child(conn, origin, number, material, job_id):
    context = require_job(conn, job_id)
    runtime = RuntimeService(conn)
    key = f"output-correction:{origin['operation_id']}:{number}"
    request = {"origin_operation_id": origin["operation_id"], "request_hash": origin["request_hash"],
               "raw_hash": origin["raw"]["raw_hash"], "material": material}
    with transaction(conn):
        slot = runtime._command(key, request)
        if not slot:
            from ..policy.failure_recovery import correction_allowance
            if correction_allowance(conn, origin) <= 0:
                error = FrameworkError('output_contract_blocked', 'The original task consumed both correction/replanning turns')
                error.diagnostics = {'classification': 'correction_exhausted', 'correctable': False,
                                     'remaining_attempts': 0, 'next_action': 'isolate_and_replan'}
                raise error
        if not slot and material.get('mode') in {'item_completion','review_completion','schema_repair'} and has_table(conn,'policy_topic_core_records'):
            if row(conn,'SELECT 1 FROM policy_topic_core_records WHERE call_id=? LIMIT 1',(origin['operation_id'],)):
                raise FrameworkError('output_correction_published','Published Core decisions cannot acquire another completion')
        if not slot and material.get('mode') == 'schema_repair' and row(conn,
                "SELECT 1 FROM jobs WHERE job_id=? AND status='done'", (origin['job_id'],)):
            raise FrameworkError('output_correction_published', 'A published task cannot acquire another field completion')
        if not slot and material.get("mode") == "source_draft":
            published = (row(conn, "SELECT 1 FROM relations WHERE call_id=? LIMIT 1", (origin["operation_id"],))
                         if has_table(conn, "relations") else None)
            if has_table(conn, "p2_target_edge_bindings"):
                published = published or row(conn, "SELECT 1 FROM p2_target_edge_bindings WHERE call_id=? LIMIT 1", (origin["operation_id"],))
            if published or row(conn, "SELECT 1 FROM jobs WHERE job_id=? AND status='done'", (origin["job_id"],)):
                raise FrameworkError("output_correction_published", "Published source drafts cannot acquire another correction")
        if not slot:
            child = "job-correct-" + digest([origin["operation_id"], number])[:24]
            payload = {"correction_of": origin["operation_id"], "number": number, "material_hash": digest(material)}
            conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         (child, "execution", "output_correction", "technical_repair", "running", canonical(payload), digest(payload), 1, now()))
            runtime.bind_job(child, context["execution_id"], parent_job_id=job_id)
            slot = runtime._receipt(key, request, "output_correction", context["execution_id"],
                                    {"job_id": child, "execution_id": context["execution_id"], "number": number})
    child = slot["job_id"]
    calls = _slot_operations(conn, child)
    if len(calls) > 1:
        raise FrameworkError("output_correction_integrity", "A correction slot has multiple operations")
    operation_id = calls[0]["operation_id"] if calls else None
    if slot["execution_id"] != context["execution_id"]:
        consumer = "job-correct-consumer-" + digest([origin["operation_id"], number, context["execution_id"]])[:20]
        with transaction(conn):
            if not row(conn, "SELECT 1 FROM jobs WHERE job_id=?", (consumer,)):
                payload = {"correction_of": origin["operation_id"], "origin_correction_job": child, "number": number}
                conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                             (consumer, "execution", "output_correction_continuation", "technical_repair", "running", canonical(payload), digest(payload), 1, now()))
                runtime.bind_job(consumer, context["execution_id"], parent_job_id=job_id)
        child = consumer
    return child, operation_id


def correct_output(client, operation_id, *, job_id, validator, error):
    """Return the real consumer's validated value; never publish science here."""
    conn = client.db.conn
    # A representational extension needs no second opinion or paid correction.
    from .output import _preview_recovery, apply_recovery
    local = _preview_recovery(conn, operation_id)
    if local.get("status") == "ready" and local.get("changes"):
        receipt = apply_recovery(conn, operation_id, job_id=job_id)
        try:
            result = validator(receipt["result"])
        except (ValidationError, FrameworkError):
            pass  # The actual typed consumer still decides correctness.
        else:
            client.last_output_receipt = receipt
            return result
    try:
        origin, contract, proof, locked = _origin(conn, operation_id)
    except FrameworkError as blocked:
        raise _blocked(str(blocked), original=diagnostics(error), reason=str(blocked)) from error
    if contract.correction_policy.mode == 'review_completion' and client.profile.model_dump(mode='json') != origin['profile']:
        raise FrameworkError('review_completion_profile_invalid','Missing checks require the original independent Reviewer profile')
    capacity = (proof.get('completion_authority') or {}).get('capacity')
    if capacity is not None and client.profile.model_dump(mode='json') != _completion_profile(origin,capacity).model_dump(mode='json'):
        raise FrameworkError('output_completion_capacity_invalid','The completion client must use its exact frozen reduced profile')
    if not _correctable(error, proof["result"], contract, conn=conn, operation=origin):
        raise _blocked("Output needs contract or scientific handling", original=diagnostics(error),
                       reason="No authorized draft correction; independent opinions and program contradictions are not resampled") from error
    OperationService(conn)._binding(origin, job_id, publish=False)
    from .correction_recovery import recovered_original
    recovered = recovered_original(conn, operation_id, job_id=job_id)
    if recovered:
        result = validator(recovered["result"])
        require_job(conn, job_id, publish=True)
        RuntimeService(conn).check_job_dependencies(job_id)
        client.last_output_receipt = recovered
        return result
    previous_raw, issue = proof["result"], error
    previous = _project_source(proof, contract)
    initial = (_review_completion_diagnostics(proof['review_completion_basis'])
               if contract.correction_policy.mode == 'review_completion' else diagnostics(error))
    if contract.wire_version == "selection-catalog/v1":
        from .output_diagnostics import correction_diagnostic
        initial = correction_diagnostic(error, previous, contract)
    history = []
    try:
        for number in range(1, contract.correction_policy.max_attempts + 1):
            proof = _review_round_proof(conn, proof, number)
            material = _slot_material(conn, origin, contract, proof, locked, number, previous_raw, previous, issue)
            protocol = material["protocol"]
            prior = row(conn, 'SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?',
                        (operation_id, f'{PROTOCOL}:{number}'))
            if prior and prior['status'] == 'valid':
                value = json.loads(prior['result_json'])['after']
                try:
                    result = validator(value)
                except (OutputIssue, ValidationError, FrameworkError) as failure:
                    if not _correctable(failure, value, contract, conn=conn, operation=origin):
                        raise
                    _revalidation(conn, origin, number, failure=failure)
                    previous_raw = previous = value
                    issue = failure
                    initial = material.get('diagnostics', initial)
                    continue
                client.last_output_receipt = consumed_output_receipt(conn, operation_id, job_id=job_id)
                return result
            child_contract = _child_contract(contract, operation_id, number, protocol=protocol, proof=proof, conn=conn, operation=origin)
            if protocol == DELTA_COMPLETION_PROTOCOL and not _history(conn, operation_id):
                # Check complete final wire before even allocating the one C2 slot.
                prepared = client.prepare_json(_system(contract,protocol),canonical(material),job_id=job_id,
                                               kind='output_correction',output_contract=child_contract)
                if _completion_capacity(prepared,client.profile)['status'] != 'fits_conservative_wire_bound':
                    raise FrameworkError('context_capacity','Complete completion input and output allocation do not fit the conservative local bound')
            child, saved = _child(conn, origin, number, material, job_id)
            child_op = None
            try:
                with job_scope(client.db, child, reference_existing=True):
                    value = client.complete_json(_system(contract,protocol), canonical(material), job_id=child, kind="output_correction",
                                                 operation_id=saved, output_contract=child_contract)
                child_op = client.last_call_id
                value, completion_projection = _completion_value(value,contract,proof,protocol)
                if any(value.get(key) != expected for key, expected in locked.items()):
                    raise FrameworkError("output_correction_scope", "Correction changed the original Offer")
                _, unknown = _schema_issues(value, contract)
                if unknown:
                    raise FrameworkError("output_correction_unknown_content", "Correction introduced undeclared scientific content")
                decoded = decode_output(value, contract)["payload"]
                if contract.correction_policy.mode == 'candidate_comparison':
                    from ..research.candidate_comparison import validate_correction
                    validate_correction(json.loads(origin['request']['user']), proof['result'], decoded)
                result = validator(decoded)
            except (OutputIssue, ValidationError, FrameworkError) as failure:
                child_op = client.last_call_id
                op = OperationService(conn).get(child_op) if child_op else None
                if not op or not op.get("raw"):
                    raise  # Budget, control and unknown remain R2 facts; no next slot.
                if (child_op == operation_id or op["request"].get("system") != _system(contract,protocol)
                        or op["request"].get("user") != canonical(material)):
                    raise  # A preflight error must not be attached to an earlier response.
                from .service import RuntimeControlError
                if isinstance(failure, RuntimeControlError) or isinstance(failure, FrameworkError) and failure.code.startswith(("runtime_", "operation_", "budget_", "execution_", "model_retry", "provider_http_error", "model_context_exceeded")):
                    raise
                fact = {"original_error": initial, "diagnostics": diagnostics(failure), "number": number}
                _append(conn, origin, number, child_op, fact, error=failure)
                with transaction(conn):
                    conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=? AND status NOT IN ('done','failed')",
                                 (canonical(diagnostics(failure)), now(), child))
                history.append({"number": number, "operation_id": child_op, "diagnostics": diagnostics(failure)})
                if protocol == AUTO_REVIEW_PROTOCOL:
                    # The next round reconstructs only independently valid checks
                    # from this saved response; it never receives old review prose.
                    issue = failure
                    continue
                try:
                    previous = _previous_output(conn, child_op, contract)
                    previous_raw = (previous if isinstance(previous,str) else OperationService(conn).saved_result(child_op)["result"])
                except FrameworkError:
                    raise _blocked("Correction cannot be safely interpreted", original=initial, reason=str(failure), history=history) from failure
                issue = failure
                if getattr(failure, "code", None) == "output_correction_scope":
                    raise _blocked("Correction exceeded original task", original=initial, reason=str(failure), history=history) from failure
                if not _correctable(failure, previous, contract, conn=conn, operation=origin):
                    raise _blocked("Correction requires contract handling", original=initial, reason=str(failure), history=history) from failure
                continue
            require_job(conn, job_id, publish=True)
            RuntimeService(conn).check_job_dependencies(job_id)
            receipt = deepcopy(client.last_output_receipt)
            explanations = _explanations(proof, receipt)
            payload = {"number": number, "original_error": initial, "before": proof["result"], "after": decoded,
                       "scientific_content_equal": False, "correction_processing_id": receipt["processing_id"],
                       "requires": _requires(contract, locked),
                       **({"contract_evolution": proof["contract_evolution"]} if proof.get("contract_evolution") else {}),
                 **({"completion_projection":completion_projection} if completion_projection else {}),
                       **({"explanatory_annotations": explanations} if explanations else {})}
            processing_id = _append(conn, origin, number, child_op, payload)
            with transaction(conn):
                conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=? AND status!='done'",
                             (canonical({"correction_receipt_id": processing_id, "result": decoded}), now(), child))
            client.last_output_receipt = {**receipt, "origin_operation_id": operation_id,
                "correction_operation_id": child_op, "correction_number": number,
                "correction_receipt_id": processing_id, "scientific_content_equal": False,
                "requires": payload["requires"],
                "metadata": {**receipt.get("metadata", {}), **({"explanatory_annotations": explanations}
                    if explanations else {})}}
            return result
        raise _blocked("Authorized correction attempts exhausted", original=initial, reason=str(issue), history=history,
                       classification="correction_exhausted")
    finally:
        client.last_call_id = operation_id


def complete_validated(client, system, user, *, job_id, kind, validator, output_contract=None):
    """The role's existing scientific consumer remains authoritative."""
    try:
        value = client.complete_json(system, user, job_id=job_id, kind=kind,
                                     **({"output_contract": output_contract} if output_contract is not None else {}))
        return validator(value)
    except (OutputIssue, ValidationError, FrameworkError) as error:
        origin = getattr(client, "last_call_id", None)
        if not origin or not hasattr(client, "profile") or not hasattr(client, "db"):
            raise
        # Control/transport failures cannot turn into output correction requests.
        op = OperationService(client.db.conn).get(origin)
        if not op or not op.get("raw"):
            raise
        # _ready/preflight can fail before resetting last_call_id. Never attach
        # such a failure to a preceding successful call from another request.
        recorded_kind = row(client.db.conn, "SELECT kind FROM calls WHERE call_id=?", (origin,))
        if (op["request"].get("system") != system or op["request"].get("user") != user
                or not recorded_kind or recorded_kind["kind"] != kind):
            raise
        try:
            OperationService(client.db.conn)._binding(op, job_id, publish=False)
        except FrameworkError:
            raise error
        if isinstance(error, FrameworkError) and (captured_capacity_failure(client.db.conn, op)
                or error.code == "model_context_exceeded"
                or error.code.startswith(("runtime_", "operation_", "budget_", "execution_", "raw_"))):
            raise
        if not isinstance(error, OutputIssue):
            from .output import record_semantic_failure
            recorded = OutputIssue(str(error), classification="task_contract", original_error=diagnostics(error))
            record_semantic_failure(client.db.conn, origin, recorded, "draft-consumer/v2")
        return correct_output(client, origin, job_id=job_id, validator=validator, error=error)


@memoized_read
def consumed_output_receipt(conn, origin_operation_id, *, job_id=None):
    """Read verified original/corrected output without rerunning a consumer or LLM.

Downstream domain services still check the returned payload against their exact
saved decision. A recorded correction is not scientific acceptance.
"""
    from .review_reference_recovery import receipt as reference_receipt
    referenced = reference_receipt(conn, origin_operation_id, job_id=job_id)
    if referenced:
        return referenced
    from .capacity_recovery import receipt as capacity_receipt
    capacity = capacity_receipt(conn, origin_operation_id, job_id=job_id)
    if capacity:
        return capacity
    from .wire_downgrade import receipt as wire_downgrade_receipt
    downgraded = wire_downgrade_receipt(conn, origin_operation_id, job_id=job_id)
    if downgraded:
        return downgraded
    from .shape_recovery import receipt as shape_receipt
    shaped = shape_receipt(conn, origin_operation_id, job_id=job_id)
    if shaped:
        return shaped
    from .output import processed_receipt
    from .correction_recovery import recovered_original
    recovered = recovered_original(conn, origin_operation_id, job_id=job_id)
    if recovered:
        return recovered
    operations = OperationService(conn)
    history = rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version LIKE ? "
                   "AND status='valid' ORDER BY processor_version", (origin_operation_id, PROTOCOL + ":%")) if has_table(conn, "execution_processing") else []
    if not history:
        return processed_receipt(conn, origin_operation_id, job_id=job_id)
    origin, contract, proof, locked = _origin(conn, origin_operation_id)
    if len(history) > 1 and (len(history) != 2 or not _revalidation(conn, origin, 1)):
        raise FrameworkError("output_correction_receipt_conflict", "Multiple accepted corrections require an exact late-consumer rejection")
    if job_id:
        if proof.get('source_format') == 'captured_text':
            operations._binding(origin,job_id,publish=False)
        else:
            operations.verify_receipt(origin_operation_id, job_id)
    saved = history[-1]
    fact = json.loads(saved["result_json"])
    number, child_id = fact.get("number"), fact.get("correction_operation_id")
    child = operations.get(child_id) if isinstance(child_id, str) else None
    if type(number) is not int or not 1 <= number <= contract.correction_policy.max_attempts or not child:
        raise FrameworkError("output_correction_receipt_conflict", "Correction receipt has no valid slot or captured child")
    validate_correction_request(conn, child["job_id"], child["request"])
    material = json.loads(child["request"]["user"])
    if material["origin_operation_id"] != origin_operation_id or material["correction_number"] != number:
        raise FrameworkError("output_correction_receipt_conflict", "Correction child belongs to another logical output")
    slot = RuntimeService(conn)._command(f"output-correction:{origin_operation_id}:{number}", {
        "origin_operation_id": origin_operation_id, "request_hash": origin["request_hash"],
        "raw_hash": origin["raw"]["raw_hash"], "material": material})
    if not slot or _slot_operations(conn, slot["job_id"]) != [{"operation_id": child_id}]:
        raise FrameworkError("output_correction_receipt_conflict", "Correction operation does not uniquely match its registered slot")
    initial_diagnostics = material["diagnostics"]
    # v7 freezes the captured original JSON, including verified metadata echoes.
    # Match _material exactly; v6/delta retain their projected-payload binding.
    previous_origin = (proof["result"] if material["protocol"] in {PROTOCOL, AUTO_REVIEW_PROTOCOL}
                       else _project_source(proof, contract))
    previous_matches = (material.get('previous_output_sha256') == digest(previous_origin)
                        if material['protocol'] in {DELTA_COMPLETION_PROTOCOL, REVIEW_COMPLETION_PROTOCOL, AUTO_REVIEW_PROTOCOL} else material.get('previous_output') == previous_origin)
    if number == 1 and not previous_matches:
        raise FrameworkError("output_correction_receipt_conflict", "First correction lost the original draft")
    if number == 2 and material['protocol'] != AUTO_REVIEW_PROTOCOL:
        first = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?",
                    (origin_operation_id, PROTOCOL + ":1"))
        previous = json.loads(first["result_json"])
        failed = operations.get(previous["correction_operation_id"])
        validate_correction_request(conn, failed["job_id"], failed["request"])
        first_material = json.loads(failed["request"]["user"])
        initial_diagnostics = first_material["diagnostics"]
        if (first_material["origin_operation_id"] != origin_operation_id or first_material["correction_number"] != 1
                or first_material["previous_output"] != (proof["result"] if first_material["protocol"] == PROTOCOL else _project_source(proof, contract))
                or material["previous_output"] != _previous_output(conn,failed['operation_id'],contract,protocol=material['protocol'])):
            raise FrameworkError("output_correction_receipt_conflict", "Second correction lost the first captured failure")
    proof = _review_round_proof(conn, proof, number)
    receipt = processed_receipt(conn, child_id, job_id=child["job_id"])
    value, completion_projection = _completion_value(receipt["result"],contract,proof,material["protocol"])
    value = decode_output(value, contract)["payload"]
    if any(value.get(key) != expected for key, expected in locked.items()):
        raise FrameworkError("output_correction_scope", "Correction changed the original Offer")
    explanations = _explanations(proof, receipt)
    expected = {"correction_operation_id": child_id, "number": number,
                "original_error": initial_diagnostics, "before": proof["result"], "after": value,
                "scientific_content_equal": False, "correction_processing_id": receipt["processing_id"],
                "requires": _requires(contract, locked),
                **({"contract_evolution": proof["contract_evolution"]} if proof.get("contract_evolution") else {}),
                 **({"completion_projection":completion_projection} if completion_projection else {}),
                **({"explanatory_annotations": explanations} if explanations else {})}
    if (saved["raw_id"] != proof["raw_id"] or saved["processor_version"] != f"{PROTOCOL}:{number}"
            or saved["processing_id"] != "process-" + digest([origin_operation_id, proof["raw_id"], f"{PROTOCOL}:{number}"])[:32]
            or saved["error_code"] is not None or saved["error"] is not None
            or saved["result_json"] != canonical(expected)):
        raise FrameworkError("output_correction_receipt_conflict", "Correction interpretation differs from its captured responses")
    return {**receipt, "result": value, "origin_operation_id": origin_operation_id,
            "correction_operation_id": child_id, "correction_number": number,
            "correction_receipt_id": saved["processing_id"], "scientific_content_equal": False,
            "requires": expected["requires"], "semantic_validation_required": True,
            "metadata": {**receipt.get("metadata", {}), **({"explanatory_annotations": explanations}
                if explanations else {})}}


def _author_consumer_preview(operation, contract, payload):
    """Re-evaluate the original delegated author's typed rules without writes.

This does not alter a saved failure, choose a replacement value or assert R1
eligibility. Only real delegated author packets have this registered consumer.
"""
    kind = contract.role.removeprefix("policy_author_")
    try:
        packet = json.loads(operation["request"]["user"])
    except (ValueError, TypeError):
        return {}
    if isinstance(payload,str) and _raw_author(contract):
        return {'consumer_valid':False, 'consumer_correctable':True,
                'consumer_diagnostics':{'classification':'representation','code':'model_json_shape',
                    'message':'Original captured author text needs a new draft, not a chosen JSON interpretation'},
                'consumer_validator':'original-author-draft', 'source_format':'captured_text',
                'scientific_content_equal':False, 'model_calls_required':1}
    if contract.correction_policy.mode == 'review_completion':
        from ..policy.topic_core_contracts import validate_core_review
        try:
            validate_core_review(_project(payload, contract)[0], packet)
        except (FrameworkError, ValidationError):
            return {'consumer_valid':False, 'consumer_correctable':True, 'consumer_validator':'topic_core_review_completion/v1'}
        return {'consumer_valid':True, 'consumer_correctable':False, 'consumer_validator':'topic_core_review_completion/v1'}
    if contract.correction_policy.mode == 'candidate_comparison':
        from ..research.candidate_comparison import validate_output
        try:
            validate_output(packet, decode_output(payload, contract)['payload'])
        except (OutputIssue, ValidationError, FrameworkError) as error:
            return {'consumer_valid': False, 'consumer_correctable': _correctable(error, payload, contract),
                    'consumer_diagnostics': diagnostics(error), 'consumer_validator': contract.semantic_validator}
        return {'consumer_valid': True, 'consumer_correctable': False, 'consumer_validator': contract.semantic_validator}
    if contract.correction_policy.mode == "source_draft":
        try:
            decode_output(payload, contract)
        except (OutputIssue, ValidationError, FrameworkError) as error:
            return {"consumer_valid": False, "consumer_correctable": _correctable(error, payload, contract),
                    "consumer_diagnostics": diagnostics(error), "consumer_validator": contract.semantic_validator}
        return {"consumer_valid": True, "consumer_correctable": False, "consumer_validator": contract.semantic_validator}
    if contract.correction_policy.mode == 'preparation_task':
        try:
            validate_preparation_output(payload, packet)
        except (OutputIssue, ValidationError, FrameworkError) as error:
            return {'consumer_valid': False, 'consumer_correctable': _correctable(error, payload, contract),
                    'consumer_diagnostics': diagnostics(error), 'consumer_validator': 'preparation-task/v2'}
        return {'consumer_valid': True, 'consumer_correctable': False, 'consumer_validator': 'preparation-task/v2'}
    if (contract.correction_policy.mode != "author_draft" or kind not in AUTHOR_DRAFT_KINDS
            or not isinstance(packet, dict) or not {"topic", "task", "upstream", "evidence", "materials"} <= set(packet)):
        return {}
    from ..policy.authoring import validate_author_payload
    try:
        decoded = decode_output(payload, contract)["payload"]
        validate_author_payload(kind, decoded, packet)
    except (OutputIssue, ValidationError, FrameworkError) as error:
        return {"consumer_valid": False, "consumer_correctable": _correctable(error, payload, contract),
                "consumer_diagnostics": diagnostics(error), "consumer_validator": "draft-consumer/v2"}
    return {"consumer_valid": True, "consumer_correctable": False, "consumer_validator": "draft-consumer/v2"}


def correction_preview(conn, operation_id, *, completion_execution_id=None):
    """Read-only correction authority/history. A quote needs an actual consumer job."""
    op = OperationService(conn).get(operation_id)
    base = {"status": "forbidden", "remaining_attempts": 0, "history": [], "quote": None,
            "quote_status": "requires_authorized_consumer", "scientific_qualification": "not_granted"}
    if not op or not op["request"].get("output_contract"):
        return base
    contract = OutputContract.model_validate(op["request"]["output_contract"])
    from .review_reference_recovery import preview as reference_preview
    referenced = reference_preview(conn, operation_id)
    if referenced is not None:
        return {**base, **referenced}
    from .shape_recovery import preview as shape_preview
    shape = shape_preview(conn, operation_id)
    if shape is not None:
        return {**base, **shape}
    if contract.role=='topic_core_review' and completion_execution_id is None:
        # The operation's saved Policy authority also applies to read-only views
        # before its first correction slot exists. This creates no authority.
        completion_execution_id=op['execution_id']
    if not contract.correction_policy:
        try:
            _,contract,_,_=_origin(conn,operation_id,completion_execution_id=completion_execution_id)
        except FrameworkError as error:
            return {**base, 'reason':str(error)}
    history = rows(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version LIKE ? ORDER BY processor_version",
                   (operation_id, PROTOCOL + ":%"))
    used = len(_history(conn, operation_id))
    base.update(mode=contract.correction_policy.mode, remaining_attempts=max(0, contract.correction_policy.max_attempts-used),
                existing_attempt_pending=used > len(history),
                history=[{**h, "result": json.loads(h["result_json"])} for h in history])
    if contract.correction_policy.mode=='review_completion':
        from ..policy.core_review_completion import progress
        base['review_completion']=progress(conn,operation_id)
    from .correction_recovery import recovered_original
    try:
        recovered = recovered_original(conn, operation_id)
    except FrameworkError as error:
        return {**base, "status": "blocked", "reason": str(error)}
    if recovered:
        return {**base, **_author_consumer_preview(op, contract, recovered["result"]),
                "status": "corrected_pending_consumer", "recovery_processing_id": recovered["processing_id"],
                "required_rechecks": _rechecks(contract) if contract.correction_policy.mode in {'preparation_task', 'source_draft'} else ["bindings", "audit_or_stage_review"]}
    if any(h["status"] == "valid" for h in history):
        try:
            verified = consumed_output_receipt(conn, operation_id)
        except FrameworkError as error:
            return {**base, "status": "blocked", "reason": str(error)}
        return {**base, **_author_consumer_preview(op, contract, verified["result"]),
                "status": "corrected_pending_consumer", "required_rechecks": _rechecks(contract) if contract.correction_policy.mode in {'preparation_task', 'source_draft'} else ["bindings", "audit_or_stage_review"]}
    if not used:
        from .output import _preview_recovery
        local = _preview_recovery(conn, operation_id)
        if local.get("status") == "ready" and local.get("metadata", {}).get("explanatory_annotations"):
            return {**base, "status": "local_recovery_available", "quote": None,
                    "model_calls_required": 0, "next_action": "apply_local_recovery",
                    "preserved_explanations": local["metadata"]["explanatory_annotations"],
                    "required_rechecks": ["schema", "references", "bindings", "eligibility"]}
    try:
        _, _, proof, locked = _origin(conn, operation_id, completion_execution_id=completion_execution_id)
    except FrameworkError as error:
        return {**base, "status": "blocked", "reason": str(error)}
    consumer = _author_consumer_preview(op, contract, proof["result"])
    base.update(consumer)
    if contract.correction_policy.mode not in {'item_completion','review_completion'} and not history and not row(conn, "SELECT 1 FROM execution_processing WHERE operation_id=? AND status='invalid'", (operation_id,)):
        return {**base, "status": "not_needed"}
    captured_pending = None
    for number, command in _history(conn, operation_id):
        child = json.loads(command["result_json"])["job_id"]
        calls = _slot_operations(conn, child)
        call = calls[0] if len(calls) == 1 else None
        current = OperationService(conn).get(call["operation_id"]) if call else None
        if current and current["transport_status"] in {"dispatching", "outcome_unknown"}:
            return {**base, "status": "waiting_original_correction", "operation_id": call["operation_id"],
                    "reason": "Reconcile the existing correction; no new output purchase"}
        if (current and current.get("raw") and not any(h["processor_version"] == f"{PROTOCOL}:{number}" for h in history)):
            try:
                captured = OperationService(conn).captured_response(call["operation_id"])
            except FrameworkError as error:
                return {**base, "status": "blocked", "reason": str(error)}
            if captured["finish_reason"] == "stop":
                captured_pending = call["operation_id"]
    # A new, verified local interpretation can make the original payload usable
    # even after a retained invalid correction. Do not quote another draft from
    # that malformed child; publication still belongs to the original consumer.
    # Reconcile any in-flight/unknown correction above before advertising this.
    from .output import _preview_recovery
    local = _preview_recovery(conn, operation_id)
    if local.get("status") == "ready" and local.get("changes"):
        return {**base, "status": "local_recovery_available", "quote": None,
                "model_calls_required": 0, "next_action": "resume_original_consumer",
                "recovery_protocol": local.get("recovery_protocol"),
                "required_rechecks": _rechecks(contract)}
    result = {**base, "status": "exhausted" if used >= contract.correction_policy.max_attempts else "available_to_original_consumer", "locked_fields": locked,
            "allowed_changes": ["missing_review_checks"] if contract.correction_policy.mode == "review_completion" else ['parameters', 'reason', 'implementation', 'requirements'] if contract.correction_policy.mode == 'preparation_task' else ["research_task", "reason"] if contract.correction_policy.mode == 'policy_task' else ["delegated_draft"],
            "required_rechecks": _rechecks(contract)}
    if consumer and not (consumer["consumer_valid"] or consumer["consumer_correctable"]):
        return {**result, "status": "blocked", "reason": "The original consumer has no declared correction for this failure"}
    if captured_pending:
        return {**result, "existing_raw_pending": captured_pending, "quote_status": "saved_raw_local_processing_first",
                "budget_blockers": [], "model_calls_required":0, "next_action": "resume_original_consumer"}
    if used < contract.correction_policy.max_attempts:
        result.update(_preview_quote(conn, op, contract, proof, locked, history, used,
                                    consumer_diagnostics=consumer.get("consumer_diagnostics")))
    return result


def _preview_quote(conn, op, contract, proof, locked, history, used, *, consumer_diagnostics=None):
    """Quote the proposed complete correction input without allocating anything."""
    from types import SimpleNamespace
    from ..p1a.client import LiveModelClient
    from ..providers.capacity import BUDGET_SCHEMA, MAXIMUM_POLICIES
    failure = row(conn, "SELECT error FROM execution_processing WHERE operation_id=? AND status='invalid' "
                  "AND (processor_version LIKE 'structured-output-processing/%' OR processor_version LIKE 'output-semantic/%') ORDER BY rowid DESC LIMIT 1",
                  (op["operation_id"],))
    if not failure and not consumer_diagnostics:
        return {"quote_status": "requires_consumer_diagnostics"}
    issue = json.loads(failure["error"]) if failure else consumer_diagnostics
    if issue.get("classification") == "task_contract" and isinstance(issue.get("original_error"), dict):
        issue = issue["original_error"]
    issue = {"stage": "consumer", **issue}
    if consumer_diagnostics:
        issue = consumer_diagnostics
    previous = _project_source(proof, contract)
    if history:
        last = json.loads(history[-1]["result_json"])
        issue = last.get("diagnostics", issue)
        if not (proof.get('completion_authority') or {}).get('automatic'):
            previous = _previous_output(conn, last["correction_operation_id"], contract)
    number = len(history) + 1
    protocol = _request_protocol(proof,previous)
    proof = _review_round_proof(conn, proof, number)
    material = _material(op, contract, proof, locked, number, previous, issue,protocol=protocol)
    child_contract = _child_contract(contract, op["operation_id"], number, protocol=protocol, proof=proof, conn=conn, operation=op)
    return _request_quote(conn, op, proof, material, child_contract, _system(contract, protocol), protocol)


def _request_quote(conn, op, proof, material, child_contract, system, protocol, *, capacity=None, user=None):
    """The same full-wire quote and budget scopes for every correction role."""
    from types import SimpleNamespace
    from ..p1a.client import LiveModelClient
    from ..providers.capacity import BUDGET_SCHEMA, MAXIMUM_POLICIES
    client = LiveModelClient(SimpleNamespace(conn=conn), _completion_profile(op,
        capacity or (proof.get('completion_authority') or {}).get('capacity')), budget_microusd=0)
    scope_ids = ["topic", "run:" + op["execution_id"], op["action_scope_id"]]
    budgets = [RuntimeService(conn).budget(scope) for scope in scope_ids]
    blocked = [b["scope_id"] for b in budgets if b["blocked"] or b["available_microusd"] is None]
    if blocked:
        return {"quote_status": "budget_blocked", "budget_blockers": blocked}
    available = min(b["available_microusd"] for b in budgets)
    snapshot = {"schema_version": BUDGET_SCHEMA, "operation_id": "preview-correction", "run_id": op["execution_id"],
                "task_id": op["job_id"], "campaign_id": "topic", "available_microusd": max(0, available),
                "task_calls_remaining": None, "action_scope_id": op["action_scope_id"], "scopes": budgets}
    try:
        prepared = client.prepare_json(system, canonical(material) if user is None else user, kind="output_correction", output_contract=child_contract,
            capacity_budget=snapshot if client.profile.capacity_policy in MAXIMUM_POLICIES else None)
    except FrameworkError as error:
        return {"quote_status": "blocked", "budget_blockers": [{"code": error.code, "message": str(error)}]}
    quote = prepared.quote.model_dump(mode="json")
    capacity = (_completion_capacity(prepared,client.profile)
                if protocol in {COMPLETION_REQUEST_PROTOCOL,DELTA_COMPLETION_PROTOCOL} else
                dict((prepared.capacity_decision or {}).get('context_preflight') or {})
                if protocol in REVIEW_PROTOCOLS else None)
    if protocol == DELTA_COMPLETION_PROTOCOL and capacity['status'] != 'fits_conservative_wire_bound':
        return {'quote':quote,'quote_status':'blocked','capacity':capacity,'budget_blockers':['context_capacity']}
    return {**({'capacity':capacity} if capacity else {}), "quote": quote, "quote_status": "preview_recheck_at_dispatch",
            "budget_blockers": ["insufficient_original_scope_balance"] if quote["cost_bound_microusd"] > available else [],
            "material_hash": digest(material), "next_action": "resume_original_consumer"}


def validate_correction_request(conn, job_id, request):
    """R2's dispatch boundary rejects unregistered or recursively created slots."""
    if request.get('capacity_recovery'):
        from .capacity_recovery import validate_request
        return validate_request(conn, job_id, request)
    if request.get('wire_downgrade'):
        from .wire_downgrade import validate_request as validate_wire_downgrade
        return validate_wire_downgrade(conn, job_id, request)
    material = json.loads(request["user"])
    from .review_reference_recovery import PROTOCOL as REFERENCES, validate_request as validate_references
    if material.get("protocol") == REFERENCES:
        return validate_references(conn, job_id, request)
    from .shape_recovery import PROTOCOLS as SHAPES, validate_request as validate_shape_request
    if material.get('protocol') in SHAPES:
        return validate_shape_request(conn, job_id, request)
    origin_id, number = material.get("origin_operation_id"), material.get("correction_number")
    protocol=material.get('protocol')
    systems = {SYSTEM, COMPARISON_SYSTEM, PREPARATION_SYSTEM, RAW_AUTHOR_SYSTEM, SOURCE_SYSTEM, SOURCE_SELECTION_SYSTEM, COMPLETION_SYSTEM, DELTA_COMPLETION_SYSTEM}
    if protocol in REVIEW_PROTOCOLS:
        systems.add(_system(None, protocol))
    if request["system"] not in systems or protocol not in {PROTOCOL, REQUEST_PROTOCOL, RAW_REQUEST_PROTOCOL, COMPLETION_REQUEST_PROTOCOL, DELTA_COMPLETION_PROTOCOL, REVIEW_COMPLETION_PROTOCOL, AUTO_REVIEW_PROTOCOL} or type(number) is not int or number not in (1, 2):
        raise FrameworkError("output_correction_unbound", "No registered correction request")
    origin, contract, proof, locked = _origin(conn, origin_id)
    proof = _review_round_proof(conn, proof, number)
    if material.get("contract_evolution") != proof.get("contract_evolution"):
        raise FrameworkError("output_correction_unbound", "Correction lost its delivered/effective contract provenance")
    if number > contract.correction_policy.max_attempts:
        raise FrameworkError('output_correction_unbound','The original completion limit cannot be renewed')
    if protocol in {COMPLETION_REQUEST_PROTOCOL, DELTA_COMPLETION_PROTOCOL, REVIEW_COMPLETION_PROTOCOL, AUTO_REVIEW_PROTOCOL}:
        if protocol != _request_protocol(proof,_project_source(proof,contract)):
            raise FrameworkError("output_completion_authority_invalid","Completion transport must match its frozen authority")
        if (material.get('completion_authority') != proof.get('completion_authority') or
                material.get('effective_contract_sha256') != digest(contract.model_dump(mode='json',by_alias=True))):
            raise FrameworkError('output_completion_authority_invalid','Completion must retain its original frozen authorization and effective contract')
    elif proof.get('completion_authority'):
        raise FrameworkError('output_completion_authority_invalid','Completion cannot lose its explicit v4 authority')
    capacity = (proof.get('completion_authority') or {}).get('capacity')
    if capacity is not None or contract.correction_policy.mode == 'review_completion':
        from ..domain.live import PreparedModelCall
        from ..providers.live import verify_prepared_call
        from .output_wire import wire_messages
        effective = _completion_profile(origin,capacity)
        prepared = PreparedModelCall.model_validate(request['prepared'])
        verify_prepared_call(effective,prepared,messages=wire_messages(request),tools=[])
        if capacity is not None and _completion_capacity(prepared,effective)['status'] != 'fits_conservative_wire_bound':
            raise FrameworkError('context_capacity','Frozen correction wire exceeds its reduced child capacity')
    if request['system'] != _system(contract,protocol):
        raise FrameworkError('output_correction_unbound', 'Correction role differs from its frozen original contract')
    slot = RuntimeService(conn)._command(f"output-correction:{origin_id}:{number}", {
        "origin_operation_id": origin_id, "request_hash": origin["request_hash"],
        "raw_hash": origin["raw"]["raw_hash"], "material": material})
    job = row(conn, "SELECT payload FROM jobs WHERE job_id=?", (job_id,))
    payload = json.loads(job["payload"]) if job else {}
    if protocol in {DELTA_COMPLETION_PROTOCOL, REVIEW_COMPLETION_PROTOCOL, AUTO_REVIEW_PROTOCOL}:
        expected_material = _material(origin,contract,proof,locked,number,_project_source(proof,contract),
                                      material.get('diagnostics'),protocol=protocol)
        expected_contract = _child_contract(contract,origin_id,number,protocol=protocol,proof=proof,conn=conn,operation=origin)
        if (not slot or job_id != slot['job_id'] and payload.get('origin_correction_job') != slot['job_id']
                or not strict_equal(material,expected_material)
                or request.get('output_contract') != expected_contract.model_dump(mode='json',by_alias=True)):
            raise FrameworkError('output_correction_unbound','Missing-item transport changed its original material, hashes, schema or slot')
        return
    if (not slot or job_id != slot["job_id"] and payload.get("origin_correction_job") != slot["job_id"]
            or material.get("locked_fields") != locked or material.get("original_output") != proof["result"]
            or material.get("original_request") != {k: origin["request"][k] for k in ("system", "user")}
            or material.get("mode") != contract.correction_policy.mode
            or not strict_equal(material.get("output_schema"), contract.model_dump(mode="json", by_alias=True)["schema"])):
        raise FrameworkError("output_correction_unbound", "Correction does not match its registered origin and slot")
    child_contract = OutputContract.model_validate(request["output_contract"])
    expected_contract = _child_contract(contract, origin_id, number, protocol=material["protocol"], proof=proof, conn=conn, operation=origin)
    if child_contract.model_dump(mode="json", by_alias=True) != expected_contract.model_dump(mode="json", by_alias=True):
        raise FrameworkError("output_correction_unbound", "Correction must use the original schema without recursive authority")
    if number == 2:
        previous = row(conn, "SELECT * FROM execution_processing WHERE operation_id=? AND processor_version=?",
                       (origin_id, PROTOCOL + ":1"))
        if not previous or (previous["status"] != "invalid" and not _revalidation(conn, origin, 1)):
            raise FrameworkError("output_correction_unbound", "Second correction requires the first saved failure")
        child = json.loads(previous["result_json"])["correction_operation_id"]
        expected_previous = _previous_output(conn,child,contract,protocol=protocol)
    else:
        expected_previous = proof["result"] if protocol == PROTOCOL else _project_source(proof, contract)
    if not strict_equal(material.get("previous_output"), expected_previous):
        raise FrameworkError("output_correction_unbound", "Correction must retain the previous captured scientific output")
    if protocol == RAW_REQUEST_PROTOCOL:
        expected={'original_output_kind':proof.get('source_format','parsed_json'),
            'previous_output_kind':'captured_text' if isinstance(expected_previous,str) else 'parsed_json',
            'source_raw_id':proof['raw_id'],'source_raw_hash':proof['raw_hash'],'scientific_content_equal':False}
        if not _raw_author(contract, conn=conn, operation=origin) or any(not strict_equal(material.get(k),v) for k,v in expected.items()):
            raise FrameworkError('output_correction_unbound','Captured-text correction lost its original raw binding')
    elif proof.get('source_format') == 'captured_text' or isinstance(expected_previous,str):
        raise FrameworkError('output_correction_unbound','Historical correction requests cannot acquire raw-text semantics')


def check_original_action_budget(conn, operation, quote):
    """Continuation may use a new execution, but cannot refresh the original cap."""
    material = (operation['request'].get('capacity_recovery')
                or operation['request'].get('wire_downgrade')
                or json.loads(operation["request"]["user"]))
    origin = OperationService(conn).get(material["origin_operation_id"])
    scope = origin["action_scope_id"]
    budget = RuntimeService(conn).budget(scope)
    extra = 0
    for _, command in _history(conn, origin["operation_id"]):
        job_id = json.loads(command["result_json"])["job_id"]
        for call in _slot_operations(conn, job_id):
            for attempt in rows(conn, "SELECT cost_microusd,held_microusd FROM execution_attempts "
                                "WHERE operation_id=? AND action_scope_id!=?", (call["operation_id"], scope)):
                extra += attempt["cost_microusd"] + attempt["held_microusd"]
    if budget["blocked"] or budget["available_microusd"] is None or budget["available_microusd"] - extra < quote:
        from .service import RuntimeControlError
        raise RuntimeControlError("budget_exceeded", "Correction exceeds its original cumulative action allowance")
