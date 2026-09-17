from copy import deepcopy
import pytest
from edara.errors import ArtifactValidationError
from edara.agent.capability_routing import CapabilityRoutingContext
from edara.agent.native_routing import native_routing_context
from edara.agent.proposal_capability_routing import ProposalDesignCoordinator, _proposal_gap_binding
from edara.agent.plan_state import prepare_plan_updates
from edara.agent.store_v2 import CommitBatch, StateUpdate
from edara.agent.task_state import initialize_task, read_task_root
import test_agent_task_state
from test_agent_task_state import create, payload, NOW
from proposal_fixture import (
    MemoryWorkspace,
    REVIEWER_IDENTITY,
    SOURCE_SNAPSHOT,
    _w11_source_bundle,
)


def node(name, capability, dependencies=(), state="pending"):
    return dict(node_id=name, capability_id=capability, dependencies=list(dependencies), state=state,
                compatibility_stage_hint=None, legacy_step_id=None)


@pytest.mark.parametrize("namespace,invalidated,next_capability", [
    ("hypothesis", {"review", "method", "experiment", "revise"}, "proposal.hypothesis.select"),
    ("method", {"method", "experiment", "revise"}, "proposal.design.review"),
    ("experiment", {"experiment", "revise"}, "proposal.design.review"),
])
def test_revision_preserves_exact_prefix_without_writing(tmp_path, namespace, invalidated, next_capability):
    with create(tmp_path) as store:
        nodes = [node("evidence", "evidence.graph.build"), node("anchor", "proposal.problem.anchor", ["evidence"]),
            node("review", "proposal.hypothesis.review", ["anchor"]), node("method", "proposal.method.design", ["review"]),
            node("experiment", "proposal.experiment.minimum.design", ["method"]),
            node("revise", "proposal.design.revise", ["experiment"])]
        task = payload(store)
        from edara.agent.contracts import canonical_json_bytes
        from edara.agent.runtime_config import template
        from edara.agent.task_state import CAPSULE_SCHEMA
        task["config_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA,
            canonical_json_bytes(template("proposal-prefix"))).as_dict()
        task["hard_budget"]["max_plan_nodes"] = len(nodes)
        task["allowed_capabilities"] = sorted({"agent.plan.extend", *(item["capability_id"] for item in nodes)})
        initialize_task(store, task)
        plan_id = "plan-" + read_task_root(store.view())["task_id"].removeprefix("task-")
        # A plan-structure fixture, without scientific execution authority.
        for state in ("pending", "verified"):
            for item in nodes: item["state"] = state
            store.commit(store.head(), CommitBatch(prepare_plan_updates(store, expected_head=store.head(),
                plan_id=plan_id, nodes=nodes, created_at=NOW)))
        context = native_routing_context(store.view())
        coordinator = ProposalDesignCoordinator(context)
        from edara.agent.proposal_kernel import ProposalAgentKernel
        turn = ProposalAgentKernel(context).prepare_turn(plan=context.plan)
        assert {item["action_type"] for item in turn.legal_actions} == {"propose_finish", "pause"}
        before, head = deepcopy(context.plan), store.head()
        reduced = coordinator.revision_reduction(context, node_id="revise", attempt_sha256="c" * 64, namespaces={namespace})
        assert set(reduced.invalidation_candidates) == invalidated
        assert reduced.continuations[0]["capability_id"] == next_capability
        assert context.plan == before and store.head() == head
        assert not hasattr(coordinator.workspace, "write_json") and not hasattr(coordinator.state, "commit")
        assert coordinator.owns("proposal.evidence.bind")  # Native T6 binding has a real Skill and gate.
        with pytest.raises(ArtifactValidationError, match="another read view"):
            coordinator.prepare_actions(native_routing_context(store.view()))
    with pytest.raises(ArtifactValidationError, match="fixed native"):
        ProposalDesignCoordinator(CapabilityRoutingContext(plan=before, workspace=MemoryWorkspace()))


def test_gap_uses_issue_target_and_rejects_unsupported_or_foreign_evidence():
    bundle = _w11_source_bundle(MemoryWorkspace(), source_snapshot_sha256=SOURCE_SNAPSHOT)
    issue = {"evidence_ids": [bundle["evidence"]["evidence_id"]], "rule_id": "method_evidence_gap"}
    assert _proposal_gap_binding(bundle["view"], [issue]) == ("atom-fixture", "boundary_condition")
    for altered in ({"evidence_ids": []}, {"evidence_ids": ["foreign"]}, {"rule_id": "unknown"}):
        with pytest.raises(ArtifactValidationError):
            _proposal_gap_binding(bundle["view"], [issue | altered])


@pytest.mark.parametrize('continuous,ready', [(True,False), (True,True), (False,False)])
def test_resource_recheck_preserves_design_and_only_replaces_same_preparation_choices(tmp_path, continuous, ready):
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.runtime_config import template
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.experiment_resources import RESOURCE_PREPARE_CAPABILITY as resource
    from edara.agent.proposal_skills import EXPERIMENT_DESIGN_CAPABILITY as redesign
    with create(tmp_path) as store:
        # Fixed plan fixture: deterministic routing, not scientific acceptance.
        nodes = [node('original',resource),node('retry',resource,['original']),
                 node('redesign',redesign,['original']),node('other',redesign)]
        task = payload(store)
        config = template('exploratory-experiment',joint_review=True,coding_container=True,
            grouped_measurements=True,repairable_measurements=True,separated_qualification=True,
            continuous_research=continuous)
        task['config_capsule'] = store.put_blob('run_capsule',CAPSULE_SCHEMA,canonical_json_bytes(config)).as_dict()
        task['allowed_capabilities'] = sorted({'agent.plan.extend',resource,redesign})
        initialize_task(store,task)
        plan_id = 'plan-'+read_task_root(store.view())['task_id'].removeprefix('task-')
        for phase in ('pending','ready'):
            for item in nodes:
                item['state'] = 'verified' if phase == 'ready' and item['node_id']=='original' else phase
            store.commit(store.head(),CommitBatch(prepare_plan_updates(store,expected_head=store.head(),
                plan_id=plan_id,nodes=nodes,created_at=NOW)))
        context = native_routing_context(store.view())
        coordinator = ProposalDesignCoordinator(context)
        head = store.head()
        reduced = coordinator.reduce_execution(context,dict(
            skill_invocation=dict(capability_id=resource,plan_node_id='retry'),
            skill_result=dict(outputs=dict(ready_for_coding=ready,preparation_sha256='f'*64))))
        routes = {item['capability_id'] for item in reduced.continuations}
        assert (resource in routes) == (continuous and not ready)
        assert (redesign in routes) == (not ready)
        if continuous:
            assert ('redesign','superseded') in reduced.node_states
        else:
            assert not reduced.node_states
        assert all(name not in {'original','other'} for name,_ in reduced.node_states)
        assert store.head() == head
        choices = coordinator.prepare_actions(context)
        retry = next(a for a in choices if a.plan_node_id=='retry')
        assert retry.execution_mode == 'policy_choice'


def test_policy_stop_routes_to_paper_phase_when_v11_is_frozen(tmp_path):
    from edara.agent.experiment_cycle import _content_id
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.native_proposal_state import PROPOSAL_CODECS
    from edara.agent.experiment_cycle import EXPERIMENT_CODECS, FEEDBACK_DECISION_SCHEMA
    from edara.agent.runtime_config import template
    from edara.agent.store_v2 import AgentStateStoreV2, StateUpdate
    from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task, read_task_root

    with AgentStateStoreV2.create(
        tmp_path / "paper-route",
        codecs=(*test_agent_task_state.CODECS, *PROPOSAL_CODECS, *EXPERIMENT_CODECS),
        validators=test_agent_task_state.VALIDATORS,
        source_manifest={"fixture": "paper route"},
    ) as store:
        task = payload(store)
        config = template(
            "exploratory-experiment",
            joint_review=True,
            coding_container=True,
            grouped_measurements=True,
            repairable_measurements=True,
            separated_qualification=True,
            continuous_research=True,
            paper_phase=True,
        )
        config["network"]["mode"] = "offline"
        config["memory"]["mode"] = "lexical_baseline"
        config["experiment"]["resource_root"] = str(tmp_path / "resources")
        config["paper"]["tectonic_executable"] = str(tmp_path / "tectonic.exe")
        task["config_capsule"] = store.put_blob(
            "run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(config)
        ).as_dict()
        task["allowed_capabilities"] = sorted({
            "agent.plan.extend", "experiment.feedback.stop",
            "paper.compose", "paper.review", "paper.export",
        })
        initialize_task(store, task)
        task_root = read_task_root(store.view())
        plan_id = "plan-" + task_root["task_id"].removeprefix("task-")
        stop_node = node("stop", "experiment.feedback.stop", state="ready")
        store.commit(store.head(), CommitBatch(prepare_plan_updates(
            store, expected_head=store.head(), plan_id=plan_id,
            nodes=[stop_node], created_at=NOW)))
        body = {
                "schema_version": FEEDBACK_DECISION_SCHEMA,
            "source_state_ref": store.head().as_dict(),
            "result_review_sha256": "a" * 64,
            "action": "stop",
            "reason": "The local experiment and interpretation are complete.",
            "next_objective": None,
            "review_verdict": "supports",
            "target_problem": "No further local experiment is required.",
            "parameters": {"route": "terminal"},
            "created_at": NOW,
        }
        decision = {**body, "decision_id": _content_id("experiment-feedback", body)}
        decision_ref = store.put_object("research_artifact", decision)
        store.commit(store.head(), CommitBatch((
            StateUpdate("research_artifacts", decision_ref.sha256, decision_ref),
        ), reason="fixture_stop"))
        context = native_routing_context(store.view())
        reduced = ProposalDesignCoordinator(context).reduce_execution(context, {
            "skill_invocation": {
                "capability_id": "experiment.feedback.stop",
                "plan_node_id": "stop",
            },
            "skill_result": {"outputs": {"feedback_decision_sha256": decision_ref.sha256}},
        })
        assert [item["capability_id"] for item in reduced.continuations] == ["paper.compose"]


def test_subject_api_execution_card_routes_to_subject_run_and_result_review(tmp_path):
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.experiment_cycle import EXPERIMENT_CODECS
    from edara.agent.native_proposal_state import PROPOSAL_CODECS
    from edara.agent.proposal_contracts import (
        build_complete_experiment_plan,
        compile_complete_execution_card,
    )
    from edara.agent.proposal_skills import EXECUTION_CARD_CAPABILITY
    from edara.agent.runtime_config import template
    from edara.agent.store_v2 import AgentStateStoreV2
    from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task, read_task_root

    with AgentStateStoreV2.create(
        tmp_path / "subject-route",
        codecs=(*test_agent_task_state.CODECS, *PROPOSAL_CODECS, *EXPERIMENT_CODECS),
        validators=test_agent_task_state.VALIDATORS,
        source_manifest={"fixture": "subject route"},
    ) as store:
        task = payload(store)
        config = template("exploratory-experiment", joint_review=True, coding_container=True)
        config["network"]["mode"] = "offline"
        config["memory"]["mode"] = "lexical_baseline"
        config["experiment"]["resource_root"] = str(tmp_path / "resources")
        task["config_capsule"] = store.put_blob(
            "run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(config)
        ).as_dict()
        task["allowed_capabilities"] = sorted({
            "agent.plan.extend", EXECUTION_CARD_CAPABILITY,
        })
        initialize_task(store, task)
        from proposal_fixture import _complete_experiment_payload
        fields = dict(_complete_experiment_payload())
        fields.update(
            execution_target="subject_api",
            subject_api={
                "schema_version": "edara.subject-api-experiment/v1",
                "port": "subject-a",
                "prompt_template": "Return a bounded risk judgment.",
                "materials": ["case"],
                "conditions": [{"condition_id": "single", "instruction": "Judge."}],
                "random_parameters": {
                    "temperature": 0, "max_tokens": 128,
                    "json_mode": True, "request_options": {},
                },
                "repetitions": fields["repetitions"],
                "metrics": fields["metrics"],
                "stop_conditions": fields["stop_conditions"],
            },
        )
        card = compile_complete_execution_card(
            candidate_sha256="a" * 64,
            method_sha256="b" * 64,
            evidence_view_sha256="c" * 64,
            experiment_plan=build_complete_experiment_plan(
                candidate_sha256="a" * 64, method_sha256="b" * 64, **fields,
            ),
        )
        card_ref = store.put_object("research_artifact", card)
        store.commit(store.head(), CommitBatch((
            StateUpdate("research_artifacts", card_ref.sha256, card_ref),
        )))
        plan_id = "plan-" + read_task_root(store.view())["task_id"].removeprefix("task-")
        store.commit(store.head(), CommitBatch(prepare_plan_updates(
            store,
            expected_head=store.head(),
            plan_id=plan_id,
            nodes=[node("card", EXECUTION_CARD_CAPABILITY, state="ready")],
            created_at=NOW,
        )))
        context = native_routing_context(store.view())
        coordinator = ProposalDesignCoordinator(context)
        reduced = coordinator.reduce_execution(context, {
            "skill_invocation": {
                "capability_id": EXECUTION_CARD_CAPABILITY,
                "plan_node_id": "card",
            },
            "skill_result": {
                "outputs": {"execution_card_sha256": card_ref.sha256},
            },
        })
        assert [item["capability_id"] for item in reduced.continuations] == [
            "experiment.subject_api.run"
        ]


@pytest.mark.parametrize(
    "decision,expected_capability,diagnostic_sha",
    [
        ("accept_limited", "proposal.execution_card.compile", "b" * 64),
        ("stop_to_paper", "paper.compose", "0" * 64),
    ],
)
def test_proposal_adjudication_routes_only_the_frozen_decision(
    tmp_path, decision, expected_capability, diagnostic_sha
):
    from edara.agent.contracts import canonical_json_bytes
    from edara.agent.experiment_cycle import EXPERIMENT_CODECS
    from edara.agent.native_proposal_state import PROPOSAL_CODECS
    from edara.agent.proposal_contracts import build_proposal_adjudication
    from edara.agent.proposal_skills import PROPOSAL_ADJUDICATE_CAPABILITY
    from edara.agent.runtime_config import template
    from edara.agent.store_v2 import AgentStateStoreV2, StateUpdate
    from edara.agent.task_state import CAPSULE_SCHEMA, initialize_task, read_task_root

    with AgentStateStoreV2.create(
        tmp_path / decision,
        codecs=(*test_agent_task_state.CODECS, *PROPOSAL_CODECS, *EXPERIMENT_CODECS),
        validators=test_agent_task_state.VALIDATORS,
        source_manifest={"fixture": "proposal adjudication route"},
    ) as store:
        task = payload(store)
        config = template(
            "exploratory-experiment",
            joint_review=True,
            coding_container=True,
            grouped_measurements=True,
            repairable_measurements=True,
            separated_qualification=True,
            continuous_research=True,
            paper_phase=True,
        )
        config["network"]["mode"] = "offline"
        config["memory"]["mode"] = "lexical_baseline"
        config["experiment"]["resource_root"] = str(tmp_path / "resources")
        config["paper"]["tectonic_executable"] = str(tmp_path / "tectonic.exe")
        task["config_capsule"] = store.put_blob(
            "run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(config)
        ).as_dict()
        task["allowed_capabilities"] = sorted({
            "agent.plan.extend",
            PROPOSAL_ADJUDICATE_CAPABILITY,
            expected_capability,
        })
        initialize_task(store, task)
        adjudication = build_proposal_adjudication(
            candidate_sha256="a" * 64,
            method_sha256="c" * 64,
            experiment_plan_sha256="d" * 64,
            diagnostic_experiment_sha256=diagnostic_sha,
            ledger_sha256="e" * 64,
            review_budget_sha256="f" * 64,
            decision=decision,
            reason_code="bounded_proposal_route",
            issue_fingerprints=["1" * 64],
            limitations=(
                ["The directional hypothesis remains unresolved."]
                if decision == "accept_limited"
                else []
            ),
            reviewer_identity=REVIEWER_IDENTITY,
            reviewer_receipt_sha256="2" * 64,
        )
        adjudication_ref = store.put_object("research_artifact", adjudication)
        store.commit(
            store.head(),
            CommitBatch((
                StateUpdate(
                    "research_artifacts",
                    adjudication_ref.sha256,
                    adjudication_ref,
                ),
            )),
        )
        plan_id = "plan-" + read_task_root(store.view())["task_id"].removeprefix(
            "task-"
        )
        store.commit(
            store.head(),
            CommitBatch(prepare_plan_updates(
                store,
                expected_head=store.head(),
                plan_id=plan_id,
                nodes=[node("adjudicate", PROPOSAL_ADJUDICATE_CAPABILITY, state="ready")],
                created_at=NOW,
            )),
        )
        context = native_routing_context(store.view())
        reduced = ProposalDesignCoordinator(context).reduce_execution(
            context,
            {
                "skill_invocation": {
                    "capability_id": PROPOSAL_ADJUDICATE_CAPABILITY,
                    "plan_node_id": "adjudicate",
                },
                "skill_result": {
                    "outputs": {
                        "adjudication_sha256": adjudication_ref.sha256,
                        "diagnostic_experiment_sha256": diagnostic_sha,
                    },
                },
            },
        )
        assert [
            item["capability_id"] for item in reduced.continuations
        ] == [expected_capability]
