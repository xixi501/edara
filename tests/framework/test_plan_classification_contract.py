"""Only unclassified original obligations can receive author stage declarations."""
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
from edara.framework.policy.plan_revision import assemble_plan
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_plan_source_definitions import packet, edit, source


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


def classified_packet(*, include_unclassified=False, initial=False):
    value = packet()
    typed = {**source(), 'requirement_id': 'already-typed', 'verification_stage': 'preparation'}
    value['plan_requirements'] = [typed, *([source()] if include_unclassified else [])]
    if initial:
        value['target'] = None
        value.pop('base_version_id')
    # Refresh only this unsent fixture's schema; no saved request is modified.
    value['output_schema'] = plan_output_schema(value)
    return value


def declaration(identity='already-typed'):
    return {'requirement_id': identity, 'verification_stage': 'preparation',
            'reason': 'Retain the existing preparation obligation without claiming completion.'}


@pytest.mark.parametrize('initial', [False, True])
def test_new_schema_excludes_typed_obligations_and_keeps_unclassified_sources(initial):
    p = classified_packet(include_unclassified=True, initial=initial)
    ids = p['output_schema']['$defs']['RequirementClassification']['properties']['requirement_id']['enum']
    assert ids == ['req-source']
    if initial:
        from tests.framework.test_plan_resource_references import value
        good = value(); good['requirement_classifications'] = [declaration('req-source')]
        bad = deepcopy(good); bad['requirement_classifications'] = [declaration()]
    else:
        good = edit(requirement_classifications=[declaration('req-source')])
        bad = edit(requirement_classifications=[declaration()])
    assert not list(Draft202012Validator(p['output_schema']).iter_errors(good))
    assert assemble_plan(good, p)['requirement_classifications'][0]['requirement_id'] == 'req-source'
    assert list(Draft202012Validator(p['output_schema']).iter_errors(bad))
    with pytest.raises(FrameworkError, match='exact unclassified'):
        assemble_plan(bad, p)


def test_no_unclassified_obligations_allows_omission_or_empty_list_only():
    p = classified_packet(); before = deepcopy(p['plan_requirements'])
    assert p['output_schema']['$defs']['RequirementClassification']['properties']['requirement_id'] is False
    for value in [edit(objective='Clarify the prospective comparison.'), edit(requirement_classifications=[])]:
        assert not list(Draft202012Validator(p['output_schema']).iter_errors(value))
        assert not assemble_plan(value, p).get('requirement_classifications')
    assert p['plan_requirements'] == before
    assert list(Draft202012Validator(p['output_schema']).iter_errors(edit(requirement_classifications=[declaration()])))


def test_legacy_consumer_reports_all_invalid_classification_references_together():
    p = classified_packet(include_unclassified=True)
    p.pop('requirement_classification_contract')
    p['output_schema'] = plan_output_schema(p)
    bad = edit(requirement_classifications=[declaration(), declaration(), declaration('req-source')])
    with pytest.raises(FrameworkError) as error:
        assemble_plan(bad, p)
    problem = error.value.diagnostics['failures'][0]
    assert problem['field_path'] == 'replacements.requirement_classifications'
    assert problem['expected'] == ['req-source']
    assert problem['actual'] == ['already-typed', 'already-typed', 'req-source']


def test_typed_requirement_echo_is_corrected_and_replay_is_free(env):
    db, client, responses, sent, _ = env
    p = classified_packet(); before = deepcopy(p['plan_requirements'])
    bad = edit(objective='Clarify the prospective comparison.', requirement_classifications=[declaration()])
    good = edit(objective='Clarify the prospective comparison.')
    responses.extend([bad, good])
    result = author_payload(db, client, p, job_id='origin', kind='experiment_plan')
    assert result['objective'] == good['replacements']['objective']
    assert not result.get('requirement_classifications') and p['plan_requirements'] == before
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


@pytest.mark.parametrize('legacy', [False, True])
def test_classification_errors_use_at_most_one_bounded_repair_slot(env, legacy):
    db, client, responses, sent, _ = env
    p = classified_packet(); bad = edit(requirement_classifications=[declaration()])
    if legacy:
        p.pop('requirement_classification_contract')
        p['output_schema'] = plan_output_schema(p)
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


@pytest.mark.parametrize('invalid', [False, True])
def test_saved_schema_wire_and_original_failure_stay_frozen(env, invalid):
    db, client, responses, sent, _ = env
    current = classified_packet(); old = deepcopy(current)
    old.pop('requirement_classification_contract')
    old['authoring_guidance'] = 'Frozen previous source-classification guidance.'
    old['output_schema'] = plan_output_schema(old)
    assert old['output_schema'] != current['output_schema']
    value = edit(requirement_classifications=[declaration()]) if invalid else edit(objective='Clarify the comparison.')
    assert not list(Draft202012Validator(old['output_schema']).iter_errors(value))
    responses.append(value)
    if invalid:
        responses.append(edit(objective='Clarify the comparison.'))
    result = author_payload(db, client, old, job_id='origin', kind='experiment_plan')
    origin = client.last_call_id; saved = OperationService(db.conn).get(origin)['request']
    if invalid:
        assert result['objective'] == 'Clarify the comparison.'
        assert not result.get('requirement_classifications')
        assert correction_preview(db.conn, origin)['status'] == 'corrected_pending_consumer'
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, current, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == (2 if invalid else 1) and RuntimeService(db.conn).budget() == money
    assert OperationService(db.conn).saved_result(origin)['result'] == value
    assert json.loads(saved['user']) == old
    assert OperationService(db.conn).get(origin)['request'] == saved
