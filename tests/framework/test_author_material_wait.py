"""Missing-input waits reuse frozen author receipts and the original replan path."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.store import digest, initialize
from edara.framework.policy.author_review import (
    author_material_fingerprint, author_material_waits, author_work_fingerprint,
    reject_repeated_author,
)
from edara.framework.policy.db import ensure_schema
from edara.framework.policy.observation_projection import compact_decision_observation
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import snapshot
from tests.framework.test_policy_science import _job, _science
from tests.framework.test_research_versions import research, idea_request


def handoff_case(research, *, needs='evidence_needed', corrupt=False):
    db, service, contract, science, mandate = _science(research)
    initialize(db.conn)
    ensure_schema(db)
    version = service.create_version(idea_request(contract))
    science.sync_families()
    view = snapshot(db.conn, budget_microusd=100_000)
    packet = {'base_version_id': version['version_id'], 'target': version['payload'],
        'upstream': [], 'evidence': [service._evidence('e1')], 'topic': contract,
        'requirements': [], 'plan_requirements': [], 'mandate_version': mandate['version_id'],
        'experimental_materials': {'resources': [], 'target_rq_ids': ['rq-1']},
        'task': {'proposed_change': 'Supply the missing scoring definition.'}}
    decision = {'action': 'author_artifact', 'target_version': version['version_id']}
    job = _job(db, 'saved-author')
    receipt = {'packet': deepcopy(packet), 'packet_sha256': digest(packet)}
    if corrupt:
        receipt['packet']['target'] = {'invented': 'not the frozen input'}
    science._receipt('author-packet:' + job,
        {'protocol': 'author-packet/v1', 'job_id': job, 'decision_sha256': digest(decision)}, receipt)
    result = {'status': 'needs_policy', 'version_id': version['version_id'],
        'author_result': 'unchanged', 'author_work_fingerprint': author_work_fingerprint(packet),
        'handoff': {'base_version_id': version['version_id'], 'needs_policy': needs,
                    'reason': 'The delegated materials lack the actual scoring input.'}}
    db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,observation_sha256,"
        "action,decision_json,status,result_json,created_at,observation_json,action_job_id) "
        "VALUES('saved-step','saved-run',1,'saved-step','snapshot','author_artifact',?,'done',?,'now',?,?)",
        (json.dumps(decision), json.dumps(result), json.dumps(view), job))
    db.conn.commit()
    return db, packet, view, version


def rephrase(packet):
    value = deepcopy(packet)
    value['task'] = {'proposed_change': 'Embed a complete scoring definition in the design.',
                     'strategy': {'mechanism': 'Describe this as a new author assignment.'}}
    return value


def test_reworded_missing_input_task_is_refused_readonly_before_another_author_call(research):
    db, packet, _, _ = handoff_case(research)
    changed = rephrase(packet)
    assert author_work_fingerprint(changed) != author_work_fingerprint(packet)
    assert author_material_fingerprint(changed) == author_material_fingerprint(packet)
    before = db.conn.total_changes
    db.conn.execute('PRAGMA query_only=ON')
    with pytest.raises(FrameworkError, match='unchanged inputs') as error:
        reject_repeated_author(db.conn, changed, 'new-author')
    assert error.value.code == 'revision_no_progress'
    assert db.conn.total_changes == before


@pytest.mark.parametrize('material', ['target', 'upstream', 'evidence', 'requirements',
    'plan_requirements', 'experimental_materials', 'mandate_version'])
def test_actual_new_material_is_not_blocked_by_the_old_handoff(research, material):
    db, packet, _, _ = handoff_case(research)
    changed = rephrase(packet)
    if material == 'evidence':
        changed['evidence'][0]['quote'] = 'A newly supplied operational scoring rule.'
    elif material == 'target':
        changed['target']['prediction'] = 'A different prospective contrast.'
    elif material == 'upstream':
        changed['upstream'] = [{'payload': {'contrast': 'A changed upstream scope'}}]
    elif material == 'experimental_materials':
        changed[material]['resources'] = [{'content_sha256': 'new-scoring-input'}]
    elif material == 'mandate_version':
        changed[material] = 'new-explicit-mandate'
    else:
        changed[material] = [{'text': 'A new source-bound requirement.'}]
    assert reject_repeated_author(db.conn, changed, 'new-author')


def test_scientific_choice_handoff_does_not_block_a_different_assignment(research):
    db, packet, _, _ = handoff_case(research, needs='scientific_choice')
    assert reject_repeated_author(db.conn, rephrase(packet), 'new-author')


@pytest.mark.parametrize('phase', ['received_raw', 'outcome_unknown'])
def test_original_sent_or_unknown_operation_retains_its_recovery(research, phase):
    db, packet, _, _ = handoff_case(research)
    _job(db, 'owned-author')
    db.execute('INSERT INTO calls(call_id,job_id,kind,provider,model,phase,cost_microusd,'
        'held_microusd,created_at,updated_at) VALUES(?,?,?,?,?,?,0,0,?,?)',
        ('original-call', 'owned-author', 'policy_author_experiment_plan', 'live', 'fixture', phase, 'now', 'now'))
    db.conn.commit()
    before = [dict(r) for r in db.fetchall('SELECT * FROM calls')]
    assert reject_repeated_author(db.conn, rephrase(packet), 'owned-author') is None
    assert [dict(r) for r in db.fetchall('SELECT * FROM calls')] == before


def test_corrupt_prior_packet_cannot_supply_a_material_wait_proof(research):
    db, packet, _, _ = handoff_case(research, corrupt=True)
    with pytest.raises(FrameworkError) as error:
        reject_repeated_author(db.conn, rephrase(packet), 'new-author')
    assert error.value.code == 'operation_identity_conflict'


def test_new_menu_and_wire_expose_wait_without_changing_historical_menu(research):
    db, packet, original, version = handoff_case(research)
    historical = deepcopy(original)
    historical.pop('author_material_waits', None)
    old_menu = offers_from_view(historical)
    current = deepcopy(original)
    current['budget']['remaining_microusd'] = 1  # Operational churn is not new material.
    current['author_material_waits'] = author_material_waits(db.conn, current)
    assert len(current['author_material_waits']['items']) == 1
    offers = offers_from_view(current)
    target = next(o for o in offers if o.action == 'author_artifact' and o.operation == 'revise'
                  and o.target_version == version['version_id'])
    assert not target.enabled and 'author_material_required' in target.blocking_reasons
    forks = [o for o in offers if o.action == 'author_artifact' and o.operation == 'fork'
             and o.target_version == version['version_id']]
    assert forks and all(not o.enabled and 'author_material_required' in o.blocking_reasons for o in forks)
    assert any(o.enabled and o.action == 'inspect' for o in offers)
    assert any(o.enabled and o.action == 'request_user_input' for o in offers)
    assert compact_decision_observation(current)['author_material_waits'] == current['author_material_waits']
    assert offers_from_view(historical) == old_menu
    current['evidence_bindings']['new-material'] = 'new-content-hash'
    assert author_material_waits(db.conn, current)['items'] == []
    current = deepcopy(original)
    current['research']['artifacts'] = []
    assert author_material_waits(db.conn, current)['items'] == []
