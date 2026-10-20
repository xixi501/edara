"""Fake scientific behavior follows delivered content and authorization."""
from __future__ import annotations

from copy import deepcopy
import asyncio
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.proposal import ProposalDraft
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.profiles.proposal import profile
from edara.framework.runtime.proposal import validate_batch


def atom(identity="atom-m", independent=False):
    return {"artifact_id": identity, "kind": "atom", "review_status": "accepted", "data": {
        "mechanism": "Method N uses independent-sample analysis." if independent else "Method M uses adaptive selection.",
        "conditions": ["Analysis requires independent samples." if independent else "Applicability requires condition C."],
        "limitations": ["Only the reported setting was measured."]}}


def evidence():
    return {"artifact_id": "evidence", "kind": "statement", "review_status": "accepted",
            "data": {"statement": "The experiment satisfies condition C; method M improves the score."}}


def messages(kind, package, records, *, tools=True):
    context = {"kind": "task_package", "package": package, "artifacts": records,
               "mandatory_spans": [{"ref": {"span_id": "source"}, "text": "Original source conditions."}]}
    result = [SystemMessage(content=json.dumps({"kind": "science_worker", "work_kind": kind})),
              HumanMessage(content=json.dumps(context))]
    if tools:
        result += [ToolMessage(content=json.dumps(records[0]), name="read_artifact", tool_call_id="artifact-read"),
                   ToolMessage(content=json.dumps(context["mandatory_spans"][0]), name="read_span", tool_call_id="source-read")]
    return result


def package(name="proposal_supported", brief=0):
    value = profile(name)
    return {"problem": value["problem"], "design_brief": value["design_briefs"][brief]}


def generate(kind, package, records):
    name, draft = ProposalFakeModel._science_worker(messages(kind, package, records))
    assert name == "ProposalDraft"
    return ProposalDraft.model_validate(draft).model_dump(mode="json")


def candidate(identity, settings, records):
    data = generate("candidate", settings, records)["candidate"]
    atoms = {r["artifact_id"]: r for r in records if r["kind"] == "atom"}
    return {"artifact_id": identity, "kind": "candidate", "current": True, "data": data,
            "bound_materials": [{**use, "original_conditions": atoms[use["atom_id"]]["data"]["conditions"],
                                 "original_limitations": atoms[use["atom_id"]]["data"]["limitations"]}
                                for use in data["material_uses"]]}


def assessment(record, settings):
    data = generate("check_candidate", settings, [record])["assessment"]
    return {"artifact_id": "check-" + record["artifact_id"], "kind": "assessment", "current": True, "data": data}


def test_tool_loop_uses_returned_artifact_body_not_call_count():
    settings = package()
    record = candidate("candidate", package("proposal_second_candidate"), [atom(), evidence()])
    initial = messages("check_candidate", settings, [record], tools=False)
    assert ProposalFakeModel._science_worker(initial) == ("read_artifact", {"artifact_id": "candidate"})
    initial.append(ToolMessage(content=json.dumps(record), name="read_artifact", tool_call_id="read"))
    assert ProposalFakeModel._science_worker(initial) == ("read_span", {"span_id": "source"})
    initial.append(ToolMessage(content=json.dumps({"ref": {"span_id": "source"}, "text": "Original source conditions."}),
                               name="read_span", tool_call_id="span"))
    assert ProposalFakeModel._science_worker(initial)[1]["assessment"]["conditions"][0]["judgment"] == "contradicted"
    changed = deepcopy(record)
    changed["data"]["scope"] = ["Condition C is unknown in the target population."]
    changed["data"]["material_uses"][0]["target_context"] = changed["data"]["scope"]
    initial[-2].content = json.dumps(changed)
    assert ProposalFakeModel._science_worker(initial)[1]["assessment"]["conditions"][0]["judgment"] == "unknown"


def test_joint_comparison_selects_second_from_conditions_not_identity_or_order():
    records = [atom(), evidence()]
    settings = package("proposal_second_candidate")
    first = candidate("z-arbitrary", settings, records)
    second = candidate("a-arbitrary", package("proposal_second_candidate", 1), records)
    a, b = assessment(first, settings), assessment(second, settings)
    for order in ([first, second, a, b], [second, first, b, a]):
        compared = generate("compare_candidates", settings, order)["comparison"]
        assert compared["preferred_candidate_id"] == second["artifact_id"]
        assert compared["recommendation"] == "select"


def test_unknown_remains_unknown_and_has_complete_validation_obligation():
    settings = package("proposal_unknown")
    record = candidate("candidate", settings, [atom(), evidence()])
    check = assessment(record, settings)
    assert check["data"]["conditions"][0]["judgment"] == "unknown"
    method = generate("method", settings, [record])["method"]
    method_record = {"artifact_id": "method", "kind": "method", "data": method}
    plan = generate("plan", settings, [record, check, method_record])["plan"]
    assert plan["experiment_status"] == "not_run"
    assert plan["obligations"] == check["data"]["obligations"]
    assert all(plan["obligations"][0].values())
    assert check["data"]["conditions"][0]["judgment"] == "unknown"


def test_composition_uses_source_bound_independence_and_checks_both_directions():
    settings = package("proposal_composition_conflict")
    record = candidate("composed", settings, [atom(), atom("atom-n", True), evidence()])
    check = assessment(record, settings)["data"]
    assert all(item["judgment"] == "supported" for item in check["conditions"])
    interactions = {(item["from_key"], item["to_key"]): item for item in check["interactions"]}
    assert interactions[("shared_information", "independent_analysis")]["judgment"] == "contradicted"
    assert interactions[("independent_analysis", "shared_information")]["judgment"] == "no_interaction"
    assert len(interactions) == 2
    with pytest.raises(FrameworkError, match="source-bound"):
        candidate("missing", settings, [atom(), evidence()])


def test_linked_repair_changes_information_boundary_and_propagates_plan():
    from edara.framework.design.rules import validate_review
    settings = package("proposal_linked_repair")
    record = candidate("candidate", settings, [atom(), evidence()])
    check = assessment(record, settings)
    method = {"artifact_id": "method", "kind": "method", "data": generate("method", settings, [record])["method"]}
    plan = {"artifact_id": "plan", "kind": "plan", "data": generate("plan", settings, [record, check, method])["plan"]}
    review = {"artifact_id": "review", "kind": "proposal_review", "data": generate("review_proposal", settings, [record, method, plan])["review"]}
    validate_review(review["data"], {"candidate", "method", "plan"})
    assert review["data"]["findings"][0]["key"] == "test_information_leak"
    assert {f["criterion_id"] for f in review["data"]["findings"]} == {"bas-02", "dat-02", "val-01"}
    revised = generate("revise_proposal", settings, [record, check, method, plan, review])
    assert "training observations only" in revised["method"]["information_boundary"]
    assert revised["method"]["information_boundary"] in revised["plan"]["data_uses"]
    assert revised["plan"]["method_id"] == "method"  # Program binds the newly stored version.
    assert revised["revision"]["original_ids"] == ["method", "plan"]
    assert revised["candidate"] is None
    assert len(review["data"]["rubrics"]) == 14


def test_linked_profile_repairs_every_negative_rubric_finding_once(tmp_path):
    from edara.framework.domain.workspace import AccountLimits
    from edara.framework.runtime.host import run
    from edara.framework.storage.async_calls import AsyncCalls
    from edara.framework.storage.workspace import Workspace
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("linked", 100000)
    workspace.configure_account("fake", AccountLimits())
    repo = workspace.create_run("proposal_linked_repair", "linked")
    calls = AsyncCalls(repo)
    result = asyncio.run(run(repo, calls))
    assert not repo.observe().blocked_task_ids, result.get("failures")
    proposal = repo.observe().research[0]["proposal"]
    assert proposal["manifest"]["status"] == "accepted"
    assert proposal["manifest"]["experiment_status"] == "not_run"
    assert proposal["proposal_revision_used"]
    assert not proposal["candidate_revision_used"]
    assert len([task for task in repo.tasks() if task.work_kind == "revise_proposal"]) == 1
    reviews = [record for record in repo.inspect("proposal") if record["kind"] == "proposal_review"]
    assert len(reviews) == 2
    initial_keys = {finding["key"] for finding in reviews[0]["data"]["findings"]}
    assert initial_keys == {"test_information_leak", "comparison_information_leak", "verification_information_leak"}
    assert set(reviews[1]["data"]["resolved_finding_keys"]) == initial_keys
    assert reviews[1]["data"]["findings"] == []
    before = calls.rows()
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before


def test_independent_reassessment_keeps_original_finding_until_scope_really_changes():
    settings = package("proposal_candidate_revision")
    old = candidate("old", settings, [atom(), evidence()])
    original_check = assessment(old, settings)
    revised = generate("revise_candidate", settings, [old, original_check])
    new = {**deepcopy(old), "artifact_id": "new", "data": revised["candidate"]}
    old["current"] = False
    original_check["current"] = False
    result = generate("check_candidate", settings, [old, original_check, new])["assessment"]
    assert result["resolved_finding_keys"] == ["condition_selection"]
    assert set(result["resolution_evidence"]) == {"old", "new"}
    renamed = {**deepcopy(old), "artifact_id": "renamed", "current": True}
    renamed["data"]["title"] = "Condition is now supported"
    rejected = generate("check_candidate", settings, [old, original_check, renamed])["assessment"]
    assert rejected["conditions"][0]["judgment"] == "contradicted"
    assert rejected["resolved_finding_keys"] == []


def test_new_reviewed_counterevidence_changes_the_assessment():
    settings = package()
    record = candidate("candidate", settings, [atom(), evidence()])
    assert assessment(record, settings)["data"]["conditions"][0]["judgment"] == "supported"
    counter = {"artifact_id": "counter", "kind": "relation", "review_status": "accepted",
               "data": {"atom_id": "atom-m", "relation": "contradicts", "reason": "New controlled result contradicts applicability."}}
    changed = generate("check_candidate", settings, [record, counter])["assessment"]
    assert changed["conditions"][0]["judgment"] == "contradicted"
    assert "counter" in changed["conditions"][0]["evidence_ids"]
    counter["review_status"] = "not_reviewed"
    pending = generate("check_candidate", settings, [record, counter])["assessment"]
    assert pending["conditions"][0]["judgment"] == "supported"


def test_final_reviewer_detects_definition_drift_and_missing_validation():
    settings = package("proposal_unknown")
    record = candidate("candidate", settings, [atom(), evidence()])
    check = assessment(record, settings)
    method = {"artifact_id": "method", "kind": "method", "data": generate("method", settings, [record])["method"]}
    plan = {"artifact_id": "plan", "kind": "plan", "data": generate("plan", settings, [record, check, method])["plan"]}
    method["data"]["definition"] = "Replace selection with an unrelated untested mechanism."
    plan["data"]["obligations"] = []
    review = generate("review_proposal", settings, [record, check, method, plan])["review"]
    assert {f["key"] for f in review["findings"]} == {"candidate_mechanism_changed", "missing_unknown_validation"}
    change = next(f for f in review["findings"] if f["key"] == "candidate_mechanism_changed")
    assert change["artifact_id"] == "candidate"
    assert "mechanism" in change["locations"]
    assert len({r["criterion_id"] for r in review["rubrics"]}) == 14
    assert len({r["reason"] for r in review["rubrics"]}) == 14


def test_policy_checks_finished_candidate_while_other_candidate_is_pending():
    action = {"action": "dispatch", "assignments": [{"target_id": "q", "subject_id": "a", "role": "reviewer",
               "work_kind": "check_candidate", "input_ids": ["candidate-a"]}]}
    value = ProposalFakeModel._decision({"observation": {"pending_task_ids": ["worker-b"],
        "research": [{"target_id": "q", "proposal": {"artifacts": []}}]}, "legal_actions": [action, {"action": "wait"}]})
    assert value["assignments"][0]["work_kind"] == "check_candidate"


def test_batch_and_role_fail_before_any_repository_or_tool_effect():
    response = AIMessage(content="", tool_calls=[
        {"id": "one", "name": "read_artifact", "args": {"artifact_id": "allowed"}},
        {"id": "two", "name": "read_artifact", "args": {"artifact_id": "other-run"}}])
    with pytest.raises(FrameworkError, match="saved repository authorization"):
        validate_batch(response, SimpleNamespace(work_kind="candidate", role="design"), None)
    record = candidate("candidate", package(), [atom(), evidence()])
    draft = generate("check_candidate", package(), [record])
    response = AIMessage(content="", tool_calls=[{"id": "one", "name": "ProposalDraft", "args": draft}])
    with pytest.raises(FrameworkError, match="authorized role"):
        validate_batch(response, SimpleNamespace(work_kind="candidate", role="design"), None)


@pytest.mark.parametrize("scope,expected,blocking", [
    ("The target population violates condition C.", "contradicted", True),
    ("Condition C is unknown in the target population and observable before intervention.", "unknown", False),
    ("Condition C is unknown and cannot be observed in the target population.", "unknown", True),
])
def test_reviewer_uses_actual_problem_instead_of_author_relabeling(scope, expected, blocking):
    settings = package()
    record = candidate("candidate", settings, [atom(), evidence()])
    settings["problem"]["scope"] = [scope]
    # The unchanged author assertion still says C is established.
    result = assessment(record, settings)["data"]
    assert result["conditions"][0]["judgment"] == expected
    assert any(f["blocking"] for f in result["findings"]) == blocking
    if "cannot be observed" in scope:
        assert result["findings"][0]["key"] == "unobservable_selection"


def test_stale_candidate_revision_rebinds_current_evidence_and_reviewer_covers_kernel_finding():
    from edara.framework.design.rules import validate_revision
    settings = package()
    old_atom, old_evidence = atom(), evidence()
    old = candidate("old", settings, [old_atom, old_evidence])
    old.update(subject_id="subject-a", current=False)
    other = {**deepcopy(old), "artifact_id": "unrelated-current", "subject_id": "subject-b", "current": True}
    old_atom["current"] = old_evidence["current"] = False
    current_atom = {**deepcopy(old_atom), "artifact_id": "current-atom", "current": True}
    current_statement = {**deepcopy(old_evidence), "artifact_id": "current-statement", "current": True}
    current_relation = {"artifact_id": "current-relation", "kind": "relation", "current": True, "review_status": "accepted",
                        "data": {"atom_id": "current-atom", "statement_id": "current-statement", "relation": "supports"}}
    finding = {"key": "dependency-old-source", "artifact_id": "old", "locations": ["material_uses", "scope"],
               "reason": "Kernel dependency fact (not a scientific verdict): original source version changed.",
               "required_change": "Read current sources and independently reassess the revised use."}
    settings.update(subject_id="subject-a", dependency_findings=[finding])
    records = [other, old, old_atom, old_evidence, current_atom, current_statement, current_relation]
    revised = generate("revise_candidate", settings, records)
    assert revised["revision"]["original_ids"] == ["old"]
    use = revised["candidate"]["material_uses"][0]
    assert use["atom_id"] == "current-atom"
    assert set(use["evidence_ids"]) == {"current-relation", "current-statement"}
    assert set(revised["revision"]["new_evidence_ids"]) == {"current-atom", "current-relation", "current-statement"}
    validate_revision(old["data"], revised["candidate"], revised["revision"], [finding])
    new = {**deepcopy(old), "artifact_id": "new", "current": True, "data": revised["candidate"],
           "bound_materials": [{**use, "original_conditions": current_atom["data"]["conditions"],
                                "original_limitations": current_atom["data"]["limitations"]}]}
    revision = {"artifact_id": "revision", "kind": "revision", "data": {"findings": [finding]}}
    checked = generate("check_candidate", settings, [old, old_atom, old_evidence, current_atom,
                        current_statement, current_relation, revision, new])["assessment"]
    assert checked["resolved_finding_keys"] == [finding["key"]]
    assert set(checked["resolution_evidence"]) == {"current-atom", "current-relation", "current-statement"}
    already_filtered = deepcopy(old)
    already_filtered["data"]["scope"] = revised["candidate"]["scope"]
    already_filtered["data"]["target_context"] = revised["candidate"]["target_context"]
    refreshed = generate("revise_candidate", settings, [already_filtered, old_atom, old_evidence,
                        current_atom, current_statement, current_relation])
    assert "scope" not in refreshed["revision"]["changed_locations"]
    validate_revision(already_filtered["data"], refreshed["candidate"], refreshed["revision"], [finding])
    with pytest.raises(FrameworkError, match="current independently reviewed"):
        generate("revise_candidate", settings, [old, old_atom, old_evidence, other])
