from edara.framework.policy.problem_scope import problem_scope, requires_eligible_parents
from tests.framework.test_research_versions import research, idea_request, approve, promotion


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


def test_new_method_offer_uses_parent_family_without_an_active_tree(research):
    from edara.framework.policy.offers import offers_from_view
    from edara.framework.policy.research_observation import snapshot
    from tests.framework.test_policy_research_loop import seed_design_problems

    db, scientific, contract = research
    first = scientific.create_version(idea_request(contract))
    other = scientific.create_version(idea_request(contract, artifact='other-idea', key='other-idea',
        payload={**first['payload'], 'mechanism': 'Vary allocation timing to distinguish a separate bounded mechanism.'}))
    approve(db, scientific, first)
    scientific.promote(promotion(scientific, first))
    science = seed_design_problems(db, scientific, contract, first)
    seed_design_problems(db, scientific, contract, other)
    view = snapshot(db.conn, budget_microusd=100_000)
    assert not view.get('research_tree')
    offer = next(item.model_dump(mode='json') for item in offers_from_view(view)
                 if item.action == 'author_artifact' and item.artifact_kind == 'method'
                 and item.parent_versions == (first['version_id'],))
    allowed = {item['id'] for item in offer['catalog'].values() if item['kind'] == 'problem'}
    own = science.family_for(first['version_id'])
    foreign = science.family_for(other['version_id'])
    assert own != foreign and offer['family_id'] == own
    assert allowed == {item['problem_id'] for item in view['problems']
                       if item['family_id'] in {'topic', own}}
    assert any(item['family_id'] == foreign for item in view['problems'])
