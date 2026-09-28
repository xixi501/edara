import pytest

from edara.agent.proposal_contracts import EXPERIMENT_PLAN_SCHEMA
from edara.agent.research_cycle import CONFIG_SCHEMA, paper_ready, validate_cycle_config
from edara.agent.store_v2 import StateStoreError


def test_continuous_cycle_contract_is_versioned_and_explicit():
    value = {"schema_version": CONFIG_SCHEMA, "completion": "policy_stop"}
    assert validate_cycle_config(value) == value


@pytest.mark.parametrize("value", [
    None,
    {},
    {"schema_version": CONFIG_SCHEMA, "completion": "all_nodes_verified"},
    {"schema_version": "edara.research-cycle-config/v0", "completion": "policy_stop"},
])
def test_continuous_cycle_rejects_implicit_completion(value):
    with pytest.raises(StateStoreError):
        validate_cycle_config(value)


class _Ref:
    def __init__(self, sha256):
        self.sha256 = sha256


class _PaperView:
    def __init__(self, objects):
        self.objects = dict(objects)

    def reference(self, collection, key):
        return _Ref(key) if key in self.objects else None

    def read_object(self, ref):
        return self.objects[ref.sha256]


def _paper_context(*, conclusions=None, scope_mismatch=False):
    hashes = {name: name * 64 for name in (
        "a", "b", "c", "d", "e", "f", "g",
    )}
    scope = {
        "experiment_scope": "exploratory",
        "scope_reason": "Resolve the bounded uncertainty before scaling.",
        "upgrade_conditions": ["Upgrade when the result remains inconclusive."],
        "source_state_ref": {"schema_version": "edara.state-ref/v1", "run_id": "r", "sequence": 1, "sha256": hashes["g"]},
        "scope_state_ref_sha256": hashes["g"],
        "policy_view_sha256": hashes["f"],
    }
    plan = {"schema_version": EXPERIMENT_PLAN_SCHEMA, **scope}
    card = {
        "candidate_sha256": hashes["a"],
        "method_sha256": hashes["b"],
        "experiment_plan_sha256": hashes["c"],
        "evidence_view_sha256": hashes["d"],
        **scope,
    }
    if scope_mismatch:
        plan["scope_reason"] = "A different reason."
    review = {
        "scientifically_valid": True,
        "outcome": "negative",
        "conclusions": ["The measured effect did not meet the success rule."] if conclusions is None else conclusions,
        "limitations": ["The result is bounded by the current design."],
        "issues": [],
        "execution_card_sha256": hashes["c"],
        "collection_sha256": hashes["e"],
        "analysis_plan_sha256": hashes["f"],
        "primary_execution_sha256": hashes["a"],
        "verification_sha256": hashes["b"],
    }
    objects = {sha: {} for sha in hashes.values()}
    objects[hashes["c"]] = plan
    return {
        "review": review,
        "execution_card": card,
    }, _PaperView(objects)


def test_paper_ready_requires_conclusion_and_bound_generic_plan(monkeypatch):
    import edara.agent.proposal_contracts as contracts
    import edara.agent.research_revision as revision

    monkeypatch.setattr(contracts, "validate_complete_execution_card", lambda value: value)
    monkeypatch.setattr(contracts, "validate_experiment_plan", lambda value: value)
    monkeypatch.setattr(revision, "pending_requests", lambda view: [])

    context, view = _paper_context()
    assert paper_ready(view, context) is True

    empty_context, empty_view = _paper_context(conclusions=[])
    assert paper_ready(empty_view, empty_context) is False

    mismatch_context, mismatch_view = _paper_context(scope_mismatch=True)
    assert paper_ready(mismatch_view, mismatch_context) is False


def test_paper_ready_rejects_broken_proposal_chain(monkeypatch):
    import edara.agent.proposal_contracts as contracts
    import edara.agent.research_revision as revision

    monkeypatch.setattr(contracts, "validate_complete_execution_card", lambda value: value)
    monkeypatch.setattr(contracts, "validate_experiment_plan", lambda value: value)
    monkeypatch.setattr(revision, "pending_requests", lambda view: [])

    context, view = _paper_context()
    del view.objects[context["execution_card"]["method_sha256"]]
    assert paper_ready(view, context) is False
