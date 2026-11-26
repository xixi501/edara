"""Scientific proof reuse must not retain stale dispatch or send authority."""
import json
from collections import Counter
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.read_scope import memoized_read
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.effects import EffectService
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.research_rounds import read_scope_key
from edara.framework.research.models import VersionRequest
from edara.framework.research.service import ResearchService
from tests.framework.test_research_versions import research, idea_request, approve
from tests.framework.test_execution_operations import db, _prepare
from tests.framework.test_experiment_effects import job


TREE_CONFIG = {"mode": "fake", "authorization_scope": "research_preparation",
    "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "preparation_ready"}}


def _chain(research, label):
    db, svc, contract = research
    first = idea_request(contract, artifact="idea-" + label, key="idea-" + label)
    idea = svc.create_version(first.model_copy(update={"payload": {
        **first.payload, "prediction": "Observe the controlled outcome under route " + label}}))
    assert approve(db, svc, idea)["qualification"] == "eligible"
    method = svc.create_version(VersionRequest(artifact_id="method-" + label, kind="method", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
        idempotency_key="method-" + label, reason="Design this exact qualified Idea",
        execution_context={"source": "test", "actor": "designer"},
        payload={"title": "Bounded method", "steps": ["Compare the conditions under route " + label],
            "validation": ["Estimate the declared observable."], "required_evidence": ["e1"]}))
    assert approve(db, svc, method)["qualification"] == "eligible"
    proposal = svc.create_version(VersionRequest(artifact_id="proposal-" + label, kind="proposal", expected_head=None,
        topic_contract_version=contract["version_id"], dependency_version_ids=(method["version_id"],),
        idempotency_key="proposal-" + label, reason="Present this exact reviewed Method",
        execution_context={"source": "test", "actor": "editor"},
        payload={"title": "Bounded prospective comparison", "problem": "The contrast remains unresolved.",
            "gap": "A controlled comparison is missing.", "idea": "Compare the declared conditions.",
            "method": method["payload"]["steps"], "validation": method["payload"]["validation"],
            "rq_coverage": {"rq-1": "direct"},
            "claims": [{"section": "problem", "text": "The source observation motivates this comparison.", "evidence_ids": ["e1"]}]}))
    assert approve(db, svc, proposal)["qualification"] == "eligible"
    return idea, method, proposal


def test_exact_parent_proofs_shared_only_within_binding_or_dependency_phase(research, monkeypatch):
    from edara.framework.policy import tree_store
    database, scientific, contract = research
    idea, method, proposal = _chain(research, 'proof-reuse')
    tree_store.ensure_tree_schema(database.conn)
    reads = Counter()
    original = ResearchService._evidence.__wrapped__

    @memoized_read
    def evidence(self, identity):
        # Current dependencies and historical Review proofs retain distinct
        # scientific scopes even when they happen to contain the same source.
        reads[(read_scope_key(self.conn), identity)] += 1
        return original(self, identity)

    monkeypatch.setattr(ResearchService, '_evidence', evidence)
    with execution_scope(database, kind='fixture', config=TREE_CONFIG, budget_microusd=100_000) as execution:
        tree_store.insert_branch(
            database.conn,
            branch_id='br-proof',
            execution_id=execution['execution_id'],
            artifact_id=idea['artifact_id'],
            kind='idea',
            fork_reason='initial',
        )
        identity = start_job(database, kind='policy_author_experiment_plan', phase='p2',
            payload={'decision': {'parent_versions': [method['version_id'], proposal['version_id']]}})
        frozen = database.fetchone('SELECT input_bindings_json FROM jobs WHERE job_id=?', (identity,))[0]
        assert set(json.loads(frozen)['parent_review_bindings']) == {method['version_id'], proposal['version_id']}
        assert reads and set(reads.values()) == {1}
        runtime = RuntimeService(database.conn)
        for _ in range(2):
            reads.clear()
            runtime.check_job_dependencies(identity)
            assert reads and set(reads.values()) == {1}
        scientific.create_version(idea_request(contract, artifact=idea['artifact_id'], head=idea['version_id'],
            key='new-material', payload={**idea['payload'], 'prediction': 'A changed prediction requires a new Review.'}))
        with pytest.raises(FrameworkError) as changed:
            runtime.check_job_dependencies(identity)
        assert changed.value.code == 'runtime_inputs_changed'
        assert database.fetchone('SELECT input_bindings_json FROM jobs WHERE job_id=?', (identity,))[0] == frozen


def test_model_claim_rechecks_lease_after_scientific_verification(db, monkeypatch):
    with execution_scope(db, kind='fixture', budget_microusd=100_000):
        operations, _ = _prepare(db)
        before = operations.runtime.budget()
        original = operations.runtime.check_job_dependencies

        def slow_verification(identity):
            original(identity)
            monkeypatch.setattr(operations.runtime, 'clock', lambda: time.time() + 1000)

        monkeypatch.setattr(operations.runtime, 'check_job_dependencies', slow_verification)
        with pytest.raises(FrameworkError) as expired:
            operations.claim('op-1')
        assert expired.value.code == 'runtime_lease_lost'
        assert operations.get('op-1')['attempts'] == []
        assert operations.runtime.budget() == before


@pytest.mark.parametrize('boundary', ['claim', 'start'])
def test_effect_rechecks_lease_after_verification_without_releasing_holds(db, monkeypatch, boundary):
    effects = EffectService(db.conn)
    effects.initialize()
    with execution_scope(db, kind='fixture', budget_microusd=100):
        effects.prepare('effect', job_id=job(db), kind='docker', request={'node': 'fixed'}, quote_microusd=40)
        if boundary == 'start':
            effects.claim('effect')
        before = effects.runtime.budget()
        attempts = effects.get('effect')['attempts']
        original = effects.runtime.check_job_dependencies

        def slow_verification(identity):
            original(identity)
            monkeypatch.setattr(effects.runtime, 'clock', lambda: time.time() + 1000)

        monkeypatch.setattr(effects.runtime, 'check_job_dependencies', slow_verification)
        with pytest.raises(FrameworkError) as expired:
            effects.claim('effect') if boundary == 'claim' else effects.intent('effect', 'start')
        assert expired.value.code == 'runtime_lease_lost'
        assert effects.get('effect')['attempts'] == attempts
        assert effects.runtime.budget() == before
        assert not db.fetchone("SELECT 1 FROM execution_commands WHERE kind='effect_intent'")
