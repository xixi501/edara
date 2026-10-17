"""A candidate revision gets one exact original-candidate scope correction."""

from types import SimpleNamespace

from edara.framework.runtime.proposal import _revision_scope_problem


class Repo:
    def inspect(self, kind):
        assert kind == "candidate"
        return [{"artifact_id": "candidate-a"}, {"artifact_id": "candidate-b"}]


def task(**overrides):
    values = {
        "work_kind": "revise_candidate",
        "input_artifact_ids": ("candidate-a", "assessment-a"),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def draft(*original_ids):
    return SimpleNamespace(revision=SimpleNamespace(original_ids=tuple(original_ids)))


def test_revision_must_target_the_one_authorized_candidate():
    problem = _revision_scope_problem(task(), draft("candidate-b"), Repo())
    assert "candidate-a" in problem
    assert "candidate-b" in problem


def test_revision_with_exact_authorized_candidate_is_accepted():
    assert _revision_scope_problem(task(), draft("candidate-a"), Repo()) is None


def test_non_revision_and_extra_original_ids():
    assert _revision_scope_problem(task(work_kind="candidate"), draft("candidate-a"), Repo()) is None
    assert _revision_scope_problem(task(), draft("candidate-a", "candidate-b"), Repo()) is not None


def test_unresolvable_candidate_input_is_reported():
    problem = _revision_scope_problem(task(input_artifact_ids=("assessment-a",)), draft("candidate-a"), Repo())
    assert problem is not None
