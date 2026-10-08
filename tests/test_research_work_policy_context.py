"""Development context admission retains source-bound remedies and real time limits."""
import json
import control_fixture as f
from test_agent_context_v5 import _v4_fixture
from edara.agent.research_work_policy import POLICY
from edara.agent import context_management as cm
from edara.agent.research_memory import CAPSULE_V5_CODEC
from edara.agent.store_v2 import ObjectRef, canonical_bytes
from edara.agent.task_state import CAPSULE_SCHEMA


def configure(monkeypatch):
    monkeypatch.setattr(f, 'CODECS', (*f.CODECS, CAPSULE_V5_CODEC))
    monkeypatch.setattr(cm, 'helper_implementation', lambda _: 'context-manager/v6')
    original = f.initialize_task
    def initialize(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['work_policy'] = POLICY
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(config)).as_dict()
        original(store, root)
    monkeypatch.setattr(f, 'initialize_task', initialize)


def test_native_context_progress_replays_and_reuses_original_extraction(tmp_path, monkeypatch):
    configure(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, proposer = _v4_fixture(store, monkeypatch, initialize=True)
        loop.step(created_at=f.NOW, policy_model=policy)
        _, ref, plan = cm.pending_plans(store.view())[0]
        assert plan['work_policy'] == POLICY and plan['helper_limits']['max_rounds'] is None
        assert plan['helper_limits']['active_timeout_ms'] == 5400000
        loop.step(created_at=f.NOW, policy_model=policy)
        loop.pause(created_at=f.NOW); loop.resume(created_at=f.NOW)
        loop.step(created_at=f.NOW, policy_model=policy)
        rows = sorted(cm.management_results(store.view(), ref), key=lambda r:r['state_ref']['sequence'])
        assert [r['step'] for r in rows] == ['extract', 'coverage']
        assert all(r['schema_version'] == 'edara.agent-context-management/v5' for r in rows)
        assert proposer.sends == 1
        assert store.verify()['verdict'] == 'passed'


def test_same_context_format_remedy_pauses_before_another_policy_call(tmp_path, monkeypatch):
    configure(monkeypatch)
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, proposer = _v4_fixture(store, monkeypatch, initialize=True)
        proposer.responses = iter(['{}'] * 4)
        for _ in range(3):
            loop.step(created_at=f.NOW, policy_model=policy)
        before = policy.transport.sends
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()['status'] == 'paused'
        assert policy.transport.sends == before and proposer.sends == 2
        assert 'development_no_progress' in json.dumps(loop.status())
        assert store.verify()['verdict'] == 'passed'
