from __future__ import annotations

import native_proposal_fixture as f

from edara.agent.plan_state import prepare_plan_updates, read_plan
from edara.agent.research_evidence_skills import QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY
from edara.agent.store_v2 import CommitBatch
from edara.agent.task_control import (
    RESEARCH_REQUEST_CAPABILITY,
    build_research_request,
    prepare_research_request_result_updates,
    research_request_batch,
    request_binding_inputs,
    research_request_action,
)
from edara.agent.turn_state import prepare_turn_batch


def test_policy_visible_request_commits_and_binds_query_plan(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from edara.agent.kernel_types import PreparedAgentTurn
    import edara.agent.native_loop as native_module
    import edara.agent.research_kernel as kernel_module

    with f.open_store(tmp_path, create=True) as store:
        # Seed an actual reviewed evidence gap.  The Proposal kernel must
        # expose a request only when such a bounded need exists; the clean
        # fixture has no legitimate request candidate.
        loop, policy, transports = f.setup(store, initialize=True, joint_review=True)
        transports[1].delegate.design_findings = [{
            "rule_id": "hypothesis_evidence_gap",
            "evidence_ids": ["evidence-fixture"],
            "message": "The quoted evidence does not distinguish the competing mechanism.",
        }]
        loop.initialize_direction(created_at=f.NOW)
        focus = next(node for node in read_plan(store.view())["nodes"] if node["state"] == "ready")
        selected = research_request_action(
            plan_node_id=focus["node_id"],
            question="Find the current baseline.",
            purpose="Resolve an information need before design.",
        )
        assert selected["capability_id"] == RESEARCH_REQUEST_CAPABILITY
        fake = SimpleNamespace(
            prepare_turn=lambda **_: PreparedAgentTurn(
                plan_node=focus,
                legal_actions=(selected,),
                auto_action=selected,
                auto_rule_id="test-research-request",
            )
        )
        real_native_kernel = native_module.native_kernel
        real_research_kernel = kernel_module.native_kernel
        monkeypatch.setattr(native_module, "native_kernel", lambda _view: fake)
        monkeypatch.setattr(kernel_module, "native_kernel", lambda _view: fake)
        store.commit(
            store.head(),
            prepare_turn_batch(
                store,
                source_state_ref=store.head(),
                selected_action=selected,
                created_at=f.NOW,
                auto_rule_id="test-research-request",
            ),
        )
        loop._step(created_at=f.NOW)

        request_ref = next(iter(store.view().references("research_requests")))[1]
        request = store.read_object(request_ref)
        plan = read_plan(store.view())
        query = next(
            node for node in plan["nodes"]
            if node["capability_id"] == QUERY_PLAN_CAPABILITY
            and store.view().reference("research_request_bindings", node["node_id"]) is not None
        )
        assert store.view().reference(
            "research_request_bindings", query["node_id"]
        ).sha256 == request_ref.sha256
        assert request_binding_inputs(request)["research_request_sha256"]
        # The request-created query remains executable even while the failed
        # Proposal repair node is still present in the active plan.
        monkeypatch.setattr(native_module, "native_kernel", real_native_kernel)
        monkeypatch.setattr(kernel_module, "native_kernel", real_research_kernel)
        prepared = loop.kernel.prepare_turn(plan=plan)
        assert any(
            action.get("action_type") == "execute_skill"
            and action.get("plan_node_id") == query["node_id"]
            for action in prepared.legal_actions
        )


def test_proposal_policy_menu_does_not_invent_request_without_evidence_gap(tmp_path):
    """A complete evidence prefix must not gain an unbound request candidate."""
    from edara.agent.turn_state import pending_turn

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, _ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        saw_request = False
        for _ in range(80):
            turn = pending_turn(store.view())
            if turn is None:
                if loop.research_context is not None and policy.pending_view() is None:
                    loop.research_context.synchronize(store)
                prepared = loop.kernel.prepare_turn(plan=read_plan(store.view()))
                saw_request = saw_request or any(
                    action.get("action_type") == "research_request"
                    for action in prepared.legal_actions
                )
            if loop.status()["status"] != "running":
                break
            loop.step(created_at=f.NOW, policy_model=policy)
        assert saw_request is False

def test_request_failure_returns_parent_decision_without_closing_or_rerunning(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        plan = read_plan(store.view())
        focus = next(
            node for node in plan["nodes"]
            if node["state"] == "ready"
        )
        request = build_research_request(
            request_kind="information_need",
            source_state_ref=store.head().as_dict(),
            parent_task_id=store.run_id,
            direction_id=next(
                store.read_object(ref)["direction_id"]
                for _, ref in store.view().references("directions")
            ),
            question="Find the current baseline.",
            purpose="Resolve an information need before design.",
            completion_conditions=["A bounded result is returned to the parent."],
            budget_scope={"scope": "request"},
            created_at=f.NOW,
        )
        store.commit(
            store.head(),
            research_request_batch(store, request, plan_node_id=focus["node_id"]),
        )
        updates = prepare_research_request_result_updates(
            store,
            plan_node_id=focus["node_id"],
            capability_id=SEARCH_CAPABILITY,
            result={
                "status": "failed",
                "failure_class": "resource_unavailable",
                "reason_code": "provider_unavailable",
                "outputs": {},
            },
            created_at=f.NOW,
        )
        store.commit(
            store.head(),
            CommitBatch(
                updates,
                reason="request_result",
            ),
        )
        parent_return = store.view().reference(
            "research_request_parent_returns", request["request_id"]
        )
        assert parent_return is not None
        result = next(
            store.read_object(ref)
            for _, ref in store.view().references("research_request_results")
        )
        assert result["status"] == "source_unavailable"
        assert len(store.view().references("research_requests")) == 1
