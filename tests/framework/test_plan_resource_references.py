"""Prospective resource needs never become invented registered resources."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.policy.author_contract import plan_output_schema
from edara.framework.policy.authoring import author_payload
from edara.framework.policy.plan_revision import configure_plan_packet, assemble_plan
from tests.framework.test_output_correction import env
from tests.framework.test_plan_design_binding import draft


def packet(entries=()):
    return configure_plan_packet({'topic': {'scope_rq_ids': ['rq-1']}, 'task': {},
        'target': None, 'upstream': [{'kind': 'proposal', 'version_id': 'proposal'}],
        'mandate_version': 'mandate', 'evidence': [], 'materials': [], 'problems': [],
        'experimental_materials': {'target_rq_ids': ['rq-1'], 'resources': [],
            'resource_inventory': {'entries': list(entries)}}})


def value():
    result = draft()
    result['resource_requirements'] = {}
    return result


@pytest.mark.parametrize('field,reference', [('access', 'resource_id'), ('model_api', 'candidate_ids'),
                                           ('compute', 'candidate_ids')])
def test_schema_and_consumer_reject_invented_or_wrong_kind_references(field, reference):
    p = packet([{'id': 'model-1', 'kind': 'model'}, {'id': 'compute-1', 'kind': 'compute'}])
    good = {'resource_id': 'model-1', 'purpose': 'Access the registered endpoint.'} if field == 'access' else {
        'need_id': 'need-1', 'reason': 'Perform the prospective comparison.',
        'candidate_ids': ['model-1' if field == 'model_api' else 'compute-1']}
    v = value(); v['resource_requirements'] = {field: [good]}
    assert not list(Draft202012Validator(p['output_schema']).iter_errors(v))
    assert assemble_plan(v, p)['resource_requirements'] == v['resource_requirements']
    for foreign in ('unregistered', 'compute-1' if field == 'model_api' else 'model-1'):
        if field == 'access' and foreign == 'model-1':
            continue
        bad = deepcopy(v)
        bad['resource_requirements'][field][0][reference] = foreign if reference == 'resource_id' else [foreign]
        assert list(Draft202012Validator(p['output_schema']).iter_errors(bad))
        with pytest.raises(FrameworkError) as error:
            assemble_plan(bad, p)
        assert error.value.code == 'plan_resource_reference_invalid'
        assert error.value.diagnostics['correctable']


def test_empty_inventory_allows_unbound_capabilities_but_never_access_placeholders():
    p = packet(); v = value()
    v['resource_requirements'] = {'compute': [{'need_id': 'compute', 'reason': 'Fit the prospective model.',
        'candidate_ids': [], 'minimum': {'memory_bytes': 1024}, 'require_verified': True}], 'access': []}
    v['limitations'] = ['Preparation must obtain and verify access; no allocation is available.']
    assert not list(Draft202012Validator(p['output_schema']).iter_errors(v))
    assert assemble_plan(v, p)['limitations'] == v['limitations']
    assert p['experimental_materials']['resource_inventory']['entries'] == []
    v['resource_requirements']['access'] = [{'resource_id': 'future-resource', 'purpose': v['limitations'][0]}]
    assert list(Draft202012Validator(p['output_schema']).iter_errors(v))


def test_legacy_resource_errors_are_reported_together_within_the_original_inventory():
    p = packet(); p.pop('resource_reference_contract')
    p['output_schema'] = plan_output_schema(p)
    bad = value()
    bad['resource_requirements'] = {'access': [
        {'resource_id': identity, 'purpose': 'Obtain before execution.'}
        for identity in ('future-data', 'future-platform', 'future-compute')]}
    with pytest.raises(FrameworkError) as error:
        assemble_plan(bad, p)
    failures = error.value.diagnostics['failures']
    assert len(failures) == 3 and all(item['expected'] == [] for item in failures)
    assert [item['actual'] for item in failures] == ['future-data', 'future-platform', 'future-compute']


def test_unknown_access_is_corrected_as_a_new_draft_and_replay_is_free(env):
    db, client, responses, sent, _ = env
    p = packet(); bad = value(); need = 'Preparation must obtain access and verify the declared capability.'
    bad['resource_requirements'] = {'access': [{'resource_id': 'future-resource', 'purpose': need}]}
    good = value(); good['limitations'] = [need]
    responses.extend([bad, good])
    result = author_payload(db, client, p, job_id='origin', kind='experiment_plan')
    assert result['limitations'] == [need] and result['resource_requirements'] == {}
    assert len(sent) == 2
    origin = client.last_call_id
    assert OperationService(db.conn).saved_result(origin)['result'] == bad
    assert client.last_output_receipt['scientific_content_equal'] is False
    assert client.last_output_receipt['requires'] == ['independent_stage_review']
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, p, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == 2 and RuntimeService(db.conn).budget() == money
    assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='experiment_resources'")


@pytest.mark.parametrize('legacy', [False, True])
def test_invalid_references_exhaust_the_existing_two_slots(env, legacy):
    db, client, responses, sent, _ = env
    p = packet(); bad = value()
    if legacy:
        p.pop('resource_reference_contract')
        p['output_schema'] = plan_output_schema(p)
    bad['resource_requirements'] = {'access': [{'resource_id': 'foreign', 'purpose': 'Unverified future access.'}]}
    responses.extend([bad, bad, bad])
    for _ in range(2):
        with pytest.raises(OutputIssue) as error:
            author_payload(db, client, p, job_id='origin', kind='experiment_plan')
        assert error.value.diagnostics['classification'] == 'correction_exhausted'
    assert len(sent) == 3
    assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='output_correction'")['n'] == 2


def test_saved_plan_packet_keeps_its_original_schema_and_wire(env):
    db, client, responses, sent, _ = env
    new = packet(); old = deepcopy(new)
    old.pop('resource_reference_contract'); old['authoring_guidance'] = 'Frozen previous guidance.'
    old.pop('plan_field_guidance_version'); old['field_ownership'] = {'seeds': 'Frozen old seed guidance.'}
    old['output_schema'] = plan_output_schema(old)
    assert old['output_schema'] != new['output_schema']
    responses.append(value())
    result = author_payload(db, client, old, job_id='origin', kind='experiment_plan')
    original = OperationService(db.conn).get(client.last_call_id)['request']
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, new, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == 1 and RuntimeService(db.conn).budget() == money
    assert json.loads(original['user']) == old
    assert OperationService(db.conn).get(client.last_call_id)['request'] == original


def test_saved_invalid_resource_uses_unused_correction_without_rewriting_history(env, monkeypatch):
    from edara.framework.policy import authoring
    db, client, responses, sent, _ = env
    current = packet(); old = deepcopy(current)
    old.pop('resource_reference_contract')
    old['output_schema'] = plan_output_schema(old)
    bad = value()
    bad['resource_requirements'] = {'access': [{'resource_id': 'future-access',
        'purpose': 'Preparation must obtain and verify access.'}]}
    assert not list(Draft202012Validator(old['output_schema']).iter_errors(bad))
    responses.append(bad)
    with monkeypatch.context() as patch:
        def legacy_consumer(*args):
            raise FrameworkError('plan_resource_reference_invalid',
                'Access requirements must name supplied registered resources')
        patch.setattr(authoring, 'validate_author_payload', legacy_consumer)
        with pytest.raises(OutputIssue) as error:
            author_payload(db, client, old, job_id='origin', kind='experiment_plan')
        assert error.value.diagnostics['classification'] == 'correction_blocked'
    origin = client.last_call_id
    original = OperationService(db.conn).get(origin)['request']
    failures = [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid'")]
    good = value(); good['limitations'] = ['Preparation must obtain and verify access.']
    responses.append(good)
    result = author_payload(db, client, current, job_id='origin', kind='experiment_plan')
    assert result['limitations'] == good['limitations'] and result['resource_requirements'] == {}
    assert len(sent) == 2 and client.last_output_receipt['requires'] == ['independent_stage_review']
    assert OperationService(db.conn).get(origin)['request'] == original
    assert OperationService(db.conn).saved_result(origin)['result'] == bad
    for failure in failures:
        assert dict(db.fetchone('SELECT * FROM execution_processing WHERE processing_id=?',
                                (failure['processing_id'],))) == failure
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, current, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == 2 and RuntimeService(db.conn).budget() == money
    assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='experiment_resources'")
