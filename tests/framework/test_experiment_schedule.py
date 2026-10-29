import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.store import digest
from edara.framework.experiments.bridge import APIBridge
from edara.framework.experiments.effects import EffectService
from edara.framework.experiments.models import resolve_model_bindings
from edara.framework.experiments.schedule import bridge_protocol, quote_schedule, verify_preconditions
from tests.framework.test_experiment_effects import db, job
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile


def schedule():
    return {'plan_version_id': 'plan', 'slots': [
        {'slot_id': 'a-u1', 'node_id': 'measure', 'profile_version': 'p1', 'unit_id': 'u1', 'condition': 'c1'},
        {'slot_id': 'b-u2', 'node_id': 'measure', 'profile_version': 'p2', 'unit_id': 'u2', 'condition': 'c2'},
        {'slot_id': 'a-final', 'node_id': 'measure', 'profile_version': 'p1', 'unit_id': 'u1', 'condition': 'c1', 'round': 1,
         'dependencies': ['a-u1']}], 'max_calls_by_profile': {'p1': 2, 'p2': 1}, 'preconditions': []}


def inputs():
    plan = {'protocol': [{'kind': 'compute', 'node_id': 'prepare', 'dependencies': []},
                        {'kind': 'model', 'node_id': 'measure', 'user': 'Measure {unit_id} round {round}', 'dependencies': ['prepare']}],
            'units': ['u1', 'u2'], 'conditions': ['c1', 'c2']}
    first, second = _profile().model_dump(mode='json'), _profile().model_dump(mode='json')
    second['model'] = 'different-fixture-model'
    return plan, {'experiment_model_profiles': {'p1': first, 'p2': second}}


def test_explicit_schedule_counts_only_declared_slots_and_does_not_fabricate_compute_proof():
    plan, config = inputs()
    resolved = resolve_model_bindings('plan', plan, config, schedule(), require_preconditions=False)
    assert resolved['calls_by_profile'] == {'p1': 2, 'p2': 1}
    assert resolved['required_compute_nodes'] == ['prepare']
    quoted = quote_schedule(resolved, config['experiment_model_profiles'])
    assert sum(p['calls'] for p in quoted['profiles']) == 3
    assert quoted['cost_bound_microusd'] > 0
    with pytest.raises(FrameworkError, match='every compute'):
        resolve_model_bindings('plan', plan, config, schedule())


def test_homogeneous_participants_can_share_model_without_collapsing_paid_slots():
    plan, config = inputs(); value = schedule()
    value['slots'] = [value['slots'][0] | {'slot_id': 'one', 'participant_id': 'one'},
                      value['slots'][0] | {'slot_id': 'two', 'participant_id': 'two'}]
    value['max_calls_by_profile'] = {'p1': 2}
    resolved = resolve_model_bindings('plan', plan, config, value, require_preconditions=False)
    assert resolved['calls_by_profile'] == {'p1': 2}


@pytest.mark.parametrize('change', ['duplicate', 'cap', 'foreign_profile', 'foreign_node', 'foreign_condition', 'cycle'])
def test_schedule_rejects_ambiguous_or_unbound_execution(change):
    plan, config = inputs(); value = schedule()
    if change == 'duplicate': value['slots'].append(value['slots'][0])
    elif change == 'cap': value['max_calls_by_profile']['p1'] = 1
    elif change == 'foreign_profile': value['slots'][0]['profile_version'] = 'absent'; value['max_calls_by_profile'] = {'p1': 1, 'p2': 1, 'absent': 1}
    elif change == 'foreign_node': value['slots'][0]['node_id'] = 'different'
    elif change == 'foreign_condition': value['slots'][0]['condition'] = 'different'
    else: value['slots'][0]['dependencies'] = ['a-final']
    with pytest.raises((ValueError, FrameworkError)):
        resolve_model_bindings('plan', plan, config, value, require_preconditions=False)


def test_compute_precondition_requires_original_bound_receipt_and_input(db):
    plan, config = inputs(); value = schedule()
    effects = EffectService(db.conn); effects.initialize()
    with execution_scope(db, kind='preparation', config={'authorization_scope': 'preparation'}, budget_microusd=0):
        parent = job(db)
        wire = {'program': {'task_kind': 'preflight', 'node_id': 'prepare', 'plan_version_id': 'plan',
                           'implementation_id': 'implementation', 'input_data': {'source': 'fixed'}}}
        effects.prepare('precondition', job_id=parent, kind='docker', request=wire)
        effects.claim('precondition', job_id=parent)
        value['preconditions'] = [{'node_id': 'prepare', 'effect_id': 'precondition', 'input_sha256': digest(wire['program']['input_data'])}]
        resolved = resolve_model_bindings('plan', plan, config, value)
        with pytest.raises(FrameworkError):
            verify_preconditions(db.conn, resolved, job_id=parent, implementation_id='implementation')
        effects.capture('precondition', {'status': 'succeeded', 'output': {'actual': 4}})
        proof = verify_preconditions(db.conn, resolved, job_id=parent, implementation_id='implementation')
        assert proof[0]['raw_id']
        with pytest.raises(FrameworkError, match='different Plan'):
            verify_preconditions(db.conn, resolved, job_id=parent, implementation_id='other')


def test_explicit_bridge_projects_declared_dependencies_and_replays_without_cartesian_calls(db, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'fixture')
    plan, config = inputs(); plan['protocol'][1]['dependencies'] = []; plan['protocol'] = plan['protocol'][1:]
    resolved = resolve_model_bindings('plan', plan, config, schedule())
    protocol = bridge_protocol(resolved, config['experiment_model_profiles'], 'commitment', subject_inputs={'u1': {'visible': 1}})
    sent = []
    async def send(prepared, profile):
        sent.append(profile.model)
        return _raw(prepared, content=json.dumps({'subject': profile.model}), model=profile.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    with execution_scope(db, kind='experiment', config={'mode': 'live', 'authorization_scope': 'execution'}, budget_microusd=100000):
        parent = job(db); bridge = APIBridge(db, protocol)
        for slot in schedule()['slots']:
            result = bridge.invoke(slot_id=slot['slot_id'], job_id=parent)
        assert len(sent) == 3
        assert bridge.invoke(slot_id='a-final', job_id=parent) == result and len(sent) == 3
        from edara.framework.execution.operations import OperationService
        request = OperationService(db.conn).get(result['operation_id'])['request']
        material = json.loads(request['user'])
        assert list(material['dependencies']) == ['a-u1'] and material['slot']['round'] == 1
        with pytest.raises(FrameworkError): bridge.invoke(slot_id='not-declared', job_id=parent)


def test_preparation_cannot_invoke_subject_even_with_constructed_protocol(db):
    plan, config = inputs(); plan['protocol'] = [plan['protocol'][1] | {'dependencies': []}]
    protocol = bridge_protocol(resolve_model_bindings('plan', plan, config, schedule()), config['experiment_model_profiles'], 'c')
    with execution_scope(db, kind='preparation', config={'mode': 'fake', 'authorization_scope': 'preparation'}):
        with pytest.raises(FrameworkError, match='cannot invoke'):
            APIBridge(db, protocol).invoke(slot_id='a-u1', job_id=job(db))
