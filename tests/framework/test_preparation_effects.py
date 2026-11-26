import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.experiments.effects import EffectService
from edara.framework.execution.service import RuntimeService
from tests.framework.test_experiment_effects import db, job


def test_confirmed_public_read_failure_can_retry_without_rewriting_attempt(db):
    effects = EffectService(db.conn); effects.initialize()
    with execution_scope(db, kind='prepare', budget_microusd=100):
        parent = job(db)
        effects.prepare('read', job_id=parent, kind='resource_download', request={'url': 'fixture'},
                        retry_policy={'schema_version': 'preparation-read-retry/v1', 'max_attempts': 2})
        assert effects.claim('read')['attempt_number'] == 1
        effects.confirmed_failure('read', {'status': 503, 'body': 'original'}, retryable=True)
        original = dict(db.fetchone("SELECT * FROM execution_commands WHERE kind='operation_transport_receipt' AND json_extract(result_json,'$.operation_id')='read'"))
        assert effects.claim('read')['attempt_number'] == 2
        effects.capture('read', {'status': 'succeeded', 'value': 7})
        saved = effects.receipt('read')['result']
        assert saved['value'] == 7
        assert effects.get('read')['raw']['attempt_number'] == 2
        assert dict(db.fetchone("SELECT * FROM execution_commands WHERE kind='operation_transport_receipt' AND json_extract(result_json,'$.operation_id')='read'")) == original
        assert len(effects.get('read')['attempts']) == 2
        assert RuntimeService(db.conn).budget()['outstanding_hold_microusd'] == 0


def test_confirmed_read_exhaustion_can_publish_terminal_failure(db):
    effects = EffectService(db.conn); effects.initialize()
    with execution_scope(db, kind='prepare', budget_microusd=0):
        effects.prepare('read', job_id=job(db), kind='resource_download', request={},
                        retry_policy={'schema_version': 'preparation-read-retry/v1', 'max_attempts': 1})
        effects.claim('read'); effects.confirmed_failure('read', {'http': 404}, retryable=False)
        with pytest.raises(FrameworkError, match='exhausted'):
            effects.claim('read')
        effects.capture('read', {'status': 'failed', 'reason': 'unavailable'})
        assert effects.receipt('read')['result']['status'] == 'failed'
        assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='operation_settlement' AND json_extract(result_json,'$.operation_id')='read'")['n'] == 1


def test_old_effects_and_unknown_reads_never_gain_retry_permission(db):
    effects = EffectService(db.conn); effects.initialize()
    with execution_scope(db, kind='prepare', budget_microusd=0):
        parent = job(db)
        old = effects.prepare('old', job_id=parent, kind='docker', request={})
        assert 'retry_policy' not in old['definition']
        effects.claim('old'); effects.fail_unknown('old', 'connection lost')
        with pytest.raises(FrameworkError, match='Observe the original'):
            effects.claim('old')
        with pytest.raises(FrameworkError, match='Historical'):
            effects.confirmed_failure('old', {}, retryable=True)
        effects.prepare('new', job_id=parent, kind='resource_download', request={},
                        retry_policy={'schema_version': 'preparation-read-retry/v1', 'max_attempts': 3})
        effects.claim('new'); effects.fail_unknown('new', 'unresolved transfer owner')
        with pytest.raises(FrameworkError, match='reclassified'):
            effects.confirmed_failure('new', {'http': 503}, retryable=True)
        with pytest.raises(FrameworkError, match='Observe the original'):
            effects.claim('new')
