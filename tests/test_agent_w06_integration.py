import json

import pytest

import native_proposal_fixture as f
from edara.agent.proposal_skills import (
    DESIGN_REVIEW_CAPABILITY,
    EXPERIMENT_DESIGN_CAPABILITY,
)
from edara.agent.store_v2 import StateStoreError
from edara.agent.turn_state import pending_turn
from edara.agent.plan_state import read_plan


def _advance_to(loop, policy, capability):
    for _ in range(192):
        view = loop.store.view()
        turn = pending_turn(view)
        if turn is None:
            if loop.research_context is not None and policy.pending_view() is None:
                loop.research_context.synchronize(loop.store)
            turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        if (turn is not None
                and turn["selected_action"]["action_type"] == "execute_skill"
                and turn["selected_action"]["capability_id"] == capability):
            return turn
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()["status"] == "running"
    raise AssertionError("Offline Proposal scenario did not reach " + capability)


def _advance_to_action(loop, policy, action_type):
    for _ in range(192):
        view = loop.store.view()
        turn = pending_turn(view)
        if turn is None:
            if loop.research_context is not None and policy.pending_view() is None:
                loop.research_context.synchronize(loop.store)
            turn = loop.select_next(created_at=f.NOW, policy_model=policy)
        if turn is not None and turn["selected_action"]["action_type"] == action_type:
            return turn
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()["status"] == "running"
    raise AssertionError("Offline Proposal scenario did not reach " + action_type)


def _artifacts(store, schema):
    return [
        (ref, store.read_object(ref))
        for _, ref in store.view().references("research_artifacts")
        if ref.object_schema == schema
    ]


def _run_to_adjudication(tmp_path, *, finding):
    store = f.open_store(tmp_path, create=True)
    loop, policy, transports = f.setup(store, initialize=True)
    transports[1].delegate.design_findings = [finding]
    original = transports[0].response

    def response(prompt_text):
        prompt = json.loads(prompt_text.split("\n<output_correction>", 1)[0])
        if prompt.get("operation") == "revise_linked_design":
            value, _, _ = transports[0].delegate.revise_linked(**prompt["inputs"])
            return value
        return original(prompt_text)

    transports[0].response = response
    _advance_to(loop, policy, DESIGN_REVIEW_CAPABILITY)
    loop.step(created_at=f.NOW, policy_model=policy)
    turn = _advance_to_action(loop, policy, "proposal_adjudicate")
    return store, loop, policy, turn


def test_w06_real_revisions_commit_three_rounds_and_exploratory_handoff(tmp_path):
    store, loop, policy, turn = _run_to_adjudication(
        tmp_path,
        finding={
            "rule_id": "experiment_unidentifiable",
            "evidence_ids": [],
            "message": "The diagnostic contrast is not identifiable.",
        },
    )
    try:
        responses = _artifacts(store, "edara.proposal-response/v1")
        rounds = _artifacts(store, "edara.proposal-review-round/v1")
        budgets = _artifacts(store, "edara.proposal-review-budget/v2")
        assert len(responses) == 3
        assert len(rounds) == 3
        assert len(budgets) == 3
        assert sorted(item["paired_round"] for _, item in budgets) == [1, 2, 3]
        assert sorted({item["dispute_fingerprint"] for _, item in budgets}) == [
            responses[0][1]["dispute_fingerprint"]
        ]
        previous = None
        for _, budget in sorted(budgets, key=lambda item: item[1]["paired_round"]):
            if previous is not None:
                assert budget["previous_budget_sha256"] == previous
            previous = next(
                ref.sha256 for ref, item in budgets
                if item["review_budget_id"] == budget["review_budget_id"]
            )
        assert turn["selected_action"]["adjudication_decision"] == "accept_limited"
        evidence_before = len(store.view().references("evidence"))
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()["status"] == "running"
        assert len(store.view().references("proposal_adjudications")) == 1
        assert len(store.view().references("evidence")) == evidence_before
        plan = read_plan(store.view())
        assert any(
            node["capability_id"] == EXPERIMENT_DESIGN_CAPABILITY
            and node["state"] == "ready"
            for node in plan["nodes"]
        )
        adjudication = store.read_object(
            store.view().references("proposal_adjudications")[0][1]
        )
        assert adjudication["allowed_use"] == "exploratory_experiment"
        assert adjudication["decision"] == "accept_limited"
        assert adjudication["limitations"]
        from edara.agent.proposal_w06 import _round_plan
        with pytest.raises(StateStoreError, match="committed candidate"):
            _round_plan(
                store.view(),
                fingerprints=adjudication["issue_fingerprints"],
                candidate_sha256="f" * 64,
                evidence_view_sha256=adjudication["evidence_view_sha256"],
                purpose="exploration",
                constraints=["Remain offline"],
                scope=["hypothesis", "method", "experiment"],
            )
        assert store.verify()["verdict"] == "passed"
    finally:
        store.close()


def test_w06_hard_blocker_cannot_be_overridden_by_accept_limited(tmp_path):
    store, loop, policy, turn = _run_to_adjudication(
        tmp_path,
        finding={
            "rule_id": "hard_blocker",
            "evidence_ids": [],
            "message": "The declared scope is outside the admitted evidence.",
        },
    )
    try:
        assert turn["selected_action"]["adjudication_decision"] == "hard_block"
        from edara.agent.proposal_w06 import prepare_adjudication_batch
        with pytest.raises(StateStoreError, match="cannot be overridden"):
            prepare_adjudication_batch(
                store,
                turn=turn,
                created_at=f.NOW,
                decision="accept_limited",
            )
    finally:
        store.close()


def test_w06_same_facts_cannot_reopen_a_completed_adjudication(tmp_path):
    store, loop, policy, turn = _run_to_adjudication(
        tmp_path,
        finding={
            "rule_id": "experiment_unidentifiable",
            "evidence_ids": [],
            "message": "The diagnostic contrast is not identifiable.",
        },
    )
    try:
        loop.step(created_at=f.NOW, policy_model=policy)
        assert loop.status()["status"] == "running"
        from edara.agent.proposal_w06 import adjudication_available
        assert adjudication_available(store.view()) is None
        with pytest.raises(StateStoreError, match="cannot reopen"):
            from edara.agent.proposal_w06 import _review_state, prepare_adjudication_batch
            review, _, ledger, evidence_view, next_round, reopen = _review_state(store.view())
            assert review is not None and ledger["issues"]
            assert evidence_view["evidence"] is not None
            assert next_round > 3 and reopen == "0" * 64
            prepare_adjudication_batch(
                store,
                turn=turn,
                created_at=f.NOW,
                decision="accept_limited",
            )
    finally:
        store.close()
