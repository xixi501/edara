"""Offline Stage 2 route choice; fixture results are not scientific evidence."""
from __future__ import annotations

import control_fixture as fixture
import pytest
from types import SimpleNamespace

from edara.agent.evidence_planning import (
    current_gap_sha256,
    evidence_gap_query_revision_available,
    evidence_gap_query_revision_count,
    supplementation_exhausted,
)
from edara.agent.native_routing import native_routing_context
from edara.agent.plan_state import read_plan
from edara.agent.research_capability_routing import EvidenceGraphCoordinator
from edara.agent.research_evidence_skills import (
    ATOM_FOCUS_CAPABILITY,
    EVIDENCE_COVERAGE_CAPABILITY,
    EVIDENCE_STATEMENT_CAPABILITY,
    QUERY_PLAN_CAPABILITY,
    SEARCH_CAPABILITY,
)
from edara.agent.turn_state import pending_turn
from test_agent_discovery_planning import advance


def test_supplement_query_budget_counts_semantic_gap_across_revisions(monkeypatch):
    from edara.agent.research_evidence_contracts import build_evidence_gap

    gaps = [
        build_evidence_gap(
            atom_id="atom-1",
            required_relation="conflict_failure",
            description="Missing conflict failure evidence",
            graph_sha256=(chr(ord("a") + index) * 64),
            status="open",
        )
        for index in range(3)
    ]
    by_sha = {str(index): gap for index, gap in enumerate(gaps)}
    history = [
        {
            "skill_invocation": {
                "capability_id": QUERY_PLAN_CAPABILITY,
                "inputs": {"evidence_gap_sha256": str(index)},
            },
            "skill_result": {"status": "completed"},
        }
        for index in range(3)
    ]
    monkeypatch.setattr(
        "edara.agent.research_capability_routing.execution_history",
        lambda _store: history,
    )
    context = SimpleNamespace(
        store=object(),
        workspace=SimpleNamespace(read_json=lambda sha: by_sha[str(sha)]),
    )

    assert evidence_gap_query_revision_count(context, gaps[-1]) == 3
    assert not evidence_gap_query_revision_available(context, gaps[-1])


def test_current_gap_selection_is_stable_when_hash_order_changes(monkeypatch):
    from edara.agent.research_evidence_contracts import (
        build_evidence_coverage,
        build_evidence_gap,
    )
    from edara.agent.store_v2 import digest

    gap_a = build_evidence_gap(
        atom_id="atom-a",
        required_relation="direct_validation",
        description="Missing validation",
        graph_sha256="a" * 64,
        status="open",
    )
    gap_b = build_evidence_gap(
        atom_id="atom-b",
        required_relation="boundary_condition",
        description="Missing boundary",
        graph_sha256="a" * 64,
        status="open",
    )
    gap_a_sha, gap_b_sha = digest(gap_a), digest(gap_b)
    coverage = build_evidence_coverage(
        graph_sha256="a" * 64,
        items=[
            {
                "atom_id": "atom-b",
                "accepted_relations": [],
                "required_relations": ["boundary_condition"],
                "complete": False,
            },
            {
                "atom_id": "atom-a",
                "accepted_relations": [],
                "required_relations": ["direct_validation"],
                "complete": False,
            },
        ],
        open_gap_sha256=[gap_b_sha, gap_a_sha],
    )
    history = [
        {
            "skill_invocation": {
                "capability_id": EVIDENCE_COVERAGE_CAPABILITY,
                "plan_node_id": "coverage",
                "inputs": {},
            },
            "skill_result": {
                "status": "completed",
                "outputs": {
                    "coverage_sha256": "coverage",
                    "open_gap_count": 2,
                },
            },
        }
    ]
    by_sha = {
        "coverage": coverage,
        gap_a_sha: gap_a,
        gap_b_sha: gap_b,
    }
    monkeypatch.setattr(
        "edara.agent.research_capability_routing.execution_history",
        lambda _store: history,
    )
    context = SimpleNamespace(
        store=object(),
        workspace=SimpleNamespace(read_json=lambda sha: by_sha[sha]),
    )

    assert current_gap_sha256(context) == gap_a_sha


def test_unchanged_coverage_semantics_exhaust_supplementation(monkeypatch):
    from edara.agent.research_evidence_contracts import (
        build_evidence_coverage,
        build_evidence_gap,
    )
    from edara.agent.store_v2 import digest

    coverage_objects = []
    by_sha = {}
    history = []
    for index in range(2):
        graph_sha = str(index) * 64
        gap = build_evidence_gap(
            atom_id="atom-a",
            required_relation="direct_validation",
            description="Missing validation",
            graph_sha256=graph_sha,
            status="open",
        )
        gap_sha = digest(gap)
        coverage = build_evidence_coverage(
            graph_sha256=graph_sha,
            items=[
                {
                    "atom_id": "atom-a",
                    "accepted_relations": [],
                    "required_relations": ["direct_validation"],
                    "complete": False,
                }
            ],
            open_gap_sha256=[gap_sha],
        )
        coverage_key = f"coverage-{index}"
        coverage_objects.append(coverage)
        by_sha[coverage_key] = coverage
        by_sha[gap_sha] = gap
        history.append(
            {
                "skill_invocation": {
                    "capability_id": EVIDENCE_COVERAGE_CAPABILITY,
                    "plan_node_id": "coverage",
                    "inputs": {},
                },
                "skill_result": {
                    "status": "completed",
                    "outputs": {
                        "coverage_sha256": coverage_key,
                        "open_gap_count": 1,
                    },
                },
            }
        )
    monkeypatch.setattr(
        "edara.agent.research_capability_routing.execution_history",
        lambda _store: history,
    )
    context = SimpleNamespace(
        store=SimpleNamespace(view=SimpleNamespace(references=lambda _: [])),
        workspace=SimpleNamespace(read_json=lambda sha: by_sha[sha]),
    )

    assert coverage_objects[0]["open_gap_sha256"] != coverage_objects[1]["open_gap_sha256"]
    assert supplementation_exhausted(context)


def test_coverage_progress_resets_no_progress_count(monkeypatch):
    from edara.agent.research_evidence_contracts import (
        build_evidence_coverage,
        build_evidence_gap,
    )
    from edara.agent.store_v2 import digest

    by_sha = {}
    history = []
    for index, accepted in enumerate(([], [], ["contradicts"])):
        graph_sha = str(index) * 64
        gap = build_evidence_gap(
            atom_id="atom-a",
            required_relation="direct_validation",
            description="Missing validation",
            graph_sha256=graph_sha,
            status="open",
        )
        gap_sha = digest(gap)
        coverage = build_evidence_coverage(
            graph_sha256=graph_sha,
            items=[
                {
                    "atom_id": "atom-a",
                    "accepted_relations": accepted,
                    "required_relations": ["direct_validation"],
                    "complete": False,
                }
            ],
            open_gap_sha256=[gap_sha],
        )
        coverage_key = f"coverage-{index}"
        by_sha[coverage_key] = coverage
        by_sha[gap_sha] = gap
        history.append(
            {
                "skill_invocation": {
                    "capability_id": EVIDENCE_COVERAGE_CAPABILITY,
                    "plan_node_id": "coverage",
                    "inputs": {},
                },
                "skill_result": {
                    "status": "completed",
                    "outputs": {
                        "coverage_sha256": coverage_key,
                        "open_gap_count": 1,
                    },
                },
            }
        )
    monkeypatch.setattr(
        "edara.agent.research_capability_routing.execution_history",
        lambda _store: history,
    )
    context = SimpleNamespace(
        store=SimpleNamespace(view=SimpleNamespace(references=lambda _: [])),
        workspace=SimpleNamespace(read_json=lambda sha: by_sha[sha]),
    )

    assert not supplementation_exhausted(context)


@pytest.mark.parametrize("last_accepted", [[], ["supports"]])
def test_coverage_regression_counts_as_no_progress(monkeypatch, last_accepted):
    from edara.agent.research_evidence_contracts import (
        build_evidence_coverage,
        build_evidence_gap,
    )
    from edara.agent.store_v2 import digest

    by_sha = {}
    history = []
    for index, accepted in enumerate(([], ["supports"], [], last_accepted)):
        graph_sha = str(index) * 64
        gap = build_evidence_gap(
            atom_id="atom-a",
            required_relation="direct_validation",
            description="Missing validation",
            graph_sha256=graph_sha,
            status="open",
        )
        gap_sha = digest(gap)
        coverage = build_evidence_coverage(
            graph_sha256=graph_sha,
            items=[
                {
                    "atom_id": "atom-a",
                    "accepted_relations": accepted,
                    "required_relations": ["direct_validation"],
                    "complete": bool(accepted),
                }
            ],
            open_gap_sha256=[gap_sha],
        )
        coverage_key = f"coverage-{index}"
        by_sha[coverage_key] = coverage
        by_sha[gap_sha] = gap
        history.append(
            {
                "skill_invocation": {
                    "capability_id": EVIDENCE_COVERAGE_CAPABILITY,
                    "plan_node_id": "coverage",
                    "inputs": {},
                },
                "skill_result": {
                    "status": "completed",
                    "outputs": {
                        "coverage_sha256": coverage_key,
                        "open_gap_count": 1,
                    },
                },
            }
        )
    monkeypatch.setattr(
        "edara.agent.research_capability_routing.execution_history",
        lambda _store: history,
    )
    context = SimpleNamespace(
        store=SimpleNamespace(view=SimpleNamespace(references=lambda _: [])),
        workspace=SimpleNamespace(read_json=lambda sha: by_sha[sha]),
    )

    final_inspection = history.pop()
    assert not supplementation_exhausted(context)
    history.append(final_inspection)
    assert supplementation_exhausted(context)


def test_runtime_evidence_gap_routes_without_a_reconstructed_focus_node():
    context = SimpleNamespace(
        plan={
            "nodes": [
                {
                    "node_id": "coverage",
                    "capability_id": EVIDENCE_COVERAGE_CAPABILITY,
                    "dependencies": [],
                    "state": "verified",
                }
            ]
        },
        store=SimpleNamespace(
            view=SimpleNamespace(get=lambda collection, key: {"status": "running"})
        ),
    )
    reduction = EvidenceGraphCoordinator().evidence_gap_reduction(
        context,
        node_id="coverage",
        gap_sha256="a" * 64,
    )
    assert reduction.node_states == (("coverage", "invalidated"),)
    assert reduction.invalidation_candidates == ("coverage",)
    assert reduction.pivot_candidate["pivot_kind"] == "evidence_gap"
    assert reduction.continuations == ()


def _reach_gap(loop, policy, reviewer):
    reviewer.include_bounds = False
    advance(loop, policy, EVIDENCE_COVERAGE_CAPABILITY)
    loop.step(created_at=fixture.NOW, policy_model=policy)
    context = native_routing_context(loop.store.view())
    gap_sha = current_gap_sha256(context)
    assert gap_sha is not None
    assert not any(
        node["state"] in {"ready", "pending"}
        for node in read_plan(loop.store.view())["nodes"]
    )
    return gap_sha


def test_gap_returns_to_policy_with_material_bound_routes(tmp_path):
    with fixture.open_store(tmp_path, create=True) as store:
        loop, policy, transport, reviewer, _ = fixture.setup(store, initialize=True)
        gap_sha = _reach_gap(loop, policy, reviewer)
        prepared = loop.kernel.prepare_turn(plan=read_plan(store.view()))
        capabilities = {
            action["capability_id"]
            for action in prepared.legal_actions
            if action["action_type"] == "propose_plan_delta"
        }
        assert {QUERY_PLAN_CAPABILITY, EVIDENCE_STATEMENT_CAPABILITY} <= capabilities
        if ATOM_FOCUS_CAPABILITY in capabilities:
            assert any(
                material["capability_id"] == ATOM_FOCUS_CAPABILITY
                for material in prepared.materials
            )
        assert prepared.materials is not None
        assert any(
            "gap:" + gap_sha in material["binding"]["material_ids"]
            for material in prepared.materials
        )

        def choose_statement(view, default):
            entries = [
                item
                for item in view["materials"]
                if item["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
            ]
            assert entries
            action = next(
                item
                for item in view["legal_actions"]
                if item["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
            )
            return action | {"_material_ids": [entries[0]["material_id"]]}

        transport.choose_action = choose_statement
        loop.step(created_at=fixture.NOW, policy_model=policy)
        plan = read_plan(store.view())
        selected = [
            node
            for node in plan["nodes"]
            if node["state"] == "ready"
            and node["node_id"].startswith("node-evidence-supplement-")
        ]
        assert len(selected) == 1
        assert selected[0]["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
        assert not any(
            node["state"] == "ready" and node["capability_id"] == QUERY_PLAN_CAPABILITY
            for node in plan["nodes"]
        )

        turn = loop.select_next(created_at=fixture.NOW, policy_model=policy)
        assert turn == pending_turn(store.view())
        inputs = loop.kernel.prepare_native_invocation(
            view=store.view(),
            capability_id=EVIDENCE_STATEMENT_CAPABILITY,
            plan_node_id=selected[0]["node_id"],
        ).inputs
        assert inputs["evidence_gap_sha256"] == gap_sha
        assert store.verify()["verdict"] == "passed"


def test_open_gap_can_project_an_inconclusive_evidence_prefix(tmp_path):
    from edara.agent.native_proposal_state import evidence_gate_nodes
    from edara.agent.proposal_skills import EVIDENCE_BIND_CAPABILITY
    from edara.agent.run_control import derive_completion

    with fixture.open_store(tmp_path, create=True) as store:
        loop, policy, _transport, reviewer, _ = fixture.setup(store, initialize=True)
        _reach_gap(loop, policy, reviewer)
        completion = derive_completion(store.view())
        assert completion["verdict"]["status"] == "accepted_with_open_questions"
        assert completion["verdict"]["reviewer_independent"] is True
        assert completion["verdict"]["reason_code"] == (
            "evidence_prefix_verified_with_open_questions"
        )
        completion_ref = store.put_object("completion", completion)
        gate_nodes = evidence_gate_nodes(
            store.view(),
            completion_ref,
            completion=completion,
        )
        assert any(
            node["capability_id"] == EVIDENCE_BIND_CAPABILITY
            for node in gate_nodes
        )


def test_projected_design_waits_for_independently_reviewed_evidence_chain(
    tmp_path, monkeypatch
):
    import edara.agent.run_control as run_control
    from edara.agent import research_design

    with fixture.open_store(tmp_path, create=True) as store:
        loop, policy, transport, reviewer, _ = fixture.setup(store, initialize=True)
        original_control_config = run_control.control_config
        monkeypatch.setattr(
            run_control,
            "control_config",
            lambda view: {
                **original_control_config(view),
                "target": "exploratory-experiment",
            },
        )
        advance(loop, policy, SEARCH_CAPABILITY)
        loop.step(created_at=fixture.NOW, policy_model=policy)
        context = native_routing_context(store.view())
        context.task_root["allowed_capabilities"] = sorted(
            set(context.task_root["allowed_capabilities"])
            | {research_design.CAPABILITY}
        )
        assert research_design.material_options(store.view()) == {}
        assert research_design.choices(context) == []

        reviewer.include_bounds = True
        advance(loop, policy, EVIDENCE_COVERAGE_CAPABILITY)
        loop.step(created_at=fixture.NOW, policy_model=policy)
        context = native_routing_context(store.view())
        context.task_root["allowed_capabilities"] = sorted(
            set(context.task_root["allowed_capabilities"])
            | {research_design.CAPABILITY}
        )
        assert current_gap_sha256(context) is None
        options = research_design.material_options(store.view())
        assert options
        assert all(
            option["material"]["kind"] == "evidence"
            or (
                option["material"]["kind"] == "technical_atom"
                and option["material"]["scientific_status"] == "accepted"
            )
            for option in options.values()
        )
        assert research_design.choices(context)


def test_policy_selected_statement_can_close_gap_without_research_route_duplication(tmp_path):
    with fixture.open_store(tmp_path, create=True) as store:
        loop, policy, transport, reviewer, _ = fixture.setup(store, initialize=True)
        _reach_gap(loop, policy, reviewer)
        reviewer.include_bounds = True

        def choose_statement(view, default):
            entries = [
                item
                for item in view["materials"]
                if item["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
            ]
            if not entries:
                return default
            return next(
                item
                for item in view["legal_actions"]
                if item["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
            ) | {"_material_ids": [entries[0]["material_id"]]}

        transport.choose_action = choose_statement
        closed = []
        for _ in range(12):
            loop.step(created_at=fixture.NOW, policy_model=policy)
            attempts = [
                store.read_object(ref)
                for _, ref in store.view().references("action_attempts")
            ]
            closed = [
                attempt
                for attempt in attempts
                if attempt["action_type"] == EVIDENCE_COVERAGE_CAPABILITY
                and attempt["result"]["state"] == "completed"
            ]
            if (closed and
                    current_gap_sha256(native_routing_context(store.view())) is None):
                break
        assert closed
        plan = read_plan(store.view())
        assert sum(
            node["state"] == "verified"
            and node["capability_id"] == "evidence.graph.build"
            for node in plan["nodes"]
        ) == 1
        assert current_gap_sha256(native_routing_context(store.view())) is None
        assert store.verify()["verdict"] == "passed"


def test_policy_selected_search_binds_the_current_gap_without_scheduling_other_routes(tmp_path):
    with fixture.open_store(tmp_path, create=True) as store:
        loop, policy, transport, reviewer, _ = fixture.setup(store, initialize=True)
        gap_sha = _reach_gap(loop, policy, reviewer)

        def choose_search(view, default):
            material = next(
                item for item in view["materials"]
                if item["capability_id"] == QUERY_PLAN_CAPABILITY
            )
            action = next(
                item for item in view["legal_actions"]
                if item["capability_id"] == QUERY_PLAN_CAPABILITY
            )
            return action | {"_material_ids": [material["material_id"]]}

        transport.choose_action = choose_search
        loop.step(created_at=fixture.NOW, policy_model=policy)
        plan = read_plan(store.view())
        ready = [node for node in plan["nodes"] if node["state"] == "ready"]
        assert len(ready) == 1
        assert ready[0]["capability_id"] == QUERY_PLAN_CAPABILITY
        assert ready[0]["node_id"].startswith("node-evidence-supplement-")
        inputs = loop.kernel.prepare_native_invocation(
            view=store.view(), capability_id=QUERY_PLAN_CAPABILITY,
            plan_node_id=ready[0]["node_id"],
        ).inputs
        assert inputs["evidence_gap_sha256"] == gap_sha
        assert inputs['revision_source_sha256'] == '0' * 64
        # Executing the selection used to fail after paying for valid queries.
        loop.step(created_at=fixture.NOW, policy_model=policy)
        assert next(n for n in read_plan(store.view())['nodes'] if n['node_id'] == ready[0]['node_id'])['state'] == 'verified'
        assert store.verify()["verdict"] == "passed"


def test_policy_admits_open_questions_through_the_native_loop(tmp_path):
    import native_proposal_fixture as proposal
    from edara.agent.discovery_planning import current_intent
    from edara.agent.native_policy import NativePolicyModel
    from edara.agent.research_autonomy import build_research_plan_intent
    from edara.agent.proposal_skills import EVIDENCE_BIND_CAPABILITY

    with proposal.open_store(tmp_path, create=True) as store:
        loop, _, _ = proposal.setup(store, initialize=True)
        transport = fixture.PolicyTransport(store)
        policy = NativePolicyModel(transport, context_factory=fixture.context_factory, parameters={
            'max_tokens':1024, 'temperature':0, 'json_mode':True,
            'request_options':{}, 'response_format_json':True})
        reviewer = loop.registry.resolve('evidence.relation.review').reviewer
        _reach_gap(loop, policy, reviewer)
        intent = build_research_plan_intent(question='Test a bounded mechanism with explicit uncertain limits',
            evidence_goals=['The reviewed direct validation supports a small diagnostic experiment'],
            priorities=['Estimate the effect within the observed source scope'],
            strategy='boundary_first', uncertainties=['Boundary-condition evidence is incomplete'])
        transport.choose_action = lambda view, default: next(a for a in view['legal_actions'] if a['action_type'] == 'propose_finish')
        transport.decision_transform = lambda view, selected, decision: {
            **decision, 'research_intent':{k:v for k,v in intent.items() if k not in {'schema_version','intent_id'}}}
        state = loop.step(created_at=fixture.NOW, policy_model=policy)
        assert state['status'] == 'running'
        completion = store.view().get('run_control', 'current')['completion_ref']
        from edara.agent.store_v2 import ObjectRef
        assert store.view().read_object(ObjectRef.parse(completion))['verdict']['status'] == 'accepted_with_open_questions'
        assert current_intent(store.view()) == intent
        assert any(n['capability_id'] == EVIDENCE_BIND_CAPABILITY and n['state'] == 'ready' for n in read_plan(store.view())['nodes'])
        loop.step(created_at=fixture.NOW, policy_model=policy)
        assert any(n['capability_id'] == EVIDENCE_BIND_CAPABILITY and n['state'] == 'verified' for n in read_plan(store.view())['nodes'])
        assert store.verify()['verdict'] == 'passed'


def test_initial_evidence_binds_all_active_parsed_sources(monkeypatch):
    from edara.agent import research_capability_routing as routing
    from edara.agent.research_evidence_skills import PDF_PARSE_CAPABILITY, EVIDENCE_QUERY_CAPABILITY
    nodes = [dict(node_id=name, capability_id=PDF_PARSE_CAPABILITY, state=state, dependencies=[])
             for name, state in [('earlier', 'verified'), ('latest', 'verified'), ('retired', 'invalidated')]]
    context = SimpleNamespace(plan=dict(nodes=nodes),
        store=SimpleNamespace(view=SimpleNamespace(get=lambda *_: {'status': 'running'})))
    outputs = dict(earlier=dict(parsed_index_sha256='a'*64), latest=dict(parsed_index_sha256='b'*64),
                   retired=dict(parsed_index_sha256='c'*64), query=dict(evidence_plan_sha256='d'*64))
    coordinator = EvidenceGraphCoordinator()
    reduction = coordinator.reduce_execution(context, dict(
        skill_invocation=dict(capability_id=EVIDENCE_QUERY_CAPABILITY, plan_node_id='query'),
        skill_result=dict(outputs=dict(evidence_plan_sha256='d'*64))))
    node, = reduction.continuations
    assert node['dependencies'] == ['earlier', 'latest', 'query']
    nodes.append(dict(node_id='query', capability_id=EVIDENCE_QUERY_CAPABILITY, state='verified', dependencies=[]))
    monkeypatch.setattr(routing, '_validated_store', lambda _: context.store)
    monkeypatch.setattr(routing, 'outputs_by_node', lambda _: outputs)
    monkeypatch.setattr(routing, 'latest_output', lambda _s, _c, field: {
        'atom_set_sha256': 'e'*64, 'evidence_plan_sha256': 'd'*64, 'parsed_index_sha256': 'b'*64}[field])
    inputs = coordinator.prepare_invocation(context, node)
    assert inputs['parsed_index_sha256s'] == ['a'*64, 'b'*64]
    assert inputs['parsed_index_sha256'] == 'a'*64
    selected = dict(node, node_id='node-evidence-supplement-fixture', dependencies=['latest', 'query'])
    monkeypatch.setattr('edara.agent.evidence_planning.current_gap_sha256', lambda _: 'f'*64)
    inputs = coordinator.prepare_invocation(context, selected)
    assert inputs['parsed_index_sha256s'] == ['b'*64]
    assert inputs['evidence_gap_sha256'] == 'f'*64


def test_explicit_evidence_source_pool_is_consumed_without_duplicates(tmp_path):
    import evidence_fixture as f
    from edara.agent.research_evidence_contracts import build_research_artifact_collection
    from edara.agent.skill_contracts import build_skill_invocation
    with f.open_store(tmp_path, create=True) as store:
        registry, reviewer, _ = f.setup(store, initialize=True)
        for _ in range(40):
            skill, call, prepared = f.next_invocation(store, registry)
            if call['capability_id'] == EVIDENCE_STATEMENT_CAPABILITY:
                break
            f.execute(store, skill, call, prepared, reviewer)
        else:
            pytest.fail('Fixture did not reach statement extraction.')
        workspace = skill.workspace
        original = workspace.read_json(call['inputs']['parsed_index_sha256'])
        assert len(original['items']) > 1
        split = [workspace.write_json(build_research_artifact_collection(
            collection_kind='parsed_papers', source_sha256=original['source_sha256'], items=[item]))['sha256']
            for item in original['items']]
        # Include an overlapping collection. Each source is still consumed once.
        inputs = dict(call['inputs'], parsed_index_sha256=split[-1],
                      parsed_index_sha256s=[*split, call['inputs']['parsed_index_sha256']])
        consumed = []
        extract = skill.proposer.extract_statements
        def observe(**kwargs):
            consumed.extend(p['candidate_id'] for p in kwargs['parsed_papers'])
            return extract(**kwargs)
        skill.proposer.extract_statements = observe
        invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id=call['plan_node_id'], inputs=inputs,
            granted_permissions=call['granted_permissions'], created_at=f.NOW)
        result = skill.execute(invocation)
        expected = [workspace.read_json(item)['candidate_id'] for item in original['items']]
        assert sorted(consumed) == sorted(expected)
        assert result['outputs']['statement_count'] > 0
