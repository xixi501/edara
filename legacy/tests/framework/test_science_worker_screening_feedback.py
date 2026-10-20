"""Exact source-read diagnostics shared by native feedback and the final Gate."""

from types import SimpleNamespace

from edara.framework.runtime.science import _unread_screening_context


def read(span_id):
    return SimpleNamespace(span_id=span_id)


def screening(source_id, *span_ids):
    return SimpleNamespace(source_id=source_id, span_ids=tuple(span_ids), basis="read_spans")


def test_unread_screening_citations_are_returned_exactly():
    package = SimpleNamespace(source_ids=("source-a",), required_span_ids=())
    draft = SimpleNamespace(
        source_screenings=(screening("source-a", "span-1", "span-2"),), extraction_coverage=()
    )
    problem = _unread_screening_context(package, draft, (read("span-1"),))
    assert problem == "Unread source-screening or module citations: span-2"


def test_unauthorized_screening_source_is_reported_as_a_source_id():
    package = SimpleNamespace(source_ids=("source-a",), required_span_ids=())
    draft = SimpleNamespace(source_screenings=(screening("source-b", "span-1"),), extraction_coverage=())
    problem = _unread_screening_context(package, draft, (read("span-1"),))
    assert problem == "Unread source-screening or module citations: source-b"


def test_required_span_shortfall_is_returned_when_no_screening_problem():
    package = SimpleNamespace(source_ids=("source-a",), required_span_ids=("span-1", "span-2"))
    draft = SimpleNamespace(source_screenings=(), extraction_coverage=())
    assert _unread_screening_context(package, draft, (read("span-1"),)) == (
        "Unread required source spans: span-2"
    )


def test_complete_reads_have_no_problem():
    package = SimpleNamespace(source_ids=("source-a",), required_span_ids=("span-1",))
    draft = SimpleNamespace(source_screenings=(screening("source-a", "span-1"),), extraction_coverage=())
    assert _unread_screening_context(package, draft, (read("span-1"),)) is None
