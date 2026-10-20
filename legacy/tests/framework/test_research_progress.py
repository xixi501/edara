"""Scientific revision admission retains history without resetting accounting."""
from copy import deepcopy
import asyncio
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import Quote
from edara.framework.storage.research_progress import (
    KEY, VERSION, action_binding, progress_view, record, reserve, revision_allowed,
    revision_history,
)
from edara.framework.storage.workspace import Workspace, dump
from test_proposal_storage import proposal_run


def seed(repo, *, label="original", scope="condition C", location="scope"):
    """Storage fixtures isolate admission from model quality or execution."""
    root = repo.root_task().model_copy(update={"target_id": "method", "subject_id": repo.run_id + ":candidate:0"})
    with repo.workspace.transaction() as db:
        atom = repo._put_artifact(db, root, "atom", {"key": label, "mechanism": "adaptive selection",
            "conditions": ["C"], "effect": "positive", "limitations": [], "span_ids": []}, ())
        statement = repo._put_artifact(db, root, "statement", {"key": label, "statement": "C was observed",
            "conditions": ["C"], "limitations": [], "span_ids": []}, ())
        candidate = repo._put_proposal(db, root, "candidate", {"title": label, "mechanism": "adaptive selection",
            "scope": [scope], "material_uses": [{"key": label, "atom_id": atom, "evidence_ids": [statement],
                "target_context": ["C"], "adaptation": "restrict eligibility", "claim": "test improvement"}]})
        review = repo._put_proposal(db, root, "assessment", {"candidate_id": candidate, "obligations": [], "findings": [{
            "key": label, "artifact_id": candidate, "criterion_id": "prb-01", "locations": [location],
            "reason": label, "required_change": label, "blocking": True, "required_action": "revise"}]})
    return candidate, review


def view(repo):
    with repo.workspace.connection() as db:
        return {"revision_progress": progress_view(repo, db, "method", repo._evidence_view(db, "method")),
                "candidate_revision_used": False, "proposal_revision_used": False}


def task(repo, inputs, suffix, *, kind="revise_candidate"):
    with repo.workspace.transaction() as db:
        goal = repo._goal(db, "method")
        result = repo.root_task().model_copy(update={"task_id": repo.run_id + ":revision:" + suffix,
            "package_id": repo.run_id + ":revision:" + suffix + ":package",
            "target_id": "method", "subject_id": repo.run_id + ":candidate:0", "role": "design",
            "work_kind": kind, "goal_lineage_id": goal["lineage_id"],
            "input_artifact_ids": inputs})
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (repo.run_id, result.task_id, dump(result)))
    return result


def test_new_scientific_versions_allow_multiple_revisions_without_old_table_changes(tmp_path):
    repo = proposal_run(tmp_path)
    identity = deepcopy(repo.workspace.identity)
    first = seed(repo)
    first_task = task(repo, first, "first")
    before = view(repo)
    # Policy restores observations from JSON before admitting source tasks.
    # An unchanged progress view must compare equal across that boundary.
    assert json.loads(json.dumps(before)) == before
    with repo.workspace.transaction() as db:
        reserve(repo, db, first_task, before)
        record(repo, db, first_task, {"new_ids": ["fixture-first-result"], "resolution_status": "awaiting_independent_review"})
    second = seed(repo, label="different IDs", scope="measured C in eligible population")
    second_task = task(repo, second, "second")
    assert revision_allowed(view(repo), "revise_candidate", second)
    with repo.workspace.transaction() as db:
        reserve(repo, db, second_task, view(repo))
        assert len(revision_history(repo, db, second_task.goal_lineage_id)) == 2
        assert db.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 0
    assert Workspace(repo.workspace.root).identity == identity
    assert len(view(repo)["revision_progress"]["attempts"]) == 2


def test_renaming_versions_titles_findings_and_material_labels_does_not_reset_work(tmp_path):
    repo = proposal_run(tmp_path)
    first = seed(repo)
    work = task(repo, first, "first")
    original = view(repo)
    with repo.workspace.transaction() as db:
        reserve(repo, db, work, original)
    renamed = seed(repo, label="entirely new labels and reviewer wording")
    current = view(repo)
    assert first != renamed
    assert action_binding(original["revision_progress"], "revise_candidate", first)[1] == action_binding(
        current["revision_progress"], "revise_candidate", renamed)[1]
    assert not revision_allowed(current, "revise_candidate", renamed)


def test_admission_rechecks_a_stale_menu_and_does_not_admit_duplicate_work(tmp_path):
    repo = proposal_run(tmp_path)
    inputs = seed(repo)
    stale = view(repo)
    first, second = task(repo, inputs, "one"), task(repo, inputs, "two")
    with repo.workspace.transaction() as db:
        reserve(repo, db, first, stale)
    with pytest.raises(FrameworkError, match="admitted after") as error:
        with repo.workspace.transaction() as db:
            reserve(repo, db, second, stale)
    assert error.value.code == "revision_no_progress"
    assert len(view(repo)["revision_progress"]["attempts"]) == 1


def test_qualified_field_paths_do_not_refresh_the_same_scientific_work(tmp_path):
    repo = proposal_run(tmp_path)
    first = seed(repo, location="scope")
    work = task(repo, first, "original")
    with repo.workspace.transaction() as db:
        reserve(repo, db, work, view(repo))
    qualified = seed(repo, label="renamed", location="candidate.scope")
    assert not revision_allowed(view(repo), "revise_candidate", qualified)


def test_historical_qualified_admission_is_read_only_and_still_blocks_repeat(tmp_path):
    from edara.framework.storage.science_sources import digest
    repo = proposal_run(tmp_path)
    inputs = seed(repo)
    first = task(repo, inputs, "old-qualified")
    snapshot = view(repo)
    admission, _ = action_binding(snapshot["revision_progress"], "revise_candidate", inputs)
    admission["obligations"][0]["locations"] = [["candidate", "scope"]]
    encoded = dump(admission)
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO research_revisions VALUES (?,?,?,?,?,?,NULL)",
            (repo.run_id, first.task_id, snapshot["revision_progress"]["lineage_id"], "candidate", digest(admission), encoded))
    assert not revision_allowed(view(repo), "revise_candidate", inputs)
    repeat = task(repo, inputs, "stale-menu")
    with pytest.raises(FrameworkError) as denied:
        with repo.workspace.transaction() as db: reserve(repo, db, repeat, snapshot)
    assert denied.value.code == "revision_no_progress"
    with repo.workspace.connection() as db:
        assert db.execute("SELECT admission FROM research_revisions WHERE task_id=?", (first.task_id,)).fetchone()[0] == encoded


def test_new_run_same_original_science_inherits_attempt_and_cannot_refresh_it(tmp_path):
    repo = proposal_run(tmp_path)
    first = seed(repo)
    work = task(repo, first, "one")
    with repo.workspace.transaction() as db:
        reserve(repo, db, work, view(repo))
        db.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (repo.run_id,))
    next_run = repo.workspace.create_run("proposal_supported", "proposal")
    second = seed(next_run, label="another run's labels")
    old, new = view(repo)["revision_progress"], view(next_run)["revision_progress"]
    assert old["lineage_id"] == new["lineage_id"]
    assert old["attempts"] == new["attempts"]
    assert not revision_allowed(view(next_run), "revise_candidate", second)
    changed = seed(next_run, scope="a new scientifically bounded scope")
    assert revision_allowed(view(next_run), "revise_candidate", changed)


def test_active_run_cannot_be_shadowed_and_creation_rolls_back_database(tmp_path):
    repo = proposal_run(tmp_path)
    with pytest.raises(FrameworkError) as error:
        repo.workspace.create_run("proposal_supported", "proposal")
    assert error.value.code == "research_lineage_active"
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM proposal_goals").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM research_run_bindings").fetchone()[0] == 1


def test_budget_scopes_calls_and_unknown_holds_are_untouched(tmp_path):
    repo = proposal_run(tmp_path)
    inputs = seed(repo)
    work = task(repo, inputs, "limited")
    # A pending unknown result is still owned by the ordinary resource ledger;
    # a scientific work admission neither replays it nor releases its reserve.
    from edara.framework.storage.resources import ResourceLedger
    ledger = ResourceLedger(repo)
    ledger.prepare("prior-unknown", repo.root_task(), {"fixture": "no transport"}, Quote(cost_bound_microusd=51))
    assert ledger.claim("prior-unknown").status == "granted"
    before = ledger.rows()
    with repo.workspace.transaction() as db:
        scope_before = [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]
        reserve(repo, db, work, view(repo))
        scope_after = [tuple(row) for row in db.execute("SELECT * FROM scopes ORDER BY scope_id")]
    assert scope_before == scope_after
    assert ledger.rows() == before
    assert ledger.claim("prior-unknown").status == "unknown"
    assert repo.task(work.task_id).resources == work.resources


def test_legacy_status_does_not_install_extension_and_legacy_history_stays_readable(tmp_path, monkeypatch):
    workspace = Workspace.create(tmp_path / "plain")
    with workspace.connection() as db:
        assert db.execute("SELECT value FROM metadata WHERE key=?", (KEY,)).fetchone() is None
    Workspace(workspace.root)
    with workspace.connection() as db:
        assert db.execute("SELECT value FROM metadata WHERE key=?", (KEY,)).fetchone() is None
    repo = proposal_run(tmp_path / "proposal")
    inputs = seed(repo)
    work = task(repo, inputs, "old")
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO proposal_revisions VALUES (?,?,?,?,?)",
            (repo.run_id, work.goal_lineage_id, "candidate", work.task_id, dump({"status": "authorized"})))
        package = repo._make_proposal_package(db, work)
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, work.package_id, work.task_id, dump(package)))
        original = list(db.execute("SELECT * FROM proposal_revisions"))[0]
        history = revision_history(repo, db, work.goal_lineage_id)
        assert len(history) == 1 and history[0]["task_id"] == work.task_id
        assert tuple(db.execute("SELECT * FROM proposal_revisions").fetchone()) == tuple(original)
        assert db.execute("SELECT value FROM metadata WHERE key=?", (KEY,)).fetchone()[0] == VERSION
    from edara.framework.domain.proposal import ProposalTaskPackage
    def reject_new_validator(*args, **kwargs):
        raise AssertionError("New package validators must not interpret historical contracts")
    monkeypatch.setattr(ProposalTaskPackage, "model_validate_json", reject_new_validator)
    assert not revision_allowed(view(repo), "revise_candidate", inputs)


@pytest.mark.parametrize("alias", ["scope[0]", "/scope/0"])
def test_equivalent_finding_paths_do_not_create_new_work(tmp_path, alias):
    repo = proposal_run(tmp_path)
    first = seed(repo, location="scope.0")
    work = task(repo, first, "one")
    with repo.workspace.transaction() as db:
        reserve(repo, db, work, view(repo))
    renamed = seed(repo, label="new finding", location=alias)
    assert not revision_allowed(view(repo), "revise_candidate", renamed)


def test_explicit_predecessor_import_preserves_isolated_paused_history(tmp_path, monkeypatch):
    import edara.framework.storage.research_progress as progress
    from edara.framework.storage.proposal_repository import create_proposal_run
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign("proposal", 100000)
    workspace.configure_account("fake")
    with monkeypatch.context() as legacy:
        legacy.setattr(progress, "bind", lambda *args, **kwargs: None)
        paused = workspace.create_run("proposal_supported", "proposal")
        stopped = workspace.create_run("proposal_supported", "proposal")
        from edara.framework.storage.resources import ResourceLedger
        old_ledger = ResourceLedger(paused)
        old_ledger.prepare("old-prepared", paused.root_task(), {"pending": "original"})
        with workspace.transaction() as db:
            db.execute("UPDATE runs SET paused=1 WHERE run_id=?", (paused.run_id,))
            db.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (stopped.run_id,))
            original = [tuple(row) for row in db.execute("SELECT * FROM runs ORDER BY run_id")]
    with pytest.raises(FrameworkError) as missing:
        workspace.create_run("proposal_supported", "proposal")
    assert missing.value.code == "research_predecessor_required"
    current = create_proposal_run(workspace, "proposal_supported", "proposal", predecessor_run_id=stopped.run_id)
    with pytest.raises(FrameworkError) as historical:
        paused.pause(False)
    assert historical.value.code == "historical_run"
    with pytest.raises(FrameworkError, match="Historical research"):
        old_ledger.claim("old-prepared")
    with pytest.raises(FrameworkError, match="Historical research"):
        old_ledger.prepare("new-historical-operation", paused.root_task(), {})
    assert old_ledger.row("old-prepared")["send_count"] == 0
    with workspace.transaction() as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM runs WHERE run_id<>? ORDER BY run_id", (current.run_id,))] == original
        kinds = {row["run_id"]: row["binding_kind"] for row in db.execute("SELECT * FROM research_run_bindings")}
        assert kinds == {paused.run_id: "historical", stopped.run_id: "historical", current.run_id: "current"}
        assert {row[0] for row in db.execute("SELECT predecessor_run_id FROM research_run_bindings")} == {stopped.run_id}
        assert db.execute("SELECT COUNT(*) FROM operations WHERE operation_id='new-historical-operation'").fetchone()[0] == 0
        db.execute("UPDATE runs SET paused=1 WHERE run_id=?", (current.run_id,))
    with pytest.raises(FrameworkError) as active:
        create_proposal_run(workspace, "proposal_supported", "proposal", predecessor_run_id=stopped.run_id)
    assert active.value.code == "research_lineage_active"


def test_policy_admits_two_distinct_linked_repairs_and_reviewer_closes_both(tmp_path, monkeypatch):
    from edara.framework.providers.proposal_fake import ProposalFakeModel, _records
    from edara.framework.providers.science_fake import visible
    from edara.framework.runtime.host import run
    from edara.framework.storage.async_calls import AsyncCalls
    original = ProposalFakeModel._science_worker
    calibration = "Declare training-only calibration before measuring the held-out contrast."

    def worker(messages):
        name, draft = original(messages)
        if name != "ProposalDraft":
            return name, draft
        prompt, context, tools = visible(messages)
        records = _records(context, tools)
        methods = [r for r in records if r["kind"] == "method" and r.get("current", True)]
        method = methods[-1] if methods else None
        if draft["kind"] == "review_proposal" and method and not draft["review"]["findings"] and calibration not in method["data"]["preparation"]:
            draft["review"]["findings"] = [{"key": "calibration", "artifact_id": method["artifact_id"],
                "locations": ["preparation"], "criterion_id": "res-02", "blocking": True,
                "reason": "The second independent review identifies a concrete missing calibration step.",
                "required_change": calibration}]
            for rubric in draft["review"]["rubrics"]:
                if rubric["criterion_id"] == "res-02":
                    rubric["rating"] = "major_gap"
        if draft["kind"] == "revise_proposal" and method and "training observations only" in method["data"]["information_boundary"]:
            draft["method"]["preparation"].append(calibration)
            draft["revision"]["changed_locations"] = ["method.preparation"]
        return name, draft

    monkeypatch.setattr(ProposalFakeModel, "_science_worker", staticmethod(worker))
    repo = proposal_run(tmp_path, "proposal_linked_repair")
    calls = AsyncCalls(repo)
    result = asyncio.run(run(repo, calls))
    assert not result.get("failures"), result.get("failures")
    assert result["observation"]["stopped"]
    assert result["observation"]["research"][0]["proposal"]["manifest"]["status"] == "accepted"
    assert len(repo.inspect("revision")) == 2
    reviews = [r for r in repo.inspect("proposal") if r["kind"] == "proposal_review"]
    assert len(reviews) == 3
    assert {f["key"] for f in reviews[0]["data"]["findings"]} <= set(reviews[-1]["data"]["resolved_finding_keys"])
    assert "calibration" in reviews[-1]["data"]["resolved_finding_keys"]
    with repo.workspace.connection() as db:
        history = revision_history(repo, db, repo._goal(db, "method")["lineage_id"])
        assert len(history) == 2
        assert len({row[0] for row in db.execute("SELECT fingerprint FROM research_revisions")}) == 2
        assert db.execute("SELECT COUNT(*) FROM proposal_revisions").fetchone()[0] == 0


def reviewed_material(repo, condition, label):
    """Accepted storage fixtures exercise projection; no model/transport runs."""
    root = repo.root_task().model_copy(update={"target_id": "method"})
    with repo.workspace.transaction() as db:
        atom = repo._put_artifact(db, root, "atom", {"key": label, "mechanism": label,
            "conditions": [condition], "effect": "observed", "limitations": [], "span_ids": []}, ())
        statement = repo._put_artifact(db, root, "statement", {"key": label, "statement": label,
            "conditions": [condition], "limitations": [], "span_ids": []}, ())
        relation = repo._put_artifact(db, root, "relation", {"atom_id": atom, "statement_id": statement,
            "relation": "supports", "reason": label, "conditions": [condition],
            "target_id": "method", "question_revision": 1}, ())
        for identity in (atom, statement, relation):
            review_id = "accepted:" + identity
            db.execute("INSERT INTO science_reviews VALUES (?,?,?,?,?)", (repo.run_id, review_id,
                identity, root.task_id, dump({"review_id": review_id, "verdict": "accepted"})))
    return atom, statement, relation


def linked_repair_inputs(repo):
    candidate, _ = seed(repo)
    related = reviewed_material(repo, "C", "related evidence A")
    unrelated = reviewed_material(repo, "D", "unrelated evidence B")
    root = repo.root_task().model_copy(update={"target_id": "method", "subject_id": "method:proposal"})
    with repo.workspace.transaction() as db:
        method = repo._put_proposal(db, root, "method", {"candidate_id": candidate,
            "definition": "Fixed comparison", "preparation": ["Missing calibration detail"]})
        plan = repo._put_proposal(db, root, "plan", {"candidate_id": candidate, "method_id": method,
            "parameters": ["fixed"], "data_uses": ["training data"]})
        review = repo._put_proposal(db, root, "proposal_review", {"candidate_id": candidate,
            "method_id": method, "plan_id": plan, "findings": [{"key": "calibration", "artifact_id": method,
            "criterion_id": "res-02", "locations": ["preparation"], "blocking": True,
            "reason": "Specify calibration", "required_change": "Record calibration before testing"}]})
    return (candidate, method, plan, review), related, unrelated


@pytest.mark.parametrize("history_kind", ["legacy", "current"])
def test_linked_repair_reuses_actual_evidence_projection_across_runs(tmp_path, history_kind):
    repo = proposal_run(tmp_path)
    inputs, related, unrelated = linked_repair_inputs(repo)
    old_task = task(repo, inputs, "old-linked", kind="revise_proposal")
    with repo.workspace.transaction() as db:
        package = repo._make_proposal_package(db, old_task)
        assert set(related) <= set(package.evidence_view.artifact_ids)
        assert not set(unrelated) & set(package.evidence_view.artifact_ids)
        assert set(unrelated) <= set(repo._evidence_view(db, "method").artifact_ids)
        db.execute("INSERT INTO packages VALUES (?,?,?,?)", (repo.run_id, old_task.package_id, old_task.task_id, dump(package)))
        if history_kind == "legacy":
            db.execute("INSERT INTO proposal_revisions VALUES (?,?,?,?,?)", (repo.run_id,
                old_task.goal_lineage_id, "proposal", old_task.task_id, dump({"status": "authorized"})))
        else:
            reserve(repo, db, old_task, view(repo))
        db.execute("UPDATE runs SET stopped=1 WHERE run_id=?", (repo.run_id,))
    current = repo.workspace.create_run("proposal_supported", "proposal")
    current_inputs, _, _ = linked_repair_inputs(current)
    reviewed_material(current, "E", "yet another unrelated report")
    progress = view(current)
    _, fingerprint = action_binding(progress["revision_progress"], "revise_proposal", current_inputs)
    assert fingerprint == progress["revision_progress"]["attempts"][0]["fingerprint"]
    assert not revision_allowed(progress, "revise_proposal", current_inputs)
    repeated = task(current, current_inputs, "repeated-linked", kind="revise_proposal")
    with pytest.raises(FrameworkError) as denied:
        with current.workspace.transaction() as db:
            reserve(current, db, repeated, progress)
    assert denied.value.code == "revision_no_progress"
    reviewed_material(current, "C", "new relevant independent evidence")
    assert revision_allowed(view(current), "revise_proposal", current_inputs)
    with current.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 0
