import pytest

import api_research_fixture as fixture
from edara.errors import ArtifactValidationError
from edara.agent.execution_state import read_skill_executions
from edara.agent.policy import _legal_action


def _cycle_action(*, cycle_action, next_objective=None, completion_conditions=()):
    return {
        "action_id": "legal-result-cycle",
        "action_type": "propose_plan_delta",
        "capability_id": "proposal.design.review",
        "plan_node_id": "node-result-cycle",
        "description": "Continue from the committed result.",
        "cycle_action": cycle_action,
        "next_objective": next_objective,
        "cycle_reason": "The valid result leaves a bounded scientific question.",
        "cycle_parent_result_review_sha256": "a" * 64,
        "cycle_preserved_prefix": ["a" * 64],
        "cycle_invalidated_suffix": [],
        "cycle_completion_conditions": list(completion_conditions),
    }


def _policy_view_for_action(action, *, material_catalogue=False):
    from edara.agent.policy import POLICY_VIEW_V4_SCHEMA
    from test_agent_policy_adapter import _native_view

    view = _native_view() | {"legal_actions": [action]}
    if material_catalogue:
        view.update(schema_version=POLICY_VIEW_V4_SCHEMA, materials=[])
    return view


@pytest.mark.parametrize("request_kind", ["information_need", "evidence_need", "research_revision"])
@pytest.mark.parametrize("material_catalogue", [False, True])
def test_policy_view_accepts_plain_research_requests_without_cycle(request_kind, material_catalogue):
    from edara.agent.policy import validate_agent_policy_view
    from edara.agent.task_control import research_request_action

    action = research_request_action(
        plan_node_id="current-node", request_kind=request_kind,
        question="Which source resolves the reviewed boundary?",
        purpose="Resolve the bounded evidence need before changing the design.",
    )
    view = validate_agent_policy_view(_policy_view_for_action(action, material_catalogue=material_catalogue))
    assert view["legal_actions"] == [action]
    assert "cycle_action" not in view["legal_actions"][0]
    assert validate_agent_policy_view(view) == view


@pytest.mark.parametrize("field,value", [
    ("next_objective", "Measure the reviewed boundary."),
    ("cycle_reason", "The valid result leaves a bounded question."),
    ("cycle_parent_result_review_sha256", "a" * 64),
    ("cycle_preserved_prefix", ["a" * 64]),
    ("cycle_invalidated_suffix", []),
    ("cycle_completion_conditions", ["The bound source answers the reviewed question."]),
])
def test_policy_view_rejects_cycle_fields_without_cycle_action(field, value):
    from edara.agent.policy import validate_agent_policy_view
    from edara.agent.task_control import research_request_action

    action = research_request_action(
        plan_node_id="current-node", request_kind="evidence_need",
        question="Which source resolves the reviewed boundary?",
        purpose="Resolve the bounded evidence need.",
    )
    action[field] = value
    with pytest.raises(ArtifactValidationError, match="research cycle action is required"):
        validate_agent_policy_view(_policy_view_for_action(action, material_catalogue=True))


@pytest.mark.parametrize("field", ["question", "purpose"])
def test_policy_view_rejects_shared_request_fields_on_execute(field):
    from edara.agent.policy import validate_agent_policy_view
    from test_agent_policy_adapter import _action

    action = _action("action-execute", "execute_skill", "Inspect the selected material.")
    action[field] = "Resolve the reviewed boundary."
    with pytest.raises(ArtifactValidationError, match="unexpected"):
        validate_agent_policy_view(_policy_view_for_action(action))


@pytest.mark.parametrize("missing", [
    "question", "purpose", "next_objective", "cycle_reason",
    "cycle_parent_result_review_sha256", "cycle_preserved_prefix",
    "cycle_invalidated_suffix", "cycle_completion_conditions",
])
def test_policy_view_supplement_cycle_requires_complete_bindings(missing):
    from edara.agent.policy import validate_agent_policy_view
    from edara.agent.task_control import research_request_action

    action = research_request_action(
        plan_node_id="current-node", request_kind="evidence_need",
        question="Which source resolves the reviewed boundary?",
        purpose="Resolve the bounded evidence need.",
        cycle_action="supplement_evidence",
        next_objective="Resolve the reviewed intervention boundary.",
        cycle_reason="The independently reviewed result leaves this boundary unresolved.",
        cycle_parent_result_review_sha256="a" * 64,
        cycle_completion_conditions=["A bound source resolves the reviewed question."],
    )
    action["cycle_preserved_prefix"] = ["b" * 64]
    action["cycle_invalidated_suffix"] = ["c" * 64]
    view = validate_agent_policy_view(_policy_view_for_action(action, material_catalogue=True))
    assert view["legal_actions"] == [action]
    assert validate_agent_policy_view(view) == view
    incomplete = {key:value for key,value in action.items() if key != missing}
    with pytest.raises(ArtifactValidationError):
        validate_agent_policy_view(_policy_view_for_action(incomplete, material_catalogue=True))


def test_result_follow_up_requires_objective_and_completion_conditions():
    with pytest.raises(ArtifactValidationError, match="concrete next objective"):
        _legal_action(_cycle_action(cycle_action="expand_experiment"))

    with pytest.raises(ArtifactValidationError, match="completion conditions"):
        _legal_action(_cycle_action(
            cycle_action="expand_experiment",
            next_objective="Measure the unresolved boundary condition.",
        ))

    action = _legal_action(_cycle_action(
        cycle_action="expand_experiment",
        next_objective="Measure the unresolved boundary condition.",
        completion_conditions=["A reviewed execution result reports the boundary condition."],
    ))
    assert _legal_action(action) == action


def test_valid_negative_result_can_stop_without_paper_or_scientific_completion(tmp_path, monkeypatch, request):
    compiler, _ = fixture.fake_compiler(monkeypatch, tmp_path)
    captured = {}
    with fixture.open_store(tmp_path / "run") as store:
        loop, policy, _, _ = fixture.setup(
            store,
            compiler,
            topic="correction",
            gap_mode="admit",
        )
        request.addfinalizer(loop.research_context.close)
        loop.initialize_direction(created_at=fixture.NOW)
        previous_choice = policy.transport.choose_action

        def select_result_stop(view, default):
            if previous_choice is not None:
                default = previous_choice(view, default)
            stop = next(
                (
                    action for action in view["legal_actions"]
                    if action.get("cycle_action") == "stop"
                    and action.get("action_type") == "task_control"
                    and action.get("control_kind") == "finish_exploration"
                ),
                None,
            )
            if stop is None:
                return default
            captured["policy_view"] = view
            review_sha = stop["cycle_parent_result_review_sha256"]
            review_ref = store.view().reference("research_artifacts", review_sha)
            captured["review_sha256"] = review_sha
            captured["review"] = store.read_object(review_ref)
            captured["execution_card"] = store.read_object(
                store.view().reference(
                    "research_artifacts", captured["review"]["execution_card_sha256"]
                )
            )
            return stop

        policy.transport.choose_action = select_result_stop
        status = loop.run(clock=lambda: fixture.NOW, policy_model=policy)

        assert status["status"] == "completed"
        assert status["reason_code"] == "direction_control_finish_exploration"
        assert status["task_result"]["outcome"] == "valid_result_reported"
        assert status["task_result"]["summary"]
        assert status["task_result"]["limitations"]

        view = store.view()
        capabilities = [
            row["skill_invocation"]["capability_id"]
            for row in read_skill_executions(view)
        ]
        assert "analysis.result.review" in capabilities
        assert "paper.compose" not in capabilities
        assert view.get("run_control", "current")["completion_ref"] is None

        cycles = [store.read_object(ref) for _, ref in view.references("research_cycles")]
        assert len(cycles) == 1
        assert cycles[0]["action"] == "stop"
        assert cycles[0]["parent_result_review_sha256"] == captured["review_sha256"]
        assert store.read_object(
            view.reference("research_artifacts", captured["review_sha256"])
        ) == captured["review"]
        card_sha = captured["review"]["execution_card_sha256"]
        assert store.read_object(
            view.reference("research_artifacts", card_sha)
        ) == captured["execution_card"]

        task_result_turn = next(
            key for key, _ in view.references("task_results")
        )
        turn = view.get("turn_decisions", task_result_turn)
        assert turn["selected_action"]["cycle_action"] == "stop"
        events = [
            {update["collection"] for update in event["updates"]}
            for event in store.history(view.state_ref)
        ]
        assert any(collections >= {"turn_decisions", "research_cycles"}
                   for collections in events)
        assert any(collections >= {"task_results", "run_control"}
                   for collections in events)

        cycle_actions = {
            action["cycle_action"]: action
            for action in captured["policy_view"]["legal_actions"]
            if action.get("cycle_action")
        }
        assert {
            "stop", "supplement_evidence", "expand_experiment",
            "revise_proposal", "prepare_paper", "close_direction", "switch_direction",
        } <= set(cycle_actions)
        for name, action in cycle_actions.items():
            if name == "stop":
                continue
            assert action["next_objective"].strip()
            assert action["cycle_reason"].strip()
            assert action["cycle_completion_conditions"]
            assert action["cycle_parent_result_review_sha256"] == captured["review_sha256"]
        assert cycle_actions["supplement_evidence"]["question"].strip()
        assert cycle_actions["supplement_evidence"]["purpose"].strip()
        assert store.verify()["verdict"] == "passed"
