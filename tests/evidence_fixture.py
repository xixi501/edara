"""Synthetic research Skills with a durable, offline Reviewer response."""
import base64
import json
from edara.agent.call_journal import ModelCallJournal
from edara.agent.contracts import canonical_json_bytes
from edara.agent.evidence_state import EVIDENCE_CODEC, validate_evidence_transition
from edara.agent.execution_state import prepare_skill
from edara.agent.model_transport import NativeResearchJSONModel, DELIVERY_SCHEMA
from edara.agent.plan_state import read_plan, prepare_plan_updates
from edara.agent.research_kernel import ResearchEvidenceAgentKernel, minimum_research_evidence_nodes
from edara.agent.research_evidence_skills import (
    LiteratureDiscoveryCapabilityPack, FullTextAtomizationCapabilityPack, EvidenceGraphCapabilityPack,
    EVIDENCE_STATEMENT_CAPABILITY, EVIDENCE_RELATION_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY,
    ZERO_SHA256,
)
from edara.agent.research_execution_state import RESEARCH_EXECUTION_CODECS, validate_research_execution_transition, prepare_research_execution_batch
from edara.agent.research_workspace_v2 import ResearchWorkspaceV2
from edara.agent.skill import SkillRegistry
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, ObjectRef
from edara.agent.task_state import initialize_task, read_task_root, CAPSULE_SCHEMA
from test_agent_task_state import CODECS as BASE_CODECS, VALIDATORS as BASE_VALIDATORS, payload, NOW
from test_agent_native_policy import context_factory
import research_fixture as f

CODECS = (*BASE_CODECS, *RESEARCH_EXECUTION_CODECS, EVIDENCE_CODEC,
          ObjectCodec("research_artifact", "edara.test-model-receipt/v1", lambda value: dict(value), "artifact_json"))
VALIDATORS = BASE_VALIDATORS | {"research_execution": validate_research_execution_transition, "evidence": validate_evidence_transition}
IDENTITY = f.FakeDiscoveryReviewer.identity


class OfflineTransport:
    def __init__(self, store):
        self.journal = ModelCallJournal(store)
        self.identity, self.ledger = IDENTITY, None
        self.sends = 0
        self.interrupt = False

    def obtain(self, call_id):
        record = self.journal.record(call_id)
        if record["phase"] not in {"received", "committed"}:
            request = self.journal.dispatch(call_id)
            from edara.agent.research_memory import context_query
            content = context_query(request)
            raw = json.dumps({"model": IDENTITY["model_id"], "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}).encode()
            self.journal.save_response(call_id, json.dumps({"schema_version": DELIVERY_SCHEMA,
                "provider_response_base64": base64.b64encode(raw).decode(), "budget_attempt": None},
                sort_keys=True, separators=(",", ":")).encode(),
                usage={"input_tokens": 5, "output_tokens": 2, "total_tokens": 7})
            self.sends += 1
            if self.interrupt:
                raise InterruptedError("offline interruption after durable Reviewer response")
        from edara.agent.model_transport import read_provider_delivery, provider_response_content
        saved, usage = self.journal.saved_response(call_id)
        response, _ = read_provider_delivery(saved, model_id=IDENTITY["model_id"], usage=usage)
        return provider_response_content(response), usage


class Reviewer:
    def __init__(self, model):
        self.model = model
        self.mutate = None
        self.insufficient = False
        self.include_bounds = False

    def review_relations(self, *, evidence_plan, atom_set, statements):
        from edara.agent.research_model_ports import GLMEvidenceReviewer
        pairs, _ = GLMEvidenceReviewer.relation_messages(
            evidence_plan=evidence_plan, atom_set=atom_set, statements=statements)
        # Keep the original synthetic scientific scenario: only the first
        # statement from another source is trusted for each atom. Other legal
        # candidates still receive an explicit insufficient assessment.
        trusted = {atom["atom_id"]: next((row["artifact_sha256"] for row in statements
            if row["candidate_id"] != atom["candidate_id"]), None) for atom in atom_set["atoms"]}
        accepted_needs = {"direct_validation", "conflict_failure"}
        if self.include_bounds:
            accepted_needs.add("boundary_condition")
        relations = []
        for pair in pairs:
            accepted = (pair["requested_need"] in accepted_needs
                and pair["statement"]["statement_sha256"] == trusted[pair["target_atom"]["atom_id"]])
            relation = pair["expected_relation"] if accepted else "insufficient"
            relations.append(dict(target_atom_id=pair["target_atom"]["atom_id"],
                statement_sha256=pair["statement"]["statement_sha256"], requested_need=pair["requested_need"],
                relation=relation, status="accepted" if accepted else "insufficient",
                quote_location_accurate=True, proposition_supported=accepted,
                condition_mechanism_sufficient=accepted, cross_sentence_complete=True,
                reason_code="synthetic_review_" + relation))
        if self.insufficient:
            for relation in relations:
                relation.update(relation="insufficient", status="insufficient", quote_location_accurate=False,
                                reason_code="synthetic_insufficient_source")
            relations = list({json.dumps(r, sort_keys=True): r for r in relations}.values())
        content, receipt, usage = self.model.call(system="Offline fixture: record synthetic assessments, no scientific acceptance.",
                                               prompt=json.dumps({"relations": relations}, sort_keys=True))
        if self.mutate:
            self.mutate(content["relations"], receipt)
        from edara.agent.research_list import single_batch
        return single_batch(content["relations"], receipt, usage)


class Parser:
    def parse(self, path):
        return {"document_text": "# Results\n"
            f"Iterative test-time correction reduces accumulated diffusion error under bounded perturbations in source {path.stem[:12]}.\n"
            "The correction becomes unstable when the local update is not contractive, defining a failure boundary.\n",
            "error_code": None, "page_count": 2, "parser": "fixture-parser", "parser_version": "1.0", "status": "parsed"}


def open_store(path, *, create=False):
    if create:
        return AgentStateStoreV2.create(path, codecs=CODECS, validators=VALIDATORS,
            source_manifest={"fixture": "T3 synthetic sources and journaled Reviewer; not a real research run"})
    return AgentStateStoreV2.open(path, codecs=CODECS, validators=VALIDATORS, writable=True)


def setup(store, *, initialize=False):
    task = payload(store, allow_models=True) if initialize else read_task_root(store.view())
    workspace = ResearchWorkspaceV2(store, input_refs=[ObjectRef.parse(ref) for ref in task["initial_input_capsules"]])
    transport = OfflineTransport(store)
    model = NativeResearchJSONModel(transport, role="scientific_reviewer", context_factory=context_factory,
        parameters={"max_tokens": 20, "temperature": 0, "json_mode": True, "request_options": {}, "response_format_json": True})
    reviewer = Reviewer(model)
    packs = (LiteratureDiscoveryCapabilityPack(workspace, f.FakeDiscoveryProposer(), f.FakeProviderSearch(), f.FakeDiscoveryReviewer(), IDENTITY),
             FullTextAtomizationCapabilityPack(workspace, f.FakeAcquisition(), f.FakeAtomProposer(), f.FakeAtomReviewer(), IDENTITY, Parser()),
             EvidenceGraphCapabilityPack(workspace, f.FakeEvidenceProposer(), reviewer, IDENTITY, native_gaps=True))
    skills = [skill for pack in packs for skill in pack.skills()]
    if initialize:
        auth = json.loads(store.read_blob(ObjectRef.parse(task["budget_capsule"])))
        auth["roles"]["proposer"].update(
            max_input_tokens=200000, request_input_token_bound=40000)
        limits = auth["roles"]["proposer"].copy()
        limits.update(identity=IDENTITY, max_calls=20, max_input_tokens=200000, request_input_token_bound=40000, max_output_tokens=1000)
        auth["roles"]["scientific_reviewer"] = limits
        task["budget_capsule"] = store.put_blob("run_capsule", CAPSULE_SCHEMA, canonical_json_bytes(auth)).as_dict()
        task["allowed_capabilities"] = sorted(["agent.plan.extend", *(s.skill_spec["capability_id"] for s in skills)])
        task["hard_budget"].update(max_model_calls=20, max_plan_nodes=150, max_input_tokens=201000, max_output_tokens=1100)
        for skill in skills:
            for permission in skill.skill_spec["required_permissions"]:
                task["permission_ceiling"][permission] = True
        initialize_task(store, task)
        nodes = minimum_research_evidence_nodes()
        if store.view().get("run_control", "current") is not None:
            nodes = nodes[:1]
        nodes[0]["state"] = "ready"
        store.commit(store.head(), CommitBatch(prepare_plan_updates(store, expected_head=store.head(),
            plan_id="plan-" + read_task_root(store.view())["task_id"].removeprefix("task-"), nodes=nodes, created_at=NOW)))
    return SkillRegistry(skills), reviewer, transport


def complete_native_inputs(skill, inputs):
    inputs = dict(inputs)
    if skill.skill_spec["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY and "evidence_gap_sha256" in skill.skill_spec["input_schema"]:
        inputs.setdefault("evidence_gap_sha256", ZERO_SHA256)
        inputs.setdefault("parsed_index_sha256s", [inputs["parsed_index_sha256"]])
    if skill.skill_spec["capability_id"] == EVIDENCE_RELATION_CAPABILITY and "evidence_gap_sha256" in skill.skill_spec["input_schema"]:
        inputs.setdefault("evidence_gap_sha256", ZERO_SHA256)
    return inputs


def next_invocation(store, registry):
    kernel = ResearchEvidenceAgentKernel()
    pending = {key: ref for key, ref in store.view().references("skill_invocations") if store.view().reference("executions", key) is None}
    if pending:
        prepared = next(iter(pending.values()))
        call = store.read_object(prepared)["invocation"]
        return registry.resolve(call["capability_id"]), call, prepared
    turn = kernel.prepare_turn(plan=read_plan(store.view()))
    selected = turn.auto_action or next(action for action in turn.legal_actions if action["action_type"] == "execute_skill")
    skill = registry.resolve(selected["capability_id"])
    inputs = complete_native_inputs(skill, kernel.prepare_native_invocation(
        view=store.view(), capability_id=selected["capability_id"],
        plan_node_id=selected["plan_node_id"]).inputs)
    call = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
        plan_node_id=selected["plan_node_id"], inputs=inputs, granted_permissions=skill.skill_spec["required_permissions"], created_at=NOW)
    return skill, call, prepare_skill(store, skill_spec=skill.skill_spec, invocation=call)


def execute(store, skill, call, prepared, reviewer, *, commit=True):
    reviewer.model.bind_execution(call["invocation_id"])
    result = skill.execute(call)
    batch = prepare_research_execution_batch(store, prepared_ref=prepared, result=result)
    if commit:
        commit_batch(store, batch, reviewer.model.call_ids)
    return result, batch


def commit_batch(store, batch, calls):
    if calls:
        return ModelCallJournal(store).commit_science(calls, batch.updates, audit_refs=batch.audit_refs, expected_head=store.head())
    return store.commit(store.head(), batch)


def until_review(store, registry, reviewer):
    for _ in range(40):
        skill, call, prepared = next_invocation(store, registry)
        if call["capability_id"] == EVIDENCE_RELATION_CAPABILITY:
            return skill, call, prepared
        execute(store, skill, call, prepared, reviewer)
    raise AssertionError("Synthetic prefix did not reach relation review")


def add_nodes(store, extra):
    plan = read_plan(store.view())
    store.commit(store.head(), CommitBatch(prepare_plan_updates(store, expected_head=store.head(),
        plan_id=plan["plan_id"], nodes=[*plan["nodes"], *extra], created_at=NOW)))


def fixed_node(node_id, capability, dependencies=()):
    return dict(node_id=node_id, capability_id=capability, dependencies=list(dependencies),
                state="ready" if not dependencies else "pending", compatibility_stage_hint=None, legacy_step_id=None)


def execute_node(store, registry, reviewer, node_id, *, inputs=None):
    node = next(n for n in read_plan(store.view())["nodes"] if n["node_id"] == node_id)
    skill = registry.resolve(node["capability_id"])
    if inputs is None:
        inputs = ResearchEvidenceAgentKernel().prepare_native_invocation(view=store.view(),
            capability_id=node["capability_id"], plan_node_id=node_id).inputs
    inputs = complete_native_inputs(skill, inputs)
    call = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=store.head().as_dict(),
        plan_node_id=node_id, inputs=inputs, granted_permissions=skill.skill_spec["required_permissions"], created_at=NOW)
    prepared = prepare_skill(store, skill_spec=skill.skill_spec, invocation=call)
    return execute(store, skill, call, prepared, reviewer)


def second_branch(store, registry, reviewer):
    """Explicit fixed-plan branch; no claim of autonomous branch selection."""
    from edara.agent.research_evidence_skills import TOPIC_FRAME_CAPABILITY, QUERY_PLAN_CAPABILITY, SEARCH_CAPABILITY, IDENTITY_MERGE_CAPABILITY, PDF_PARSE_CAPABILITY, PASSAGE_RANK_CAPABILITY, EVIDENCE_STATEMENT_CAPABILITY

    class BranchProposer(f.FakeDiscoveryProposer):
        def plan_queries(self, **kwargs):
            queries, receipt, usage = super().plan_queries(**kwargs)
            for query in queries:
                query["text"] += " independent branch b"
            return queries, receipt, usage

    registry.resolve(QUERY_PLAN_CAPABILITY).proposer = BranchProposer()
    root = "fixture-independent-topic"
    add_nodes(store, [fixed_node(root, TOPIC_FRAME_CAPABILITY), fixed_node("fixture-independent-query", QUERY_PLAN_CAPABILITY, [root])])
    first_query_inputs = next(store.read_object(ref)["invocation"]["inputs"] for _, ref in store.view().references("skill_invocations")
        if store.read_object(ref)["invocation"]["capability_id"] == QUERY_PLAN_CAPABILITY)
    merged = False
    for _ in range(35):
        nodes = {n["node_id"]: n for n in read_plan(store.view())["nodes"]}
        branch = {root}
        while True:
            expanded = branch | {key for key, n in nodes.items() if n["dependencies"] and set(n["dependencies"]) <= branch}
            if expanded == branch:
                break
            branch = expanded
        ready = [n for key, n in nodes.items() if key in branch and n["state"] == "ready"
                 and not (n["capability_id"] == EVIDENCE_STATEMENT_CAPABILITY
                          and all(nodes[d]["capability_id"] == PDF_PARSE_CAPABILITY for d in n["dependencies"]))]
        if not ready:
            raise AssertionError("Fixed independent branch lacks ready work")
        node = sorted(ready, key=lambda n: n["node_id"])[0]
        inputs = first_query_inputs if node["capability_id"] == QUERY_PLAN_CAPABILITY else None
        if node["capability_id"] in {"literature.fulltext.acquire", "literature.pdf.parse"}:
            inputs = dict(ResearchEvidenceAgentKernel().prepare_native_invocation(view=store.view(),
                capability_id=node["capability_id"], plan_node_id=node["node_id"]).inputs)
            for key in inputs:
                if key.startswith("prior_"):
                    inputs[key] = "0" * 64
        execute_node(store, registry, reviewer, node["node_id"], inputs=inputs)
        if node["capability_id"] == QUERY_PLAN_CAPABILITY and not merged:
            after = read_plan(store.view())["nodes"]
            searches = [n["node_id"] for n in after if n["capability_id"] == SEARCH_CAPABILITY and n["dependencies"] == [node["node_id"]]]
            add_nodes(store, [fixed_node("fixture-independent-merge", IDENTITY_MERGE_CAPABILITY, searches)])
            merged = True
        if node["capability_id"] == PDF_PARSE_CAPABILITY:
            rank = fixed_node("fixture-independent-passage", PASSAGE_RANK_CAPABILITY, [node["node_id"]])
            rank["state"] = "ready"
            add_nodes(store, [rank])
        if node["capability_id"] == EVIDENCE_RELATION_CAPABILITY:
            return root
    raise AssertionError("Second branch did not produce Evidence")


def retire_first_branch(store, registry, reviewer):
    from edara.agent.research_evidence_skills import SCREEN_CAPABILITY, SEARCH_CAPABILITY
    from edara.agent.research_evidence_contracts import build_candidate_review_v2
    plan = read_plan(store.view())
    from edara.agent.evidence_state import read_evidence
    first = min(read_evidence(store.view()), key=lambda e: e["source_state_ref"]["sequence"])
    first_screen = next(n for n in plan["nodes"] if n["capability_id"] == SCREEN_CAPABILITY and n["node_id"] in first["dependency_node_ids"])
    first_search = next(n for n in plan["nodes"] if n["capability_id"] == SEARCH_CAPABILITY and n["node_id"] in first["dependency_node_ids"])
    attempt = next(store.read_object(ref) for _, ref in store.view().references("action_attempts")
                   if store.read_object(ref)["plan_node_id"] == first_search["node_id"])
    search_receipt = store.read_object(ObjectRef.parse(attempt["output_artifacts"][0]))
    class RevisionReviewer(f.FakeDiscoveryReviewer):
        def review(self, **kwargs):
            review, receipt, usage = super().review(**kwargs)
            fields = {k: v for k, v in review.items() if k not in {"schema_version", "review_id"}}
            fields.update(status="revision_required", reason_code="synthetic_source_branch_revision", revision_requests=[{
                "query_id": search_receipt["query_id"], "reason_code": "source_scope_incomplete",
                "coverage_target": "independent boundary evidence"}])
            return build_candidate_review_v2(**fields), receipt, usage
    registry.resolve(SCREEN_CAPABILITY).reviewer = RevisionReviewer()
    node = fixed_node("fixture-source-recheck", SCREEN_CAPABILITY, first_screen["dependencies"])
    node["state"] = "ready"
    add_nodes(store, [node])
    return execute_node(store, registry, reviewer, node["node_id"])


def resume_in_new_process(path):
    import subprocess
    import sys
    from pathlib import Path
    code = '''import json, sys
from evidence_fixture import open_store, setup, next_invocation, execute
from edara.agent.evidence_state import read_evidence
from edara.agent.model_budget_state import model_budget_usage
with open_store(sys.argv[1]) as store:
    before = model_budget_usage(store.view())
    registry, reviewer, transport = setup(store)
    execute(store, *next_invocation(store, registry), reviewer)
    print(json.dumps(dict(sends=transport.sends, budget_before=before, budget_after=model_budget_usage(store.view()),
                         evidence=read_evidence(store.view()), head=store.head().as_dict(), audit=store.verify())))
'''
    completed = subprocess.run([sys.executable, "-B", "-c", code, str(path)], cwd=Path(__file__).parent,
                               capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(completed.stdout)
