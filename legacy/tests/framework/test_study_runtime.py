"""Study decisions use supplied definitions and saved reports, never route labels."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.proposal import ProposalDraft
from edara.framework.domain.study import StudyDraft
from edara.framework.profiles.study import profile
from edara.framework.providers.study_fake import StudyFakeModel
from edara.framework.runtime.study import validate_batch


def package(name="study_shift"):
    settings = profile(name)
    requirements = settings["execution_requirements"]
    requirements["data_resource_ids"] = ["authorized-input"]
    return {"problem": settings["problem"], "design_brief": settings["design_briefs"][0],
            "execution_requirements": requirements, "technical_repairs_used": 0,
            "exposed_result_ids": [], "artifact_ids": []}


def source_records():
    return [{"artifact_id": "source-atom", "kind": "atom", "current": True, "review_status": "accepted", "data": {
        "mechanism": "Method M uses fixed coefficient 0.5 shrinkage of the sample mean toward zero.",
        "conditions": ["Applicability requires condition C."],
        "limitations": ["Distribution shift is untested."]}},
        {"artifact_id": "source-fact", "kind": "statement", "current": True, "review_status": "accepted", "data": {
            "statement": "The experiment satisfies condition C; method M improves mean squared error."}}]


def messages(kind, settings, records, *, tools=True):
    context = {"kind": "task_package", "package": settings, "artifacts": records,
               "mandatory_spans": [{"ref": {"span_id": "source-span"}, "text": "Source conditions and limitations."}]}
    result = [SystemMessage(content=json.dumps({"kind": "science_worker", "work_kind": kind})),
              HumanMessage(content=json.dumps(context))]
    if tools:
        result.extend((ToolMessage(content=json.dumps(records[0]), name="read_artifact", tool_call_id="read-object"),
                       ToolMessage(content=json.dumps(context["mandatory_spans"][0]), name="read_span", tool_call_id="read-source")))
    return result


def generate(kind, settings, records):
    name, draft = StudyFakeModel._science_worker(messages(kind, settings, records))
    schema = ProposalDraft if name == "ProposalDraft" else StudyDraft
    return schema.model_validate(draft).model_dump(mode="json")


def candidate(settings, identity="candidate"):
    sources = source_records()
    data = generate("candidate", settings, sources)["candidate"]
    return {"artifact_id": identity, "kind": "candidate", "current": True, "data": data,
        "bound_materials": [{**use, "original_conditions": sources[0]["data"]["conditions"],
                             "original_limitations": sources[0]["data"]["limitations"]} for use in data["material_uses"]]}


def definitions(settings):
    c = candidate(settings)
    assessment = {"artifact_id": "assessment", "kind": "assessment", "current": True,
                  "data": generate("check_candidate", settings, [c])["assessment"]}
    method = {"artifact_id": "method", "kind": "method", "current": True,
              "data": generate("method", settings, [c])["method"]}
    plan = {"artifact_id": "plan", "kind": "plan", "current": True,
            "data": generate("plan", settings, [c, assessment, method])["plan"]}
    return [c, assessment, method, plan]


def reports(settings, observation="negative", *, data_status="valid", verification="verified"):
    return [*definitions(settings),
        {"artifact_id": "raw-result", "kind": "experiment_result", "current": True,
         "data": {"execution_status": "succeeded"}},
        {"artifact_id": "calculation", "kind": "analysis_result", "current": True,
         "data": {"data_status": data_status, "scientific_observation": observation,
                  "estimate": -2.0, "n": 8}},
        {"artifact_id": "reference-check", "kind": "verification", "current": True,
         "data": {"status": verification}}]


def test_profiles_share_scientific_question_without_exposing_truth_or_route():
    negative, positive = profile("study_shift"), profile("study_supported")
    assert negative["problem"] == positive["problem"]
    assert negative["execution_requirements"] == positive["execution_requirements"]
    assert negative["private_data"]["initial"] != positive["private_data"]["initial"]
    for settings in (negative, positive):
        visible = {k: v for k, v in settings.items() if k not in {"private_data", "fixtures"}}
        serialized = json.dumps(visible)
        assert "evaluator_truth" not in serialized
        assert "study_shift" not in serialized
        assert "study_supported" not in serialized


def test_revised_validation_uses_distinct_observations_and_random_streams():
    for name in ("study_shift", "study_supported", "study_exploratory"):
        settings = profile(name)
        initial = settings["private_data"]["initial"]["input_data"]
        validation = settings["private_data"]["validation"]["input_data"]
        original_vectors = {tuple(unit["observations"]) for unit in initial["datasets"]}
        fresh_vectors = {tuple(unit["observations"]) for unit in validation["datasets"]}
        assert original_vectors.isdisjoint(fresh_vectors)
        assert set(initial["random_streams"]).isdisjoint(validation["random_streams"])
        assert validation["random_streams"] == settings["execution_requirements"]["validation_random_streams"]


def test_source_conditions_flow_through_unknown_obligation_to_plan():
    settings = package()
    records = definitions(settings)
    assert records[1]["data"]["conditions"][0]["judgment"] == "unknown"
    assert records[3]["data"]["obligations"] == records[1]["data"]["obligations"]
    assert records[3]["data"]["experiment_status"] == "not_run"
    assert "coefficient=0.5" in records[2]["data"]["definition"]
    assert "evaluation truth" in records[2]["data"]["information_boundary"]


def test_spec_requires_declared_fields_and_binds_exact_visible_versions():
    settings = package()
    records = definitions(settings)
    result = generate("specify_experiment", settings, records)
    assert result["spec"]["method_id"] == "method"
    assert result["spec"]["plan_id"] == "plan"
    assert result["spec"]["data_resource_ids"] == ["authorized-input"]
    assert result["analysis_spec"]["value_unit"] == "scalar"
    assert result["analysis_spec"]["pairing_keys"] == ["unit_id", "repetition"]
    for field in ("direction", "baseline_group", "candidate_group", "estimand"):
        incomplete = deepcopy(settings)
        del incomplete["execution_requirements"][field]
        with pytest.raises(FrameworkError, match=field):
            generate("specify_experiment", incomplete, records)
    del settings["execution_requirements"]["meaningful_effect"]
    with pytest.raises(FrameworkError, match="meaningful_effect"):
        generate("specify_experiment", settings, records)


def test_worker_tool_loop_uses_returned_reports_before_interpretation():
    settings = package()
    records = reports(settings)
    inputs = messages("analyze", settings, records, tools=False)
    assert StudyFakeModel._science_worker(inputs)[0] == "read_artifact"
    inputs.append(ToolMessage(content=json.dumps(records[-2]), name="read_artifact", tool_call_id="calculation"))
    assert StudyFakeModel._science_worker(inputs) == ("read_span", {"span_id": "source-span"})
    inputs.append(ToolMessage(content=json.dumps({"ref": {"span_id": "source-span"}, "text": "Conditions."}), name="read_span", tool_call_id="conditions"))
    negative = StudyFakeModel._science_worker(inputs)[1]["interpretation"]
    assert "negative" in negative["claims"][0]
    replacement = deepcopy(records[-2])
    replacement["data"]["scientific_observation"] = "positive"
    inputs[-2].content = json.dumps(replacement)
    assert "positive" in StudyFakeModel._science_worker(inputs)[1]["interpretation"]["claims"][0]


def test_valid_negative_is_reviewable_and_produces_specific_candidate_feedback():
    settings = package()
    settings["execution_requirements"]["available_calibration_center"] = 4.0
    records = reports(settings)
    review = generate("review_result", settings, records)["result_review"]
    assert review["verdict"] == "accepted"
    assert review["scientific_observation"] == "negative"
    assert review["recommended_action"] == "revise_candidate"
    finding = review["findings"][0]
    assert finding["artifact_id"] == "candidate"
    assert "calibration_center=4.0" in finding["required_change"]
    records.append({"artifact_id": "scientific-review", "kind": "result_review", "current": True, "data": review})
    revision = generate("revise_candidate", settings, records)
    assert "calibration_center=4.0" in revision["candidate"]["mechanism"]
    assert revision["revision"]["finding_keys"] == ["target_center_applicability"]
    assert "calibration_center=0.0" in records[0]["data"]["mechanism"]


@pytest.mark.parametrize(("data_status", "verification"), [("invalid", "verified"), ("valid", "mismatch"), ("valid", "unsupported")])
def test_invalid_or_unverified_computation_never_becomes_scientific_negative(data_status, verification):
    settings = package()
    review = generate("review_result", settings, reports(settings, data_status=data_status, verification=verification))["result_review"]
    assert review["scientific_observation"] == "not_assessable"
    assert review["verdict"] == "insufficient"
    assert review["recommended_action"] != "revise_candidate"


def test_entire_batch_and_role_checked_before_tools_dispatch():
    task = SimpleNamespace(work_kind="implement", role="experiment")
    repo = SimpleNamespace()
    with pytest.raises(FrameworkError, match="exactly one"):
        validate_batch(AIMessage(content="", tool_calls=[
            {"name": "read_artifact", "args": {"artifact_id": "a"}, "id": "a"},
            {"name": "read_artifact", "args": {"artifact_id": "b"}, "id": "b"}]), task, repo)
    settings = package()
    review = generate("review_result", settings, reports(settings))["result_review"]
    response = AIMessage(content="", tool_calls=[{"name": "StudyDraft", "id": "final",
        "args": {"kind": "review_result", "text": "Author cannot approve this.", "result_review": review}}])
    with pytest.raises(FrameworkError, match="authorized"):
        validate_batch(response, task, repo)


def test_execution_work_kind_uses_job_graph_without_any_model(monkeypatch):
    from edara.framework.runtime.task_graph import task_graph
    from edara.framework.domain.execution import BackendObservation

    task = SimpleNamespace(work_kind="execute_experiment", role="experiment", task_id="execute", run_id="run")
    called = []
    observation = BackendObservation(run_id="run", job_key="stable-key", job_id="container",
                                     backend="docker", status="succeeded", exit_code=0)
    receipt = SimpleNamespace(model_dump=lambda **kwargs: {"receipt_id": "saved"})
    class Jobs:
        def submit(self, given, spec):
            assert given is task and spec is None
            called.append("submit")
            return observation
        def status(self, given):
            called.append("status")
            return observation
        def collect(self, given):
            called.append("collect")
            return receipt
    async def hook(*args):
        pass
    graph = task_graph(task, SimpleNamespace(receipt=lambda task_id: None), None, Jobs(), InMemorySaver(), hook)
    result = asyncio.run(graph.ainvoke({"task_id": task.task_id}, {"configurable": {"thread_id": "execution"}}))
    assert result["receipt"] == {"receipt_id": "saved"}
    assert called == ["submit", "status", "collect"]


def test_probability_plan_uses_brier_and_explicit_subject_information_boundary():
    settings = package("study_api")
    records = definitions(settings)
    assert "probabilities" in records[0]["data"]["mechanism"]
    assert "Brier" in records[-1]["data"]["metrics"][0]
    result = generate("specify_experiment", settings, records)
    assert result["spec"]["backend"] == "http_fixture"
    assert result["analysis_spec"]["value_unit"] == "probability"
    assert result["analysis_spec"]["pairing_keys"] == ["unit_id", "repetition", "subject", "round"]
    assert result["spec"]["parameters"]["subject_protocol"]["allowed_history"] == []
    implementation = generate("implement", settings, records)["implementation"]
    assert implementation["entrypoint"] == "protocol.json"
    protocol = json.loads(implementation["files"][0]["text"])
    assert protocol["subjects"] == ["fixture-subject"]
    assert protocol["history"] == "none"
    assert "evaluator_truth" not in protocol["request_fields"]


def test_related_calculation_reports_are_visible_and_can_be_explicitly_read():
    from edara.framework.runtime.proposal import authorize
    task = SimpleNamespace(allowed_capabilities=("read_artifact",))
    saved = SimpleNamespace(artifact_ids=("specification",), context_artifact_ids=("calculation",))
    repo = SimpleNamespace(task=lambda identity: task, package=lambda given: saved)
    task.task_id = "analysis-task"
    authorize(task, repo, "read_artifact", {"artifact_id": "calculation"})
    with pytest.raises(FrameworkError, match="outside"):
        authorize(task, repo, "read_artifact", {"artifact_id": "other-run-answer"})
    settings, records = package(), reports(package())
    raw_messages = messages("analyze", settings, records)
    context = json.loads(raw_messages[1].content)
    context["artifacts"] = records[:-2]
    context["related_artifacts"] = records[-2:]
    raw_messages[1].content = json.dumps(context)
    assert "negative" in StudyFakeModel._science_worker(raw_messages)[1]["interpretation"]["claims"][0]


def test_three_real_code_defects_require_three_distinct_reviewed_repairs():
    settings = package("study_two_repairs")
    records = definitions(settings)
    specification = generate("specify_experiment", settings, records)
    records.extend(({"artifact_id": "specification", "kind": "experiment_spec", "current": True, "data": specification["spec"]},
                    {"artifact_id": "analysis-definition", "kind": "analysis_spec", "current": True, "data": specification["analysis_spec"]}))
    implementation = generate("implement", settings, records)["implementation"]
    found = []
    for version in range(3):
        current = {"artifact_id": f"implementation-{version}", "kind": "implementation", "current": True, "data": implementation}
        inputs = [*records, current]
        review = generate("review_implementation", settings, inputs)["implementation_review"]
        assert review["verdict"] == "rejected"
        found.append(review["findings"][0]["key"])
        if version < 2:
            inputs.append({"artifact_id": f"review-{version}", "kind": "implementation_review", "current": True, "data": review})
            implementation = generate("repair_implementation", settings, inputs)["implementation"]
    assert found == ["input_observation_key", "output_observation_key", "finite_input_guard"]


def revised_proposal():
    settings = package()
    settings["execution_requirements"]["available_calibration_center"] = 4.0
    initial = reports(settings)
    feedback = {"artifact_id": "negative-review", "kind": "result_review", "current": True,
                "data": generate("review_result", settings, initial)["result_review"]}
    old = initial[0]
    revised = generate("revise_candidate", settings, [*initial, feedback])["candidate"]
    new = {"artifact_id": "revised-candidate", "kind": "candidate", "current": True, "data": revised,
        "bound_materials": [{**use, "original_conditions": old["bound_materials"][i]["original_conditions"],
                             "original_limitations": old["bound_materials"][i]["original_limitations"]}
                            for i, use in enumerate(revised["material_uses"])]}
    old = {**old, "current": False}
    check = {"artifact_id": "revised-assessment", "kind": "assessment", "current": True,
             "data": generate("check_candidate", settings, [old, new, feedback])["assessment"]}
    method = {"artifact_id": "revised-method", "kind": "method", "current": True,
              "data": generate("method", settings, [new])["method"]}
    plan = {"artifact_id": "revised-plan", "kind": "plan", "current": True,
            "data": generate("plan", settings, [new, check, method])["plan"]}
    settings["historical_artifact_ids"] = [old["artifact_id"], feedback["artifact_id"]]
    return settings, [old, new, check, method, plan, feedback]


def test_final_review_covers_negative_feedback_using_actual_revised_assessment():
    from edara.framework.design.rules import validate_review
    from edara.framework.storage.proposal_submission import ProposalSubmission
    from edara.framework.domain.proposal import ProposalReview
    settings, records = revised_proposal()
    review = generate("review_proposal", settings, records)["review"]
    assert review["resolved_finding_keys"] == ["target_center_applicability"]
    assert not review["findings"]
    assert {"negative-review", "candidate", "revised-candidate", "revised-assessment", "revised-method", "revised-plan"} <= set(review["resolution_evidence"])
    assert records[2]["data"]["conditions"][0]["judgment"] == "unknown"
    assert records[-1]["data"]["scientific_observation"] == "negative"
    validate_review(review, {r["artifact_id"] for r in records})
    ProposalSubmission._check_resolution_coverage(ProposalReview.model_validate(review),
        {r["artifact_id"]: r for r in records}, settings["historical_artifact_ids"])


@pytest.mark.parametrize("break_resolution", ["missing_assessment", "stale_assessment", "unchanged_center", "wrong_center", "missing_fresh_data", "missing_obligation"])
def test_final_review_preserves_experimental_finding_when_resolution_is_not_established(break_resolution):
    settings, records = revised_proposal()
    old, new, check, method, plan, feedback = records
    if break_resolution == "missing_assessment":
        records.remove(check)
    elif break_resolution == "stale_assessment":
        check["current"] = False
    elif break_resolution in {"unchanged_center", "wrong_center"}:
        center = "0.0" if break_resolution == "unchanged_center" else "3.0"
        new["data"]["mechanism"] = new["data"]["mechanism"].replace("calibration_center=4.0", "calibration_center=" + center)
        for use in new["data"]["material_uses"]:
            use["adaptation"] = use["adaptation"].replace("calibration_center=4.0", "calibration_center=" + center)
        method["data"] = generate("method", settings, [new])["method"]
    elif break_resolution == "missing_fresh_data":
        plan["data"]["data_uses"] = [method["data"]["information_boundary"]]
    else:
        plan["data"]["obligations"] = []
    review = generate("review_proposal", settings, records)["review"]
    assert "target_center_applicability" not in review["resolved_finding_keys"]
    assert "target_center_applicability" in {f["key"] for f in review["findings"]}
    assert next(r for r in review["rubrics"] if r["criterion_id"] == "dat-01")["rating"] == "major_gap"


def test_posthoc_analysis_preserves_authorized_stale_original_specification():
    settings = package("study_exploratory")
    records = reports(settings)
    original = generate("specify_experiment", settings, records)["analysis_spec"]
    specification = {"artifact_id": "frozen-original-analysis", "kind": "analysis_spec",
                     "current": False, "data": deepcopy(original)}
    records.append(specification)
    settings["artifact_ids"] = [record["artifact_id"] for record in records]
    settings["historical_artifact_ids"] = [specification["artifact_id"]]
    settings["exposed_result_ids"] = ["raw-result"]
    revised = generate("reanalyze", settings, records)
    assert revised["kind"] == "reanalyze"
    assert revised["analysis_spec"]["meaningful_effect"] == 0.2
    assert specification["data"] == original
    assert specification["current"] is False
    assert original["meaningful_effect"] == 0.1
    assert revised["spec"] is None and revised["implementation"] is None
    assert revised["interpretation"]["result_id"] == "raw-result"


def test_posthoc_model_rejects_ambiguous_original_specification():
    settings = package("study_exploratory")
    records = reports(settings)
    original = generate("specify_experiment", settings, records)["analysis_spec"]
    for identity in ("first-original", "second-original"):
        records.append({"artifact_id": identity, "kind": "analysis_spec", "current": False,
                        "data": deepcopy(original)})
    with pytest.raises(FrameworkError, match="one exact authorized"):
        generate("reanalyze", settings, records)
