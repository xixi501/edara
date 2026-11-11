from edara.framework.policy.problem_scope import problem_scope, requires_eligible_parents


def _view():
    return {
        "families": [
            {"family_id": "family-a", "version_ids": ["v-a"]},
            {"family_id": "family-b", "version_ids": ["v-b"]},
        ],
        "problems": [
            {"problem_id": "p-topic", "family_id": "topic"},
            {"problem_id": "p-a", "family_id": "family-a"},
            {"problem_id": "p-b", "family_id": "family-b"},
        ],
    }


def test_targeted_actions_keep_only_topic_and_the_target_family():
    view = _view()
    assert problem_scope("author_artifact", "v-a", view) == {"p-topic", "p-a"}
    assert problem_scope("focus_candidate", "v-b", view) == {"p-topic", "p-b"}
    assert problem_scope("review_version", "v-a", view) == {"p-topic", "p-a"}


def test_administrative_reads_own_no_problem():
    assert problem_scope("inspect", None, _view()) == frozenset()
    assert problem_scope("request_user_input", None, _view()) == frozenset()


def test_new_root_may_cite_any_observed_problem_as_motivation():
    assert problem_scope("author_artifact", None, _view(), creates_candidate=True) == {
        "p-topic", "p-a", "p-b"}


def test_targetless_action_uses_the_single_active_direction():
    view = {**_view(), "family_id": "family-b"}
    assert problem_scope("seek_evidence", None, view) == {"p-topic", "p-b"}
    assert problem_scope("seek_evidence", None, _view()) == {"p-topic"}


def test_portfolio_review_is_the_only_action_that_may_span_ineligible_parents():
    assert requires_eligible_parents("review_portfolio") is False
    assert requires_eligible_parents("author_artifact") is True
    assert requires_eligible_parents("review_version") is True
