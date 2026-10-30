"""Scout projection preserves authority and traceability without changing input."""
from copy import deepcopy
import json

import pytest

from edara.framework.policy.observation_projection import (
    RESEARCH_ONLY_PROJECTION, compact_decision_observation, compact_observation,
    compact_policy_observation,
)


def query(index=1, abstract_size=50_000):
    work = {"source": "crossref", "external_id": f"10.fixture/{index}", "title": "A traceable source",
            "url": f"https://doi.org/10.fixture/{index}", "authors": "Fixture author", "year": "2026",
            "abstract": "界" * abstract_size}
    return {"job_id": f"query-{index}", "query": f"bounded question {index}", "status": "partial",
            "source": {"provider": "MultiSearchClient"}, "hit_ids": [f"hit-{index}"],
            "response_hash": "original-response-hash", "works": [work],
            "errors": [{"source": "semantic_scholar", "status_code": 403}],
            "source_results": [{"source": "crossref", "status": "done", "works": [deepcopy(work)],
                                "transport_receipts": [{"status_code": 200, "response_sha256": "abc"}]}]}


def package():
    queries = [query(1), query(2)]
    return {"status": "partial", "queries": 2, "hits": 2, "evidence": 0, "scientific_acceptance": False,
            "errors": [{"source": "semantic_scholar", "status_code": 403}],
            "query_results": queries, "literature_hits": [{**q["works"][0], "hit_id": q["hit_ids"][0],
                "query_id": f"sq-{i}", "status": "reference"} for i, q in enumerate(queries)],
            "search_history": [{"job_id": q["job_id"], "status": "partial", "result": deepcopy(q)} for q in queries]}


def size(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


def test_large_scout_duplicates_compact_without_mutating_authority_or_losing_ids():
    scout = package()
    mandatory = {"candidates": [{"version_id": "v1", "payload": {"mechanism": "Full scientific content"}}],
        "research": {"artifacts": [{"requirements": [{"text": "Preserve all substantive requirements"}]}]},
        "research_blockers": [{"code": "review_required", "version_id": "v1"}],
        "technical_pending": [{"operation_id": "op1", "status": "unknown"}],
        "evidence": [{"evidence_id": "e1", "quote": "Exact scientific source quote"}],
        "review_packet": {"scientific_body": "Full independent Review input"},
        "budget": {"held_microusd": 123}, "mandate": {"require_supplementary_search": True}}
    view = {**deepcopy(mandatory), "outcomes": [{"step_id": "step1", "result": deepcopy(scout)}],
            "families": [{"family_id": "family1", "outcomes": [{"step_id": "step1", "result": deepcopy(scout)}]}],
            "recent_steps": [{"action": "seek_evidence", "result_json": json.dumps({**scout,
                "outcome": {"step_id": "step1", "result": deepcopy(scout)}})}],
            "run_requirements": {"required": True, "search_completed": True, "completed": False,
                "blocking_reasons": ["search_disposition_required"], "searches": deepcopy(scout["query_results"])}}
    before = deepcopy(view)
    result = compact_observation(view)
    assert view == before and result is not view
    assert size(result) < size(view) / 40
    for key, expected in mandatory.items():
        assert result[key] == expected
    original = result["outcomes"][0]["result"]
    assert {ref["job_id"] for ref in original["detail_refs"]} == {"query-1", "query-2"}
    assert original["errors"] == scout["errors"] and original["queries"] == 2 and original["hits"] == 2
    for prior, reduced in zip(scout["query_results"], result["run_requirements"]["searches"]):
        for key in ("job_id", "query", "source", "response_hash", "status", "errors"):
            assert reduced[key] == prior[key]
        assert "works" not in reduced and "hit_ids" not in reduced
        assert reduced["work_count"] == reduced["hit_count"] == 1
        assert reduced["omitted"]["works"]
        assert reduced["detail_refs"][0] == {"kind": "search_query", "job_id": prior["job_id"],
                                              "action": "inspect", "target": prior["job_id"]}
    recent = json.loads(result["recent_steps"][0]["result_json"])
    assert "query_results" not in recent["outcome"]["result"]
    assert recent["outcome"]["result"]["omitted"]["query_results"]
    assert recent["outcome"]["result"]["detail_refs"][0]["target"] == "query-1"
    assert recent["query_job_ids"] == ["query-1", "query-2"]
    assert compact_observation(result) == result


def test_one_current_query_detail_window_is_full_but_historical_copies_are_compact():
    latest, earlier = query(2), query(1)
    review = {"status": "done", "review_packet": {"title": "Independent review", "text": "R" * 50_000}}
    view = {"outcomes": [{"result": {"query_result": deepcopy(latest)}}, {"result": deepcopy(review)}],
            "families": [{"outcomes": [{"result": {"query_result": deepcopy(latest)}}]}],
            "recent_steps": [{"action": "inspect", "result_json": json.dumps({"query_result": latest,
                                 "picked_source_ids": latest["hit_ids"], "outcome": {"result": {"query_result": deepcopy(latest)}}})},
                             {"action": "inspect", "result_json": json.dumps(review)},
                             {"action": "inspect", "result_json": json.dumps({"query_result": earlier})}]}
    result = compact_observation(view)
    current = json.loads(result["recent_steps"][0]["result_json"])
    assert current["query_result"] == latest and current["picked_source_ids"] == latest["hit_ids"]
    assert "works" not in current["outcome"]["result"]["query_result"]
    assert json.loads(result["recent_steps"][1]["result_json"]) == review
    assert result["outcomes"][1]["result"] == review
    assert "works" not in json.loads(result["recent_steps"][2]["result_json"])["query_result"]
    assert result["outcomes"][0]["result"]["query_result"]["detail_sha256"]
    assert result["outcomes"][0]["result"]["detail_refs"][0]["target"] == "query-2"
    assert compact_observation(result) == result


def test_projection_size_does_not_scale_with_repeated_abstract_body_length():
    def view(length):
        return {"run_requirements": {"searches": [query(1, length)]}, "outcomes": [], "recent_steps": []}
    assert compact_observation(view(1)) == compact_observation(view(1_000_000))
    malformed = {"recent_steps": [{"action": "inspect", "result_json": "invalid saved output"}],
                 "research_blockers": ["malformed historical response"], "families": []}
    assert compact_observation(malformed) == malformed


def test_runtime_terminal_receipts_keep_status_proof_without_repeating_search_bodies():
    result = {"status": "failed", "error": "context_capacity", "execution_id": "exec1", "run_id": "run1",
              "qualification": "not_assessed", "validation_complete": False,
              "run_requirements": {"required": True, "search_completed": True, "completed": False,
                  "status": "pending", "blocking_reasons": ["search_disposition_required"],
                  "searches": [query(1), query(2)], "accepted_dispositions": []}}
    execution = {"execution_id": "exec1", "result": result, "config": {"frozen": True},
                 "available_actions": [], "budget": {"settled_microusd": 123}, "control_revision": 7}
    view = {"runtime": {"executions": [execution]}, "run_requirements": deepcopy(result["run_requirements"])}
    original = deepcopy(view)
    projected = compact_observation(view)
    receipt = projected["runtime"]["executions"][0]["result"]
    assert view == original and size(receipt) < size(result) / 100
    assert receipt["status"] == "failed" and receipt["error"] == "context_capacity"
    assert receipt["qualification"] == "not_assessed" and receipt["validation_complete"] is False
    assert receipt["run_requirements"]["search_job_ids"] == ["query-1", "query-2"]
    assert receipt["run_requirements"]["blocking_reasons"] == ["search_disposition_required"]
    assert receipt["detail_refs"][0]["source_ref"] == "execution:exec1:result" and receipt["result_sha256"]
    for key in ("config", "available_actions", "budget", "control_revision"):
        assert projected["runtime"]["executions"][0][key] == execution[key]
    assert projected["run_requirements"]["searches"][0]["work_count"] == 1
    assert compact_observation(projected) == projected


@pytest.mark.parametrize("query_count", [14, 140])
def test_actual_policy_wire_fits_many_queries_without_repeated_literature_packages(query_count):
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.model import PolicyModel
    from edara.framework.policy.offers import offers_from_view
    from tests.framework.test_p1a_live_ledger import _profile
    queries = [query(index, abstract_size=64) for index in range(query_count)]
    result = {"status": "partial", "queries": query_count, "hits": query_count,
              "query_results": deepcopy(queries), "search_history": deepcopy(queries),
              "literature_hits": [dict(q["works"][0], hit_id=q["hit_ids"][0]) for q in queries]}
    current = deepcopy(queries[-1])
    body = {"mandate": {"active": True, "version_id": "mandate1", "allowed_actions": ["inspect", "request_user_input", "seek_evidence", "conclude"]},
            "research": {"topic_contract": {"version_id": "contract1", "payload": {}}, "artifacts": []},
            "budget": {"remaining_microusd": 9_000_000}, "observation_id": "obs1", "scientific_snapshot_token": "token1",
            "problems": [], "literature_hits": result["literature_hits"][:16],
            "outcomes": [{"step_id": "step1", "result": deepcopy(result)}],
            "families": [{"family_id": "family1", "outcomes": [{"step_id": "step1", "result": deepcopy(result)}]}],
            "recent_steps": [{"action": "seek_evidence", "result_json": json.dumps({**result, "outcome": {"result": deepcopy(result)}})},
                             {"action": "inspect", "result_json": json.dumps({"search_job_id": current["job_id"], "query_result": current})}],
            "run_requirements": {"required": True, "search_completed": True, "completed": False, "searches": deepcopy(queries)}}
    projected = compact_observation(body)
    assert "query_results" not in projected["outcomes"][0]["result"]
    assert "literature_hits" not in projected["outcomes"][0]["result"]
    assert len(projected["run_requirements"]["searches"]) == query_count
    assert all("works" not in q and "source_results" not in q for q in projected["run_requirements"]["searches"])
    assert json.loads(projected["recent_steps"][1]["result_json"])["query_result"] == current
    assert projected["literature_hits"] == body["literature_hits"]
    class Captured(Exception):
        pass
    class CaptureClient:
        def complete_json(self, system, user, **kwargs):
            self.system, self.user = system, user
            raise Captured()
    client = CaptureClient()
    offers = offers_from_view(projected)
    assert len([o for o in offers if o.operation == "search_results"]) == query_count
    with pytest.raises(Captured):
        PolicyModel(client).select([o.model_dump(mode="json") for o in offers], projected)
    profile = _profile().model_copy(update={"context_window": 1_000_000, "max_output_tokens": 393216,
        "capacity_policy": "max_available/v1", "capability_checked_on": "2026-10-23",
        "capability_source": "https://example.invalid/offline-capability-fixture", "reasoning_in_output": True})
    prepared = LiveModelClient(None, profile, budget_microusd=9_000_000).prepare_json(client.system, client.user,
        kind="policy_selection",
        capacity_budget={"schema_version": "edara.framework-capacity-budget/v1", "operation_id": "local-preview",
            "run_id": "run1", "task_id": "task1", "campaign_id": "topic1", "available_microusd": 9_000_000,
            "task_calls_remaining": None})
    assert prepared.input_bound < 550_000
    assert prepared.output_limit == profile.max_output_tokens
    assert prepared.input_bound + prepared.output_limit + profile.context_margin <= profile.context_window
    from edara.framework.execution.output_catalog import contract_for_call
    contract = contract_for_call("policy_selection", prepared.body["messages"][-1]["content"])
    assert contract.role == "policy_selection"
    assert "research_task" in prepared.body["messages"][0]["content"]


def test_query_inspect_search_job_id_alias_keeps_latest_and_locates_historical_detail():
    first, old = query(2), query(1)
    del first["job_id"]
    del old["job_id"]
    view = {"recent_steps": [
        {"action": "inspect", "result_json": json.dumps({"search_job_id": "query-2", "query_result": first})},
        {"action": "inspect", "result_json": json.dumps({"search_job_id": "query-1", "query_result": old})}],
        "outcomes": [{"result": {"search_job_id": "query-2", "query_result": deepcopy(first)}}]}
    projected = compact_observation(view)
    assert json.loads(projected["recent_steps"][0]["result_json"])["query_result"] == first
    assert json.loads(projected["recent_steps"][1]["result_json"])["detail_refs"][0]["target"] == "query-1"
    assert projected["outcomes"][0]["result"]["detail_refs"][0]["job_id"] == "query-2"


def test_conclusion_requirements_are_receipt_summaries_but_scientific_conclusion_is_complete():
    conclusion = {"conclusion_id": "conclusion-1", "status": "direction_abandoned",
                  "reason": "The bounded sources do not resolve the specified question.",
                  "scope": {"family_id": "family-1"}, "limitations": ["No empirical result."],
                  "run_requirements": {"required": True, "search_completed": True, "completed": True,
                      "status": "complete", "blocking_reasons": [], "searches": [query()],
                      "accepted_dispositions": [{"search_job_id": "query-1", "outcome": "no_useful_sources"}]}}
    view = {"conclusions": [conclusion], "science": {"conclusions": [deepcopy(conclusion)]}}
    before = deepcopy(view)
    projected = compact_observation(view)
    assert view == before
    for body in [projected, projected["science"]]:
        reduced = body["conclusions"][0]
        assert {key: value for key, value in reduced.items() if key != "run_requirements"} == {
            key: value for key, value in conclusion.items() if key != "run_requirements"}
        receipt = reduced["run_requirements"]
        assert receipt["completed"] and receipt["search_completed"] and receipt["status"] == "complete"
        assert "searches" not in receipt and receipt["search_job_ids"] == ["query-1"]
        assert receipt["accepted_disposition_count"] == 1 and receipt["requirement_sha256"]
        assert receipt["detail_refs"][0]["target"] == "query-1"
    assert compact_observation(projected) == projected


def policy_history():
    sources = [{"paper_id": f"paper-{i}", "title": f"Source {i}", "parsed": True, "processed": True,
                "evidence_count": 2, "section_count": 30,
                "sections": [{"section_id": f"section-{i}-{n}", "title": f"Section {n}",
                              "text_sha256": f"bound-{i}-{n}", "atomized": True} for n in range(30)],
                "processed_section_ids": [f"section-{i}-{n}" for n in range(30)], "unprocessed_section_ids": []}
               for i in range(18)]
    outcomes = [{"step_id": f"step-{i}", "admission_id": f"admission-{i}", "execution_result": "success",
                 "problem_ids": ["problem-current"], "research_progress": "none", "independently_checked": False,
                 "material_changes": {"added_evidence_ids": [f"e-{i}"], "scientific_content_changed": False},
                 "result": {"status": "done", "action": "admit_evidence", "scientific_acceptance": False,
                            "source_state": deepcopy(sources[i % len(sources)]),
                            "selected_source_metadata": {"paper_id": f"paper-{i % len(sources)}", "abstract": "Source metadata. " * 800},
                            "evidence_ids": [f"e-{i}"], "reason": "The observed result is bounded; no causal conclusion follows.",
                            "limitations": ["No external validity is established."]}}
                for i in range(60)]
    outcomes[1]["result"].update(verdict="rejected", reason="The observed contrast fails to support the hypothesis.")
    outcomes[2]["result"]["unresolved"] = ["An earlier conflicting result still requires explanation."]
    outcomes[3]["execution_result"] = "technical_pending"
    outcomes[7]["material_changes"]["version_id"] = "current-head"
    outcomes[-1]["result"]["verdict"] = "insufficient"
    config = {"mode": "live", "policy_protocol": "research/offers-v2",
              "profiles": {f"role-{i}": {"model": "fixture", "parameters": {"description": "large frozen configuration " * 300}}
                           for i in range(12)}, "prompts": {"original": "frozen task " * 2500}}
    executions = [{"execution_id": f"exec-{i}", "status": "failed" if i % 2 else "completed",
                   "config": deepcopy(config), "config_sha256": f"config-{i}",
                   "command": {"kind": "policy", "config": deepcopy(config)},
                   "control_revision": i, "desired_control": "run", "available_actions": [],
                   "budget": {"settled_cost_microusd": i + 1, "unknown_hold_microusd": 0},
                   "error": "Source was insufficient" if i % 2 else None,
                   "result": {"status": "failed" if i % 2 else "completed", "reason": "Historical outcome"}}
                  for i in range(30)]
    executions[0]["status"] = "waiting"
    executions[1]["budget"]["unknown_hold_microusd"] = 77
    executions[4]["blocking_reasons"] = [{"code": "outcome_unknown", "operation_id": "zero-cost-unknown"}]
    quote = "Latest explicit source quote; preserve this complete reading. " * 100
    return {"schema_version": "policy-research/v1", "observation_id": "obs-current", "scientific_snapshot_token": "token-current",
        "mandate": {"version_id": "mandate-current", "active": True, "allowed_actions": ["inspect", "seek_evidence", "request_user_input"]},
        "research": {"topic_contract": {"version_id": "contract-current", "payload": {}},
                     "artifacts": [{"kind": "idea", "artifact_id": "current-idea", "version_id": "current-head", "payload": {"mechanism": "The current complete scientific body"},
                                    "requirements": [{"text": "Preserve the earlier negative finding.", "source_ref": "policy-step:step-1"}]}]},
        "candidates": [{"version_id": "current-head", "eligibility": {"qualification": "ineligible", "blocking_reasons": ["direct RQ coverage missing"]}}],
        "problems": [{"problem_id": "problem-current", "status": "unresolved", "question": "Explain conflicting observations"}],
        "technical_pending": [{"operation_id": "operation-unknown", "status": "unknown"}],
        "output_pending": [{"operation_id": "operation-blocked", "status": "blocked",
                            "decision": {"action": "author_artifact", "artifact_kind": "method", "contract_version": "contract-current",
                                         "parent_versions": ["current-head"], "parameters": {}}}],
        "source_pending": [], "requests": [{"request_id": "request-current", "answered": False, "question": "A declared resource is unavailable"}],
        "evidence": [{"evidence_id": "e-current", "claim": "Negative source observation", "quote": "Exact bounded text"}],
        "source_states": sources, "literature_hits": [], "budget": {"remaining_microusd": 9_000_000, "unknown_hold_microusd": 77},
        "staged_documents": [{**deepcopy(sources[0]), "document_sha256": "processed-upload", "source": "uploads"},
                             {"document_sha256": "unread-upload", "processed": False, "source": "uploads",
                              "sections": [{"title": "Unread source", "text": "The unread upload must remain visible."}]}],
        "runtime": {"executions": executions, "budget": {"settled_cost_microusd": 12345, "unknown_hold_microusd": 77}},
        "outcomes": outcomes, "families": [{"family_id": "family-current", "active": True,
            "outcomes": deepcopy(outcomes), "progress": {"family_id": "family-current", "outcomes": deepcopy(outcomes)},
            "strategy_windows": [{"closed": True, "no_progress_streak": 5}]}],
        "recent_steps": [{"step_id": "inspect-current", "action": "inspect", "status": "done",
                          "result_json": json.dumps({"kind": "section", "item": {"section_id": "selected-section", "text": quote},
                              "outcome": {"step_id": "inspect-current", "result": {"kind": "section", "text": quote}}})},
                         {"step_id": "inspect-old", "action": "inspect", "status": "done",
                          "result_json": json.dumps({"page": {"items": sources}, "source": deepcopy(sources[0]),
                                                     "reason": "Earlier exact source reading"})}],
        "pagination": {name: {"collection": name, "cursor": "0", "limit": 12, "next_cursor": "12", "first_cursor": "0"}
                       for name in ("outcomes", "executions")}}


def test_new_policy_projection_is_bounded_without_summarizing_open_or_negative_science():
    view = policy_history()
    original = deepcopy(view)
    reduced = compact_policy_observation(view)
    assert view == original and compact_policy_observation(reduced) == reduced
    assert compact_observation(view) == compact_observation(original), "Legacy replay projection is unchanged"
    assert size(reduced) < size(view) / 25
    for field in ("research", "candidates", "problems", "technical_pending", "output_pending", "source_pending",
                  "requests", "mandate", "evidence", "source_states", "budget", "pagination"):
        assert reduced[field] == view[field]
    by_step = {item["step_id"]: item for item in reduced["outcomes"]}
    assert set(by_step) == {"step-1", "step-2", "step-3", "step-7", *(f"step-{n}" for n in range(48, 60))}
    assert by_step["step-1"]["result"]["verdict"] == "rejected"
    assert by_step["step-1"]["result"]["reason"] == view["outcomes"][1]["result"]["reason"]
    assert by_step["step-2"]["result"]["unresolved"] == view["outcomes"][2]["result"]["unresolved"]
    assert by_step["step-3"]["execution_result"] == "technical_pending"
    assert by_step["step-59"]["result"]["verdict"] == "insufficient"
    assert by_step["step-59"]["material_changes"] == view["outcomes"][-1]["material_changes"]
    assert "sections" not in by_step["step-59"]["result"]["source_state"]
    assert by_step["step-59"]["result"]["source_state"]["section_count"] == 30
    assert by_step["step-59"]["detail_refs"][0]["target"] == "step-59"
    assert "outcomes" not in reduced["families"][0] and "outcomes" not in reduced["families"][0]["progress"]
    assert reduced["families"][0]["strategy_windows"] == view["families"][0]["strategy_windows"]
    executions = {item["execution_id"]: item for item in reduced["runtime"]["executions"]}
    assert set(executions) == {"exec-0", "exec-1", "exec-4", "exec-28", "exec-29"}
    for identity, execution in executions.items():
        before = next(item for item in view["runtime"]["executions"] if item["execution_id"] == identity)
        for field in ("status", "error", "budget", "control_revision", "available_actions", "config_sha256"):
            assert execution[field] == before[field]
        assert "profiles" not in execution["config"] and "config" not in execution["command"]
        assert execution["config"]["content_sha256"] and execution["detail_refs"][0]["target"] == identity
    assert reduced["runtime"]["budget"] == view["runtime"]["budget"]
    assert "sections" not in reduced["staged_documents"][0]
    assert reduced["staged_documents"][0]["detail_refs"][0]["target"] == "paper-0"
    assert reduced["staged_documents"][0]["section_count"] == 30
    assert reduced["staged_documents"][1] == view["staged_documents"][1]
    latest = json.loads(reduced["recent_steps"][0]["result_json"])
    assert latest["item"] == json.loads(view["recent_steps"][0]["result_json"])["item"]
    assert "result" not in latest["outcome"]
    earlier = json.loads(reduced["recent_steps"][1]["result_json"])
    assert "items" not in earlier["page"] and earlier["page"]["detail_refs"][0]["target"] == "inspect-old"
    assert "sections" not in earlier["source"] and earlier["source"]["section_count"] == 30
    assert earlier["source"]["detail_refs"][0]["target"] == "inspect-old"
    assert {item["target"] for item in reduced["model_projection"]["detail_refs"]} == {"collection:outcomes", "collection:executions", "collection:policy_steps"}


def test_model_step_window_keeps_recent_negative_pinned_unfinished_and_last_exact_read():
    steps = [{"step_id": f"step-{i}", "action": "review_version", "status": "done",
              "decision_json": json.dumps({"action": "review_version", "reason": "Original delegated work " * 100}),
              "audit_json": json.dumps({"verdict": "approve", "reason": "Independent audit of that old action " * 100}),
              "result_json": json.dumps({"verdict": "misaligned", "reason": "This result does not support the proposed contrast.",
                                         "required_actions": ["Revise the prospective comparison before promotion"]})}
             for i in range(20)]
    steps[7]["status"] = "output_waiting"
    steps[9].update(action="inspect", result_json=json.dumps({"kind": "source", "source": {
        "paper_id": "read-source", "sections": [{"section_id": "read-section", "text": "Exact most recently requested source text " * 200}]},
        "outcome": {"step_id": "step-9", "result": {"duplicated": "source text " * 200}}}))
    steps[15].update(action="inspect", result_json=json.dumps({"source": {"paper_id": "older-source",
                                                                          "sections": [{"text": "Earlier read"}]}}))
    view = {"recent_steps": steps, "requirements": [{"text": "Keep this current obligation's original audit",
                                                      "source_ref": "policy-step:step-12"}],
            "problems": [{"status": "unresolved", "question": "The comparison remains unsupported"}]}
    original = deepcopy(view)
    reduced = compact_policy_observation(view)
    assert view == original and compact_policy_observation(reduced) == reduced
    assert [step["step_id"] for step in reduced["recent_steps"]] == ["step-0", "step-1", "step-2", "step-3", "step-4", "step-7", "step-9", "step-12"]
    assert reduced["requirements"] == view["requirements"] and reduced["problems"] == view["problems"]
    by_id = {step["step_id"]: step for step in reduced["recent_steps"]}
    assert json.loads(by_id["step-0"]["result_json"])["verdict"] == "misaligned"
    assert by_id["step-7"]["status"] == "output_waiting"
    assert by_id["step-12"]["audit_json"] == steps[12]["audit_json"]
    last_read = json.loads(by_id["step-9"]["result_json"])
    assert last_read["source"] == json.loads(steps[9]["result_json"])["source"]
    assert "result" not in last_read["outcome"]
    assert reduced["model_projection"]["omitted"]["historical_policy_steps"] == 12
    assert any(ref["target"] == "collection:policy_steps" for ref in reduced["detail_refs"])


def test_large_policy_history_uses_actual_live_wire_with_output_contract_and_complete_current_read():
    from edara.framework.p1a.client import LiveModelClient
    from edara.framework.policy.model import PolicyModel
    from edara.framework.policy.offers import offers_from_view
    from tests.framework.test_p1a_live_ledger import _profile
    body = policy_history()
    class Captured(Exception):
        pass
    class CaptureClient:
        def complete_json(self, system, user, **kwargs):
            self.system, self.user, self.kind = system, user, kwargs["kind"]
            raise Captured()
    captured = CaptureClient()
    with pytest.raises(Captured):
        PolicyModel(captured).select([offer.model_dump(mode="json") for offer in offers_from_view(body)], body)
    packet = json.loads(captured.user)
    from edara.framework.policy.observation_projection import compact_decision_observation
    expected = compact_decision_observation(body)
    assert packet["observation"]["research"] == expected["research"]
    assert packet["observation"]["recent_steps"] == expected["recent_steps"]
    assert packet["observation"]["latest_inspection"] == expected["latest_inspection"]
    profile = _profile().model_copy(update={"context_window": 1_000_000, "max_output_tokens": 393216,
        "capacity_policy": "max_available/v1", "capability_checked_on": "2026-10-23",
        "capability_source": "https://example.invalid/offline-capability-fixture", "reasoning_in_output": True})
    prepared = LiveModelClient(None, profile, budget_microusd=9_000_000).prepare_json(captured.system, captured.user,
        kind=captured.kind, capacity_budget={"schema_version": "edara.framework-capacity-budget/v1", "operation_id": "local-preview",
            "run_id": "run1", "task_id": "task1", "campaign_id": "topic1", "available_microusd": 9_000_000,
            "task_calls_remaining": None})
    # Section actions are paged; the exact latest reading stays available.
    # Output allowance is unaffected by removing repeated historical packages.
    assert prepared.output_limit == 393216 and prepared.input_bound < 550_000
    assert prepared.input_bound + prepared.output_limit + profile.context_margin <= profile.context_window
    from edara.framework.execution.output_catalog import contract_for_call
    contract = contract_for_call("policy_selection", prepared.body["messages"][-1]["content"])
    assert contract.role == "policy_selection"
    assert "research_task" in prepared.body["messages"][0]["content"]
    assert "research_task" in prepared.body["messages"][0]["content"]


def test_new_runtime_detail_refs_resolve_original_configuration_read_only(tmp_path):
    from edara.framework.p1a.db import Database
    from edara.framework.execution.service import RuntimeService
    from edara.framework.policy.research_observation import detail, material_page
    db = Database(tmp_path / "research.db")
    try:
        service = RuntimeService(db.conn)
        service.initialize()
        execution = service.submit({"kind": "policy", "reason": "Original command"}, idempotency_key="projection-fixture",
            source="test", actor="fixture", budget_microusd=0, config={"mode": "fake", "description": "original config " * 100})
        projected = compact_policy_observation({"runtime": {"executions": [execution], "budget": service.budget()}})
        reference = projected["runtime"]["executions"][0]["config"]["detail_refs"][0]
        changed = db.conn.total_changes
        db.conn.execute("PRAGMA query_only=ON")
        resolved = detail(db.conn, reference["target"])
        assert resolved["kind"] == "execution" and resolved["item"]["config"] == execution["config"]
        page = material_page(db.conn, "executions", cursor="0", limit=12)
        assert page["items"][0]["execution_id"] == reference["target"]
        assert db.conn.total_changes == changed
    finally:
        db.close()


def test_research_memory_omits_resolved_execution_errors():
    target = {"atom_id": "e1", "atom_sha256": "hash", "proposition": "A bounded mechanism",
              "mechanism": "m", "conditions": ["c"], "measurement": ["x"],
              "requested_need": "boundary", "search_scope": "scope", "limits": {"max_queries": 8}}
    view = {
        "schema_version": "policy-research/v1",
        "research_scope": {"protocol": "edara.research-scope/focused-v1"},
        "technical_pending": [
            {"code": "old_output_block", "error": "Traceback: raw internal failure"},
            {"status": "old", "error": "resolved provider stack"},
        ],
        "source_pending": [{"paper_id": "p1", "status": "waiting",
            "required_action": "recover_original_source_operation",
            "error_code": "received_raw", "sections": ["secret body"]}],
        "output_pending": [{"step_id": "s1", "status": "blocked",
            "required_action": "recover_original_output", "classification": "model_json_shape",
            "error_code": "model_json_shape", "raw": "malformed provider body"}],
        "runtime": {"executions": [{"execution_id": "x", "status": "paused", "error": "provider stack",
            "blocking_reasons": [{"code": "control_pause", "message": "raw reason"},
                                 {"message": "not actionable"}],
            "budget": {"remaining_microusd": 1}}]},
        "search_history": [{"job_id": "q1", "query": "scientific query", "status": "partial",
                            "work_count": 2, "error_code": "HTTP403", "errors": [{"status_code": 403}]}],
        "recent_steps": [{"step_id": "old", "status": "failed", "error": "raw failure"}],
        "atom_evidence_needs": [{
            "need_id": "n1", "target": target, "rounds": 1, "queries": 4, "reads": 1,
            "scientific_sufficiency": "not_determined",
            "history": [{"job_id": "j1", "ordinal": 1, "status": "done", "result": {
                "new_fact_count": 1, "search_outcome": "results_returned",
                "search_failures": [{"error": "semantic scholar failed"}],
                "acquisition_failures": [{"error": "download failed"}],
                "search": {"query_results": [{"job_id": "q1", "errors": [{"status_code": 403}]}]},
                "reads": [{"paper_id": "p1", "status": "admitted", "error": "old"}],
                "cards": [{"evidence_id": "x1", "actual_relation": "bounds",
                           "reason": "Only the measured condition", "limitations": ["single source"],
                           "review_verdict": "accepted_with_limits", "error": "ignored"}]}}],
        }],
        "topic_core": {"members": [{"atom_id": "e1", "assessment": {
            "verdict": "needs_more",
            "relation_coverage": [{"relation": "boundary", "status": "found",
                                   "evidence_refs": ["fact1"], "reason": "Measured boundary"}]}}]},
    }
    before = deepcopy(view)
    projected = compact_decision_observation(view)
    wire = json.dumps(projected, ensure_ascii=False)
    assert view == before
    assert projected["model_projection"]["version"] == RESEARCH_ONLY_PROJECTION
    assert "Traceback" not in wire and "provider stack" not in wire
    assert "malformed provider body" not in wire
    assert projected["technical_pending"] == [{"code": "old_output_block"}]
    assert projected["search_history"] == [{"job_id": "q1", "query": "scientific query",
                                             "status": "partial", "work_count": 2}]
    assert projected["recent_steps"] == []
    need = projected["atom_evidence_needs"][0]
    assert need["projection"] == "atom-research-memory/v1"
    assert need["history"][0]["cards"][0]["actual_relation"] == "bounds"
    assert "search_failures" not in need["history"][0]
    assert "errors" not in need["history"][0]["reads"][0]
    assert need["relation_coverage"][0]["status"] == "found"
