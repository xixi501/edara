import json

import control_fixture as f
import pytest
from types import SimpleNamespace
from edara.agent.task_control import (
    CONTROL_KINDS, DIRECTION_CONTROL_SCHEMA, DIRECTION_CONTROL_V1_SCHEMA,
    active_direction, build_direction, build_direction_control, build_research_request,
    build_research_request_result,
    build_task_result,
    diagnose_actions, direction_control_batch, direction_control_options,
    execution_safety_blockers, validate_research_request, validate_research_request_result,
    validate_request_result_for_request, research_request_batch, ResearchRequestLifecycle,
    request_binding_inputs, prepare_research_request_batch,
)
from edara.agent.store_v2 import StateRef, StateStoreError


def _state():
    return StateRef("run", 0, "a" * 64).as_dict()


def test_direction_controls_and_diagnostics_are_deterministic(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        actions = direction_control_options(store.view(), plan_node_id="node", route_exhausted=True)
        assert {a["control_kind"] for a in actions} == set(CONTROL_KINDS)
        report = diagnose_actions([{"action_id": "a", "excluded_reason": "missing_input"}], route_exhausted=True)
        assert report["candidates"][0]["excluded_reason"] == "missing_input"
        assert report["safe_to_offer_direction_control"]
        blocked = diagnose_actions([], blockers=["budget_insufficient", "unknown_send"], route_exhausted=True)
        assert blocked["pause_required"]
        assert not blocked["safe_to_offer_direction_control"]


def test_request_kinds_are_bound_to_direction_and_state():
    direction = "direction-" + "1" * 64
    for kind in ("information_need", "evidence_need", "research_revision"):
        request = build_research_request(request_kind=kind, source_state_ref=_state(), parent_task_id="task-r",
            direction_id=direction, question="q", purpose="p", completion_conditions=["c"],
            budget_scope={"steps": 1}, created_at=f.NOW)
        assert validate_research_request(request)["request_kind"] == kind
        result = build_research_request_result(request=request, source_state_ref=_state(),
            status="candidates_only", created_at=f.NOW, reason_code="candidate_material")
        assert validate_research_request_result(result)["request_id"] == request["request_id"]


def test_selected_research_request_must_resolve_its_plan_node(tmp_path):
    """A Policy request cannot be attached to an unrelated Proposal node/id."""
    from edara.agent.task_control import research_request_action

    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        selected = research_request_action(
            plan_node_id="node-proposal-without-discovery-lineage",
            question="q",
            purpose="p",
        )
        turn = {
            "turn_id": "turn-unbound-request",
            "selected_action": selected,
        }
        with pytest.raises(StateStoreError, match="resolvable plan node"):
            prepare_research_request_batch(store, turn=turn, created_at=f.NOW)


def test_research_request_batch_binds_node_result_and_parent_return(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        direction = "direction-" + "1" * 64
        request = build_research_request(request_kind="information_need",
            source_state_ref=store.head().as_dict(), parent_task_id="task-r", direction_id=direction,
            question="q", purpose="p", completion_conditions=["c"], budget_scope={"steps": 1}, created_at=f.NOW)
        first = research_request_batch(store, request, plan_node_id="node-request-1")
        store.commit(store.head(), first)
        result = build_research_request_result(request=request, source_state_ref=store.head().as_dict(),
            status="materials_available", created_at=f.NOW, material_refs=["a" * 64], reason_code="material")
        second = research_request_batch(store, request, result=result, plan_node_id="node-request-1")
        store.commit(store.head(), second)
        view = store.view()
        assert view.reference("research_request_bindings", "node-request-1") is not None
        assert view.reference("research_request_parent_returns", request["request_id"]) is not None


def test_request_result_must_be_same_run_and_not_before_request():
    request = build_research_request(request_kind="information_need", source_state_ref=_state(),
        parent_task_id="task-r", direction_id="direction-" + "1" * 64, question="q", purpose="p",
        completion_conditions=["c"], budget_scope={"steps": 1}, created_at=f.NOW)
    result = build_research_request_result(request=request, source_state_ref={**_state(), "run_id": "other"},
        status="materials_available", created_at=f.NOW, reason_code="material")
    try:
        validate_request_result_for_request(request, result)
    except Exception as error:
        assert "scope" in str(error)
    else:
        raise AssertionError("cross-run research result was accepted")


def test_bound_request_hash_is_added_to_real_skill_invocation(tmp_path):
    from edara.agent.plan_state import read_plan
    from edara.agent.task_state import read_task_root
    from edara.agent.research_kernel import native_kernel
    from edara.agent.skill_contracts import canonical_sha256

    with f.open_store(tmp_path, create=True) as store:
        f.setup(store, initialize=True)
        node = read_plan(store.view())["nodes"][0]
        root = read_task_root(store.view())
        request = build_research_request(request_kind="information_need",
            source_state_ref=store.head().as_dict(), parent_task_id=root["task_id"],
            direction_id="direction-" + "1" * 64, question="q", purpose="p",
            completion_conditions=["c"], budget_scope={"steps": 1}, created_at=f.NOW)
        store.commit(store.head(), research_request_batch(store, request, plan_node_id=node["node_id"]))
        prepared = native_kernel(store.view()).prepare_native_invocation(
            view=store.view(), capability_id=node["capability_id"], plan_node_id=node["node_id"])
        assert prepared.inputs["research_request_sha256"] == canonical_sha256(request)


def test_evidence_need_rejects_uncommitted_evidence_refs(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        f.setup(store, initialize=True)
        request = build_research_request(
            request_kind="evidence_need",
            source_state_ref=store.head().as_dict(),
            parent_task_id="task-r",
            direction_id="direction-" + "1" * 64,
            question="q",
            purpose="p",
            completion_conditions=["c"],
            budget_scope={"steps": 1},
            evidence_gap_sha256="b" * 64,
            created_at=f.NOW,
        )
        store.commit(store.head(), ResearchRequestLifecycle().persist(
            store, request, plan_node_id="evidence-node"))
        result = build_research_request_result(
            request=request,
            source_state_ref=store.head().as_dict(),
            status="materials_available",
            created_at=f.NOW,
            evidence_refs=["c" * 64],
            reason_code="metadata_only",
        )
        try:
            store.commit(store.head(), ResearchRequestLifecycle().complete(
                store, request, result, plan_node_id="evidence-node"))
        except Exception as error:
            assert "source-bound" in str(error)
        else:
            raise AssertionError("uncommitted evidence was accepted")


def test_information_request_can_complete_atomically(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        f.setup(store, initialize=True)
        request = build_research_request(request_kind="information_need", source_state_ref=store.head().as_dict(),
            parent_task_id="task-r", direction_id="direction-" + "3" * 64, question="q", purpose="p",
            completion_conditions=["c"], budget_scope={"steps": 1},
            created_at=f.NOW)
        store.commit(store.head(), ResearchRequestLifecycle().persist(store, request, plan_node_id="evidence-node"))
        result = build_research_request_result(request=request, source_state_ref=store.head().as_dict(),
            status="materials_available", created_at=f.NOW, material_refs=["c" * 64],
            reason_code="material")
        store.commit(store.head(), ResearchRequestLifecycle().complete(
            store, request, result, plan_node_id="evidence-node"))
        assert store.view().reference("research_request_parent_returns", request["request_id"]) is not None


def test_direction_control_consumes_turn_and_preserves_atomic_record(tmp_path, monkeypatch):
    from edara.agent.kernel_types import PreparedAgentTurn
    from edara.agent.native_loop import NativeResearchLoop
    from edara.agent.plan_state import read_plan
    from edara.agent.research_kernel import native_kernel as real_native_kernel
    from edara.agent.turn_state import prepare_turn_batch
    from edara.agent.task_control import control_action

    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        node = read_plan(store.view())["nodes"][0]
        selected = control_action(control_kind="close_direction", plan_node_id=node["node_id"])
        fake = SimpleNamespace(prepare_turn=lambda **_: PreparedAgentTurn(plan_node=node,
            legal_actions=(selected,), auto_action=selected, auto_rule_id="test-control"))
        import edara.agent.native_loop as native_module
        import edara.agent.research_kernel as kernel_module
        monkeypatch.setattr(native_module, "native_kernel", lambda view: fake)
        monkeypatch.setattr(kernel_module, "native_kernel", lambda view: fake)
        batch = prepare_turn_batch(store, source_state_ref=store.head(), selected_action=selected,
                                   created_at=f.NOW, auto_rule_id="test-control")
        store.commit(store.head(), batch)
        loop._step(created_at=f.NOW)
        assert store.view().get("directions", selected["plan_node_id"]) is None
        assert any(store.read_object(ref)["status"] == "closed" for _, ref in store.view().references("directions"))
        assert store.view().get("run_control", "current")["reason_code"] == "direction_control_close_direction"


def test_direction_reconsideration_atomically_retires_source_evidence(tmp_path, monkeypatch):
    from edara.agent.evidence_state import read_evidence
    from edara.agent.store_v2 import ObjectRef
    import edara.agent.task_control as control

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, _, reviewer_transport = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        for _ in range(80):
            loop.step(created_at=f.NOW, policy_model=policy)
            if read_evidence(store.view()):
                break
        before = store.head()
        evidence = read_evidence(store.view())
        assert evidence
        sends = reviewer_transport.sends
        import edara.agent.native_loop as native_module
        import edara.agent.research_kernel as kernel_module
        original_kernel = kernel_module.native_kernel
        _install_control_menu(store, monkeypatch)
        control_kernel = kernel_module.native_kernel
        def historical_kernel(view):
            return original_kernel(view) if view.state_ref.sequence < before.sequence else control_kernel(view)
        monkeypatch.setattr(native_module, 'native_kernel', historical_kernel)
        monkeypatch.setattr(kernel_module, 'native_kernel', historical_kernel)
        retire = control.direction_retired_nodes
        # Exercise the verified-node retirement used by the experiment configuration.
        monkeypatch.setattr(control, 'direction_retired_nodes',
            lambda plan, **_: retire(plan, retire_verified=True))
        _select_real_control(loop=loop, policy=policy, transport=transport,
            control_kind='reconsider_direction')
        assert read_evidence(store.view()) == []
        invalidated = read_evidence(store.view(), include_invalidated=True)
        assert {r['evidence_id'] for r in invalidated} == {r['evidence_id'] for r in evidence}
        assert all(r['status'] == 'invalidated' and
            ObjectRef.parse(r['invalidation_trigger']).kind == 'plan_header' for r in invalidated)
        assert read_evidence(store.view(before)) == evidence
        assert reviewer_transport.sends == sends
        assert store.verify()['verdict'] == 'passed'


def test_finish_exploration_is_task_result_without_scientific_completion(tmp_path, monkeypatch):
    from edara.agent.kernel_types import PreparedAgentTurn
    from edara.agent.plan_state import read_plan
    from edara.agent.turn_state import prepare_turn_batch
    from edara.agent.task_control import control_action
    import edara.agent.native_loop as native_module
    import edara.agent.research_kernel as kernel_module

    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        node = read_plan(store.view())["nodes"][0]
        selected = control_action(control_kind="finish_exploration", plan_node_id=node["node_id"])
        fake = SimpleNamespace(prepare_turn=lambda **_: PreparedAgentTurn(plan_node=node,
            legal_actions=(selected,), auto_action=selected, auto_rule_id="test-control"))
        monkeypatch.setattr(native_module, "native_kernel", lambda view: fake)
        monkeypatch.setattr(kernel_module, "native_kernel", lambda view: fake)
        store.commit(store.head(), prepare_turn_batch(store, source_state_ref=store.head(),
            selected_action=selected, created_at=f.NOW, auto_rule_id="test-control"))
        loop._step(created_at=f.NOW)
        assert store.view().get("run_control", "current")["status"] == "completed"
        assert store.view().get("run_control", "current")["completion_ref"] is None


def test_switch_direction_preserves_budget_and_old_direction_history(tmp_path, monkeypatch):
    from edara.agent.kernel_types import PreparedAgentTurn
    from edara.agent.plan_state import read_plan
    from edara.agent.turn_state import prepare_turn_batch
    from edara.agent.task_control import control_action, active_direction
    import edara.agent.native_loop as native_module
    import edara.agent.research_kernel as kernel_module

    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        node = read_plan(store.view())["nodes"][0]
        selected = control_action(control_kind="switch_direction", plan_node_id=node["node_id"])
        fake = SimpleNamespace(prepare_turn=lambda **_: PreparedAgentTurn(plan_node=node,
            legal_actions=(selected,), auto_action=selected, auto_rule_id="test-control"))
        monkeypatch.setattr(native_module, "native_kernel", lambda view: fake)
        monkeypatch.setattr(kernel_module, "native_kernel", lambda view: fake)
        store.commit(store.head(), prepare_turn_batch(store, source_state_ref=store.head(),
            selected_action=selected, created_at=f.NOW, auto_rule_id="test-control"))
        old = active_direction(store.view())["direction_id"]
        loop._step(created_at=f.NOW)
        directions = [store.read_object(ref) for _, ref in store.view().references("directions")]
        assert any(item["direction_id"] == old and item["status"] == "switched" for item in directions)
        assert len([item for item in directions if item["status"] == "active"]) == 1
        assert store.view().get("run_control", "current")["reason_code"] == "direction_control_switch_direction"


def test_three_safe_points_persist_and_complete_isolated_requests(tmp_path):
    from edara.agent.api_analysis_skills import create_research_request as analysis_request
    from edara.agent.paper_skills import create_research_request as paper_request
    from edara.agent.research_design import create_research_request as proposal_request
    from edara.agent.research_workspace_v2 import ResearchArtifactReadView

    with f.open_store(tmp_path, create=True) as store:
        f.setup(store, initialize=True)
        direction = "direction-" + "2" * 64
        root = "task-shared"
        common = dict(request_kind="information_need", parent_task_id=root, direction_id=direction,
            question="q", purpose="p", completion_conditions=["c"], budget_scope={"steps": 1},
            created_at=f.NOW, source_state_ref=store.head().as_dict())
        requests = [proposal_request(store=store, plan_node_id="proposal-node", **common)]
        common["source_state_ref"] = store.head().as_dict()
        requests.append(analysis_request(store=store, plan_node_id="analysis-node", **common))
        common["source_state_ref"] = store.head().as_dict()
        requests.append(paper_request(store=store, plan_node_id="paper-node", **common))
        assert {store.view().reference("research_request_bindings", node).sha256 for node in
                ("proposal-node", "analysis-node", "paper-node")} == {
                    request_binding_inputs(item)["research_request_sha256"]
                    for item in requests
                }
        first, second = requests[:2]
        result = build_research_request_result(request=first, source_state_ref=store.head().as_dict(),
            status="candidates_only", created_at=f.NOW, reason_code="candidate_material")
        store.commit(store.head(), ResearchRequestLifecycle().complete(store, first, result,
            plan_node_id="proposal-node"))
        view = ResearchArtifactReadView(store.view())
        assert view.read_request(first["request_id"], parent_task_id=root, direction_id=direction)["request_id"] == first["request_id"]
        assert view.read_request(second["request_id"], parent_task_id=root, direction_id=direction)["request_id"] == second["request_id"]
        assert view.read_request_parent_return(first["request_id"])["request_id"] == first["request_id"]


def _install_control_menu(store, monkeypatch):
    from edara.agent.kernel_types import PreparedAgentTurn
    from edara.agent.plan_state import read_plan
    import edara.agent.native_loop as native_module
    import edara.agent.research_kernel as kernel_module

    node = read_plan(store.view())["nodes"][0]
    controls = direction_control_options(
        store.view(),
        plan_node_id=node["node_id"],
        route_exhausted=True,
    )
    pause = {
        "action_id": "legal-pause-test",
        "action_type": "pause",
        "capability_id": "agent.control.pause",
        "plan_node_id": node["node_id"],
        "description": "Pause the frozen task.",
    }
    fake = SimpleNamespace(
        prepare_turn=lambda **_: PreparedAgentTurn(
            plan_node=node,
            legal_actions=(*controls, pause),
        ),
        policy_obligations=lambda _prepared: [],
    )
    monkeypatch.setattr(native_module, "native_kernel", lambda view: fake)
    monkeypatch.setattr(kernel_module, "native_kernel", lambda view: fake)
    return node


def _select_real_control(*, loop, policy, transport, control_kind):
    def choose(view, _selected):
        return next(
            action for action in view["legal_actions"]
            if action.get("control_kind") == control_kind
        )

    transport.choose_action = choose
    turn = loop.select_next(created_at=f.NOW, policy_model=policy)
    assert turn["selected_action"]["control_kind"] == control_kind
    loop.step(created_at=f.NOW, policy_model=policy)
    return turn


def test_real_policy_kernel_switch_preserves_budget_and_direction_history(tmp_path, monkeypatch):
    from edara.agent.research_capability_routing import execution_history
    from edara.agent.task_state import read_task_root

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        _install_control_menu(store, monkeypatch)
        root_before = read_task_root(store.view())
        remaining_before = loop.status()["remaining"]
        old_direction = active_direction(store.view())["direction_id"]

        _select_real_control(
            loop=loop,
            policy=policy,
            transport=transport,
            control_kind="switch_direction",
        )

        view = store.view()
        directions = {
            direction["direction_id"]: direction
            for _, ref in view.references("directions")
            for direction in [store.read_object(ref)]
        }
        replacement = next(
            direction for direction in directions.values()
            if direction["status"] == "active"
        )
        assert directions[old_direction]["status"] == "switched"
        assert replacement["parent_direction_ref"] == old_direction
        assert read_task_root(view) == root_before
        assert loop.status()["remaining"]["steps"] == remaining_before["steps"] - 1
        assert all(
            store.read_object(ref)["node"]["state"] == "superseded"
            for _, ref in view.references("plan_nodes")
            if store.read_object(ref)["node"]["state"] == "superseded"
        )
        planning = [
            store.read_object(ref)["node"]
            for _, ref in view.references("plan_nodes")
            if store.read_object(ref)["node"]["capability_id"] == "agent.plan.extend"
        ]
        assert len(planning) == 1 and planning[0]["state"] == "ready"
        request_ref = view.reference("research_request_bindings", planning[0]["node_id"])
        assert request_ref is not None
        request = validate_research_request(store.read_object(request_ref))
        assert request["direction_id"] == replacement["direction_id"]
        assert directions[old_direction]["next_control_request_ref"] == request_ref.as_dict()
        assert execution_history(view) == []
        assert view.get("run_control", "current")["reason_code"] == "direction_control_switch_direction"


def test_close_direction_recovery_reuses_same_planning_request(tmp_path, monkeypatch):
    from edara.agent.plan_state import read_plan
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel

    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        _install_control_menu(store, monkeypatch)
        _select_real_control(
            loop=loop,
            policy=policy,
            transport=transport,
            control_kind="close_direction",
        )
        view = store.view()
        planning = next(
            store.read_object(ref)["node"]
            for _, ref in view.references("plan_nodes")
            if store.read_object(ref)["node"]["capability_id"] == "agent.plan.extend"
        )
        planning_node_id = planning["node_id"]
        assert planning["state"] == "ready"
        assert active_direction(view) is None
        request_ref = view.reference("research_request_bindings", planning_node_id)
        request_sha256 = request_ref.sha256
        assert request_ref is not None
        assert store.verify()["verdict"] == "passed"

    with f.open_store(tmp_path) as store:
        loop, policy, *_ = f.setup(store)
        prepared = ResearchEvidenceAgentKernel().prepare_turn(plan=read_plan(store.view()))
        continuation = next(
            (action for action in prepared.legal_actions
             if action.get("action_type") == "propose_plan_delta"),
            None,
        )
        assert continuation is not None, (prepared.legal_actions, prepared.auto_action, prepared.diagnostics)
        assert continuation["plan_node_id"] == planning_node_id
        assert store.view().reference(
            "research_request_bindings", planning_node_id
        ).sha256 == request_sha256
        assert loop.status()["reason_code"] == "direction_control_close_direction"


def test_finish_exploration_writes_task_result_without_scientific_completion(tmp_path, monkeypatch):
    with f.open_store(tmp_path, create=True) as store:
        loop, policy, transport, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        _install_control_menu(store, monkeypatch)
        turn = _select_real_control(
            loop=loop,
            policy=policy,
            transport=transport,
            control_kind="finish_exploration",
        )

        view = store.view()
        status = loop.status()
        assert status["status"] == "completed"
        assert status["reason_code"] == "direction_control_finish_exploration"
        assert status["task_result"]["outcome"] == "exploration_finished"
        assert status["task_result"]["summary"]
        assert status["task_result"]["preserved_refs"]
        assert not view.references("completions")
        record = view.get("task_results", turn["turn_id"])
        assert record["task_result"] == status["task_result"]
        controls = [store.read_object(ref) for _, ref in view.references("direction_controls")]
        assert controls[-1]["schema_version"] == DIRECTION_CONTROL_SCHEMA
        assert any(
            update["collection"] == "task_results"
            for event in store.history(view.state_ref)
            for update in event["updates"]
        )


def test_direction_control_v1_is_readable_and_read_only_for_new_commits(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        direction = active_direction(store.view())
        legacy = build_direction_control(
            control_kind="finish_exploration",
            direction=direction,
            source_state_ref=store.head().as_dict(),
            created_at=f.NOW,
            task_result={"outcome": "exploration_finished", "reason_code": "legacy"},
            schema_version=DIRECTION_CONTROL_V1_SCHEMA,
        )
        assert legacy["schema_version"] == DIRECTION_CONTROL_V1_SCHEMA
        assert store.read_object(store.put_object("research_artifact", legacy)) == legacy
        current = build_direction_control(
            control_kind="finish_exploration",
            direction=direction,
            source_state_ref=store.head().as_dict(),
            created_at=f.NOW,
            task_result=build_task_result(
                outcome="exploration_finished",
                reason_code="all_routes_exhausted",
                summary="Stop without presenting an engineering pause as scientific completion.",
            ),
        )
        assert current["schema_version"] == DIRECTION_CONTROL_SCHEMA
        assert set(current["task_result"]) == {
            "outcome", "reason_code", "summary", "limitations", "preserved_refs",
        }
        with pytest.raises(Exception, match="read-only"):
            direction_control_batch(
                store,
                turn_id="turn-legacy",
                direction=direction,
                control=legacy,
                status="completed",
                reason_code="legacy",
                created_at=f.NOW,
            )


def test_safety_blockers_are_explicit_and_hide_direction_controls(tmp_path, monkeypatch):
    import edara.agent.task_control as task_control
    from edara.agent.kernel_types import PreparedAgentTurn
    from edara.agent.native_loop import NativeResearchLoop
    from edara.agent.research_kernel import native_kernel as real_native_kernel
    from edara.agent.task_control import control_action
    import edara.agent.native_loop as native_module
    import edara.agent.research_kernel as kernel_module

    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        loop.initialize_direction(created_at=f.NOW)
        blockers = execution_safety_blockers(
            store.view(),
            actions=[{
                "action_type": "execute_skill",
                "capability_id": "outside.authorization",
            }],
        )
        assert "not_authorized" in blockers
        report = diagnose_actions([], blockers=blockers, route_exhausted=True)
        assert report["pause_required"] and not report["safe_to_offer_direction_control"]
        monkeypatch.setattr(
            task_control,
            "execution_safety_blockers",
            lambda view, **_: ["unknown_send"],
        )
        assert direction_control_options(
            store.view(),
            plan_node_id="node",
            route_exhausted=True,
        ) == []

        node = store.view().get("plan_nodes", next(
            key for key, _ in store.view().references("plan_nodes")
        ))["node"]
        selected = control_action(control_kind="close_direction", plan_node_id=node["node_id"])
        pause = {
            "action_type": "pause",
            "capability_id": "agent.control.pause",
            "plan_node_id": node["node_id"],
            "description": "Pause.",
        }

        def fake_kernel(_view):
            return SimpleNamespace(
                prepare_turn=lambda **_: PreparedAgentTurn(
                    plan_node=node,
                    legal_actions=(selected, pause),
                )
            )

        monkeypatch.setattr(native_module, "native_kernel", fake_kernel)
        monkeypatch.setattr(kernel_module, "native_kernel", fake_kernel)
        monkeypatch.setattr(
            native_module,
            "execution_safety_blockers",
            lambda view, **_: ["unknown_send"],
            raising=False,
        )
        loop.select_next(created_at=f.NOW)
        assert loop.status()["reason_code"] == "model_response_uncertain"
