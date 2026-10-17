"""Policy menus and actual recorded agent graphs for actionable review loops."""
import asyncio
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import visible
from edara.framework.profiles.proposal import profile
from edara.framework.runtime.host import run
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.proposal_repository import create_proposal_run
from edara.framework.storage.review_corrections import VERSION
from edara.framework.storage.workspace import Workspace
from test_proposal_storage import BoundaryReached


def loop_run(tmp_path, name="proposal_supported", **overrides):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("proposal", 100000)
    workspace.configure_account("fake")
    settings = {**profile(name), "review_loop_contract": VERSION, **overrides}
    return create_proposal_run(workspace, name, "proposal", settings=settings)


def test_negative_candidate_offers_direct_revision(tmp_path):
    repo = loop_run(tmp_path, "proposal_candidate_revision")
    calls = AsyncCalls(repo)
    checked = []

    async def exercise():
        hold = asyncio.Event()
        async def hook(boundary, task_id):
            task = repo.task(task_id)
            if task.work_kind == "check_candidate" and boundary == "before_worker":
                if checked: await hold.wait()
                checked.append(task_id)
            if task_id in checked and boundary == "after_science_commit":
                observation = repo.observe()
                proposal = observation.research[0]["proposal"]
                assert sum(s["assessment_id"] is not None for s in proposal["subjects"]) == 1
                actions = repo.legal_actions(observation)
                repairs = [a for item in actions for a in item.get("assignments", ()) if a["work_kind"] == "revise_candidate"]
                assert len(repairs) == 1 and repairs[0]["subject_id"] == task.subject_id
                assert not any(a["action"] == "stop" for a in actions)
                assert not any(r["kind"] == "comparison" for r in proposal["artifacts"])
                from edara.framework.storage.review_corrections import original
                with repo.workspace.connection() as db:
                    assert original(repo, db, task_id) is None
                raise BoundaryReached()
        with pytest.raises(BoundaryReached): await run(repo, calls, hooks=hook)
    asyncio.run(exercise())


@pytest.mark.parametrize("name", ["proposal_candidate_revision", "proposal_linked_repair"])
def test_scientific_repairs_use_graph_and_new_independent_reviews(tmp_path, name):
    repo = loop_run(tmp_path, name)
    calls = AsyncCalls(repo)
    output = asyncio.run(run(repo, calls))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    view = repo.observe().research[0]["proposal"]
    assert view["manifest"]["status"] == "accepted"
    kind = "revise_candidate" if name.endswith("candidate_revision") else "revise_proposal"
    assert any(t.work_kind == kind for t in repo.tasks())
    assert view["review_pairs"][view["manifest"]["review_id"]]["passed"]
    before = calls.rows()
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before


def test_source_work_identity_survives_run_renaming(tmp_path):
    from edara.framework.storage.review_workflow import source_work, reserve_source, source_available
    repo = loop_run(tmp_path)
    task = repo.root_task().model_copy(update={"work_kind":"acquire", "target_id":"method"})
    with repo.workspace.transaction() as db:
        initial, _ = source_work(repo, db, "method", "acquire")
        reserve_source(repo, db, task)
        assert not source_available(repo, db, "method", "acquire")
        db.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (repo.run_id,))
    successor = create_proposal_run(repo.workspace, "proposal_supported", "proposal",
        settings={**profile("proposal_supported"), "review_loop_contract":VERSION}, predecessor_run_id=repo.run_id)
    with successor.workspace.connection() as db:
        assert source_work(successor, db, "method", "acquire")[0] == initial
        assert not source_available(successor, db, "method", "acquire")


@pytest.mark.parametrize("bad", ["missing", "expression", "unactionable", "challenge", "partial",
    "screening", "condition", "interaction", "comparison", "unread_source"])
def test_failed_review_reenters_same_opportunity_and_blind_challenge(tmp_path, monkeypatch, bad):
    fixture = ("proposal_candidate_revision" if bad == "unactionable" else
        "proposal_composition_conflict" if bad in {"condition", "interaction"} else "proposal_supported")
    repo = loop_run(tmp_path, fixture,
        material_coverage_required=bad in {"screening", "unread_source"})
    calls = AsyncCalls(repo)
    worker = ProposalFakeModel._science_worker
    failures = []
    corrected = []
    def answer(messages):
        name, draft = worker(messages)
        if name != "ProposalDraft": return name, draft
        prompt, context, _ = visible(messages)
        package = context["package"]
        if prompt["work_kind"] == "check_candidate" and bad in {"screening", "unread_source"}:
            from test_material_coverage import coverage_response
            draft["assessment"]["material_coverage"] = coverage_response(context, visible(messages)[2])
        if prompt["work_kind"] == ("compare_candidates" if bad == "comparison" else "check_candidate"):
            feedback = package.get("review_submission_feedback")
            if feedback:
                assert feedback["original_payload"] and feedback["diagnostics"]
                assert "structural_diagnostics" in feedback
                assert feedback["rubrics_sha256"] and feedback["input_bindings"]
                corrected.append(package["task_id"])
                if bad == "partial" and len(corrected) == 1:
                    del draft["assessment"]["reason"]
            elif package["review_phase"] == "challenge":
                assert "UNCOMMITTED_MARKER" not in repr(context)
            if (not feedback and not failures and (package["review_phase"] == "challenge") == (bad == "challenge")
                    and (bad not in {"condition", "interaction"} or draft["assessment"]["interactions"])):
                failures.append(package["task_id"])
                if bad != "comparison": draft["assessment"]["reason"] += " UNCOMMITTED_MARKER"
                if bad in {"missing", "challenge", "partial"}:
                    del draft["assessment"]["candidate_id"]
                    if bad == "partial": del draft["assessment"]["reason"]
                elif bad == "expression": draft["assessment"] = '{"candidate_id": "x"} if False else UNCOMMITTED_MARKER'
                elif bad == "screening":
                    draft["assessment"]["material_coverage"]["sources"][0]["span_ids"] = []
                elif bad == "unread_source":
                    draft["assessment"]["material_coverage"]["sources"][0]["span_ids"] = ["not-actually-read"]
                elif bad == "condition":
                    draft["assessment"]["interactions"][0]["affected_conditions"] = ["Invented receiver condition"]
                elif bad == "interaction":
                    item = draft["assessment"]["interactions"][0]
                    item["judgment"] = "no_interaction"
                    assert item["affected_conditions"] or item["obligation_keys"]
                elif bad == "comparison":
                    draft["comparison"]["candidate_ids"] = list(reversed(draft["comparison"]["candidate_ids"]))
                    # Both entries must name distinct, exact candidates.
                    draft["comparison"]["candidate_ids"][1] = draft["comparison"]["candidate_ids"][0]
                else:
                    assert any(c["judgment"] == "contradicted" for c in draft["assessment"]["conditions"])
                    draft["assessment"]["findings"] = []
        return name, draft
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(answer))
    # The fake Policy explicitly follows a bound correction offer before ordinary work.
    decision = ProposalFakeModel._decision
    def choose(prompt):
        for action in prompt["legal_actions"]:
            if any(a.get("correction_of") for a in action.get("assignments", ())):
                return {**action, "reason": "Complete the original uncommitted review with exact feedback"}
        return decision(prompt)
    monkeypatch.setattr(ProposalFakeModel, "_decision", staticmethod(choose))
    output = asyncio.run(run(repo, calls))
    assert corrected, output.get("failures")
    view = repo.observe().research[0]["proposal"]
    assert all(s["status"] == "handled" for s in view["review_submission_feedback"])
    assert view["manifest"]["status"] == "accepted", output.get("failures")
    assert failures[0] in repo.observe().blocked_task_ids  # immutable history remains visible
    expected_code = {"screening": "invalid_source_screening", "condition": "unbound_condition",
        "interaction": "interaction_conflict", "comparison": "comparison_scope", "unread_source": "unread_source"}.get(bad)
    if expected_code:
        assert next(f["code"] for f in output["failures"] if f["task_id"] == failures[0]) == expected_code
    parent, child = repo.task(failures[0]), repo.task(corrected[0])
    assert child.correction_of == parent.task_id
    assert child.input_artifact_ids == parent.input_artifact_ids
    assert child.resources.max_model_calls < parent.resources.max_model_calls
    assert {read.span_id for read in repo.science_reads(parent.task_id)} <= set(repo.package(child).required_span_ids)
    if bad == "partial": assert len(set(corrected)) == 2
    with repo.workspace.connection() as db:
        assert db.execute("SELECT parent_id FROM scopes WHERE scope_id=?", (child.budget_scope_id,)).fetchone()[0] == parent.budget_scope_id
    before = calls.rows()
    asyncio.run(run(repo, calls, resume=True))
    assert calls.rows() == before
    if bad == "condition":
        # The same error code on broken frozen input is not model-correctable.
        from copy import deepcopy
        from edara.framework.storage.review_corrections import original
        with repo.workspace.transaction() as db:
            assert original(repo, db, failures[0]) is not None
            for code in ("unauthorized", "scope_violation", "unbound_source", "review_conflict", "outcome_unknown"):
                db.execute("UPDATE failures SET code=? WHERE run_id=? AND task_id=?", (code, repo.run_id, failures[0]))
                assert original(repo, db, failures[0]) is None
            db.execute("UPDATE failures SET code='unbound_condition' WHERE run_id=? AND task_id=?", (repo.run_id, failures[0]))
        get = repo._any_artifact
        def corrupt(db, key):
            record = deepcopy(get(db, key))
            if record["kind"] == "candidate": record["bound_materials"] = []
            return record
        monkeypatch.setattr(repo, "_any_artifact", corrupt)
        with repo.workspace.connection() as db:
            assert original(repo, db, failures[0]) is None
    if bad == "missing":
        # History stays readable when a later source or design invalidates it.
        packages = {t.task_id:repo.package(t) for t in repo.tasks() if t.correction_of or t.challenge_of}
        with repo.workspace.transaction() as db:
            repo._invalidate(db, parent.input_artifact_ids[0], "later-source-fixture", "A later scientific dependency changed")
        assert all(repo.package(repo.task(identity)) == package for identity,package in packages.items())
        from edara.framework.storage.review_corrections import original, current
        with repo.workspace.connection() as db:
            feedback = original(repo, db, failures[0])
            assert feedback is not None and not current(repo, db, parent, feedback)


@pytest.mark.parametrize("format_first", [False, True])
def test_illegal_policy_stop_is_corrected_with_original_allowance_and_replays(tmp_path, monkeypatch, format_first):
    from test_live_execution import live_workspace, install_sender
    from test_live_policy_runtime import turn
    repo, _, clock = live_workspace(tmp_path, monkeypatch, review_loop=True)
    offer = next(a for a in repo.legal_actions(repo.observe()) if a["action"] == "dispatch")
    # A scoped acquisition menu entry only exposes the granted method and gaps;
    # the decision itself must carry an acquisition object. Copying the menu
    # entry verbatim is an invalid Policy draft, not an illegal science action.
    accepted = {key: offer[key] for key in ("action", "role", "work_kind", "targets")}
    grant = offer.get("acquisition_scope")
    if grant:
        accepted["acquisition"] = {"gap_ids": list(grant["gap_ids"]), "method": grant["methods"][0],
            "target_ids": [], "expected_change": "Resolve the open gap from the authorized external source."}
    reason = "Mistook new work for an old review"
    prefix = [(json.dumps({"action":"STOP", "reason":reason}), "stop", 10)] if format_first else []
    sent = install_sender(monkeypatch, *prefix,
        (json.dumps({"action":"stop", "reason":reason}), "stop", 10),
        (json.dumps({**accepted, "reason":"Select the actual admissible new work"}), "stop", 20))
    from edara.framework.providers import live
    sender = live.send_raw
    async def spaced(prepared, profile):
        reply = await sender(prepared, profile)
        clock.advance()
        return reply
    monkeypatch.setattr(live, "send_raw", spaced)
    calls = AsyncCalls(repo)
    result = turn(repo, calls)
    assert result["decision"]["draft"]["action"] == "dispatch"
    assert len(sent) == 2 + int(format_first)
    assert "policy_selection_feedback" in str(sent[-1].body)
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM consumption WHERE run_id=?", (repo.run_id,)).fetchone()[0] == len(sent)
    before = calls.rows()
    assert turn(repo, calls, resume=True)["decision"] == result["decision"]
    assert calls.rows() == before and len(sent) == 2 + int(format_first)


def test_two_substantive_revisions_of_one_candidate_then_independent_resolution(tmp_path, monkeypatch):
    repo = loop_run(tmp_path, "proposal_candidate_revision")
    calls = AsyncCalls(repo)
    worker = ProposalFakeModel._science_worker
    injected = set()
    unit = "The independent subject is the analysis unit; repeated measurements are clustered within subject."
    key = "analysis-unit-ambiguity"
    def answer(messages):
        name, draft = worker(messages)
        if name != "ProposalDraft": return name, draft
        prompt, context, _ = visible(messages)
        package = context["package"]
        if prompt["work_kind"] == "revise_candidate" and key in draft["revision"]["finding_keys"]:
            # A separate, concrete author change follows the independent second objection.
            draft["candidate"]["scope"].append(unit)
            draft["revision"]["changed_locations"] = ["candidate.scope"]
            draft["revision"]["expected_resolution"] = "Define the independent unit and preserve within-subject clustering."
        if prompt["work_kind"] == "check_candidate" and package["review_phase"] == "initial":
            value = draft["assessment"]
            candidates = [r for r in context["artifacts"] if r["artifact_id"] == value["candidate_id"]]
            candidate = candidates[0]
            if key in {f["key"] for f in package["review_findings"]} and unit in candidate["data"]["scope"]:
                value["findings"] = [f for f in value["findings"] if f["key"] != key]
                value["resolved_finding_keys"] = list(dict.fromkeys([*value["resolved_finding_keys"], key]))
                value["resolution_evidence"] = list(dict.fromkeys([*value["resolution_evidence"], candidate["artifact_id"]]))
            elif candidate["version"] == 2 and not value["findings"] and not injected:
                injected.add(candidate["subject_id"])
                value["findings"].append({"key":key, "artifact_id":candidate["artifact_id"], "locations":["candidate.scope"],
                    "reason":"The eligible population is now bounded, but the independent analysis unit is unspecified.",
                    "required_change":"Specify the independent subject and how repeated observations stay clustered.",
                    "criterion_id":"dat-01", "blocking":True, "required_action":"revise"})
        # The blind challenge must independently recognize the same concrete fix.
        if prompt["work_kind"] == "check_candidate" and package["review_phase"] == "challenge" and key in {f["key"] for f in package["review_findings"]}:
            value = draft["assessment"]
            candidate = next(r for r in context["artifacts"] if r["artifact_id"] == value["candidate_id"])
            assert unit in candidate["data"]["scope"]
            value["findings"] = [f for f in value["findings"] if f["key"] != key]
            value["resolved_finding_keys"] = list(dict.fromkeys([*value["resolved_finding_keys"], key]))
            value["resolution_evidence"] = list(dict.fromkeys([*value["resolution_evidence"], candidate["artifact_id"]]))
        return name, draft
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(answer))
    output = asyncio.run(run(repo, calls))
    assert not output["observation"]["blocked_task_ids"], output.get("failures")
    assert injected
    assert sum(t.work_kind == "revise_candidate" and t.subject_id in injected for t in repo.tasks()) == 2
    proposal = repo.observe().research[0]["proposal"]
    assert proposal["manifest"]["status"] == "accepted"
    assert any(r["kind"] == "assessment_challenge" and key in r["data"]["resolved_finding_keys"] for r in proposal["artifacts"])


def test_repeat_illegal_policy_choice_cannot_spend_another_correction(tmp_path, monkeypatch):
    from test_live_execution import live_workspace, install_sender
    from test_live_policy_runtime import turn
    repo, _, _ = live_workspace(tmp_path, monkeypatch, review_loop=True)
    sent = install_sender(monkeypatch,
        (json.dumps({"action":"stop", "reason":"Wrong stop"}), "stop", 10),
        (json.dumps({"action":"stop", "reason":"Same stop with new wording"}), "stop", 10))
    with pytest.raises(FrameworkError) as error: turn(repo, AsyncCalls(repo))
    assert error.value.code == "policy_no_progress" and len(sent) == 2
    assert not repo.observe().stopped


@pytest.mark.parametrize("kind,field,missing", [("compare_candidates","comparison","reasons"), ("review_proposal","review","rubrics")])
def test_comparison_and_final_review_resubmission_share_the_same_graph(tmp_path, monkeypatch, kind, field, missing):
    repo = loop_run(tmp_path)
    worker = ProposalFakeModel._science_worker
    failed = []
    def answer(messages):
        name, draft = worker(messages)
        if name == "ProposalDraft":
            prompt, context, _ = visible(messages)
            if prompt["work_kind"] == kind and not failed:
                failed.append(context["package"]["task_id"])
                del draft[field][missing]
        return name, draft
    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(answer))
    async def hook(boundary, task_id):
        task = repo.task(task_id)
        if boundary == "after_science_commit" and task.correction_of:
            assert task.correction_of == failed[0] and task.work_kind == kind
            package = repo.package(task)
            assert package.review_submission_feedback["original_payload"][field].get(missing) is None
            assert repo.receipt(task_id).status == "recorded"
            view = repo.observe().research[0]["proposal"]
            assert view["review_submission_feedback"][0]["status"] == "handled"
            assert any(a.get("challenge_of") for action in repo.legal_actions(repo.observe()) for a in action.get("assignments", ()))
            raise BoundaryReached()
    with pytest.raises(BoundaryReached): asyncio.run(run(repo, AsyncCalls(repo), hooks=hook))


def test_finding_locations_must_resolve_to_actual_fields():
    from edara.framework.domain.proposal import ReviewFinding
    from edara.framework.design.rules import validate_finding_locations
    finding = ReviewFinding(key="unit", artifact_id="candidate", locations=("scope",),
        reason="Unit unspecified", required_change="Define independent unit")
    records = {"candidate":{"kind":"candidate", "data":{"scope":["eligible subjects"]}}}
    validate_finding_locations((finding,), records)
    with pytest.raises(FrameworkError) as invalid:
        validate_finding_locations((finding.model_copy(update={"locations":("scope.nonexistent",)}),), records)
    assert invalid.value.code == "unactionable_review"


def test_reordered_review_wording_cannot_refresh_correction_identity(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from test_research_progress import seed
    from edara.framework.storage import review_corrections
    repo = loop_run(tmp_path)
    first = seed(repo, label="original", location="scope")
    second = seed(repo, label="renamed opinion", location="candidate.scope")
    package = SimpleNamespace(evidence_view=SimpleNamespace(artifact_ids=(),counterevidence_ids=()))
    monkeypatch.setattr(review_corrections, "_package", lambda *_:package)
    feedback = {"diagnostics":[{"path":["comparison","reasons"],"code":"missing"}], "rubrics_sha256":"fixed-rubrics"}
    task = repo.root_task().model_copy(update={"target_id":"method", "work_kind":"compare_candidates", "input_artifact_ids":first})
    with repo.workspace.connection() as db:
        original = review_corrections._grant_key(repo,db,task,feedback)
        renamed = task.model_copy(update={"input_artifact_ids":tuple(reversed(second))})
        assert review_corrections._grant_key(repo,db,renamed,feedback) == original
        for supplemental in ([], [{"code":"interaction_coverage"}],
                [{"code":"missing"}, {"code":"interaction_coverage"}],
                [{"code":"interaction_coverage"}, {"code":"missing"}]):
            enriched = {**feedback, "structural_diagnostics": supplemental}
            assert review_corrections._grant_key(repo,db,task,enriched) == original
