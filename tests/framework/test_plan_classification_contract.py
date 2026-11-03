"""Only unclassified original obligations can receive author stage declarations."""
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
from edara.framework.policy.plan_revision import assemble_plan
from tests.framework.test_output_correction import env
from tests.framework.test_plan_source_definitions import packet, edit, source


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
    assert client.last_output_receipt['requires'] == ['independent_stage_review']
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, p, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == 2 and RuntimeService(db.conn).budget() == money


@pytest.mark.parametrize('legacy', [False, True])
def test_classification_errors_use_only_the_existing_two_correction_slots(env, legacy):
    db, client, responses, sent, _ = env
    p = classified_packet(); bad = edit(requirement_classifications=[declaration()])
    if legacy:
        p.pop('requirement_classification_contract')
        p['output_schema'] = plan_output_schema(p)
    responses.extend([bad, bad, bad])
    for _ in range(2):
        with pytest.raises(OutputIssue) as error:
            author_payload(db, client, p, job_id='origin', kind='experiment_plan')
        assert error.value.diagnostics['classification'] == 'correction_exhausted'
    assert len(sent) == 3


@pytest.mark.parametrize('invalid', [False, True])
def test_saved_schema_wire_and_original_failure_stay_frozen(env, invalid, monkeypatch):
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
        # Reproduce the old consumer's uncorrectable diagnostic before upgrading.
        from edara.framework.policy import authoring
        with monkeypatch.context() as patch:
            def legacy_consumer(*args):
                raise FrameworkError('requirement_classification_unbound',
                    'Only the exact unclassified original requirement may be classified')
            patch.setattr(authoring, 'validate_author_payload', legacy_consumer)
            with pytest.raises(OutputIssue) as error:
                author_payload(db, client, old, job_id='origin', kind='experiment_plan')
            assert error.value.diagnostics['classification'] == 'correction_blocked'
    else:
        result = author_payload(db, client, old, job_id='origin', kind='experiment_plan')
    origin = client.last_call_id; saved = OperationService(db.conn).get(origin)['request']
    failures = [dict(r) for r in db.fetchall("SELECT * FROM execution_processing WHERE status='invalid'")]
    if invalid:
        responses.append(edit(objective='Clarify the comparison.'))
        result = author_payload(db, client, current, job_id='origin', kind='experiment_plan')
        assert result['objective'] == 'Clarify the comparison.'
        assert not result.get('requirement_classifications')
        assert client.last_output_receipt['requires'] == ['independent_stage_review']
        for failure in failures:
            assert dict(db.fetchone('SELECT * FROM execution_processing WHERE processing_id=?',
                                    (failure['processing_id'],))) == failure
    money = RuntimeService(db.conn).budget()
    assert author_payload(db, client, current, job_id='origin', kind='experiment_plan') == result
    assert len(sent) == (2 if invalid else 1) and RuntimeService(db.conn).budget() == money
    assert OperationService(db.conn).saved_result(origin)['result'] == value
    assert json.loads(saved['user']) == old
    assert OperationService(db.conn).get(origin)['request'] == saved
