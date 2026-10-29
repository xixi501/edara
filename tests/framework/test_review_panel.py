from __future__ import annotations

from edara.framework.domain.review import ReviewVote, aggregate


def vote(verdict: str) -> ReviewVote:
    return ReviewVote(reviewer=verdict, verdict=verdict)


def test_aligned_panel_requires_majority_and_no_misaligned():
    result = aggregate([vote("aligned"), vote("aligned"), vote("partially_aligned")])
    assert result.verdict == "aligned"
    assert not result.arbitration_required


def test_one_misaligned_vote_blocks_hard_gate():
    result = aggregate([vote("aligned"), vote("aligned"), vote("misaligned")])
    assert result.verdict == "misaligned"
    assert result.misaligned == 1


def test_empty_panel_is_blocked():
    result = aggregate([])
    assert result.verdict == "insufficient"
    assert result.arbitration_required


def test_partial_majority_needs_arbitration():
    result = aggregate([vote("aligned"), vote("partially_aligned"), vote("partially_aligned")])
    assert result.verdict == "partially_aligned"
    assert result.arbitration_required is True
