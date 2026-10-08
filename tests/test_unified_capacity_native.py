"""Actual journaled requests grow after formal repair; no scientific gate is bypassed."""
from test_context_readable_repair_native import test_literal_remedy_formal_repair_retains_failed_review_and_successful_work as exercise


def test_reviewer_capacity_repair_preserves_history_and_science(tmp_path, monkeypatch, request):
    exercise(tmp_path, monkeypatch, request, unified=True)
