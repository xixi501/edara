"""The existing host, scientific submissions and final gates consume X41 together."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json

import pytest

from edara.framework.design import rules
from edara.framework.domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.proposal import CandidateAssessment
from edara.framework.providers.proposal_fake import ProposalFakeModel, _records, _obligation
from edara.framework.providers.science_fake import visible, _readings
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.science_sources import digest
from edara.framework.storage.review_workflow import complete
from edara.framework.storage.material_coverage import selectable
from test_material_coverage import coverage_response

CONTROL_TEXT = ("The matched control keeps the measurement schedule unchanged. "
    "The matched control satisfies condition C and improves measurement repeatability, distinguishing selection from measurement effects. "
    "This synthetic report does not validate the new candidate contrast.")


def strict_model(monkeypatch, *, exploration_gap=False, omission=False, repair_omission=False):
    from edara.framework.profiles import proposal as proposal_profile
    original_profile = proposal_profile.profile
    def with_control(name):
        settings = original_profile(name)
        for raw, text in settings["fixtures"]["parsed_documents"].items():
            settings["fixtures"]["parsed_documents"][raw] = text + "\n\n" + CONTROL_TEXT
        return settings
    monkeypatch.setattr(proposal_profile, "profile", with_control)
    original_decision = ProposalFakeModel._decision
    def decision(payload):
        result = original_decision(payload)
        resolution = next((action for action in payload["legal_actions"]
                           if action.get("work_kind") == "resolve_gap"), None)
        if resolution and result.get("action") in {"stop", "dispatch"} and (
                result["action"] == "stop" or result.get("work_kind") == "acquire"):
            return {**resolution, "reason": "Use the existing source-bound resolution route for the current coverage gap; independent review is still required."}
        return result
    monkeypatch.setattr(ProposalFakeModel, "_decision", staticmethod(decision))
    original = ProposalFakeModel._science_worker

    def response(messages):
        name, draft = original(messages)
        if name not in {"ScienceDraft", "ProposalDraft"}:
            return name, draft
        _, context, tools = visible(messages)
        package = context["package"]
        draft = deepcopy(draft)
        if draft["kind"] == "extract":
            by_doc = {source["document_id"]: source["source_id"]
                      for source in package["material_coverage"]["sources"]}
            readings = _readings(context, tools)
            needed = package["material_coverage"].get("reviewer_module_requirements", ())
            if repair_omission and needed:
                item = needed[0]
                draft["atoms"] = [{"key": "matched-control", "mechanism": "The matched control keeps the measurement schedule unchanged.",
                    "conditions": ["Condition C holds."], "effect": "The control distinguishes selection from measurement effects.",
                    "limitations": ["This is a synthetic report, not an observed candidate experiment."], "span_ids": item["span_ids"]}]
                draft["statements"] = [{"key": "control-statement", "statement": CONTROL_TEXT,
                    "conditions": ["Condition C holds."], "limitations": ["Synthetic source only."], "span_ids": item["span_ids"]}]
                draft["relations"] = [{"key": "control-support", "atom_key": "matched-control", "statement_key": "control-statement",
                    "relation": "supports", "reason": "The source specifies the unchanged measurement control.", "conditions": ["Condition C holds."]}]
            draft["extraction_coverage"] = []
            for atom in draft["atoms"]:
                document = readings[atom["span_ids"][0]]["ref"]["document_id"]
                draft["extraction_coverage"].append({"source_id": by_doc[document], "document_id": document,
                    "module_id": needed[0]["module_id"] if repair_omission and needed else "selection-" + atom["key"],
                    "module_kind": "experiments" if repair_omission and needed else "method", "status": "extracted",
                    "reason": "The synthetic selection mechanism and its eligibility condition are explicitly extracted.",
                    "span_ids": atom["span_ids"], "atom_keys": [atom["key"]],
                    "statement_keys": [statement["key"] for statement in draft["statements"]
                        if readings[statement["span_ids"][0]]["ref"]["document_id"] == document],
                    "relation_keys": [relation["key"] for relation in draft["relations"]
                        if relation["atom_key"] == atom["key"]]})
        if draft["kind"] == "check_candidate":
            records = _records(context, tools)
            candidate = next(item for item in records if item["artifact_id"] == draft["assessment"]["candidate_id"])
            evidence = [item["artifact_id"] for item in records if item["kind"] in {"atom", "statement", "relation"}
                        and item.get("current") and item.get("review_status") == "accepted"]
            coverage = coverage_response(context, tools, gap=exploration_gap)
            catalog = package["material_coverage"]["scientific_exploration"]
            refs = [{key: fact[key] for key in ("run_id", "search_id", "proof_sha256")}
                    for fact in catalog["searches"]]
            coverage["exploration"] = {
                "candidate_id": candidate["artifact_id"], "candidate_version": candidate["version"],
                "candidate_content_sha256": digest(candidate["data"]),
                "scope_sha256": package["review_checklist"]["scientific_coverage"]["candidate_scopes"][candidate["artifact_id"]],
                "time_range": "Deterministic synthetic search fixtures only; no real literature or scientific effectiveness is validated.",
                "judgment": "gap" if exploration_gap else "adequate",
                "reason": "Inspect actual query results against the specific synthetic mechanism and unchanged baseline.",
                "search_refs": [] if exploration_gap else refs,
                "screenings": [] if exploration_gap else [{"run_id": fact["run_id"], "search_id": fact["search_id"],
                    "record_id": result["record_id"], "judgment": "relevant",
                    "reason": "This synthetic report specifies the comparison mechanism and source condition."}
                    for fact in catalog["searches"] for result in fact["candidates"]],
                "needed_fact": "Inspect prior tests of the candidate-specific adaptation." if exploration_gap else None}
            readings = _readings(context, tools)
            coverage["module_coverage"] = [{"source_id": module["source_id"], "document_id": module["document_id"],
                "module_id": module["module_id"], "module_kind": module["module_kind"],
                "judgment": "supporting", "reason": "The read mechanism and explicit source condition support this limited premise.",
                "span_ids": [key for key, value in readings.items() if value["ref"]["document_id"] == module["document_id"]],
                "evidence_ids": evidence} for module in package["material_coverage"]["extraction_modules"]]
            if omission and not (repair_omission and any(module["module_id"] == "unread-comparison-control"
                    for module in package["material_coverage"]["extraction_modules"])):
                source = coverage["sources"][0]
                coverage["module_coverage"].append({"source_id": source["source_id"],
                    "document_id": package["material_coverage"]["sources"][0]["document_id"],
                    "module_id": "unread-comparison-control", "module_kind": "experiments", "judgment": "gap",
                    "reason": "The control protocol is not represented by the overview atom.",
                    "span_ids": source["span_ids"], "needed_fact": "Extract the existing matched control before claiming it is new."})
            assessment = draft["assessment"]
            assessment["material_coverage"] = coverage
            uses = [use["key"] for use in candidate["data"]["material_uses"]]
            obligation = _obligation("scientific-claim", [candidate["artifact_id"], *uses],
                "Source conditions hold, but the new matched contrast has not been experimentally tested.")
            assessment["obligations"].append(obligation)
            assessment["rubrics"] = [{"criterion_id": criterion, "applicability": "applicable", "rating": "stage_adequate",
                "reason": "The specific controlled mechanism question has a testable information gain; no completed experiment is claimed.",
                "artifact_ids": [candidate["artifact_id"]]} for criterion in rules.CRITERION_IDS]
            assessment["claims"] = [{"location": location, "kind": "hypothesis", "reason": "The matched contrast remains untested.",
                "evidence_ids": evidence, "obligation_keys": [obligation["key"]], "material_keys": uses,
                "conditions": ["Condition C and the source measurement protocol must hold."],
                "experimental_basis": "Original synthetic source reports establish premises, not the new controlled contrast.",
                "limitations": ["No independent experimental outcome has been observed."],
                "source_independence": "Atoms sharing this source are one report, not independent replications."}
                for location in rules.required_claim_locations(candidate)]
            assessment["contribution"] = {"nearest_work": [{"source_id": coverage["sources"][0]["source_id"],
                "evidence_ids": evidence, "candidate_locations": ["mechanism", "predictions.0"],
                "commonality": "The published synthetic component applies adaptive selection under C.",
                "difference": "The candidate prespecifies a matched mechanism contrast within the eligible population."}],
                "knowledge_gain": "Determine whether the prespecified contrast distinguishes eligibility from selection effects.",
                "reason": "A mechanism study can be informative without a new component or a positive result."}
        if draft["kind"] == "compare_candidates" and (exploration_gap or omission):
            assessments = [record for record in _records(context, tools) if record["kind"] == "assessment"]
            if any(not selectable(record["data"]) for record in assessments):
                draft["comparison"].update(recommendation="supplement", preferred_candidate_id=None,
                    findings=[{"key": "specific-coverage", "artifact_id": draft["comparison"]["candidate_ids"][0],
                        "locations": ["mechanism"], "reason": "Inspect the specific prior control before comparing contributions.",
                        "required_change": "Read and extract the existing protocol, then independently reassess coverage.",
                        "required_action": "supplement", "blocking": True}])
        return name, draft

    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(response))


def scientific_run(tmp_path, profile_name="proposal_supported"):
    from edara.framework.profiles.proposal import profile
    from edara.framework.storage.workspace import Workspace
    from edara.framework.storage.proposal_repository import create_proposal_run
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("coverage", 100000)
    workspace.configure_account("fake")
    settings = profile(profile_name)
    settings.update(material_coverage_required=True, scientific_coverage_contract=SCIENTIFIC_COVERAGE_CONTRACT,
        material_protocol={"initial_materials": "retrieved", "supplemental_search": True})
    return create_proposal_run(workspace, profile_name, "coverage", settings=settings)


def pause_after_assessment(repo, calls):
    class Paused(BaseException):
        pass
    selected = []
    async def exercise():
        waiting = asyncio.Event()
        async def hook(boundary, task_id):
            if repo.task(task_id).work_kind != "check_candidate":
                return
            if boundary == "before_worker":
                if not selected:
                    selected.append(task_id)
                elif task_id != selected[0]:
                    await waiting.wait()  # No sibling send is abandoned by this fault.
            if boundary == "after_science_commit" and task_id == selected[0]:
                raise Paused()
        await run(repo, calls, hooks=hook)
    with pytest.raises(Paused):
        asyncio.run(exercise())


def test_existing_host_reaches_reviewed_proposal_and_idempotent_resume(tmp_path, monkeypatch):
    strict_model(monkeypatch)
    repo = scientific_run(tmp_path)
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assert output["observation"]["stopped"]
    view = repo.observe().research[0]
    assert complete(view), output
    assert view["proposal"]["manifest"]["status"] == "accepted"
    assert view["proposal"]["manifest"]["experiment_status"] == "not_run"
    assessments = [record for record in repo.inspect("proposal") if record["kind"] == "assessment"]
    assert len(assessments) == 2
    assert all(record["data"]["material_coverage"]["exploration"]["search_refs"] for record in assessments)
    rows = calls.rows()
    with repo.workspace.connection() as db:
        consumed = [tuple(row) for row in db.execute("SELECT * FROM consumption ORDER BY operation_id")]
        budget = [tuple(row) for row in db.execute("SELECT operation_id,cost,hold,send_count FROM operations ORDER BY operation_id")]
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == rows
    with repo.workspace.connection() as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM consumption ORDER BY operation_id")] == consumed
        assert [tuple(row) for row in db.execute("SELECT operation_id,cost,hold,send_count FROM operations ORDER BY operation_id")] == budget


def test_module_omission_retains_original_gap_and_prevents_selection(tmp_path, monkeypatch):
    strict_model(monkeypatch, omission=True)
    repo = scientific_run(tmp_path)
    calls = AsyncCalls(repo)
    pause_after_assessment(repo, calls)
    assert not repo.inspect("selection")
    assert any("matched control" in gap["needed_fact"] for gap in repo.inspect("gap"))
    assert any(action.get("work_kind") == "extract" for action in repo.legal_actions(repo.observe()))
    # Existing source reviews remain source-faithfulness judgments.
    assert repo.inspect("review")


def test_no_exploration_cannot_be_replaced_by_topic_or_source_acceptance(tmp_path, monkeypatch):
    strict_model(monkeypatch, exploration_gap=True)
    repo = scientific_run(tmp_path)
    pause_after_assessment(repo, AsyncCalls(repo))
    assert not repo.inspect("selection")
    assert any("candidate" in gap["needed_fact"] or "independent baseline" in gap["needed_fact"]
               for gap in repo.inspect("gap"))
    assert any(action.get("work_kind") == "acquire" for action in repo.legal_actions(repo.observe()))


def test_module_gap_incremental_extraction_independent_review_and_resume_close_existing_chain(tmp_path, monkeypatch):
    strict_model(monkeypatch, omission=True, repair_omission=True)
    repo = scientific_run(tmp_path)
    calls = AsyncCalls(repo)
    pause_after_assessment(repo, calls)
    before = calls.rows()
    original_atoms = {record["artifact_id"] for record in repo.inspect("artifact") if record["kind"] == "atom"}
    output = asyncio.run(run(repo, calls, resume=True))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assert complete(repo.observe().research[0]), output
    module_gaps = [gap for gap in repo.inspect("gap") if "matched control" in gap["needed_fact"]]
    assert module_gaps and all(gap["status"] == "resolved" for gap in module_gaps), module_gaps
    with repo.workspace.connection() as db:
        decisions = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM decisions WHERE run_id=? ORDER BY round_index", (repo.run_id,))]
    select_round = next(decision["round_index"] for decision in decisions if decision["draft"]["action"] == "select")
    for gap in module_gaps:
        assert any(decision["round_index"] < select_round and gap["gap_id"] in decision["draft"]["resolve_gap_ids"]
                   for decision in decisions if decision["draft"]["action"] == "close_gaps")
    assert original_atoms <= {record["artifact_id"] for record in repo.inspect("artifact") if record["kind"] == "atom"}
    after = {row["operation_id"]: row for row in calls.rows()}
    for row in before:
        saved = after[row["operation_id"]]
        assert (saved["send_count"], saved["cost_microusd"]) == (row["send_count"], row["cost_microusd"])
    extracts = [task for task in repo.tasks() if task.work_kind == "extract"]
    assert len(extracts) == 2
    assert repo.package(extracts[-1]).extraction_requirements[0].module_ids == ("unread-comparison-control",)
    # Another atom from the same paper does not establish this specific module.
    from edara.framework.storage.scientific_coverage import validate_modules
    assessment = next(record for record in reversed(repo.inspect("proposal"))
        if record["kind"] == "assessment" and record["current"]
        and any(module["module_id"] == "unread-comparison-control"
                for module in record["data"]["material_coverage"]["module_coverage"]))
    task = repo.task(assessment["task_id"])
    value = deepcopy(assessment["data"])
    next(module for module in value["material_coverage"]["module_coverage"]
         if module["module_id"] == "unread-comparison-control")["evidence_ids"] = sorted(original_atoms)
    changed = CandidateAssessment.model_validate(value)
    with repo.workspace.connection() as db:
        records = {read.artifact_id: repo._any_artifact(db, read.artifact_id) for read in repo._proposal_reads(db, task.task_id)}
        with pytest.raises(FrameworkError) as error:
            validate_modules(repo, db, task, repo.package(task), changed, changed.material_coverage,
                             records, repo.science_reads(task.task_id))
        assert error.value.code == "material_coverage"


def test_opt_in_schemas_and_live_settings_keep_original_topic_identity():
    from edara.framework.domain.proposal_output import draft_schema as proposal_schema
    from edara.framework.domain.science_output import draft_schema as science_schema
    from edara.framework.profiles.live import settings
    from test_live_profile import config, public_case, PARSER
    from edara.framework.domain.live import LiveRunConfig
    base = config().model_dump(mode="json")
    public = public_case("The topic of this paper is a research area.")
    base.update(public_case=public, public_case_sha256=digest(public), case_id=public["case_id"],
                seed_sources=public["references"], scientific_coverage_contract=SCIENTIFIC_COVERAGE_CONTRACT)
    value = settings(LiveRunConfig.model_validate(base), PARSER)
    assert value["question"] == value["problem"]["question"] == public["topic"]
    legacy = settings(LiveRunConfig.model_validate({**base, "scientific_coverage_contract": None}), PARSER)
    assert value["problem"] == legacy["problem"]
    assert "independently informative mechanism" in value["goal"]
    assert value["material_coverage_required"]
    assert "extraction_coverage" in science_schema("extract", scientific_coverage=True)["required"]
    assert "extraction_coverage" not in science_schema("extract")["properties"]
    assert {"rubrics", "claims", "contribution", "material_coverage"} <= set(
        proposal_schema("check_candidate", scientific_coverage=True)["$defs"]["CandidateAssessment"]["required"])
    assert "claims" not in proposal_schema("check_candidate")["$defs"]["CandidateAssessment"]["properties"]


def test_scientific_revision_reassesses_exact_replacement_and_preserves_objections(tmp_path, monkeypatch):
    strict_model(monkeypatch)
    repo = scientific_run(tmp_path, "proposal_candidate_revision")
    output = asyncio.run(run(repo, AsyncCalls(repo)))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assert complete(repo.observe().research[0]), output
    records = repo.inspect("proposal")
    replacements = [record for record in records if record["kind"] == "candidate" and record["version"] > 1]
    assert replacements
    selected = repo.observe().research[0]["proposal"]["manifest"]["candidate_id"]
    assert selected in {record["artifact_id"] for record in replacements}
    assert any(record["kind"] == "assessment" and record["data"]["findings"] for record in records)
    assert any(record["kind"] == "assessment_challenge" and record["data"]["candidate_id"] == selected
               for record in records)
