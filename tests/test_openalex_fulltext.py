import pytest

from edara.search.openalex_fulltext import OpenAlexOaPdfError, _stream_pdf, canonicalize_openalex_oa_pdf_url

def test_canonicalize_openalex_oa_url_preserves_allowed_query():
    assert canonicalize_openalex_oa_pdf_url(
        "https://Repository.Example.edu/paper.pdf?download=1"
    ) == "https://repository.example.edu/paper.pdf?download=1"

@pytest.mark.parametrize(
    "url",
    [
        "http://repository.example.edu/paper.pdf",
        "https://localhost/paper.pdf",
        "https://127.0.0.1/paper.pdf",
        "https://user:secret@repository.example.edu/paper.pdf",
        "https://repository.example.edu/paper.pdf#fragment",
    ],
)
def test_canonicalize_openalex_oa_url_rejects_unsafe_locations(url):
    with pytest.raises(OpenAlexOaPdfError, match="invalid_openalex_oa_pdf_url"):
        canonicalize_openalex_oa_pdf_url(url)

def test_openalex_oa_pdf_stream_deadline_prevents_slow_stream_hang():
    class Response:
        def read(self, size):
            raise AssertionError("expired deadline must prevent a read")

    with pytest.raises(TimeoutError, match="pdf_stream_timeout"):
        _stream_pdf(Response(), 1024, deadline=0.0)
