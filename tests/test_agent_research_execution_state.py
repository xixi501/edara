from __future__ import annotations

import pytest
from edara.agent.contracts import _validate_result
from edara.agent.execution_state import prepare_skill
from edara.agent.plan_state import prepare_plan_updates
from edara.agent.research_evidence_contracts import build_literature_search_receipt_v2
from edara.agent.research_evidence_skills import TopicFrameV2Skill, SEARCH_CAPABILITY, EVIDENCE_RELATION_CAPABILITY
from edara.agent.research_evidence_skills import PDF_PARSE_CAPABILITY
from edara.agent.research_execution_state import RESEARCH_EXECUTION_CODECS, assess_research_result, prepare_research_execution_batch, validate_research_execution_transition
from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
from edara.agent.skill_contracts import build_skill_invocation, canonical_sha256
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectRef, StateStoreError, StateUpdate
from edara.agent.task_state import initialize_task, read_task_root
from test_agent_task_state import CODECS, VALIDATORS, payload, NOW
from test_agent_research_workspace_v2 import Proposer

NATIVE_CODECS = (*CODECS, *RESEARCH_EXECUTION_CODECS)


NATIVE_VALIDATORS = VALIDATORS | {"research_execution": validate_research_execution_transition}


def test_all_insufficient_relations_are_completed_inconclusive():
    assessment = assess_research_result(
        EVIDENCE_RELATION_CAPABILITY,
        {"status": "completed", "outputs": {"accepted_count": 0},
         "outcome": "inconclusive", "reason_code": "relations_reviewed"},
        lambda _: {},
    )
    assert assessment["failed"] is False
    assert assessment["result"] == {
        "state": "completed", "failure_class": None,
        "outcome": "inconclusive", "reason_code": "all_review_relations_insufficient",
    }


def test_all_parser_runtime_failures_are_environment_failures():
    papers = [
        {'status': 'failed', 'pdf_sha256': 'a' * 64,
         'parser_version': 'runtime-current', 'error_code': 'parser_process_failed'},
        {'status': 'unavailable', 'pdf_sha256': 'b' * 64,
         'parser_version': 'runtime-current', 'error_code': 'dependency_missing'},
    ]
    objects = {'index': {'items': ['paper-a', 'paper-b']},
               'paper-a': papers[0], 'paper-b': papers[1]}
    result = {'status': 'completed',
              'outputs': {'parsed_count': 0, 'parsed_index_sha256': 'index'},
              'outcome': 'inconclusive', 'reason_code': 'pdf_parse_attempts_recorded'}
    assessment = assess_research_result(PDF_PARSE_CAPABILITY, result, objects.__getitem__)
    assert assessment['failed'] is True
    assert assessment['result']['failure_class'] == 'environment_failure'


def test_proposal_pivot_reports_final_suffix_not_ordinary_reduction(monkeypatch):
    """Proposal pivots are distinct from the ordinary execution reduction."""
    from types import SimpleNamespace
    from edara.agent import research_execution_state as subject
    from edara.agent import native_routing, native_proposal_state, plan_state, research_kernel
    from edara.agent.capability_routing import CapabilityReduction

    def node(key, state, dependencies=()):
        return dict(node_id=key, state=state, dependencies=list(dependencies),
                    capability_id='proposal.design.revise')

    original = [node('prefix', 'verified'), node('trigger', 'ready', ['prefix']),
                node('old', 'verified', ['prefix']), node('child', 'pending', ['old']),
                node('completed', 'verified', ['old']),
                node('historical', 'invalidated', ['prefix']), node('retired', 'superseded')]
    plan = dict(nodes=original)
    prepared_ref = ObjectRef('fixture', 'prepared_skill', 'fixture/v1', 'a' * 64, 1)
    execution_ref = ObjectRef('fixture', 'skill_execution', 'fixture/v1', 'b' * 64, 1)
    call = dict(plan_node_id='trigger', capability_id='proposal.design.revise', invocation_id='call')
    result = dict(output_artifact_sha256=[], outputs={})
    objects = {prepared_ref.sha256: dict(invocation=call),
               execution_ref.sha256: dict(prepared_ref=prepared_ref.as_dict(), skill_result=result)}
    view = SimpleNamespace(read_object=lambda ref: objects[ref.sha256], get=lambda *_: None,
                           reference=lambda *_: None)
    context = SimpleNamespace(plan=plan, workspace=SimpleNamespace(read_json=lambda *_: None))
    ordinary = CapabilityReduction()
    pivot = CapabilityReduction(node_states=(('old', 'invalidated'),),
        invalidation_candidates=('historical', 'old'),
        pivot_candidate=dict(pivot_kind='proposal_local_revision'))
    kernel = SimpleNamespace(reduce_native_execution=lambda **_: ordinary,
                             coordinator_for=lambda *_: None)
    monkeypatch.setattr(plan_state, 'read_plan', lambda _: plan)
    monkeypatch.setattr(native_routing, 'native_routing_context', lambda *_, **__: context)
    monkeypatch.setattr(research_kernel, 'native_kernel', lambda _: kernel)
    monkeypatch.setattr(native_proposal_state, 'proposal_pivot', lambda *_, **__: pivot)
    monkeypatch.setattr(subject, '_derive_attempt', lambda *_: {})
    monkeypatch.setattr(subject, 'assess_research_result', lambda *_, **__: dict(failed=False))
    from edara.agent import research_revision
    monkeypatch.setattr(research_revision, 'derive_outcome', lambda *_: None)

    nodes, returned_pivot = subject.reduce_research_plan(view, execution_ref, ())
    assert returned_pivot.invalidation_candidates == ('child', 'old')
    assert next(n for n in nodes if n['node_id'] == 'prefix')['state'] == 'verified'
    assert next(n for n in nodes if n['node_id'] == 'retired')['state'] == 'superseded'
    assert next(n for n in nodes if n['node_id'] == 'completed')['state'] == 'verified'
    assert original[2]['state'] == 'verified'  # Fixed source remains unchanged.


def test_injected_source_failure_is_failed_resource_not_scientific_rejection():
    receipt = build_literature_search_receipt_v2(query_plan_sha256="a" * 64,
        query_id="query-repair", query_text="failure boundary", provider_attempts=[{
            "provider": "openalex", "status": "unavailable", "result_count": 0,
            "failure_class": "resource_unavailable", "reason_code": "provider_unavailable_validation_fault",
            "request_sha256": "b" * 64}], validation_injected=True, candidates=[])
    result = {"status": "completed", "outputs": {"search_receipt_sha256": canonical_sha256(receipt), "candidate_count": 0},
              "outcome": "not_assessed", "reason_code": "source_unavailable"}
    assessment = assess_research_result(SEARCH_CAPABILITY, result, lambda sha: receipt)
    assert assessment["provider_fault"] is True and assessment["failed"] is False
    assert _validate_result(assessment["result"]) == {
        "state": "failed", "outcome": "not_assessed", "failure_class": "resource_unavailable",
        "reason_code": "provider_unavailable_requires_route_choice"}


def _search_assessment_receipt(statuses):
    return build_literature_search_receipt_v2(
        query_plan_sha256="a" * 64,
        query_id="query-routing",
        query_text="routing test",
        provider_attempts=[{
            "provider": provider,
            "status": status,
            "result_count": 0,
            "failure_class": None if status == "zero_results" else "resource_unavailable",
            "reason_code": "provider_zero_results" if status == "zero_results" else "rate_limited",
            "request_sha256": chr(97 + index) * 64,
        } for index, (provider, status) in enumerate(statuses)],
        validation_injected=False,
        candidates=[],
    )


@pytest.mark.parametrize("statuses, expected", [
    ([('arxiv', 'zero_results'), ('openalex', 'zero_results')],
     dict(provider_fault=False, query_revision=True, failed=True,
          reason_code='search_zero_results_requires_query_revision')),
    ([('arxiv', 'unavailable'), ('openalex', 'unavailable')],
     dict(provider_fault=True, query_revision=False, failed=False,
          reason_code='search_provider_unavailable_requires_retry')),
    ([('arxiv', 'zero_results'), ('openalex', 'unavailable')],
     dict(provider_fault=False, query_revision=False, failed=False,
          reason_code='inconclusive_provider')),
])
def test_search_feedback_separates_direction_from_provider_failure(statuses, expected):
    receipt = _search_assessment_receipt(statuses)
    result = {"status": "completed", "outputs": {
        "search_receipt_sha256": canonical_sha256(receipt), "candidate_count": 0},
        "outcome": "not_assessed", "reason_code": "search_finished"}
    assessment = assess_research_result(SEARCH_CAPABILITY, result, lambda sha: receipt, discovery=True)
    for key in ("provider_fault", "query_revision", "failed"):
        assert assessment[key] is expected[key]
    assert assessment["result"]["reason_code"] == expected["reason_code"]


def test_all_auth_provider_failures_are_durable_inconclusive_results():
    receipt = build_literature_search_receipt_v2(
        query_plan_sha256="a" * 64,
        query_id="query-auth-outage",
        query_text="authentication boundary",
        provider_attempts=[
            {
                "provider": provider,
                "status": "unavailable",
                "result_count": 0,
                "failure_class": "resource_unavailable",
                "reason_code": "provider_forbidden",
                "request_sha256": chr(97 + index) * 64,
            }
            for index, provider in enumerate(("arxiv", "openalex", "crossref"))
        ],
        validation_injected=False,
        candidates=[],
    )
    assert receipt["status"] == "inconclusive_provider"
    result = {
        "status": "completed",
        "outputs": {"search_receipt_sha256": canonical_sha256(receipt), "candidate_count": 0},
        "outcome": "inconclusive",
        "reason_code": "inconclusive_provider",
    }
    assessment = assess_research_result(
        SEARCH_CAPABILITY, result, lambda sha: receipt, discovery=True
    )
    assert assessment["provider_fault"] is False
    assert assessment["failed"] is False
    assert assessment["result"]["reason_code"] == "inconclusive_provider"


def test_native_attempt_is_derived_and_cannot_promote_or_rewrite_execution(tmp_path):
    with AgentStateStoreV2.create(tmp_path, codecs=NATIVE_CODECS, validators=NATIVE_VALIDATORS,
            source_manifest={"fixture": "research attempt integrity"}) as store:
        root_payload = payload(store, allow_models=True)
        source = ObjectRef.parse(root_payload["initial_input_capsules"][0])
        skill = TopicFrameV2Skill(ResearchWorkspaceV2(store, input_refs=[source]), Proposer())
        capability = skill.skill_spec["capability_id"]
        root_payload["allowed_capabilities"] = sorted(["agent.plan.extend", capability])
        for permission in skill.skill_spec["required_permissions"]:
            root_payload["permission_ceiling"][permission] = True
        initialize_task(store, root_payload)
        root = read_task_root(store.view())
        plan_id = "plan-" + root["task_id"].removeprefix("task-")
        nodes = [{"node_id": "topic", "capability_id": capability, "dependencies": [], "state": "ready",
                  "compatibility_stage_hint": None, "legacy_step_id": None}]
        store.commit(store.head(), CommitBatch(prepare_plan_updates(store, expected_head=store.head(),
            plan_id=plan_id, nodes=nodes, created_at=NOW)))
        invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id="topic", inputs={"topic_sha256": source.sha256},
            granted_permissions=skill.skill_spec["required_permissions"], created_at=NOW)
        prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=invocation)
        result = skill.execute(invocation)
        nodes[0]["state"] = "verified"
        updates = prepare_plan_updates(store, expected_head=store.head(), plan_id=plan_id, nodes=nodes, created_at=NOW)
        head = store.head()
        with pytest.raises(StateStoreError, match="lacks its new execution"):
            store.commit(head, CommitBatch(updates))
        batch = prepare_research_execution_batch(store, prepared_ref=prepared, result=result,
            updates=(*updates, *(StateUpdate("research_artifacts", sha, store.object_ref(sha))
                                 for sha in result["output_artifact_sha256"])))
        attempt_update = batch.updates[-1]
        attempt = store.read_object(attempt_update.value)
        assert attempt["result"]["outcome"] == "not_assessed"
        fabricated = {**attempt, "result": {**attempt["result"], "outcome": "positive"}}
        fabricated["attempt_id"] = "research-attempt-" + canonical_sha256(
            {key: value for key, value in fabricated.items() if key != "attempt_id"})
        altered = store.put_object("action_attempt", fabricated)
        with pytest.raises(StateStoreError, match="differs from its recorded"):
            store.commit(head, CommitBatch((*batch.updates[:-1], StateUpdate("action_attempts",
                fabricated["attempt_id"], altered)), batch.audit_refs))
        assert store.head() == head
        committed = store.commit(head, batch)
        assert store.view().get("action_attempts", attempt["attempt_id"]) == attempt
        assert store.verify()["verdict"] == "passed"
    with AgentStateStoreV2.open(tmp_path, codecs=NATIVE_CODECS, validators=NATIVE_VALIDATORS,
            writable=True, expected_head=committed) as store:
        assert store.view().get("action_attempts", attempt["attempt_id"]) == attempt
        with pytest.raises(StateStoreError, match="single atomic"):
            store.commit(store.head(), CommitBatch((attempt_update,)))
        assert store.verify()["verdict"] == "passed"


@pytest.mark.parametrize("recovery", ["normal", "provider_retry", "query_revision"])
def test_native_w11_gap_keeps_exact_prefix_and_atomic_pivot_after_reopen(tmp_path, recovery):
    import research_fixture as fixture
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel, minimum_research_evidence_nodes
    from edara.agent.research_evidence_skills import (
        LiteratureDiscoveryCapabilityPack, FullTextAtomizationCapabilityPack, EvidenceGraphCapabilityPack,
    )
    from edara.agent.plan_state import read_plan
    from edara.agent.skill import SkillRegistry
    from edara.agent.store_v2 import digest, ObjectCodec

    inject_fault = recovery != "normal"

    # Test-only receipt codec: production runs cannot accept these fake reviews.
    codecs = (*NATIVE_CODECS, ObjectCodec("research_artifact", "edara.test-model-receipt/v1",
                                        lambda value: dict(value), "artifact_json"))

    class Parser:
        def parse(self, path):
            assert path.read_bytes().startswith(b"%PDF")
            return {"document_text": "# Results\n"
                f"Iterative test-time correction reduces accumulated diffusion error under bounded perturbations in source {path.stem[:12]}.\n"
                "The correction becomes unstable when the local update is not contractive, defining a failure boundary.\n",
                "error_code": None, "page_count": 2, "parser": "fixture-parser", "parser_version": "1.0", "status": "parsed"}

    class DiscoveryProposer(fixture.FakeDiscoveryProposer):
        def plan_queries(self, **kwargs):
            queries, receipt, usage = super().plan_queries(**kwargs)
            if kwargs["revision"] > 2:
                queries[0]["text"] += " alternative source for bounded update instability"
            return queries, receipt, usage

    def execute_next(store, registry):
        kernel = ResearchEvidenceAgentKernel()
        prepared_turn = kernel.prepare_turn(plan=read_plan(store.view()))
        actions = [action for action in prepared_turn.legal_actions if action["action_type"] == "execute_skill"]
        preferred = fixture.SEARCH_CAPABILITY if search.injected and recovery == "provider_retry" else fixture.QUERY_PLAN_CAPABILITY
        selected = prepared_turn.auto_action or next((action for action in actions
            if inject_fault and action["capability_id"] == preferred), actions[0])
        skill = registry.resolve(selected["capability_id"])
        inputs = kernel.prepare_native_invocation(view=store.view(), capability_id=selected["capability_id"],
            plan_node_id=selected["plan_node_id"]).inputs
        invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
            plan_node_id=selected["plan_node_id"], inputs=inputs,
            granted_permissions=skill.skill_spec["required_permissions"], created_at=NOW)
        prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=invocation)
        result = skill.execute(invocation)
        return selected, result, prepare_research_execution_batch(store, prepared_ref=prepared, result=result)

    with AgentStateStoreV2.create(tmp_path, codecs=codecs, validators=NATIVE_VALIDATORS,
            source_manifest={"fixture": "W11 deterministic gap and native transaction, no live scientific acceptance"}) as store:
        task = payload(store, allow_models=True)
        workspace = ResearchWorkspaceV2(store, input_refs=[ObjectRef.parse(task["initial_input_capsules"][0])])
        reviewer = fixture.FakeDiscoveryReviewer()
        search = fixture.FakeProviderSearch(inject_once=inject_fault)
        packs = (
            LiteratureDiscoveryCapabilityPack(workspace, DiscoveryProposer(), search, reviewer, reviewer.identity),
            FullTextAtomizationCapabilityPack(workspace, fixture.FakeAcquisition(), fixture.FakeAtomProposer(),
                fixture.FakeAtomReviewer(), reviewer.identity, Parser()),
            EvidenceGraphCapabilityPack(workspace, fixture.FakeEvidenceProposer(), fixture.FakeEvidenceReviewer(), reviewer.identity),
        )
        skills = [skill for pack in packs for skill in pack.skills()]
        registry = SkillRegistry(skills)
        task["allowed_capabilities"] = sorted(["agent.plan.extend", *(skill.skill_spec["capability_id"] for skill in skills)])
        task["hard_budget"]["max_plan_nodes"] = 100
        for skill in skills:
            for permission in skill.skill_spec["required_permissions"]:
                task["permission_ceiling"][permission] = True
        initialize_task(store, task)
        nodes = minimum_research_evidence_nodes()
        nodes[0]["state"] = "ready"
        store.commit(store.head(), CommitBatch(prepare_plan_updates(store, expected_head=store.head(),
            plan_id="plan-" + read_task_root(store.view())["task_id"].removeprefix("task-"), nodes=nodes, created_at=NOW)))
        for _ in range(35):
            _, _, batch = execute_next(store, registry)
            source = store.head()
            pivots = [update for update in batch.updates if update.collection == "pivot_cases"]
            if pivots:
                pivot_update = pivots[0]
                pivot = store.read_object(pivot_update.value)
                assert pivot["pivot_kind"] == "evidence_gap" and pivot["status"] == "routes_available"
                with pytest.raises(StateStoreError, match="atomic plan and record"):
                    store.commit(source, CommitBatch(tuple(item for item in batch.updates if item != pivot_update), batch.audit_refs))
                changed = dict(pivot) | {"retained_nodes": []}
                changed["pivot_id"] = "pivot-" + digest({key: value for key, value in changed.items() if key != "pivot_id"})
                forged = StateUpdate("pivot_cases", changed["pivot_id"], store.put_object("pivot_case", changed))
                with pytest.raises(StateStoreError, match="preserved prefix"):
                    store.commit(source, CommitBatch(tuple(forged if item == pivot_update else item for item in batch.updates), batch.audit_refs))
                assert store.head() == source
            store.commit(source, batch)
            if pivots:
                break
        else:
            pytest.fail("Fixed W11 fixture did not reach its declared evidence gap.")
        assert pivot["retained_nodes"] and pivot["retained_attempts"]
        assert store.verify()["verdict"] == "passed"
    with AgentStateStoreV2.open(tmp_path, codecs=codecs, validators=NATIVE_VALIDATORS, writable=True) as store:
        assert store.view().get("pivot_cases", pivot["pivot_id"]) == pivot
        for reference in pivot["retained_nodes"]:
            ref = ObjectRef.parse(reference)
            node = store.read_object(ref)["node"]
            assert store.view().reference("plan_nodes", node["node_id"]) == ref and node["state"] == "verified"
        for node_id in pivot["invalidated_node_ids"]:
            assert store.view().get("plan_nodes", node_id)["node"]["state"] == "invalidated"
        with pytest.raises(StateStoreError, match="atomic triggering"):
            store.commit(store.head(), CommitBatch((pivot_update,)))
        workspace = ResearchWorkspaceV2(store, input_refs=[ObjectRef.parse(ref)
            for ref in read_task_root(store.view())["initial_input_capsules"]])
        for skill in skills:
            skill.workspace = workspace
        for _ in range(25):
            selected, result, batch = execute_next(store, registry)
            store.commit(store.head(), batch)
            if selected["capability_id"] == fixture.EVIDENCE_COVERAGE_CAPABILITY and result["outputs"]["open_gap_count"] == 0:
                break
        else:
            pytest.fail("Fixed native W11 fixture did not close its gap after reopening.")
        if inject_fault:
            faults = [store.read_object(ref) for _, ref in store.view().references("pivot_cases")
                      if store.read_object(ref)["pivot_kind"] == "provider_fault"]
            assert len(faults) == 1 and search.injected
            trigger = store.read_object(ObjectRef.parse(faults[0]["trigger_attempt"]))
            assert trigger["result"]["state"] == "failed" and trigger["result"]["failure_class"] == "resource_unavailable"
        assert store.view().get("pivot_cases", pivot["pivot_id"]) == pivot
        assert all(store.view().reference("plan_nodes", store.read_object(ObjectRef.parse(ref))["node"]["node_id"])
                   == ObjectRef.parse(ref) for ref in pivot["retained_nodes"])
        assert store.verify()["verdict"] == "passed"
