"""Typed citations survive original-call recovery without changing a judgment."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RawModelResponse
from edara.framework.execution.context import execution_scope
from edara.framework.execution.output import preview_recovery
from edara.framework.execution.output_catalog import _review, contract_for_call
from edara.framework.execution.output_contract import OutputIssue, decode_output
from edara.framework.execution.output_projection import REVIEW_REFERENCE_VERSION, REVIEW_CHECK_ID_VERSION, recover_projection
from edara.framework.execution.output_wire import wire_schema
from edara.framework.execution.service import RuntimeService
from edara.framework.research import reviews
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.references import with_review_catalog, project_references, reference_aliases, REVIEW_REFERENCE_FIELDS
from tests.framework.test_execution_operations import _raw
from tests.framework.test_research_recovery import _live_suite
from tests.framework.test_research_reviews import db, _inputs


def _http_500(prepared, *, status=500, code='internal_error'):
    body = {'error': {'code': code, 'message': 'Fixture provider temporary failure.'}}
    return RawModelResponse(status_code=status, headers={}, request_fingerprint=prepared.request_fingerprint,
        body_base64=__import__('base64').b64encode(json.dumps(body).encode()).decode())


def case(stage='idea', *, legacy=False):
    packet = with_review_catalog({
        'target': {'kind': stage, 'payload': {'hypothesis': 'A prospective contrast'}},
        'topic': {'questions': [{'rq_id': 'primary', 'question': 'A necessary question'}],
                  'exclusion': ['Do not execute experiments']},
        'evidence': [{'evidence_id': 'ev-1', 'claim': 'A bounded source observation'},
                     {'evidence_id': 'ev-2', 'claim': 'An unrelated source'}],
        'required_criteria': ['grounding', 'constraints', 'rq:primary', 'source:ev-1:semantics'],
        'candidate_evidence': {'checklist': [{'criterion': 'source:ev-1:semantics',
            'allowed_evidence_ids': ['ev-1']}]}})
    delivered = {'packet': packet, 'stage': stage, 'role': 'reviewer'}
    contract = contract_for_call('research_reviewer', json.dumps(delivered))
    if legacy:
        contract = contract.model_copy(update={'output_schema': _review(delivered, False, field_references=False),
                                              'semantic_validator': 'research_reviewer/v1'})
    value = {'items': {key: {'verdict': 'pass', 'reason': 'The stated condition is addressed.',
        'evidence_ids': ['ev-1'], 'required_changes': []} for key in packet['required_criteria']}}
    value['items']['constraints'].update(verdict='partial', reason='Preserve this unresolved condition.',
        evidence_ids=['packet:/topic/exclusion/0'], required_changes=['Keep the boundary explicit.'])
    value['items']['rq:primary']['evidence_ids'] = ['packet:/topic/questions/0', 'packet:/target/payload/hypothesis']
    request = {'user': json.dumps(delivered), 'output_contract': contract.model_dump(mode='json', by_alias=True)}
    return packet, request, contract, value


@pytest.mark.parametrize('stage', ['idea', 'method', 'proposal', 'experiment_plan'])
@pytest.mark.parametrize('short', [False, True])
def test_schema_wire_and_consumer_share_typed_reference_rules(stage, short):
    packet, request, contract, value = case(stage)
    raw = value
    if short:
        raw, _ = project_references(value, {v: k for k, v in reference_aliases(packet).items()}, REVIEW_REFERENCE_FIELDS)
        Draft202012Validator(wire_schema(request['output_contract'])).validate(raw)
    result = decode_output(raw, contract)['payload']
    assert result == value
    assert reviews._validate_output(raw, packet['required_criteria'], packet, arbiter=False) == value
    assert result['items']['constraints']['verdict'] == 'partial'


@pytest.mark.parametrize('criterion,refs', [
    ('rq:primary', ['packet:/target/version_id']), ('rq:primary', ['packet:/target/payload/missing']),
    ('rq:primary', ['ev-invented']), ('rq:primary', ['f1-other-packet']),
    ('rq:primary', [1]), ('rq:primary', 'packet:/topic/questions/0'),
])
def test_invalid_or_non_supporting_citations_fail_schema_consumer_and_legacy_recovery(criterion, refs):
    packet, _, contract, value = case()
    value['items'][criterion]['evidence_ids'] = refs
    with pytest.raises(OutputIssue):
        decode_output(value, contract)
    with pytest.raises(FrameworkError):
        reviews._validate_output(value, packet['required_criteria'], packet, arbiter=False)
    _, request, old, _ = case(legacy=True)
    assert recover_projection(value, old, request) is None


@pytest.mark.parametrize('refs', [['packet:/target/payload/hypothesis'], []])
def test_grounding_without_admitted_evidence_fails_consumer_and_legacy_recovery(refs):
    packet, request, contract, value = case()
    value['items']['grounding']['evidence_ids'] = refs
    with pytest.raises(FrameworkError):
        reviews._validate_output(value, packet['required_criteria'], packet, arbiter=False)
    assert recover_projection(value, contract, request) is None


def test_old_field_citations_have_an_explicit_lossless_interpretation():
    packet, request, contract, value = case(legacy=True)
    original = deepcopy(request)
    with pytest.raises(OutputIssue):
        decode_output(value, contract)
    recovered = recover_projection(value, contract, request)
    assert recovered['recovery_protocol'] == REVIEW_REFERENCE_VERSION
    assert recovered['payload'] == value and request == original
    for fault in ('schema', 'directory', 'frozen_contract'):
        altered = deepcopy(request)
        if fault == 'schema':
            changed = contract.model_copy(update={'output_schema': {**contract.output_schema, 'maxProperties': 1}})
            altered['output_contract'] = changed.model_dump(mode='json', by_alias=True)
        elif fault == 'directory':
            changed = contract
            material = json.loads(altered['user'])
            material['packet']['reference_catalog']['foreign'] = {'kind': 'field', 'reference': 'packet:/topic/questions/0'}
            altered['user'] = json.dumps(material)
        else:
            changed = contract
            altered['output_contract']['semantic_validator'] = 'unbound/v1'
        assert recover_projection(value, changed, altered) is None


def test_schema_walk_reuses_the_evidence_index(monkeypatch):
    packet, _, _, _ = case()
    original = reviews._valid_ref
    scanned = []
    def checked(reference, material, *, evidence_ids=None):
        assert evidence_ids is not None, 'Do not rescan the full packet for each field'
        scanned.append(reference)
        return original(reference, material, evidence_ids=evidence_ids)
    monkeypatch.setattr(reviews, '_valid_ref', checked)
    _review({'packet': packet}, False)
    assert scanned


@pytest.mark.parametrize('fault', [None, 'ambiguous', 'uncited', 'foreign_citation', 'wrong_dimension', 'two_characters'])
def test_check_key_recovery_requires_a_unique_redundant_complete_identity(fault):
    identity = 'ev-a123456'
    dimensions = ['applicability', 'counterevidence']
    checks = [{'atom_id': identity, 'dimension': d, 'criterion': 'source:' + identity + ':' + d,
               'allowed_evidence_ids': [identity]} for d in dimensions]
    if fault == 'ambiguous':
        checks += [{'atom_id': 'ev-a123546', 'dimension': d, 'criterion': 'source:ev-a123546:' + d,
                    'allowed_evidence_ids': [identity, 'ev-a123546']} for d in dimensions]
        for check in checks:
            check['allowed_evidence_ids'] = [identity, 'ev-a123546']
    packet = with_review_catalog({'target': {'kind': 'idea', 'payload': {'hypothesis': 'Original candidate'}},
        'required_criteria': [c['criterion'] for c in checks],
        'evidence': [{'evidence_id': key, 'claim': 'Bounded source'} for key in {c['atom_id'] for c in checks}],
        'candidate_evidence': {'checklist': checks}})
    delivered = {'packet': packet, 'stage': 'idea', 'role': 'reviewer'}
    contract = contract_for_call('research_reviewer', json.dumps(delivered))
    request = {'user': json.dumps(delivered), 'output_contract': contract.model_dump(mode='json', by_alias=True)}
    broken = 'ev-a12346' if fault != 'two_characters' else 'ev-a1246'
    refs = [identity]
    if fault == 'uncited': refs = []
    if fault == 'foreign_citation': refs += ['ev-foreign']
    if fault == 'ambiguous': refs += ['ev-a123546']
    raw = {'items': {'source:' + broken + ':' + ('semantics' if fault == 'wrong_dimension' else d): {
        'verdict': 'partial', 'reason': 'Keep the unresolved source limitation.',
        'evidence_ids': refs, 'required_changes': ['Disclose the actual limitation.']} for d in dimensions}}
    original = deepcopy(raw)
    recovered = recover_projection(raw, contract, request)
    if fault:
        assert recovered is None
    else:
        assert recovered['recovery_protocol'] == REVIEW_CHECK_ID_VERSION
        assert list(recovered['payload']['items']) == packet['required_criteria']
        assert list(recovered['payload']['items'].values()) == list(raw['items'].values())
        assert reviews._validate_output(recovered['payload'], packet['required_criteria'], packet, arbiter=False) == recovered['payload']
    assert raw == original


def test_original_capacity_and_exhausted_field_repair_resume_paid_review_without_resend(db, monkeypatch):
    from edara.framework.execution import output_catalog, output_projection
    from edara.framework.execution.correction import consumed_output_receipt
    from edara.framework.execution.operations import OperationService
    from edara.framework.research.policy import LIGHT_POLICY
    sent = []
    expected = []
    async def send(prepared, profile):
        sent.append(prepared)
        if len(sent) == 1:
            return _http_500(prepared)
        assert len(sent) == 2
        delivered = json.loads(prepared.body['messages'][-1]['content'])
        value = FakeStageClient(db, overrides={'constraints': 'partial'}).response(delivered)
        value['items']['constraints']['evidence_ids'] = ['packet:/target/payload/hypothesis']
        for dimension in ('applicability', 'counterevidence'):
            value['items']['source:ev-1:' + dimension]['evidence_ids'] = ['ev-1']
        expected.append(deepcopy(value))
        for dimension in ('applicability', 'counterevidence'):
            value['items']['source:ev1:' + dimension] = value['items'].pop('source:ev-1:' + dimension)
        return _raw(prepared, content=json.dumps(value), model=profile.model)

    original_contract = output_catalog.contract_for_call
    def old_contract(kind, user):
        contract = original_contract(kind, user)
        if kind == 'research_reviewer':
            contract = contract.model_copy(update={
                'output_schema': _review(json.loads(user), False, field_references=False),
                'semantic_validator': 'research_reviewer/v1'})
        return contract
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fixture')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with execution_scope(db, kind='review', budget_microusd=200_000,
                         config={'recovery_policy': {'model_transport': {
                             'protocol': 'model-transport-recovery/v1', 'enabled': True,
                             'max_attempts': 3, 'backoff_seconds': [0, 0], 'jitter_fraction': 0,
                             'http_statuses': [500], 'retry_closed_unknown': False}}}):
        reviewers = _live_suite(db)[:1]
        _, packet, binding, policy = _inputs(db, reviewers=reviewers)
        packet['candidate_evidence'] = {'protocol': 'candidate-evidence/v2', 'checklist': [
            {'atom_id': 'ev-1', 'dimension': d, 'criterion': 'source:ev-1:' + d,
             'allowed_evidence_ids': ['ev-1']} for d in ('applicability', 'counterevidence')]}
        packet['required_criteria'] += [c['criterion'] for c in packet['candidate_evidence']['checklist']]
        packet = with_review_catalog(packet)
        binding.update(packet_hash=reviews._sha(packet), policy_version=LIGHT_POLICY)
        policy.update(mode='live', budget_microusd=200_000, policy_version=LIGHT_POLICY,
                      author_model_family='author-fixture',
                      candidate_evidence_protocol='candidate-evidence/v2', required_criteria=packet['required_criteria'])
        bundle = reviews.create_bundle(db.conn, binding=binding, packet=packet, stage='idea', policy=policy)
        with monkeypatch.context() as old:
            old.setattr(output_catalog, 'contract_for_call', old_contract)
            old.setattr(output_projection, '_review_reference_contract', lambda *a: None)
            assert reviews.run_bundle(db, bundle, reviewers)['status'] == 'unavailable'
        assert len(sent) == 2
        origin = db.fetchone("SELECT operation_id FROM execution_operations WHERE kind='research_reviewer'")['operation_id']
        protected = ('execution_operations', 'execution_attempts', 'execution_raw_responses',
                     'research_review_attempts', 'research_review_bundles')
        before = {t: [dict(r) for r in db.fetchall('SELECT * FROM ' + t)] for t in protected}
        settlements_before = [dict(r) for r in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")]
        failures = [dict(r) for r in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_processing' AND json_extract(result_json,'$.status')='invalid'")]
        budget = RuntimeService(db.conn).budget()
        count = db.conn.total_changes
        preview = preview_recovery(db.conn, origin)
        assert preview['status'] == 'ready' and preview['recovery_protocol'] == REVIEW_REFERENCE_VERSION
        assert db.conn.total_changes == count
        result = reviews.run_bundle(db, bundle, reviewers)
        assert result['status'] == 'needs_revision'
        proof = consumed_output_receipt(db.conn, origin)
        assert proof['result'] == expected[0]
        assert proof['raw_id'] == OperationService(db.conn).get(origin)['raw']['raw_id']
        assert reviews.run_bundle(db, bundle, reviewers) == result
        assert len(sent) == 2
        assert {t: [dict(r) for r in db.fetchall('SELECT * FROM ' + t)] for t in protected} == before
        assert [dict(r) for r in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_settlement'")] == settlements_before
        assert [dict(r) for r in db.fetchall("SELECT * FROM execution_commands WHERE kind='operation_processing' AND json_extract(result_json,'$.status')='invalid'")] == failures
        assert RuntimeService(db.conn).budget() == budget


def test_scoped_pointer_fast_path_retains_exact_reference_domain():
    from edara.framework.research.reviews import _valid_ref
    packet={'target':{'payload':{'zero':0,'no':False,'blank':'','none':None,'a/b':{'~key':'value'}}},
            'evidence':[{'evidence_id':'ev-known'}, {'evidence_id':'packet:/unusual-id'}],
            'secret':{'text':'outside material scope'}}
    for ref in ('packet:/target/payload/zero','packet:/target/payload/no',
                'packet:/target/payload/a~1b/~0key','ev-known','packet:/unusual-id'):
        assert _valid_ref(ref,packet)
    for ref in ('packet:/','packet:/target/payload/blank','packet:/target/payload/none',
                'packet:/secret/text','packet:/target/payload/missing','ev-unknown'):
        assert not _valid_ref(ref,packet)
    assert not _valid_ref('ev-known',packet,evidence_ids=set())
    assert _valid_ref('packet:/target/payload/zero',packet,evidence_ids=set())


def test_source_check_allows_packet_context_evidence_when_required_atom_is_cited():
    packet, _, contract, value = case()
    # Citing both the required supporting atom and another admitted packet atom succeeds.
    value['items']['source:ev-1:semantics']['evidence_ids'] = ['ev-1', 'ev-2']
    assert decode_output(value, contract)['payload'] == value
    assert reviews._validate_output(value, packet['required_criteria'], packet, arbiter=False) == value
    # Non-pass finding may also cite contextual counterevidence in the same packet.
    value['items']['source:ev-1:semantics'].update(
        verdict='partial',
        evidence_ids=['ev-2'],
        required_changes=['Reconcile ev-1 scope with ev-2 boundary.'],
    )
    assert decode_output(value, contract)['payload'] == value
    assert reviews._validate_output(value, packet['required_criteria'], packet, arbiter=False) == value


def test_topic_optional_extensions_validation_requirements_and_problem_scope_pointers_valid():
    packet = with_review_catalog({
        'target': {'kind': 'method', 'payload': {'title': 'Candidate Method', 'steps': ['Step 1'], 'validation': ['Metric 1']}},
        'topic': {
            'problem_scope': 'Core algorithmic comparison under bounded compute.',
            'questions': [{'rq_id': 'primary', 'question': 'Core question'}],
            'validation_requirements': [{'validation_id': 'val-1', 'text': 'Match baseline compute budget.'}],
            'optional_extensions': ['Evaluate secondary modality if budget allows.'],
            'user_constraints': ['Budget <= 200 GPU-hours'],
            'constraint_records': [{'kind': 'requirement', 'text': 'Budget <= 200 GPU-hours'}],
            'exclusion': ['No experiment execution'],
        },
        'evidence': [{'evidence_id': 'ev-1', 'claim': 'Bounded observation'}],
        'required_criteria': ['grounding', 'constraints', 'rq:primary'],
    })
    delivered = {'packet': packet, 'stage': 'method', 'role': 'reviewer'}
    contract = contract_for_call('research_reviewer', json.dumps(delivered))
    value = {
        'items': {
            'grounding': {'verdict': 'pass', 'reason': 'Grounded in ev-1.', 'evidence_ids': ['ev-1'], 'required_changes': []},
            'constraints': {'verdict': 'pass', 'reason': 'Respects constraints.', 'evidence_ids': ['packet:/topic/problem_scope', 'packet:/topic/validation_requirements/0', 'packet:/topic/constraint_records/0'], 'required_changes': []},
            'rq:primary': {'verdict': 'pass', 'reason': 'Answers primary.', 'evidence_ids': ['packet:/topic/questions/0'], 'required_changes': []},
        },
        'carried_limits': [
            {
                'text': 'Address optional extension in proposal if within compute ceiling.',
                'required_by': 'proposal_to_plan_design',
                'evidence_refs': ['packet:/topic/optional_extensions/0'],
            }
        ],
    }
    assert decode_output(value, contract)['payload'] == value
    assert reviews._validate_output(value, packet['required_criteria'], packet, arbiter=False) == value
    # Empty optional_extensions (e.g. claim_bound=True) remains non-citable.
    empty_pkt = {**packet, 'topic': {**packet['topic'], 'optional_extensions': []}}
    assert not reviews._valid_ref('packet:/topic/optional_extensions/0', empty_pkt)


def test_out_of_range_packet_list_pointer_normalizes_to_allowed_parent_and_rejects_invalid():
    packet = with_review_catalog({
        'target': {'kind': 'method', 'payload': {'title': 'Candidate Method', 'steps': ['Step 0', 'Step 1']}},
        'topic': {
            'questions': [{'rq_id': 'primary', 'question': 'Core question'}],
            'optional_extensions': [],
        },
        'evidence': [{'evidence_id': 'ev-1', 'claim': 'Bounded observation'}],
        'required_criteria': ['grounding', 'rq:primary'],
    })
    delivered = {'packet': packet, 'stage': 'method', 'role': 'reviewer'}
    contract = contract_for_call('research_reviewer', json.dumps(delivered))

    # Off-by-one numeric index on a non-empty list normalizes to its allowed parent list pointer
    # and preserves uniqueItems when the parent pointer is already present.
    off_by_one = {
        'items': {
            'grounding': {'verdict': 'pass', 'reason': 'Grounded in ev-1.', 'evidence_ids': ['ev-1'], 'required_changes': []},
            'rq:primary': {
                'verdict': 'pass',
                'reason': 'Addressed by steps.',
                'evidence_ids': ['packet:/target/payload/steps', 'packet:/target/payload/steps/2'],
                'required_changes': [],
            },
        }
    }
    decoded = decode_output(off_by_one, contract)
    assert decoded['payload']['items']['rq:primary']['evidence_ids'] == ['packet:/target/payload/steps']
    assert decoded.get('recovery_protocol') == 'output-packet-list-parent-ref/v1'
    assert any(c.get('rule') == 'packet_list_parent_ref' for c in decoded['changes'])
    assert reviews._validate_output(decoded['payload'], packet['required_criteria'], packet, arbiter=False) == decoded['payload']

    # Fabricated evidence IDs, missing fields, and empty-list pointers MUST still fail strictly.
    for bad_ref in (
        'ev-fake',
        'packet:/target/payload/missing/0',
        'packet:/topic/optional_extensions/0',
        'packet:/target/payload/title/0',
    ):
        bad = deepcopy(off_by_one)
        bad['items']['rq:primary']['evidence_ids'] = [bad_ref]
        with pytest.raises(OutputIssue):
            decode_output(bad, contract)


