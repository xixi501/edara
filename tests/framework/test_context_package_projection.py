"""Candidate-check context excludes author acquisition work reports only."""

from types import SimpleNamespace

from edara.framework.context.builder import _context_package


def package(outcomes=("author-work-report",)):
    return SimpleNamespace(
        acquisition_outcomes=outcomes,
        model_copy=lambda update: SimpleNamespace(
            **{**vars(package()), **update}
        ),
    )


def task(kind):
    return SimpleNamespace(work_kind=kind)


def test_candidate_check_drops_acquisition_work_reports():
    projected = _context_package(task("check_candidate"), package())
    assert projected.acquisition_outcomes == ()


def test_review_drops_acquisition_work_reports():
    projected = _context_package(task("review"), package())
    assert projected.acquisition_outcomes == ()


def test_other_tasks_keep_acquisition_work_reports():
    assert _context_package(task("review_proposal"), package()).acquisition_outcomes == (
        "author-work-report",
    )
    assert _context_package(task("candidate"), package()).acquisition_outcomes == (
        "author-work-report",
    )


def test_empty_acquisition_reports_are_unchanged():
    original = package(())
    assert _context_package(task("check_candidate"), original) is original
