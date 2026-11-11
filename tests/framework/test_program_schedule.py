from edara.framework.policy.program_schedule import next_program_obligation


def _view(candidates, **portfolio):
    return {"idea_portfolio": {"candidates": candidates, **portfolio}}


def test_open_direction_is_reviewed_before_any_new_direction():
    view = _view([{"version_id": "v1", "review_completed": False}])
    assert next_program_obligation(view) == {
        "action": "review_version", "target": "v1",
        "reason": "program: finish the open direction Review before adding or selecting"}


def test_recorded_repair_is_used_before_adding_a_direction():
    view = _view([{"version_id": "v1", "review_completed": True, "qualification": "ineligible"}],
                 repairs_remaining=["v1"])
    assert next_program_obligation(view)["action"] == "author_artifact"
    assert next_program_obligation(view)["target"] == "v1"


def test_third_direction_is_created_by_the_program_until_the_frontier():
    view = _view([{"version_id": "v1", "review_completed": True, "qualification": "eligible"}])
    assert next_program_obligation(view)["action"] == "author_artifact"
    assert next_program_obligation(view)["target"] is None


def test_review_portfolio_is_scheduled_once_three_directions_are_frozen():
    view = _view([{"version_id": f"v{i}", "review_completed": True,
                   "qualification": "eligible" if i == 0 else "ineligible"} for i in range(3)],
                 review_ready=True, repairs_remaining=[])
    assert next_program_obligation(view)["action"] == "review_portfolio"
    done = {**view, "idea_portfolio": {**view["idea_portfolio"], "portfolio_id": "p1"}}
    assert next_program_obligation(done) is None


def test_no_program_obligation_outside_a_portfolio_stage():
    assert next_program_obligation({}) is None


def test_select_candidate_remains_the_obligation_after_portfolio_receipt():
    view = _view([{"version_id": "v0", "review_completed": True, "qualification": "eligible"},
                  {"version_id": "v1", "review_completed": True, "qualification": "ineligible"},
                  {"version_id": "v2", "review_completed": True, "qualification": "ineligible"}],
                 portfolio_id="p1", review_ready=False, selection_ready=True,
                 winner_version_id="v0", selected_portfolio_valid=False)
    assert next_program_obligation(view) == {
        "action": "select_candidate", "target": "v0",
        "reason": "program: apply the deterministic trusted frontier"}


def test_selected_portfolio_and_exhausted_portfolio_end_the_stage():
    base = _view([{"version_id": "v0", "review_completed": True, "qualification": "eligible"}],
                 portfolio_id="p1", selection_ready=True, winner_version_id="v0")
    assert next_program_obligation({**base, "idea_portfolio": {**base["idea_portfolio"],
                                                               "selected_portfolio_valid": True}}) is None
    assert next_program_obligation({**base, "idea_portfolio": {**base["idea_portfolio"],
                                                               "portfolio_exhausted": True}}) is None


def test_default_repair_limit_allows_a_second_revision():
    from edara.framework.research.idea_portfolio import IdeaPortfolioConfig

    config = IdeaPortfolioConfig(protocol="idea-portfolio/v1", novelty_floor=3, actionability_floor=3)
    assert config.repair_limit_per_lineage == 2
