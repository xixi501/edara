from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import transaction
from edara.framework.experiments import responsibility
from edara.framework.policy import tree_store
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.author_contract import idea_output_schema
from edara.framework.policy.program_schedule import next_program_obligation
from edara.framework.policy.tree_engine import build_world_state_summary, compute_stage_dependency_digest
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.idea_portfolio import (
    IdeaPortfolioConfig,
    FakeIdeaPortfolioClient,
    build_packet,
    create_or_reuse,
    get,
    heuristic_review,
    latest_for_candidates,
    project_status,
    require_current,
    validate_output,
)
from edara.framework.bench.idea_portfolio_report import build_report
from edara.framework.research.service import ResearchService
from edara.framework.research.store import digest
from edara.framework.storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from edara.framework.ui.current import snapshot
from tests.framework.test_research_versions import (
    approve,
    idea_request,
    promotion,
    research,
)
from tests.framework.experiment_fixture import make_version


def authorize(db, _unused=None, key="authorize-experiments"):
    with execution_scope(
        db,
        kind="research_response",
        source="human",
        actor="fixture-user",
        config={"mode": "local"},
        budget_microusd=0,
    ) as execution:
        mandate = responsibility.read_mandate(db.conn)
        allowed_actions = list(dict.fromkeys([*mandate.get("allowed_actions", ()), *responsibility.EXPERIMENT_ACTIONS]))
        allowed_kinds = list(dict.fromkeys([*mandate.get("allowed_artifact_kinds", ()), *responsibility.EXPERIMENT_KINDS]))
        with transaction(db.conn):
            return responsibility.save_mandate(
                db.conn,
                {
                    "active": True,
                    "authorization_scope": "full_research",
                    "target_stage": "experiment_plan",
                    "candidate_target": mandate.get("candidate_target", 3),
                    "candidate_max": mandate.get("candidate_max", 3),
                    "stagnation_limit": mandate.get("stagnation_limit", 5),
                    "allowed_actions": allowed_actions,
                    "allowed_artifact_kinds": allowed_kinds,
                    "scientific_caps": mandate.get("scientific_caps", {}),
                    "require_supplementary_search": mandate.get("require_supplementary_search", False),
                    "topic_contract_version": mandate["topic_contract_version"],
                    **({"evidence_search_policy": mandate["evidence_search_policy"]} if "evidence_search_policy" in mandate else {}),
                    **({"idea_portfolio": mandate["idea_portfolio"]} if "idea_portfolio" in mandate else {}),
                },
                mandate["mandate_version"],
                job_id=execution["execution_id"],
            )


class _LocalPortfolioDispatcher:
    def __init__(self, db, service, contract, _unused=None, *, portfolio_reviewer, portfolio_reviewer_descriptor, p2_clients=None):
        self.db = db
        self.service = service
        self.contract = contract
        self.portfolio_reviewer = portfolio_reviewer
        self.portfolio_reviewer_descriptor = portfolio_reviewer_descriptor
        self.p2_clients = p2_clients or {}

    def dispatch(self, decision, *, key):
        action = decision["action"]
        mandate = responsibility.read_mandate(self.db.conn)
        if action == "review_portfolio":
            candidate_ids = list(decision["parameters"]["candidate_version_ids"])
            reused = latest_for_candidates(self.db.conn, candidate_ids)
            if reused is not None:
                try:
                    reused = require_current(self.db.conn, self.service, reused["portfolio_id"])
                except FrameworkError:
                    reused = None
            if reused is not None:
                return {"status": "done", "portfolio_id": reused["portfolio_id"], "receipt": reused["receipt"]}
            packet = build_packet(self.db.conn, self.service, mandate, self.service.snapshot()["artifacts"])
            job = start_job(
                self.db,
                kind="policy_review_portfolio",
                phase="policy_actions",
                payload={"step_id": key, "decision": decision},
                action_budget_microusd=1000,
            )
            try:
                prompt_packet = {
                    key_name: value
                    for key_name, value in packet.items()
                    if key_name != "portfolio_lineage"
                }
                raw = self.portfolio_reviewer.complete_json(
                    "Compare portfolio directions",
                    json.dumps(prompt_packet),
                    job_id=job,
                    kind="policy_review_portfolio",
                )
                output = validate_output(packet, raw)
                saved = create_or_reuse(
                    self.db.conn,
                    research=self.service,
                    packet=packet,
                    output=output,
                    reviewer=self.portfolio_reviewer_descriptor,
                    job_id=job,
                    call_ids=(),
                    cost_microusd=0,
                )
                return {"status": "done", "portfolio_id": saved["portfolio_id"], "receipt": saved["receipt"]}
            except FrameworkError as error:
                with transaction(self.db.conn):
                    self.db.conn.execute(
                        "UPDATE jobs SET status='failed', error=? WHERE job_id=?",
                        (str(error), job),
                    )
                raise
        if action == "select_candidate":
            portfolio_id = decision["parameters"]["portfolio_id"]
            portfolio = require_current(self.db.conn, self.service, portfolio_id)
            winner = decision["target_version"]
            if portfolio["receipt"]["winner_version_id"] != winner:
                raise FrameworkError("idea_portfolio_frontier_mismatch", "Selected candidate must match deterministic frontier winner")
            job = start_job(
                self.db,
                kind="policy_select_candidate",
                phase="policy_actions",
                payload={"step_id": key, "decision": decision},
                action_budget_microusd=0,
            )
            ver = self.service.get_version(winner)
            command = promotion(self.service, ver, key=key)
            if decision.get("expected_selection_revision") is not None:
                command = command.model_copy(
                    update={"expected_selection_revision": decision["expected_selection_revision"]}
                )
            receipt = self.service.promote(command)
            with transaction(self.db.conn):
                self.db.conn.execute(
                    "UPDATE jobs SET status='done' WHERE job_id=?",
                    (job,),
                )
            if tree_store.tree_enabled(self.db.conn):
                br = tree_store.branch_for_version(self.db.conn, winner)
                if br:
                    br_id = br["branch_id"]
                    cur = tree_store.current_cursor(self.db.conn)
                    RuntimeService(self.db.conn).update_tree_cursor(
                        br["execution_id"],
                        active_branch_id=br_id,
                        tree_status="active",
                        branch_states={**(cur.get("states") or {}), br_id: "active"},
                    )
            return {"status": "done", "idea_portfolio": portfolio, "version_id": winner, **receipt}
        if action == "author_artifact" and decision.get("artifact_kind") == "method":
            parent = decision["parent_versions"][0]
            packet = {"upstream": [self.service.get_version(parent)], "evidence": self.service.get_version(parent).get("evidence", [])}
            authored = self.p2_clients["method"].complete_json("Author method", json.dumps(packet), job_id=key, kind="policy_author_method")
            ver = make_version(self.service, self.contract, "method", authored, [parent], artifact="method-portfolio")
            return {"status": "done", "kind": "method", "version_id": ver["version_id"]}
        raise AssertionError(f"Unsupported local dispatch action: {action}")


CONFIG = {
    "protocol": "idea-portfolio/v1",
    "direction_target": 3,
    "repair_limit_per_lineage": 1,
    "winner_reselection_limit": 1,
    "novelty_floor": 3,
    "actionability_floor": 3,
    "selection_rule": "bottleneck-then-novelty/v1",
}


def _candidates(db, service, contract):
    values = []
    for index, operator in enumerate(("measurement", "boundary_test", "transfer"), 1):
        payload = {
            "title": f"Portfolio candidate {index}",
            "gap_id": "g",
            "operator": operator,
            "mechanism": f"Mechanism {index} changes the declared comparison.",
            "prediction": f"Prediction {index} changes the observable contrast.",
            "falsifier": f"Falsifier {index} leaves the contrast unchanged.",
            "evidence_ids": ["e1", "e2"],
            "mechanism_ids": [],
            "rq_ids": ["rq-1"],
        }
        version = service.create_version(
            idea_request(
                contract,
                artifact=f"idea-{index}",
                key=f"portfolio-create-{index}",
                payload=payload,
            )
        )
        assert approve(db, service, version, key=f"portfolio-review-{index}")[
            "qualification"
        ] == "eligible"
        values.append(service.get_version(version["version_id"]))
    return values


def _configured(research, client=None):
    db, service, contract = research
    RuntimeService(db.conn).initialize()
    mandate = _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio=IdeaPortfolioConfig.model_validate(CONFIG),
    )
    candidates = _candidates(db, service, contract)
    reviewer = client or FakeIdeaPortfolioClient(db)
    dispatcher = _LocalPortfolioDispatcher(
        db,
        service,
        contract,
        None,
        portfolio_reviewer=reviewer,
        portfolio_reviewer_descriptor={
            "reviewer_id": "fixture-idea-portfolio-reviewer",
            "model_family": "fixture-idea-portfolio",
            "config_hash": digest("fixture-idea-portfolio/v1"),
        },
    )
    return db, service, contract, responsibility, mandate, candidates, dispatcher


def _dispatch(db, dispatcher, decision, *, key):
    with execution_scope(
        db,
        kind="idea-portfolio-test",
        budget_microusd=1000,
        config={"mode": "fake", "policy_protocol": "research/v1"},
    ):
        return dispatcher.dispatch(decision, key=key)


def _review_decision(contract, mandate, candidate_ids):
    return {
        "action": "review_portfolio",
        "mandate_version": mandate["mandate_version"],
        "contract_version": contract["version_id"],
        "parent_versions": tuple(candidate_ids),
        "parameters": {"candidate_version_ids": list(candidate_ids)},
    }


def _select_decision(
    contract,
    mandate,
    winner,
    candidate_ids,
    portfolio_id,
    *,
    expected_selection_revision=0,
):
    return {
        "action": "select_candidate",
        "mandate_version": mandate["mandate_version"],
        "contract_version": contract["version_id"],
        "target_version": winner,
        "expected_head": winner,
        "expected_selection_revision": expected_selection_revision,
        "parameters": {"portfolio_id": portfolio_id},
    }


def test_portfolio_is_ready_only_after_three_independent_reviewed_directions(research):
    db, service, contract, science, mandate, candidates, _ = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    assert status["initial_candidate_count"] == 3
    assert status["eligible_count"] == 3
    assert status["review_ready"] is True
    assert status["selection_ready"] is False
    obl = next_program_obligation({"idea_portfolio": status})
    assert obl is not None and obl["action"] == "review_portfolio"
    packet = build_packet(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert set(packet["candidate_mapping"].values()) == {item["version_id"] for item in candidates}


def test_eligible_first_direction_cannot_block_a_new_portfolio_candidate(research):
    db, service, contract = research
    RuntimeService(db.conn).initialize()
    mandate = _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio=IdeaPortfolioConfig.model_validate(CONFIG),
    )
    version = service.create_version(
        idea_request(
            contract,
            artifact="idea-first-direction",
            key="first-direction",
            payload={
                "title": "First eligible direction",
                "gap_id": "g",
                "operator": "measurement",
                "mechanism": "Mechanism one changes the declared comparison.",
                "prediction": "Prediction one changes the observable contrast.",
                "falsifier": "Falsifier one leaves the contrast unchanged.",
                "evidence_ids": ["e1", "e2"],
                "mechanism_ids": [],
                "rq_ids": ["rq-1"],
            },
        )
    )
    assert approve(db, service, version, key="first-direction-review")[
        "qualification"
    ] == "eligible"
    status = project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert status["initial_candidate_count"] == 1
    assert status["coverage_missing"] is True
    obl = next_program_obligation({"idea_portfolio": status})
    assert obl is not None and obl["action"] == "author_artifact" and obl["target"] is None


def test_one_portfolio_review_freezes_receipt_and_controls_selection(research):
    db, service, contract, science, mandate, candidates, dispatcher = _configured(research)
    candidate_ids = [
        item["version_id"]
        for item in project_status(
            db.conn, service, mandate, service.snapshot()["artifacts"]
        )["candidates"]
    ]
    result = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-review",
    )
    receipt = result["receipt"]
    assert receipt["trusted_yield"] == 2
    assert receipt["winner_version_id"] == candidate_ids[0]
    assert receipt["novelty_limited"] is False
    assert db.fetchone(
        "SELECT COUNT(*) n FROM research_commands WHERE kind='idea_portfolio'"
    )["n"] == 1
    selected = _dispatch(
        db,
        dispatcher,
        _select_decision(
            contract,
            mandate,
            receipt["winner_version_id"],
            candidate_ids,
            receipt["portfolio_id"],
        ),
        key="portfolio-select",
    )
    assert selected["idea_portfolio"]["portfolio_id"] == receipt["portfolio_id"]
    assert service.current_selection()["version_id"] == receipt["winner_version_id"]


def test_portfolio_candidate_set_is_order_independent(research):
    db, service, contract, _, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    reversed_ids = list(reversed(candidate_ids))
    result = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, reversed_ids),
        key="portfolio-reversed",
    )
    assert result["receipt"]["candidate_version_ids"] == candidate_ids


def test_portfolio_review_is_reused_without_a_second_model_call(research):
    db, service, contract, _, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    first = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-review-first",
    )
    calls = db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"]
    second = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-review-second",
    )
    assert second["portfolio_id"] == first["portfolio_id"]
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == calls


def test_low_novelty_selects_best_trusted_candidate_and_marks_limit(research):
    def low(packet):
        value = heuristic_review(packet)
        for candidate in value["candidates"]:
            candidate.update(
                problem_reframing=2,
                mechanism_distinctiveness=2,
                nearest_work_contrast=2,
                grounded_information_gain=2,
                decisive_test=3,
                metric=3,
                dependency_path=3,
                falsifier=3,
            )
        return value

    db, service, contract, _, mandate, _, dispatcher = _configured(
        research, client=FakeIdeaPortfolioClient(None, response_factory=low)
    )
    dispatcher.portfolio_reviewer.db = db
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    result = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-low",
    )
    assert result["receipt"]["novelty_limited"] is True
    assert result["receipt"]["winner_version_id"] == candidate_ids[0]


def test_stale_portfolio_cannot_authorize_selection(research):
    db, service, contract, _, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    result = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-review",
    )
    winner = service.get_version(result["receipt"]["winner_version_id"])
    changed = service.create_version(
        idea_request(
            contract,
            artifact=winner["artifact_id"],
            head=winner["version_id"],
            key="portfolio-winner-change",
            payload={**winner["payload"], "title": "Changed after portfolio review"},
        )
    )
    with pytest.raises(FrameworkError) as error:
        require_current(db.conn, service, result["portfolio_id"])
    assert error.value.code == "idea_portfolio_stale"
    with pytest.raises(FrameworkError) as error:
        _dispatch(
            db,
            dispatcher,
            _select_decision(
                contract,
                mandate,
                changed["version_id"],
                [changed["version_id"]],
                result["portfolio_id"],
            ),
            key="portfolio-select-stale",
        )
    assert error.value.code in {
        "idea_portfolio_stale",
        "idea_portfolio_frontier_mismatch",
        "candidate_ineligible",
        "invalid_comparison",
    }


def test_invalidated_winner_requires_a_superseding_receipt_and_new_selection(research):
    db, service, contract, _, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    first_candidates = [item["version_id"] for item in status["candidates"]]
    first = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, first_candidates),
        key="invalidation-review-first",
    )
    first_receipt = first["receipt"]
    _dispatch(
        db,
        dispatcher,
        _select_decision(
            contract,
            mandate,
            first_receipt["winner_version_id"],
            first_candidates,
            first_receipt["portfolio_id"],
        ),
        key="invalidation-select-first",
    )
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    assert status["selected_portfolio_valid"] is True
    assert status["winner_reopen_available"] is True

    old_winner = service.get_version(first_receipt["winner_version_id"])
    revised = service.create_version(
        idea_request(
            contract,
            artifact=old_winner["artifact_id"],
            head=old_winner["version_id"],
            key="invalidation-winner-revision",
            payload={
                **old_winner["payload"],
                "mechanism": "A downstream contradiction changes the causal mechanism.",
            },
        )
    )
    assert approve(
        db,
        service,
        revised,
        key="invalidation-winner-review",
    )["qualification"] == "eligible"
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    second_candidates = [item["version_id"] for item in status["candidates"]]
    assert status["invalidated_portfolio_id"] == first_receipt["portfolio_id"]
    assert status["invalidated_winner_version_id"] == old_winner["version_id"]
    assert status["selected_portfolio_valid"] is False
    assert status["reselect_required"] is True
    assert status["reselect_exhausted"] is False
    assert status["review_ready"] is True
    assert next(
        item for item in status["candidates"]
        if item["version_id"] == revised["version_id"]
    )["portfolio_state"] == "invalidated_winner_lineage"

    second = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, second_candidates),
        key="invalidation-review-second",
    )
    second_receipt = second["receipt"]
    assert second_receipt["supersedes_portfolio_id"] == first_receipt["portfolio_id"]
    assert second_receipt["invalidated_winner_version_id"] == old_winner["version_id"]
    assert second_receipt["invalidation_ref"].startswith(
        "idea-portfolio-invalidation-"
    )
    assert second_receipt["reselect_generation"] == 1
    assert dispatcher.portfolio_reviewer.requests[-1].get("portfolio_lineage") is None
    assert "supersedes_portfolio_id" not in dispatcher.portfolio_reviewer.requests[-1]
    report = build_report(db.path.parent, second_receipt["portfolio_id"])
    assert report["portfolio"]["supersedes_portfolio_id"] == first_receipt["portfolio_id"]
    assert report["portfolio"]["reselect_generation"] == 1

    with pytest.raises(FrameworkError) as error:
        require_current(db.conn, service, first_receipt["portfolio_id"])
    assert error.value.code == "idea_portfolio_stale"
    _dispatch(
        db,
        dispatcher,
        _select_decision(
            contract,
            mandate,
            second_receipt["winner_version_id"],
            second_candidates,
            second_receipt["portfolio_id"],
            expected_selection_revision=1,
        ),
        key="invalidation-select-second",
    )
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    assert status["selected_portfolio_id"] == second_receipt["portfolio_id"]
    assert status["selected_portfolio_valid"] is True
    assert status["winner_reopen_available"] is False


def test_second_winner_invalidation_requests_user_instead_of_reopening_again(research):
    db, service, contract, _, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    first_candidates = [item["version_id"] for item in status["candidates"]]
    first = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, first_candidates),
        key="bounded-review-first",
    )
    _dispatch(
        db,
        dispatcher,
        _select_decision(
            contract,
            mandate,
            first["receipt"]["winner_version_id"],
            first_candidates,
            first["receipt"]["portfolio_id"],
        ),
        key="bounded-select-first",
    )
    old_winner = service.get_version(first["receipt"]["winner_version_id"])
    revised = service.create_version(
        idea_request(
            contract,
            artifact=old_winner["artifact_id"],
            head=old_winner["version_id"],
            key="bounded-winner-revision-first",
            payload={**old_winner["payload"], "prediction": "The first downstream result disagrees."},
        )
    )
    approve(db, service, revised, key="bounded-winner-review-first")
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    second_candidates = [item["version_id"] for item in status["candidates"]]
    second = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, second_candidates),
        key="bounded-review-second",
    )
    _dispatch(
        db,
        dispatcher,
        _select_decision(
            contract,
            mandate,
            second["receipt"]["winner_version_id"],
            second_candidates,
            second["receipt"]["portfolio_id"],
            expected_selection_revision=1,
        ),
        key="bounded-select-second",
    )
    second_winner = service.get_version(second["receipt"]["winner_version_id"])
    second_revision = service.create_version(
        idea_request(
            contract,
            artifact=second_winner["artifact_id"],
            head=second_winner["version_id"],
            key="bounded-winner-revision-second",
            payload={
                **second_winner["payload"],
                "falsifier": "A second downstream result invalidates the selected direction.",
            },
        )
    )
    approve(db, service, second_revision, key="bounded-winner-review-second")
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    assert status["selected_portfolio_valid"] is False
    assert status["reselect_exhausted"] is True
    assert status["review_ready"] is False
    assert status["selection_ready"] is False
    with pytest.raises(FrameworkError) as exc:
        build_packet(db.conn, service, mandate, service.snapshot()["artifacts"])
    assert exc.value.code == "idea_portfolio_reselection_limit"
    assert next_program_obligation({"idea_portfolio": status}) is None


def test_selected_winner_can_use_one_downstream_reopen_after_its_local_repair(research):
    db, service, contract, _, mandate, candidates, dispatcher = _configured(research)
    for index, candidate in enumerate(candidates):
        revised = service.create_version(
            idea_request(
                contract,
                artifact=candidate["artifact_id"],
                head=candidate["version_id"],
                key=f"repaired-before-portfolio-{index}",
                payload={
                    **candidate["payload"],
                    "mechanism": candidate["payload"]["mechanism"] + " Repaired once.",
                },
            )
        )
        approve(
            db,
            service,
            revised,
            key=f"repaired-before-portfolio-review-{index}",
        )
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    assert all(item["repairs_used"] == 1 for item in status["candidates"])
    assert status["review_ready"] is True
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    reviewed = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="repaired-portfolio-review",
    )
    _dispatch(
        db,
        dispatcher,
        _select_decision(
            contract,
            mandate,
            reviewed["receipt"]["winner_version_id"],
            candidate_ids,
            reviewed["receipt"]["portfolio_id"],
        ),
        key="repaired-portfolio-select",
    )
    winner_id = reviewed["receipt"]["winner_version_id"]
    after_status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    assert after_status["selected_portfolio_valid"] is True
    assert after_status["winner_reopen_available"] is True
    assert winner_id not in after_status["repairs_remaining"]
    assert next_program_obligation({"idea_portfolio": after_status}) is None


def test_supported_hard_fail_and_duplicate_group_are_applied_by_receipt(research):
    def hard_fail(packet):
        value = heuristic_review(packet)
        candidates = {item["candidate_ref"]: item for item in value["candidates"]}
        candidates["C"]["hard_fail"] = True
        candidates["C"]["hard_fail_reasons"] = [
            {
                "reason": "The candidate contradicts the supplied bounded observation.",
                "evidence_refs": ["e1"],
                "artifact_refs": ["candidate:C/payload/mechanism"],
            }
        ]
        value["pairings"][0].update(
            relation="duplicate",
            core_difference="No material mechanism difference in the frozen fixture.",
        )
        return value

    db, service, contract, _, mandate, _, dispatcher = _configured(
        research, client=FakeIdeaPortfolioClient(None, response_factory=hard_fail)
    )
    dispatcher.portfolio_reviewer.db = db
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    result = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-hard-fail",
    )
    receipt = result["receipt"]
    assert receipt["scores"][candidate_ids[2]]["trust_pass"] is False
    assert len(receipt["direction_groups"]) == 2
    assert receipt["trusted_yield"] == 1
    assert receipt["winner_version_id"] == candidate_ids[0]


def test_invalid_pairwise_coverage_is_rejected_before_receipt(research):
    db, service, contract, _, mandate, _, _ = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    from edara.framework.research.idea_portfolio import build_packet

    packet = build_packet(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    raw = heuristic_review(packet)
    raw["pairings"] = raw["pairings"][:-1]
    with pytest.raises(FrameworkError) as error:
        validate_output(packet, raw)
    assert error.value.code == "idea_portfolio_output_invalid"


def test_failed_portfolio_review_is_not_offered_for_automatic_resend(research):
    class FailingClient(FakeIdeaPortfolioClient):
        def complete_json(self, system, user, *, job_id, kind):
            super().complete_json(system, user, job_id=job_id, kind=kind)
            raise FrameworkError("fixture_worker_failed", "Fixture review failure")

    db, service, contract, _, mandate, _, dispatcher = _configured(
        research, client=FailingClient(None)
    )
    dispatcher.portfolio_reviewer.db = db
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    with pytest.raises(FrameworkError):
        _dispatch(
            db,
            dispatcher,
            _review_decision(contract, mandate, candidate_ids),
            key="portfolio-failed",
        )
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    assert status["review_ready"] is False
    assert status["review_failure"]["status"] == "failed"
    assert next_program_obligation({"idea_portfolio": status}) is None


def test_read_only_portfolio_report_recomputes_receipt(research, tmp_path):
    db, service, contract, _, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    result = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-report",
    )
    value = build_report(db.path.parent, result["portfolio_id"])
    assert value["portfolio"]["portfolio_id"] == result["portfolio_id"]
    assert value["portfolio"]["trusted_yield"] == 2
    assert all(value["verification"].values())


def test_selection_must_match_deterministic_frontier_winner(research):
    db, service, contract, _, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    reviewed = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-winner-review",
    )
    wrong = next(
        identity
        for identity in candidate_ids
        if identity != reviewed["receipt"]["winner_version_id"]
    )
    with pytest.raises(FrameworkError) as error:
        _dispatch(
            db,
            dispatcher,
            _select_decision(
                contract,
                mandate,
                wrong,
                [wrong],
                reviewed["portfolio_id"],
            ),
            key="portfolio-wrong-winner",
        )
    assert error.value.code == "idea_portfolio_frontier_mismatch"


def test_default_mandate_never_exposes_portfolio_action(research):
    db, _, contract = research
    RuntimeService(db.conn).initialize()
    _ensure_mandate(db.conn, contract["version_id"])
    view = snapshot(db.conn)
    assert view["policy"]["mandate"].get("idea_portfolio") is None
    assert next_program_obligation({"idea_portfolio": None}) is None


def test_portfolio_author_schema_restricts_the_direction_operator():
    packet = {
        "author_contract_version": "idea-evidence/v1",
        "evidence": [{"evidence_id": "e1"}],
        "idea_portfolio": {"allowed_operators": ["measurement"]},
    }
    schema = idea_output_schema(packet)
    assert schema["properties"]["operator"]["enum"] == ["measurement"]


def test_one_repaired_but_ineligible_lineage_does_not_consume_a_direction_slot(research):
    db, service, contract = research
    RuntimeService(db.conn).initialize()
    mandate = _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio=IdeaPortfolioConfig.model_validate(CONFIG),
    )
    candidates = _candidates(db, service, contract)
    first = candidates[0]
    revised = service.create_version(
        idea_request(
            contract,
            artifact=first["artifact_id"],
            head=first["version_id"],
            key="repair-once",
            payload={**first["payload"], "mechanism": "A repaired mechanism statement."},
        )
    )
    assert approve(
        db,
        service,
        revised,
        key="repair-once-review",
        overrides={"grounding": "partial"},
    )["qualification"] == "ineligible"
    status = project_status(
        db.conn,
        service,
        mandate,
        service.snapshot()["artifacts"],
    )
    repaired = next(
        item for item in status["candidates"]
        if item["artifact_id"] == first["artifact_id"]
    )
    assert repaired["repairs_used"] == 1
    assert repaired["qualification"] == "ineligible"
    assert repaired["version_id"] not in status["repairs_remaining"]
    assert status["eligible_count"] == 2
    assert status["review_ready"] is True
    obl = next_program_obligation({"idea_portfolio": status})
    assert obl is not None and obl["action"] == "review_portfolio"


def test_selected_portfolio_direction_reaches_a_reviewed_plan_in_fake_pipeline(research):
    db, service, contract, science, mandate, _, dispatcher = _configured(research)
    status = project_status(
        db.conn, service, mandate, service.snapshot()["artifacts"]
    )
    candidate_ids = [item["version_id"] for item in status["candidates"]]
    reviewed = _dispatch(
        db,
        dispatcher,
        _review_decision(contract, mandate, candidate_ids),
        key="portfolio-e2e-review",
    )
    selected = _dispatch(
        db,
        dispatcher,
        _select_decision(
            contract,
            mandate,
            reviewed["receipt"]["winner_version_id"],
            candidate_ids,
            reviewed["portfolio_id"],
        ),
        key="portfolio-e2e-select",
    )
    method = make_version(
        service,
        contract,
        "method",
        {
            "title": "Measure the selected portfolio direction",
            "steps": ["Measure each independent unit under both conditions."],
            "validation": ["Compare the prespecified unit-level contrast."],
            "required_evidence": ["e1"],
        },
        [selected["version_id"]],
        artifact="method-portfolio",
    )
    assert approve(db, service, method, key="method-portfolio-review")[
        "qualification"
    ] == "eligible"
    proposal = make_version(
        service,
        contract,
        "proposal",
        {
            "title": "A bounded portfolio study",
            "problem": "The selected contrast has not been measured.",
            "gap": "The empirical difference is unknown.",
            "idea": "Measure the selected bounded contrast prospectively.",
            "method": ["Measure independent units under both conditions."],
            "validation": ["Report every declared unit outcome."],
            "rq_coverage": {"rq-1": "direct"},
        },
        [method["version_id"]],
        artifact="proposal-portfolio",
    )
    assert approve(db, service, proposal, key="proposal-portfolio-review")[
        "qualification"
    ] == "eligible"
    authorize(db, key="authorize-portfolio-plan")
    plan_mandate = responsibility.read_mandate(db.conn)
    plan = make_version(
        service,
        contract,
        "experiment_plan",
        {
            "proposal_version_id": proposal["version_id"],
            "mandate_version": plan_mandate["mandate_version"],
            "rq_ids": ["rq-1"],
            "purpose": "feasibility",
            "objective": "Measure the selected prospective contrast.",
            "hypothesis": "The selected contrast changes the outcome.",
            "alternative_explanations": ["A unit imbalance explains the contrast."],
            "conditions": ["baseline", "candidate"],
            "falsification": "No contrast appears across the declared units.",
            "independent_unit": "case",
            "sampling_plan": "Use both declared cases once per condition.",
            "sample_size_rationale": "A bounded feasibility check, not a population estimate.",
            "units": ["case-a", "case-b"],
            "randomization": "Use the disclosed fixed execution order.",
            "seeds": [41],
            "protocol": [
                {
                    "node_id": "contrast",
                    "kind": "compute",
                    "purpose": "Compute the declared paired contrast.",
                }
            ],
            "data": [],
            "analysis": {
                "estimand": "Mean paired contrast over the declared cases.",
                "metrics": ["mean_contrast"],
                "independent_unit": "case",
                "aggregation": "Mean paired difference.",
                "missing_rule": "error",
                "exclusion_rules": [],
                "uncertainty_method": "Report both case outcomes.",
                "interpretation_rules": ["No population-level conclusion follows."],
            },
            "resource_requirements": {
                "backend": "fixture",
                "timeout_seconds": 5,
            },
            "stop_conditions": ["Stop at the declared fixture bound."],
            "decision_rules": ["Malformed output requires technical investigation."],
            "limitations": ["This is a fixed-provider feasibility fixture."],
        },
        [proposal["version_id"]],
        artifact="plan-portfolio",
    )
    approved = approve(db, service, plan, key="plan-portfolio-review")
    assert approved["review_completed"] is True
    assert approved["qualification"] == "eligible"
    assert plan["dependencies"][0]["version_id"] == proposal["version_id"]


TREE_CONFIG = {
    "mode": "fake",
    "policy_protocol": "research/offers-v2",
    "authorization_scope": "research_plan",
    "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "plan_reviewed"},
    "idea_portfolio": CONFIG,
}


def _tree_idea(service, contract, db, artifact, operator, *, execution_id=None):
    payload = {
        "title": "Direction " + artifact,
        "gap_id": "g",
        "operator": operator,
        "mechanism": "Mechanism " + artifact + " changes the declared comparison.",
        "prediction": "Prediction " + artifact + " changes the observable contrast.",
        "falsifier": "Falsifier " + artifact + " leaves the contrast unchanged.",
        "evidence_ids": ["e1", "e2"],
        "mechanism_ids": [],
        "rq_ids": ["rq-1"],
    }
    version = service.create_version(
        idea_request(contract, artifact=artifact, key="tree-create-" + artifact, payload=payload)
    )
    if execution_id:
        cur = tree_store.current_cursor(db.conn)
        existing = tree_store.branch_for_version(db.conn, version["version_id"])
        existing_id = existing["branch_id"] if existing else None
        if existing_id is None:
            fork_reason = "initial" if not tree_store.list_branches(db.conn, execution_id) else "divergent_candidate"
            br = tree_store.insert_branch(
                db.conn,
                branch_id=f"br-{artifact}",
                execution_id=execution_id,
                artifact_id=artifact,
                origin_version_id=version["version_id"],
                kind="idea",
                fork_reason=fork_reason,
            )
            existing_id = br["branch_id"]
        ckpt = tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id=f"ckpt-{version['version_id'][:16]}",
            execution_id=execution_id,
            branch_id=existing_id,
            stage="stage_3",
            stage_status="active",
            version_id=version["version_id"],
            evidence_bundle_sha256="sha-portfolio",
            stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-portfolio"),
            world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"]),
        )
        RuntimeService(db.conn).update_tree_cursor(
            execution_id,
            active_branch_id=existing_id,
            active_checkpoint_id=ckpt["checkpoint_id"],
            tree_status="active",
            branch_states={**(cur.get("states") or {}), existing_id: "active"},
        )
    return service.get_version(version["version_id"])


def _tree_configured(research, client=None):
    from contextlib import ExitStack
    from edara.framework.research.policy import LIGHT_POLICY

    db, service, contract = research
    RuntimeService(db.conn).initialize()
    tree_store.ensure_tree_schema(db.conn)
    service.apply_review_policy(
        service.review_policy_preview(LIGHT_POLICY),
        idempotency_key="tree-light",
        execution_context={"source": "test", "actor": "bootstrap"},
    )
    stack = ExitStack()
    execution = stack.enter_context(
        execution_scope(db, kind="policy", config=TREE_CONFIG, budget_microusd=2_000_000)
    )
    mandate = _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio=IdeaPortfolioConfig.model_validate(CONFIG),
    )
    assert mandate["idea_portfolio"]["protocol"] == "idea-portfolio/v1"
    assert "review_portfolio" in mandate["allowed_actions"]
    reviewer = client or FakeIdeaPortfolioClient(db)
    dispatcher = _LocalPortfolioDispatcher(
        db,
        service,
        contract,
        None,
        portfolio_reviewer=reviewer,
        portfolio_reviewer_descriptor={
            "reviewer_id": "fixture-idea-portfolio-reviewer",
            "model_family": "fixture-idea-portfolio",
            "config_hash": digest("fixture-idea-portfolio/v1"),
        },
        p2_clients={"method": _MethodAuthor()},
    )
    return stack, db, service, contract, execution["execution_id"], mandate, dispatcher


def _dispatch_current(db, dispatcher, decision, *, key):
    return dispatcher.dispatch(decision, key=key)


def _method_decision(contract, mandate, parent):
    return {
        "action": "author_artifact",
        "mandate_version": mandate["mandate_version"],
        "contract_version": contract["version_id"],
        "parent_versions": (parent,),
        "artifact_kind": "method",
    }


class _MethodAuthor:
    phase = "p2"
    provider_mode = "fake"

    def complete_json(self, system, user, *, job_id, kind, **kwargs):
        packet = json.loads(user)
        evidence = [item["evidence_id"] for item in packet.get("evidence", [])]
        return {
            "title": "A prospective bounded method",
            "steps": ["Compare the supplied source-grounded conditions"],
            "validation": ["A null measured contrast would falsify the declared prediction"],
            "risks": ["No empirical result is asserted"],
            "required_evidence": evidence[:1],
        }


def _prefer_measurement(packet):
    from edara.framework.research.idea_portfolio import ACTIONABILITY_FIELDS, NOVELTY_FIELDS

    value = heuristic_review(packet)
    for candidate in value["candidates"]:
        card = next(
            item for item in packet["candidates"]
            if item["candidate_ref"] == candidate["candidate_ref"]
        )
        best = card["payload"]["operator"] == "measurement"
        for field in (*NOVELTY_FIELDS, *ACTIONABILITY_FIELDS):
            candidate[field] = 4 if best else 2
    return value


def _exhaust_ineligible(db, service, contract, version, *, index):
    result = approve(
        db, service, version, overrides={"rq:rq-1": "partial"}, key="ineligible-" + index + "-1"
    )
    assert result["qualification"] == "ineligible"
    revised = service.create_version(
        idea_request(
            contract,
            artifact=version["artifact_id"],
            head=version["version_id"],
            key="repair-" + index,
            payload={
                **version["payload"],
                "falsifier": "Repair " + index + " narrows the declared falsifier boundary.",
            },
        )
    )
    result = approve(
        db, service, revised, overrides={"rq:rq-1": "partial"}, key="ineligible-" + index + "-2"
    )
    assert result["qualification"] == "ineligible"
    return service.get_version(revised["version_id"])


def test_portfolio_with_priority_dfs_research_tree_end_to_end(research):
    stack, db, service, contract, eid, mandate, dispatcher = _tree_configured(
        research, client=FakeIdeaPortfolioClient(None, response_factory=_prefer_measurement)
    )
    dispatcher.portfolio_reviewer.db = db
    with stack:
        first = _tree_idea(service, contract, db, "idea-1", "measurement", execution_id=eid)
        assert approve(db, service, first, key="tree-review-1")["qualification"] == "eligible"
        branch1 = tree_store.branch_for_version(db.conn, first["version_id"])["branch_id"]
        assert tree_store.current_cursor(db.conn)["active_branch_id"] == branch1

        second = _tree_idea(service, contract, db, "idea-2", "boundary_test", execution_id=eid)
        branch2 = tree_store.branch_for_version(db.conn, second["version_id"])["branch_id"]
        state = tree_store.current_cursor(db.conn)
        assert state["active_branch_id"] == branch2
        assert state["states"][branch1] == "active"
        assert approve(db, service, second, key="tree-review-2")["qualification"] == "eligible"

        third = _tree_idea(service, contract, db, "idea-3", "transfer", execution_id=eid)
        branch3 = tree_store.branch_for_version(db.conn, third["version_id"])["branch_id"]
        assert tree_store.current_cursor(db.conn)["active_branch_id"] == branch3
        assert approve(
            db, service, third, overrides={"rq:rq-1": "partial"}, key="tree-review-3"
        )["qualification"] == "ineligible"
        revised = service.create_version(
            idea_request(
                contract,
                artifact="idea-3",
                head=third["version_id"],
                key="tree-revise-3",
                payload={
                    **third["payload"],
                    "falsifier": "A repaired boundary changes the declared falsification test.",
                },
            )
        )
        tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id=f"ckpt-{revised['version_id'][:16]}",
            execution_id=eid,
            branch_id=branch3,
            stage="stage_3",
            stage_status="active",
            version_id=revised["version_id"],
            evidence_bundle_sha256="sha-portfolio",
            stage_dependency_digest=compute_stage_dependency_digest(contract["version_id"], "sha-portfolio"),
            world_state_summary=build_world_state_summary(topic_contract_version=contract["version_id"]),
        )
        assert approve(db, service, revised, key="tree-review-3b")["qualification"] == "eligible"
        assert tree_store.branch_for_version(db.conn, revised["version_id"])["branch_id"] == branch3

        status = project_status(
            db.conn, service, mandate, service.snapshot()["artifacts"]
        )
        assert status["eligible_count"] == 3 and status["review_ready"] is True
        candidate_ids = [item["version_id"] for item in status["candidates"]]
        reviewed = _dispatch_current(
            db,
            dispatcher,
            _review_decision(contract, mandate, candidate_ids),
            key="tree-portfolio-review",
        )
        receipt = reviewed["receipt"]
        assert receipt["winner_version_id"] == first["version_id"]
        selected = _dispatch_current(
            db,
            dispatcher,
            _select_decision(
                contract,
                mandate,
                first["version_id"],
                candidate_ids,
                receipt["portfolio_id"],
            ),
            key="tree-portfolio-select",
        )
        assert selected["idea_portfolio"]["portfolio_id"] == receipt["portfolio_id"]
        assert tree_store.current_cursor(db.conn)["active_branch_id"] == branch1
        assert service.current_selection()["version_id"] == first["version_id"]

        method = _dispatch_current(
            db, dispatcher, _method_decision(contract, mandate, first["version_id"]),
            key="tree-method-author",
        )
        assert method["status"] == "done" and method["kind"] == "method"
        authored = service.get_version(method["version_id"])
        assert [item["version_id"] for item in authored["dependencies"]] == [first["version_id"]]


def test_single_eligible_direction_graceful_fallback_after_repairs_exhausted(research):
    stack, db, service, contract, eid, mandate, dispatcher = _tree_configured(
        research, client=FakeIdeaPortfolioClient(None, response_factory=_prefer_measurement)
    )
    dispatcher.portfolio_reviewer.db = db
    with stack:
        good = _tree_idea(service, contract, db, "idea-1", "measurement", execution_id=eid)
        assert approve(db, service, good, key="single-review-good")["qualification"] == "eligible"
        left = _tree_idea(service, contract, db, "idea-2", "boundary_test", execution_id=eid)
        right = _tree_idea(service, contract, db, "idea-3", "transfer", execution_id=eid)
        _exhaust_ineligible(db, service, contract, left, index="left")
        _exhaust_ineligible(db, service, contract, right, index="right")

        status = project_status(
            db.conn, service, mandate, service.snapshot()["artifacts"]
        )
        assert status["initial_candidate_count"] == 3
        assert status["eligible_count"] == 1
        assert status["exploration_exhausted"] is True
        assert status["single_eligible_fallback"] is True
        assert status["review_ready"] is True
        assert status["review_candidate_ids"] == [good["version_id"]]
        obl = next_program_obligation({"idea_portfolio": status})
        assert obl is not None and obl["action"] == "review_portfolio"

        result = _dispatch_current(
            db,
            dispatcher,
            _review_decision(contract, mandate, [good["version_id"]]),
            key="single-portfolio-review",
        )
        receipt = result["receipt"]
        assert receipt["candidate_version_ids"] == [good["version_id"]]
        assert receipt["winner_version_id"] == good["version_id"]
        assert receipt["direction_groups"] == [[good["version_id"]]]
        selected = _dispatch_current(
            db,
            dispatcher,
            _select_decision(
                contract, mandate, good["version_id"], [good["version_id"]],
                receipt["portfolio_id"],
            ),
            key="single-portfolio-select",
        )
        assert selected["status"] == "done"
        assert service.current_selection()["version_id"] == good["version_id"]
        assert tree_store.current_cursor(db.conn)["active_branch_id"] == tree_store.branch_for_version(
            db.conn, good["version_id"]
        )["branch_id"]


def test_zero_eligible_directions_clean_exhaustion(research):
    stack, db, service, contract, eid, mandate, _ = _tree_configured(research)
    with stack:
        versions = [
            _tree_idea(service, contract, db, "idea-" + str(index), operator, execution_id=eid)
            for index, operator in ((1, "measurement"), (2, "boundary_test"), (3, "transfer"))
        ]
        for index, version in enumerate(versions, 1):
            _exhaust_ineligible(db, service, contract, version, index=str(index))

        status = project_status(
            db.conn, service, mandate, service.snapshot()["artifacts"]
        )
        assert status["eligible_count"] == 0
        assert status["exploration_exhausted"] is True
        assert status["review_ready"] is False
        assert status["portfolio_exhausted"] is True
        assert status["exhaustion_reason"] == "no_eligible_direction_after_repairs"
        assert next_program_obligation({"idea_portfolio": status}) is None


def test_eligible_direction_is_locked_while_new_direction_remains_offered(research):
    stack, db, service, contract, eid, mandate, _ = _tree_configured(research)
    with stack:
        first = _tree_idea(service, contract, db, "idea-1", "measurement", execution_id=eid)
        assert approve(db, service, first, key="lock-review-1")["qualification"] == "eligible"
        assert tree_store.current_cursor(db.conn)["status"] == "active"
        status = project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
        assert first["version_id"] not in status["repairs_remaining"]
        obl = next_program_obligation({"idea_portfolio": status, "research_tree": LegacyReadOnlyAdapter(db.conn).research_tree_projection()})
        assert obl is not None and obl["action"] == "author_artifact" and obl["target"] is None


def test_search_limit_recovery_avances_after_exhaustion_without_infinite_search_loop(research):
    from edara.framework.research import candidate_comparison as comparison
    from edara.framework.research.design_oversight import novelty_grounding_status

    db, service, contract = research
    RuntimeService(db.conn).initialize()
    mandate = _ensure_mandate(
        db.conn,
        contract["version_id"],
        idea_portfolio={"protocol": comparison.PROTOCOL, "oversight_protocol": "research-design/v4"},
    )
    first = service.create_version(idea_request(contract, artifact="idea-1", key="recovery-parent"))
    second = service.create_version(
        idea_request(
            contract,
            artifact="idea-2",
            key="recovery-sibling",
            payload={
                "title": "Sibling portfolio idea",
                "gap_id": "g",
                "operator": "boundary_test",
                "mechanism": "Sibling mechanism tests an orthogonal boundary condition.",
                "prediction": "Sibling prediction shifts the boundary observable.",
                "falsifier": "Sibling falsifier leaves the boundary observable unchanged.",
                "evidence_ids": ["e1", "e2"],
                "mechanism_ids": [],
                "rq_ids": ["rq-1"],
            },
        )
    )
    ordered = [first, second]
    packet = comparison.build_packet(service, ordered)
    raw = comparison.fixture_unknown_output(packet)
    _save_cmp = comparison.create_or_reuse(
        db.conn,
        research=service,
        packet=packet,
        output=comparison.validate_output(packet, raw),
        reviewer={"reviewer_id": "cmp-fix", "model_family": "ind", "config_hash": "h"},
        job_id="cmp-job",
        call_ids=(),
        cost_microusd=0,
    )
    assert _save_cmp["comparison_id"]
    with transaction(db.conn):
        db.conn.execute(
            "CREATE TABLE IF NOT EXISTS policy_steps ("
            "step_id TEXT PRIMARY KEY, policy_run_id TEXT, action TEXT, status TEXT, "
            "action_job_id TEXT, decision_json TEXT)"
        )
        for i in (1, 2):
            db.conn.execute(
                "INSERT INTO policy_steps VALUES (?, 'run-1', 'seek_evidence', 'done', ?, ?)",
                (f"ns-{i}", f"job-ns-{i}", json.dumps({"parameters": {"novelty_lineage_id": first["lineage_id"], "novelty_version_id": first["version_id"]}})),
            )
    grounding = novelty_grounding_status(db.conn, first)
    assert grounding["search_exhausted"] is True
    assert grounding["status"] == "UNVERIFIED_EXHAUSTION"
    status = comparison.project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
    obl = next_program_obligation({"idea_portfolio": status, "research_tree": {"active_version_ids": [first["version_id"]]}})
    assert obl is not None and obl["action"] != "seek_evidence"


def test_new_direction_waits_for_the_current_direction_review(research):
    stack, db, service, contract, eid, mandate, _ = _tree_configured(research)
    with stack:
        first = _tree_idea(service, contract, db, "idea-1", "measurement", execution_id=eid)
        status_before = project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
        obl_before = next_program_obligation({"idea_portfolio": status_before, "research_tree": LegacyReadOnlyAdapter(db.conn).research_tree_projection()})
        assert obl_before is not None and obl_before["action"] == "review_version"
        assert obl_before["target"] == first["version_id"]
        assert approve(db, service, first, key="sequence-review-1")["qualification"] == "eligible"
        status_after = project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
        obl_after = next_program_obligation({"idea_portfolio": status_after, "research_tree": LegacyReadOnlyAdapter(db.conn).research_tree_projection()})
        assert obl_after is not None and obl_after["action"] == "author_artifact" and obl_after["target"] is None


def test_completed_review_survives_post_review_evidence(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    first = approve(db, service, version)
    assert first["qualification"] == "eligible"
    binding = service.review_binding(version["version_id"])
    db.execute(
        "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("post-review-evidence", "p", "s", "atom", "A later admitted observation.", "{}",
         "Observed a bounded effect.", "admitted", "accepted_with_limits",
         "2099-01-01T00:00:00+00:00"))
    db.conn.commit()
    second = service.eligibility(version["version_id"])
    assert second["qualification"] == "eligible"
    assert second["review_completed"] is True
    assert second["review_bundle_id"] == first["review_bundle_id"]
    assert second["binding_fingerprint"] == first["binding_fingerprint"]
    assert service.review_binding(version["version_id"]) == binding
    advisory = [item for item in second.get("advisory_findings", [])
                if item.get("code") == "post_review_evidence_available"]
    assert advisory and "post-review-evidence" in advisory[0]["evidence_ids"]


def test_completed_bundle_wins_over_a_newer_pending_bundle(research):
    db, service, contract = research
    version = service.create_version(idea_request(contract))
    first = approve(db, service, version)
    assert first["qualification"] == "eligible"
    packet = service.review_packet(version["version_id"])
    pending = json.loads(json.dumps(packet))
    pending["search_obligations"] = {"protocol": "fixture-dynamic/v1", "blocking_reasons": []}
    binding = service.review_binding(version["version_id"])
    bundle_id = "rrb-fixture-pending"
    db.execute(
        "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
        ("job-" + bundle_id, "fixture", "research_review_bundle", "research_review",
         "queued", "{}", "2099-01-01T00:00:00+00:00"))
    db.execute(
        "INSERT INTO research_review_bundles VALUES(?,?,?,?,?,?,?,?)",
        (bundle_id, digest({"fixture": bundle_id}), json.dumps(binding), json.dumps(pending),
         version["kind"], json.dumps({"policy_version": first["review_policy_version"], "mode": "fake"}),
         "job-" + bundle_id, "2099-01-01T00:00:00+00:00"))
    db.conn.commit()
    second = service.eligibility(version["version_id"])
    assert second["review_bundle_id"] == first["review_bundle_id"]
    assert second["review_completed"] is True
    assert second["qualification"] == "eligible"


def test_unbound_statement_is_not_offered_for_authoring(research):
    from edara.framework.scout.query import atom_binding

    db, service, contract = research
    RuntimeService(db.conn).initialize()
    _ensure_mandate(
        db.conn, contract["version_id"], require_supplementary_search=True,
        evidence_search_policy="idea-first-evidence/v3")
    db.execute(
        "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        ("orphan-statement", "p", "s", "statement", "An unbound statement.", "{}",
         "Observed a bounded effect.", "admitted", "accepted_with_limits",
         "2026-11-10T00:00:00+00:00"))
    db.conn.commit()
    with pytest.raises(FrameworkError) as exc_target:
        atom_binding(db.conn, "orphan-statement")
    assert exc_target.value.code == "atom_evidence_target_invalid"


def test_three_reviewed_directions_survive_cross_direction_evidence(research):
    stack, db, service, contract, eid, mandate, _ = _tree_configured(research)
    with stack:
        versions = []
        for index, operator in ((1, "measurement"), (2, "boundary_test"), (3, "transfer")):
            version = _tree_idea(service, contract, db, "idea-" + str(index), operator, execution_id=eid)
            result = approve(db, service, version, key="cross-evidence-review-" + str(index))
            assert result["qualification"] == "eligible"
            versions.append(version)
            db.execute(
                "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("cross-evidence-" + str(index), "p", "s", "atom",
                 "A later admitted observation " + str(index), "{}",
                 "Observed a bounded effect.", "admitted", "accepted_with_limits",
                 "2099-01-01T00:00:0" + str(index) + "+00:00"))
            db.conn.commit()
            refreshed = service.eligibility(version["version_id"])
            assert refreshed["qualification"] == "eligible"
            assert refreshed["review_bundle_id"] == result["review_bundle_id"]
        status = project_status(db.conn, service, mandate, service.snapshot()["artifacts"])
        assert status["eligible_count"] == 3
        assert status["review_ready"] is True
