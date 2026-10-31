"""A successful context recovery bounds fresh calls without changing history."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.capacity_recovery import observed_bound, validate_observed_bound
from edara.framework.execution.correction import _history
from edara.framework.execution.operations import OperationService
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from tests.framework.test_capacity_recovery import rejection
from tests.framework.test_execution_operations import _job, _raw
from tests.framework.test_p1a_max_capacity import maximum_profile


CONTRACT = OutputContract(role='research_reviewer', semantic_validator='fixture/v1', schema={
    'type': 'object', 'properties': {'verdict': {'enum': ['insufficient']}}, 'required': ['verdict']})


def job(db, name):
    _job(db, name)
    db.execute('UPDATE jobs SET payload=? WHERE job_id=?', (json.dumps({'reviewer_id': 'independent-'+name}), name))
    db.conn.commit()


def transport(monkeypatch, rejections):
    sent = []
    async def send(prepared, profile):
        sent.append(deepcopy(prepared))
        return rejection(prepared) if len(sent) in rejections else _raw(prepared, content='{"verdict":"insufficient"}')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline')
    monkeypatch.setattr('edara.framework.providers.live.send_raw', send)
    return sent


def call(client, name):
    return client.complete_json('Keep the independent scientific judgment.', json.dumps({'target': name}),
        job_id=name, kind='research_reviewer', output_contract=CONTRACT)


def test_restart_reuses_successful_bound_and_keeps_original_calls_and_fees(tmp_path, monkeypatch):
    sent = transport(monkeypatch, {1})
    profile = maximum_profile()
    config = {'profile': profile.model_dump(mode='json')}
    path = tmp_path/'research.db'
    db = Database(path)
    with execution_scope(db, kind='fixture', config=config, budget_microusd=200000):
        job(db, 'first'); client = LiveModelClient(db, profile, budget_microusd=200000)
        assert call(client, 'first') == {'verdict': 'insufficient'}
        origin = client.last_call_id
        frozen = OperationService(db.conn).get(origin)
        fees = RuntimeService(db.conn).budget()
        changes = db.conn.total_changes
        bound = observed_bound(db.conn, profile.model_dump(mode='json'))
        assert db.conn.total_changes == changes
        assert bound['output_limit'] == 8192 and fees['unknown_hold_microusd'] > 0
        assert observed_bound(db.conn, profile.model_copy(update={'profile_id': 'another-config'}).model_dump(mode='json')) is None
    db.close()
    db = Database(path)
    try:
        with execution_scope(db, kind='continued', config=config, budget_microusd=200000):
            job(db, 'next'); client = LiveModelClient(db, profile, budget_microusd=200000)
            assert call(client, 'next') == {'verdict': 'insufficient'}
            next_op = OperationService(db.conn).get(client.last_call_id)
            assert [p.output_limit for p in sent] == [16384, 8192, 8192]
            assert next_op['profile'] == frozen['profile'] == profile.model_dump(mode='json')
            assert next_op['prepared']['capacity_decision']['budget_snapshot']['observed_output_bound'] == bound
            assert 'observed_output_bound' in next_op['prepared']['capacity_decision']['constraints']['binding']
            assert len(_history(db.conn, origin)) == 1 and _history(db.conn, client.last_call_id) == []
            money = RuntimeService(db.conn).budget()
            assert money['unknown_hold_microusd'] == fees['unknown_hold_microusd']
            assert call(client, 'next') == {'verdict': 'insufficient'} and len(sent) == 3
            assert RuntimeService(db.conn).budget() == money
            assert OperationService(db.conn).verify_receipt(client.last_call_id, 'next')['result'] == {'verdict': 'insufficient'}
            after = OperationService(db.conn).get(origin)
            assert all(after[k] == frozen[k] for k in ['raw', 'attempts', 'request', 'prepared', 'profile'])
    finally:
        db.close()


def test_larger_new_input_can_recover_again_without_requoting_an_earlier_request(tmp_path, monkeypatch):
    sent = transport(monkeypatch, {1, 4})
    profile = maximum_profile(); db = Database(tmp_path/'research.db')
    try:
        with execution_scope(db, kind='fixture', config={'profile': profile.model_dump(mode='json')}, budget_microusd=300000):
            client = LiveModelClient(db, profile, budget_microusd=300000)
            for name in ['first', 'saved', 'larger', 'later']:
                job(db, name); assert call(client, name) == {'verdict': 'insufficient'}
                if name == 'saved': saved = deepcopy(OperationService(db.conn).get(client.last_call_id))
                if name == 'larger': assert len(_history(db.conn, client.last_call_id)) == 1
            assert [p.output_limit for p in sent] == [16384, 8192, 8192, 8192, 4096, 4096]
            assert observed_bound(db.conn, profile.model_dump(mode='json'))['output_limit'] == 4096
            assert call(client, 'saved') == {'verdict': 'insufficient'} and len(sent) == 6
            assert OperationService(db.conn).get(client.last_call_id)['prepared'] == saved['prepared']
    finally:
        db.close()


def test_budget_restricted_success_does_not_claim_an_untested_ceiling(tmp_path, monkeypatch):
    sent = transport(monkeypatch, {1}); profile = maximum_profile(); db = Database(tmp_path/'research.db')
    try:
        with execution_scope(db, kind='fixture', config={'profile': profile.model_dump(mode='json')}, budget_microusd=24000):
            job(db, 'limited'); client = LiveModelClient(db, profile, budget_microusd=24000)
            assert call(client, 'limited') == {'verdict': 'insufficient'}
            assert len(sent) == 2 and sent[1].output_limit < sent[0].output_limit // 2
            assert observed_bound(db.conn, profile.model_dump(mode='json')) is None
    finally:
        db.close()


@pytest.mark.parametrize('field,value', [('raw_id','foreign'), ('processing_id','foreign'),
    ('operation_id','missing'), ('output_limit',4096), ('profile_sha256','wrong')])
def test_forged_bound_cannot_authorize_a_new_dispatch(tmp_path, monkeypatch, field, value):
    sent = transport(monkeypatch, {1}); profile = maximum_profile(); db = Database(tmp_path/'research.db')
    try:
        with execution_scope(db, kind='fixture', config={'profile': profile.model_dump(mode='json')}, budget_microusd=200000):
            client = LiveModelClient(db, profile, budget_microusd=200000)
            job(db, 'first'); call(client, 'first')
            snapshot = client.capacity_snapshot
            def forged(*args, **kwargs):
                value_snapshot = snapshot(*args, **kwargs)
                value_snapshot['observed_output_bound'][field] = value
                return value_snapshot
            # Pure quotes cannot bless ledger evidence; dispatch also checks
            # the original successful raw/processing receipt against the DB.
            monkeypatch.setattr(client, 'capacity_snapshot', forged)
            job(db, 'forged')
            with pytest.raises(FrameworkError, match='capacity|Capacity|bound|ceiling'):
                call(client, 'forged')
            assert len(sent) == 2
    finally:
        db.close()
