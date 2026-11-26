"""Prospective resource needs never become invented registered resources."""
from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.correction import correction_preview
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputIssue
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.policy.author_contract import plan_output_schema
from edara.framework.policy.authoring import author_payload
from edara.framework.policy.plan_revision import configure_plan_packet, assemble_plan
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_plan_design_binding import draft


@pytest.fixture
def env(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    responses, sent = [], []

    async def send(prepared, profile):
        sent.append(prepared)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _raw(prepared, content=json.dumps(item), model=profile.model)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    client = LiveModelClient(db, _profile(), budget_microusd=100_000)
    with execution_scope(
        db,
        kind="fixture",
        budget_microusd=100_000,
        config={"profile": client.profile.model_dump(mode="json")},
    ) as execution:
        _job(db, "origin")
        yield db, client, responses, sent, execution
    db.close()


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
    preview = correction_preview(db.conn, origin)
    assert preview['status'] == 'corrected_pending_consumer'
    assert preview['remaining_attempts'] == 0
    assert preview['scientific_qualification'] == 'not_granted'
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, p, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == 2 and RuntimeService(db.conn).budget() == money
    assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='experiment_resources'")


@pytest.mark.parametrize('legacy', [False, True])
def test_invalid_references_exhaust_the_one_bounded_repair_slot(env, legacy):
    db, client, responses, sent, _ = env
    p = packet(); bad = value()
    if legacy:
        p.pop('resource_reference_contract')
        p['output_schema'] = plan_output_schema(p)
    bad['resource_requirements'] = {'access': [{'resource_id': 'foreign', 'purpose': 'Unverified future access.'}]}
    responses.extend([bad, bad])
    for _ in range(2):
        with pytest.raises((OutputIssue, FrameworkError)) as error:
            author_payload(db, client, p, job_id='origin', kind='experiment_plan')
        if legacy:
            assert error.value.code == 'output_contract_blocked'
            assert error.value.diagnostics['classification'] == 'schema'
            assert 'Output invalid after 1 bounded repair' in str(error.value)
        else:
            assert error.value.diagnostics['classification'] == 'schema'
    assert len(sent) == 2
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='output_correction'")['n'] == 1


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


def test_saved_invalid_resource_uses_bounded_correction_without_rewriting_history(env):
    db, client, responses, sent, _ = env
    current = packet(); old = deepcopy(current)
    old.pop('resource_reference_contract')
    old['output_schema'] = plan_output_schema(old)
    bad = value()
    bad['resource_requirements'] = {'access': [{'resource_id': 'future-access',
        'purpose': 'Preparation must obtain and verify access.'}]}
    assert not list(Draft202012Validator(old['output_schema']).iter_errors(bad))
    good = value(); good['limitations'] = ['Preparation must obtain and verify access.']
    responses.extend([bad, good])
    result = author_payload(db, client, old, job_id='origin', kind='experiment_plan')
    origin = client.last_call_id
    original = OperationService(db.conn).get(origin)['request']
    assert result['limitations'] == good['limitations'] and result['resource_requirements'] == {}
    assert len(sent) == 2
    assert correction_preview(db.conn, origin)['status'] == 'corrected_pending_consumer'
    assert OperationService(db.conn).get(origin)['request'] == original
    assert OperationService(db.conn).saved_result(origin)['result'] == bad
    assert json.loads(original['user']) == old
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, current, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == 2 and RuntimeService(db.conn).budget() == money
    assert not db.fetchone("SELECT 1 FROM sqlite_master WHERE name='experiment_resources'")
