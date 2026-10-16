"""Policy can consume independently reviewed resolution without ending research."""
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.policy_output import PolicyOutputContract
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.workspace import DecisionDraft
from test_adopted_source_spans import submit_with_context
from test_proposal_storage import proposal_run, decide_recorded, save_policy_response
from test_science_storage import setup_science, reviewed_evidence, authorize, review, finish, add_document, parsed, saved, policy_request


def resolution(repo):
    reviewed_evidence(repo)
    task = authorize(repo, "resolve_gap")
    draft = ScienceDraft(kind="resolve_gap", text="The independently checked evidence establishes condition C.",
        artifact_ids=repo.package(task).eligible_evidence_ids, conclusion="supported", gap_resolved=True)
    submit_with_context(repo, task, draft)
    return tuple(gap["gap_id"] for gap in repo.inspect("gap"))


@pytest.mark.parametrize("proposal", [False, True])
def test_gap_closure_requires_review_and_continues_same_run(tmp_path, proposal):
    repo = proposal_run(tmp_path) if proposal else setup_science(tmp_path)
    gaps = resolution(repo)
    draft = DecisionDraft(action="close_gaps", resolve_gap_ids=gaps, reason="Close only independently verified obligations.")
    with pytest.raises(FrameworkError) as blocked:
        decide_recorded(repo, draft)
    assert blocked.value.code == "illegal_action"
    assert all(g["status"] == "open" for g in repo.inspect("gap"))
    reviewer, assessment = review(repo)
    finish(repo, reviewer, assessment)
    original_reviews = repo.inspect("review")
    observation = repo.observe()
    contract = PolicyOutputContract(repo.legal_actions(observation), observation)
    assert contract.validate({"action": "close_gaps", "resolve_gap_ids": list(gaps), "reason": draft.reason}) == draft
    for invalid in ([], [gaps[0], gaps[0]], ["foreign-gap"]):
        with pytest.raises(FrameworkError):
            contract.validate({"action": "close_gaps", "resolve_gap_ids": invalid, "reason": draft.reason})
    ordinal, before, call = save_policy_response(repo, draft)
    decision = repo.decide(ordinal, draft, before, call)
    assert repo.decide(ordinal, draft, before, call) == decision
    after = repo.observe()
    assert not after.stopped and not after.paused and decision.task_ids == ()
    assert any(event.kind == "control" and event.reference.endswith(":gaps-closed") for event in after.events)
    assert all(g["status"] == "resolved" and g["resolution_id"] for g in repo.inspect("gap"))
    assert repo.inspect("review") == original_reviews
    assert not any(a["action"] == "close_gaps" for a in repo.legal_actions(after))
    # A later design objection can arrive without a source-version change.
    # The still-current resolution for old closed gaps must not block it.
    view = {**after.research[0], "no_progress": 9,
            "gaps": [*after.research[0]["gaps"], {"gap_id": "new-design-gap", "status": "open",
                "needed_fact": "A distinct newly raised design obligation"}]}
    new_problem = after.model_copy(update={"research": (view,)})
    assert any(a.get("work_kind") == "resolve_gap" for a in repo.legal_actions(new_problem))
    author = authorize(repo, "synthesize")
    assert author.run_id == repo.run_id and not repo.observe().stopped


def test_stale_resolution_cannot_close_an_open_gap(tmp_path):
    repo = proposal_run(tmp_path)
    gaps = resolution(repo)
    reviewer, draft = review(repo)
    finish(repo, reviewer, draft)
    close = DecisionDraft(action="close_gaps", resolve_gap_ids=gaps, reason="Use the reviewed evidence version.")
    observed = repo.observe()
    acquire = authorize(repo, "acquire")
    add_document(repo, acquire, parse=parsed(version="changed"))
    finish(repo, acquire)
    assert not repo.observe().research[0]["accepted_resolutions"]
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    call = saved(repo, repo.root_task(), f"stale-close/{ordinal}", close,
        request=policy_request(repo, ordinal, observed))
    decision = repo.decide(ordinal, close, observed, call)
    assert decision.admission_status == "stale" and not decision.task_ids
    assert all(g["status"] == "open" for g in repo.inspect("gap"))
    assert not repo.observe().stopped


def test_closure_binds_resolution_identity_not_only_gap_id(tmp_path):
    repo = proposal_run(tmp_path)
    gaps = resolution(repo)
    reviewer, draft = review(repo)
    finish(repo, reviewer, draft)
    observed = repo.observe()
    view = dict(observed.research[0])
    view["accepted_resolutions"] = [{**value, "artifact_id": "prior-resolution-version"}
                                   for value in view["accepted_resolutions"]]
    prior = observed.model_copy(update={"research": (view,)})
    with repo.workspace.connection() as db:
        ordinal = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (repo.run_id,)).fetchone()[0]
    close = DecisionDraft(action="close_gaps", resolve_gap_ids=gaps, reason="Use the resolution seen by Policy.")
    call = saved(repo, repo.root_task(), f"prior-resolution/{ordinal}", close,
        request=policy_request(repo, ordinal, prior))
    decision = repo.decide(ordinal, close, prior, call)
    assert decision.admission_status == "stale" and not decision.task_ids
    assert all(g["status"] == "open" for g in repo.inspect("gap"))
