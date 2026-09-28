import hashlib

import json

from concurrent.futures import ThreadPoolExecutor

from threading import Event

from unittest.mock import patch, MagicMock

import urllib.error

import pytest

from edara.search import adapter as search_adapter_module

from edara.errors import NetworkCacheError, SearchAPIError

from edara.network_cache import NetworkCache

from edara.network_policy import load_network_policy

from edara.search.adapter import SearchAdapter, _parse_arxiv_feed

from edara.search.arxiv_fulltext import ArxivPdfError, DEFAULT_PDF_MAX_BYTES, MAX_PDF_BYTES, canonical_arxiv_work_id, canonicalize_arxiv_pdf_url

def test_search_papers_falls_back_when_arxiv_provider_fails():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    fallback = MagicMock()
    fallback.provider = "openalex"
    adapter._search_arxiv = MagicMock(side_effect=SearchAPIError("provider_error"))
    adapter._search_openalex = MagicMock(return_value=[fallback])

    papers = adapter.search_papers("provider fallback", limit=4, year_from=2020)

    assert papers == [fallback]
    adapter._search_openalex.assert_called_once_with(
        "provider fallback", 4, 2020, None
    )

def test_search_papers_applies_both_year_bounds_to_arxiv_results():
    adapter = SearchAdapter(rate_limit_delay=0.0)
    old = MagicMock(provider="arxiv", year=2019)
    in_window = MagicMock(provider="arxiv", year=2024)
    future = MagicMock(provider="arxiv", year=2027)
    adapter._search_arxiv = MagicMock(return_value=[old, in_window, future])
    adapter._search_semantic_scholar = MagicMock()

    papers = adapter.search_papers(
        "bounded evidence", limit=5, year_from=2020, year_to=2026
    )

    assert papers == [in_window]
    adapter._search_semantic_scholar.assert_not_called()

def test_search_papers_reports_safe_error_when_all_providers_fail():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    adapter._search_arxiv = MagicMock(side_effect=SearchAPIError("provider_error"))
    adapter._search_openalex = MagicMock(side_effect=SearchAPIError("provider_error"))

    with pytest.raises(SearchAPIError, match="All literature providers failed"):
        adapter.search_papers("provider fallback", limit=4)


def test_search_papers_circuit_breaker_stops_openalex_after_arxiv_also_fails():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    adapter._search_arxiv = MagicMock(side_effect=SearchAPIError("provider_error"))
    adapter._search_openalex = MagicMock(side_effect=SearchAPIError("rate_limited"))

    with pytest.raises(SearchAPIError, match="All literature providers failed"):
        adapter.search_papers("provider fallback", limit=4)
    with pytest.raises(SearchAPIError, match="All literature providers failed"):
        adapter.search_papers("provider fallback again", limit=4)

    assert adapter._search_openalex.call_count == 1

def test_search_papers_degrades_to_arxiv_when_openalex_is_unavailable():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    adapter._search_arxiv = MagicMock(return_value=[])
    adapter._search_openalex = MagicMock(side_effect=SearchAPIError("timeout"))

    papers, audit = adapter.search_papers_with_audit("single provider", limit=4)

    assert papers == []
    assert audit["degraded_providers"] == ["openalex"]
    assert audit["provider_status"][-1] == {
        "provider": "openalex",
        "status": "unavailable",
        "category": "timeout",
        "returned_count": 0,
    }
    adapter.search_papers_with_audit("second query", limit=4)
    assert adapter._search_openalex.call_count == 1

def test_stage0_search_unions_both_providers_and_filters_arxiv_years():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    old_arxiv = MagicMock(provider="arxiv", year=2019)
    recent_arxiv = MagicMock(provider="arxiv", year=2025)
    openalex = MagicMock(provider="openalex", year=2024)
    adapter._search_arxiv = MagicMock(return_value=[old_arxiv, recent_arxiv])
    adapter._search_openalex = MagicMock(return_value=[openalex])

    papers, errors = adapter.search_stage0_papers(
        arxiv_query='(all:"agentic systems")',
        supplement_query="agentic systems",
        limit=5,
        year_from=2024,
        year_to=2026,
    )

    assert papers == [recent_arxiv, openalex]
    assert errors == []
    adapter._search_arxiv.assert_called_once_with(
        '(all:"agentic systems")', 5, structured=True
    )
    adapter._search_openalex.assert_called_once_with(
        "agentic systems", 5, 2024, 2026
    )

def test_stage0_search_keeps_one_provider_when_the_other_fails():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    openalex = MagicMock(provider="openalex", year=2025)
    adapter._search_arxiv = MagicMock(side_effect=SearchAPIError("provider_error"))
    adapter._search_openalex = MagicMock(return_value=[openalex])

    papers, errors = adapter.search_stage0_papers(
        arxiv_query='(all:"agentic systems")',
        supplement_query="agentic systems",
        limit=5,
    )

    assert papers == [openalex]
    assert errors == [{"provider": "arxiv", "category": "provider_error"}]

def test_stage0_arxiv_primary_results_skip_supplemental_providers():
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        stage0_primary_min_results=2,
        openalex_enabled=True,
    )
    arxiv = [
        MagicMock(provider="arxiv", year=2025),
        MagicMock(provider="arxiv", year=2024),
    ]
    adapter._search_arxiv = MagicMock(return_value=arxiv)
    adapter._search_semantic_scholar = MagicMock()
    adapter._search_openalex = MagicMock()

    papers, errors = adapter.search_stage0_papers(
        arxiv_query="(all:agentic)",
        supplement_query="agentic systems",
        limit=5,
    )

    assert papers == arxiv
    assert errors == []
    adapter._search_semantic_scholar.assert_not_called()
    adapter._search_openalex.assert_not_called()

def test_stage0_configured_openalex_supplement_runs_after_sufficient_arxiv():
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        stage0_primary_min_results=2,
        openalex_enabled=True,
        stage0_openalex_supplement=True,
    )
    arxiv = [
        MagicMock(provider="arxiv", year=2025),
        MagicMock(provider="arxiv", year=2024),
    ]
    openalex = MagicMock(provider="openalex", year=2025)
    adapter._search_arxiv = MagicMock(return_value=arxiv)
    adapter._search_openalex = MagicMock(return_value=[openalex])

    papers, errors = adapter.search_stage0_papers(
        arxiv_query="(all:agentic)",
        supplement_query="agentic systems",
        limit=5,
    )

    assert papers == [*arxiv, openalex]
    assert errors == []
    adapter._search_openalex.assert_called_once_with(
        "agentic systems", 5, None, None
    )

def test_stage0_openalex_timeout_opens_a_run_scoped_circuit():
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        openalex_enabled=True,
        stage0_openalex_supplement=True,
    )
    arxiv = MagicMock(provider="arxiv", year=2025)
    adapter._search_arxiv = MagicMock(return_value=[arxiv])
    adapter._search_openalex = MagicMock(side_effect=SearchAPIError("timeout"))

    first_papers, first_errors = adapter.search_stage0_papers(
        arxiv_query="(all:agentic)",
        supplement_query="agentic systems",
        limit=5,
    )
    second_papers, second_errors = adapter.search_stage0_papers(
        arxiv_query="(all:agentic)",
        supplement_query="agentic systems",
        limit=5,
    )

    assert first_papers == [arxiv]
    assert first_errors == [{"provider": "openalex", "category": "timeout"}]
    assert second_papers == [arxiv]
    assert second_errors == [
        {"provider": "openalex", "category": "circuit_open_timeout"}
    ]
    assert adapter._search_openalex.call_count == 1

def test_stage0_openalex_circuit_releases_queued_queries_without_network_call():
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        openalex_enabled=True,
        stage0_openalex_supplement=True,
    )
    arxiv = MagicMock(provider="arxiv", year=2025)
    adapter._search_arxiv = MagicMock(return_value=[arxiv])
    entered = Event()
    release = Event()

    def timeout_after_queueing(*_args):
        entered.set()
        assert release.wait(timeout=2)
        raise SearchAPIError("timeout")

    adapter._search_openalex = MagicMock(side_effect=timeout_after_queueing)

    def search_once():
        return adapter.search_stage0_papers(
            arxiv_query="(all:agentic)",
            supplement_query="agentic systems",
            limit=5,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(search_once)
        assert entered.wait(timeout=2)
        second = executor.submit(search_once)
        release.set()
        first_papers, first_errors = first.result(timeout=2)
        second_papers, second_errors = second.result(timeout=2)

    assert first_papers == [arxiv]
    assert first_errors == [{"provider": "openalex", "category": "timeout"}]
    assert second_papers == [arxiv]
    assert second_errors == [
        {"provider": "openalex", "category": "circuit_open_timeout"}
    ]
    assert adapter._search_openalex.call_count == 1

def test_stage0_openalex_supplements_sparse_arxiv_results():
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        stage0_primary_min_results=2,
        openalex_enabled=True,
    )
    fallback = MagicMock(provider="openalex", year=2025)
    adapter._search_arxiv = MagicMock(return_value=[])
    adapter._search_openalex = MagicMock(return_value=[fallback])

    papers, errors = adapter.search_stage0_papers(
        arxiv_query="(all:agentic)",
        supplement_query="agentic systems",
        limit=5,
    )

    assert papers == [fallback]
    assert errors == []
    adapter._search_openalex.assert_called_once_with(
        "agentic systems", 5, None, None
    )

def test_stage0_provider_trace_records_empty_fallback_attempts():
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        stage0_primary_min_results=2,
        openalex_enabled=True,
    )
    adapter._search_arxiv = MagicMock(return_value=[])
    adapter._search_openalex = MagicMock(return_value=[])

    papers, errors = adapter.search_stage0_papers(
        arxiv_query="(all:agentic)",
        supplement_query="agentic systems",
        limit=5,
    )

    assert papers == []
    assert errors == []
    assert adapter.stage0_search_trace() == {
        "attempted_providers": ["arxiv", "openalex"],
        "provider_result_counts": {},
    }

def test_openalex_results_preserve_identity_and_reconstruct_abstract():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    adapter._get_json = MagicMock(return_value={
        "results": [
            {
                "id": "https://openalex.org/W123",
                "doi": "https://doi.org/10.1000/example",
                "display_name": "Provider-owned OpenAlex title",
                "publication_year": 2025,
                "publication_date": "2025-02-03",
                "cited_by_count": 7,
                "ids": {"arxiv": "https://arxiv.org/abs/2501.00001"},
                "authorships": [
                    {"author": {"display_name": "Researcher"}}
                ],
                "primary_location": {
                    "source": {"display_name": "ICLR"}
                },
                "open_access": {"oa_url": "https://example.test/paper.pdf"},
                "abstract_inverted_index": {
                    "Latent": [0],
                    "communication": [1],
                },
            }
        ]
    })

    papers = adapter._search_openalex("latent communication", 5, 2024, 2026)

    assert papers[0].provider == "openalex"
    assert papers[0].provider_record_id == "W123"
    assert papers[0].arxiv_id == "2501.00001"
    assert papers[0].abstract == "Latent communication"
    assert papers[0].doi == "10.1000/example"
    adapter._get_json.assert_called_once()
    assert adapter._get_json.call_args.kwargs["provider"] == "openalex"

def test_openalex_uses_only_declared_direct_oa_pdf_not_landing_page():
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    common = {
        "display_name": "Direct OA source",
        "publication_year": 2025,
        "publication_date": "2025-02-03",
        "cited_by_count": 1,
        "authorships": [{"author": {"display_name": "Researcher"}}],
        "primary_location": {"source": {"display_name": "Repository"}},
        "abstract_inverted_index": {"Direct": [0], "evidence": [1]},
    }
    adapter._get_json = MagicMock(
        return_value={
            "results": [
                {
                    **common,
                    "id": "https://openalex.org/WPDF",
                    "ids": {},
                    "open_access": {"oa_url": "https://repository.test/landing"},
                    "best_oa_location": {
                        "landing_page_url": "https://repository.test/landing",
                        "pdf_url": "https://repository.test/paper.pdf",
                        "license": "cc-by",
                    },
                },
                {
                    **common,
                    "id": "https://openalex.org/WLANDING",
                    "ids": {},
                    "open_access": {"oa_url": "https://repository.test/landing-only"},
                    "best_oa_location": {
                        "landing_page_url": "https://repository.test/landing-only",
                        "pdf_url": None,
                    },
                },
            ]
        }
    )

    direct, landing_only = adapter._search_openalex("direct evidence", 5, None, None)

    assert direct.pdf_url == "https://repository.test/paper.pdf"
    assert direct.license_uri == "cc-by"
    assert landing_only.pdf_url == ""

def test_provider_rate_limit_reserves_shared_request_slots(monkeypatch):
    adapter = SearchAdapter(rate_limit_delay=2.0)
    search_adapter_module._provider_next_request.pop("fixture", None)
    monkeypatch.setattr(search_adapter_module.time, "monotonic", lambda: 100.0)
    sleeps = []
    monkeypatch.setattr(search_adapter_module.time, "sleep", sleeps.append)

    adapter._provider_rate_limit("fixture")
    adapter._provider_rate_limit("fixture")

    assert sleeps == [2.0]


@pytest.mark.parametrize('unsafe', [
    'http://repository.test/paper.pdf', 'https://user@repository.test/paper.pdf',
    'https://repository.test/paper.pdf#fragment', 'https://[invalid/paper.pdf',
])
def test_openalex_unusable_pdf_does_not_discard_source_or_abort_candidates(unsafe):
    from edara.agent.research_providers import LiveLiteratureProvider
    from edara.agent.research_evidence_skills import _paper_from_provider_row
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    common = dict(display_name='Source with restricted access', publication_year=2025,
        authorships=[{'author':{'display_name':'Researcher'}}],
        abstract_inverted_index={'Bounded':[0],'source':[1]},
        best_oa_location={'pdf_url':unsafe})
    adapter._get_json = MagicMock(return_value={'results':[
        dict(common, id='https://openalex.org/W1', locations=[
            {'pdf_url':'https://repository.test/safe.pdf','license':'cc-by'}]),
        dict(common, id='https://openalex.org/W2'),
    ]})
    rows = LiveLiteratureProvider(adapter).search('openalex', {'text':'bounded source'})
    assert len(rows) == 2
    assert rows[0]['access_locations'][0]['locator'] == 'https://repository.test/safe.pdf'
    assert rows[1]['access_locations'] == []
    for row in rows:
        candidate = _paper_from_provider_row(row, provider='openalex', query_id='query-source')
        assert candidate['title'] == 'Source with restricted access'

def test_search_arxiv_raises_search_api_error_on_http_500():
    adapter = SearchAdapter()
    with patch.object(adapter._opener, "open") as mock_open:
        mock_open.side_effect = urllib.error.HTTPError(
            url="http://test", code=500, msg="Internal Error", hdrs={}, fp=None
        )
        try:
            adapter._search_arxiv("test query", limit=5)
            assert False, "should have raised SearchAPIError"
        except SearchAPIError:
            pass

def test_search_arxiv_raises_search_api_error_on_network_failure():
    adapter = SearchAdapter()
    with patch.object(adapter._opener, "open") as mock_open:
        mock_open.side_effect = urllib.error.URLError("network down")
        try:
            adapter._search_arxiv("test query", limit=5)
            assert False, "should have raised SearchAPIError"
        except SearchAPIError:
            pass

def test_get_json_rate_limit_runs_before_request():
    """Verify _rate_limit is called before opening the URL, not after."""
    adapter = SearchAdapter(rate_limit_delay=0.0)
    order = []

    def fake_rate_limit(provider):
        order.append(("rate_limit", provider))

    def fake_open(req, timeout=None):
        order.append("open")

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"{}"

        return _Resp()

    adapter._provider_rate_limit = fake_rate_limit
    with patch.object(adapter._opener, "open", side_effect=fake_open):
        adapter._get_json("http://example.com")
        assert order == [
            ("rate_limit", "openalex"),
            "open",
        ], f"unexpected order: {order}"

def test_semantic_scholar_search_is_registered_for_new_runs():
    adapter = SearchAdapter()
    assert hasattr(adapter, "_search_semantic_scholar")
    assert "semantic_scholar" not in adapter.sources


def test_four_provider_registry_and_crossref_normalization():
    adapter = SearchAdapter(rate_limit_delay=0.0, sources=("crossref",))
    adapter._get_json = MagicMock(
        return_value={
            "message": {
                "items": [
                    {
                        "DOI": "10.1000/example",
                        "title": ["Crossref result"],
                        "author": [{"given": "Ada", "family": "Lovelace"}],
                        "published": {"date-parts": [[2024]]},
                        "container-title": ["Journal"],
                    }
                ]
            }
        }
    )
    papers = adapter.search_provider("crossref", "stable retrieval", limit=3)
    assert papers[0].provider == "crossref"
    assert papers[0].doi == "10.1000/example"
    assert papers[0].authors == ["Ada Lovelace"]


def test_provider_health_and_topic_index_are_persistent(tmp_path):
    from edara.search.adapter import SearchPaper
    from edara.search.provider_health import ProviderHealthJournal
    from edara.search.literature_index import LiteratureIndex

    journal = ProviderHealthJournal(tmp_path / "provider-health.json")
    journal.mark("openalex", category="rate_limited", cooldown_seconds=30)
    assert ProviderHealthJournal(tmp_path / "provider-health.json").is_degraded("openalex")
    journal.quarantine("semantic_scholar", category="provider_forbidden")
    restored = ProviderHealthJournal(tmp_path / "provider-health.json")
    assert restored.is_quarantined("semantic_scholar")
    assert restored.availability("semantic_scholar") == "quarantined"

    index = LiteratureIndex(tmp_path / "literature.sqlite3")
    index.upsert([SearchPaper(provider="crossref", provider_record_id="10.1000/x", title="Stable retrieval", abstract="bounded cache", authors=["A"], year=2024, doi="10.1000/x")])
    assert index.search("stable cache")[0]["doi"] == "10.1000/x"


@pytest.mark.parametrize("provider", ["arxiv", "openalex"])
def test_auth_failure_quarantines_every_discovery_provider(monkeypatch, provider):
    from edara.search.adapter import SearchAdapter

    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        openalex_enabled=provider == "openalex",
        sources=(provider,),
    )
    calls = []
    error = SearchAPIError("provider_forbidden")
    error.category = "provider_forbidden"

    if provider == "arxiv":
        def fail(*args, **kwargs):
            calls.append(1)
            raise error
        monkeypatch.setattr(adapter, "_search_arxiv", fail)
    else:
        def fail(*args, **kwargs):
            calls.append(1)
            raise error
        monkeypatch.setattr(adapter, "_search_stage0_openalex", fail)

    with pytest.raises(SearchAPIError):
        adapter.search_provider(provider, "authentication boundary")
    assert adapter.provider_availability(provider) == "quarantined"

    with pytest.raises(SearchAPIError, match="provider_quarantined"):
        adapter.search_provider(provider, "authentication boundary")
    assert calls == [1]

def test_openalex_results_preserve_provider_identity():
    adapter = SearchAdapter(rate_limit_delay=0.0)
    adapter._get_json = MagicMock(
        return_value={
            "results": [
                {
                    "id": "https://openalex.org/W1",
                    "display_name": "Provider-owned title",
                    "authorships": [{"author": {"display_name": "Researcher"}}],
                    "publication_year": 2024,
                    "primary_location": {"source": {"display_name": "ICML"}},
                    "ids": {"arxiv": "https://arxiv.org/abs/2401.00001"},
                    "abstract_inverted_index": {"Abstract": [0]},
                    "cited_by_count": 12,
                }
            ],
        }
    )

    papers = adapter._search_openalex("provider", 5, None, None)

    assert papers[0].provider == "openalex"
    assert papers[0].provider_record_id == "W1"

def test_openalex_citation_lookup_preserves_identity_and_year(monkeypatch):
    adapter = SearchAdapter(rate_limit_delay=0.0, openalex_enabled=True)
    responses = [
        {"id": "https://openalex.org/WANCHOR"},
        {
            "results": [
                {
                    "id": "https://openalex.org/WCITING",
                    "display_name": "Citing paper",
                    "authorships": [{"author": {"display_name": "Researcher"}}],
                    "publication_year": 2025,
                    "primary_location": {"source": {"display_name": "ICML"}},
                    "ids": {"arxiv": "https://arxiv.org/abs/2501.00001"},
                    "abstract_inverted_index": {"Evidence": [0]},
                    "cited_by_count": 3,
                }
            ]
        },
    ]
    adapter._get_json = MagicMock(side_effect=responses)

    citations = adapter.get_citations("2401.00001", limit=4, year_from=2024)

    assert len(citations) == 1
    assert citations[0].paper.provider == "openalex"
    assert citations[0].paper.provider_record_id == "WCITING"
    first_url = adapter._get_json.call_args_list[0].args[0]
    second_url = adapter._get_json.call_args_list[1].args[0]
    assert "api.openalex.org/works/" in first_url
    assert "cites%3AWANCHOR" in second_url

def test_arxiv_results_preserve_provider_identity():
    adapter = SearchAdapter(rate_limit_delay=0.0)
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>https://arxiv.org/abs/2401.00001v2</id>
        <title>Provider-owned arXiv title</title>
        <published>2024-01-01T00:00:00Z</published>
        <summary>Abstract</summary>
        <author><name>Researcher</name></author>
      </entry>
    </feed>"""

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return xml

    with patch.object(adapter._opener, "open", return_value=Response()):
        papers = adapter._search_arxiv("provider", limit=1)

    assert papers[0].provider == "arxiv"
    assert papers[0].provider_record_id == "2401.00001v2"

def test_arxiv_feed_preserves_canonical_links_and_license():
    full_abstract = "A" * 700
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom"
          xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry>
        <id>http://arxiv.org/abs/2401.00001v2</id>
        <title>Full text metadata</title>
        <published>2024-01-01T00:00:00Z</published>
        <summary>{full_abstract}</summary>
        <author><name>Researcher</name></author>
        <link href="http://arxiv.org/abs/2401.00001v2"
              rel="alternate" type="text/html" />
        <link title="pdf" href="http://arxiv.org/pdf/2401.00001v2.pdf"
              rel="related" type="application/pdf" />
        <arxiv:license>http://arxiv.org/licenses/nonexclusive-distrib/1.0/</arxiv:license>
      </entry>
    </feed>"""

    paper = _parse_arxiv_feed(xml)[0]

    assert paper.abs_url == "https://arxiv.org/abs/2401.00001v2"
    assert paper.pdf_url == "https://arxiv.org/pdf/2401.00001v2"
    assert paper.license_uri == ("http://arxiv.org/licenses/nonexclusive-distrib/1.0/")
    assert paper.abstract == full_abstract

@pytest.mark.parametrize(
    ("arxiv_id", "url", "expected"),
    [
        (
            "2401.00001v2",
            "https://arxiv.org/pdf/2401.00001v2.pdf",
            "https://arxiv.org/pdf/2401.00001v2",
        ),
        (
            "2401.00001",
            "https://arxiv.org/pdf/2401.00001v3",
            "https://arxiv.org/pdf/2401.00001v3",
        ),
        (
            "hep-th/9901001",
            "",
            "https://arxiv.org/pdf/hep-th/9901001",
        ),
    ],
)
def test_canonical_arxiv_pdf_url_accepts_only_matching_arxiv_papers(
    arxiv_id, url, expected
):
    assert canonicalize_arxiv_pdf_url(arxiv_id, url) == expected

@pytest.mark.parametrize(
    ("arxiv_id", "expected"),
    [
        ("2401.00001", "2401.00001"),
        ("2401.00001v3", "2401.00001"),
        ("hep-th/9901001v2", "hep-th/9901001"),
    ],
)
def test_canonical_arxiv_work_id_strips_only_the_version(arxiv_id, expected):
    assert canonical_arxiv_work_id(arxiv_id) == expected

@pytest.mark.parametrize(
    "url",
    [
        "http://arxiv.org/pdf/2401.00001",
        "https://export.arxiv.org/pdf/2401.00001",
        "https://arxiv.org:444/pdf/2401.00001",
        "https://user@arxiv.org/pdf/2401.00001",
        "https://arxiv.org/pdf/2401.00002",
        "https://arxiv.org/pdf/2401.00001?download=1",
        "https://arxiv.org/abs/2401.00001",
    ],
)
def test_canonical_arxiv_pdf_url_rejects_unsafe_or_mismatched_urls(url):
    with pytest.raises(ArxivPdfError, match="invalid_arxiv_pdf_url"):
        canonicalize_arxiv_pdf_url("2401.00001", url)

class _PdfResponse:
    def __init__(self, data, *, url, media_type="application/pdf"):
        self._data = data
        self._offset = 0
        self._url = url
        self.headers = {
            "Content-Type": media_type,
            "Content-Length": str(len(data)),
        }
        self.read_sizes = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return self._url

    def read(self, size=-1):
        self.read_sizes.append(size)
        if size < 0:
            raise AssertionError("PDF response must be read in bounded chunks")
        result = self._data[self._offset : self._offset + size]
        self._offset += len(result)
        return result

def test_fetch_arxiv_pdf_streams_hashes_and_reuses_cache_offline(tmp_path, monkeypatch):
    strict_policy = load_network_policy(
        {
            "network": {
                "mode": "strict",
                "proxy": {"mode": "direct"},
                "cache": {"root": str(tmp_path / "network-cache")},
            },
        },
        config_dir=tmp_path,
    )
    cache = NetworkCache(strict_policy.cache_root, max_age_seconds=600)
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        network_policy=strict_policy,
        network_cache=cache,
    )
    data = b"%PDF-1.7\n" + (b"x" * 70000)
    response = _PdfResponse(
        data,
        url="https://arxiv.org/pdf/2401.00001v2",
    )
    monkeypatch.setattr(
        "edara.search.arxiv_fulltext._open_live",
        lambda *args: (response, "direct"),
    )

    live = adapter.fetch_arxiv_pdf("2401.00001v2")

    assert live.data == data
    assert live.sha256 == hashlib.sha256(data).hexdigest()
    assert live.size_bytes == len(data)
    assert live.retrieval == "live"
    assert live.network_mode == "strict"
    assert live.network_mode_source == "config"
    assert live.proxy_source == "direct"
    assert len(response.read_sizes) >= 2
    assert max(response.read_sizes) <= 64 * 1024

    offline_policy = load_network_policy(
        {
            "network": {
                "mode": "offline",
                "proxy": {"mode": "direct"},
                "cache": {"root": str(strict_policy.cache_root)},
            },
        },
        config_dir=tmp_path,
    )
    offline = SearchAdapter(
        rate_limit_delay=0.0,
        network_policy=offline_policy,
        network_cache=cache,
    )
    monkeypatch.setattr(
        "edara.search.arxiv_fulltext._open_live",
        lambda *args: (_ for _ in ()).throw(AssertionError("opened")),
    )

    cached = offline.fetch_arxiv_pdf("2401.00001v2")

    assert cached.data == data
    assert cached.sha256 == live.sha256
    assert cached.retrieval == "cache"
    assert cached.network_mode == "offline"

def test_fetch_arxiv_pdf_offline_miss_opens_no_transport(tmp_path, monkeypatch):
    policy, cache = _search_policy_and_cache(tmp_path, "offline")
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        network_policy=policy,
        network_cache=cache,
    )
    opened = []
    monkeypatch.setattr(
        "edara.search.arxiv_fulltext._open_live",
        lambda *args: opened.append(args),
    )

    with pytest.raises(ArxivPdfError, match="cache_miss"):
        adapter.fetch_arxiv_pdf("2401.00001")

    assert opened == []

def test_from_config_constructs_configured_network_cache(tmp_path):
    config_path = tmp_path / "config.yaml"
    cache_root = tmp_path / "configured-cache"
    config_path.write_text(
        "\n".join(
            [
                "network:",
                "  mode: offline",
                "  proxy:",
                "    mode: direct",
                "  cache:",
                f"    root: '{cache_root.as_posix()}'",
                "    max_age_sec: 1234",
                "search:",
                "  rate_limit_delay: 0",
                "  anchor:",
                "    primary_provider_min_results: 4",
                "    arxiv_pdf_max_bytes: 50331648",
                "    openalex_fallback_enabled: true",
                "  sources:",
                "    - arxiv",
                "    - openalex",
            ]
        ),
        encoding="utf-8",
    )

    adapter = SearchAdapter.from_config(str(config_path))

    assert adapter.network_cache is not None
    assert adapter.network_cache.root == cache_root.resolve()
    assert adapter.network_cache.max_age_seconds == 1234
    assert adapter.literature_index is not None
    assert adapter.literature_index.path == (cache_root / "literature.sqlite3").resolve()
    assert adapter.stage0_primary_min_results == 4
    assert adapter.openalex_enabled is True
    assert adapter.stage0_openalex_supplement is True
    assert adapter.arxiv_pdf_max_bytes == 48 * 1024 * 1024

def test_from_config_accepts_registered_literature_sources(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        """
network:
  mode: strict
  proxy:
    mode: direct
search:
  sources: [arxiv, openalex]
  anchor:
    openalex_fallback_enabled: true
""",
        encoding="utf-8",
    )
    adapter = SearchAdapter.from_config(str(config_path))
    assert adapter.openalex_enabled is True

    config_path.write_text(
        "search:\n  sources: [arxiv, semantic_scholar, openalex]\n",
        encoding="utf-8",
    )
    adapter = SearchAdapter.from_config(str(config_path))
    assert adapter.sources == ("arxiv", "semantic_scholar", "openalex")

def test_fetch_arxiv_pdf_uses_configured_default_bound(tmp_path, monkeypatch):
    policy = load_network_policy(
        {"network": {"mode": "strict", "proxy": {"mode": "direct"}}},
        config_dir=tmp_path,
    )
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        network_policy=policy,
        arxiv_pdf_max_bytes=48 * 1024 * 1024,
    )
    observed = {}

    def fetch(*args, **kwargs):
        observed.update(kwargs)
        return _PdfResponse(
            b"%PDF-1.7\ncomplete", url="https://arxiv.org/pdf/2401.00001"
        )

    monkeypatch.setattr("edara.search.adapter._fetch_arxiv_pdf", fetch)

    adapter.fetch_arxiv_pdf("2401.00001")

    assert observed["max_bytes"] == 48 * 1024 * 1024
    assert DEFAULT_PDF_MAX_BYTES > 25 * 1024 * 1024

def test_arxiv_pdf_bound_rejects_values_above_absolute_ceiling():
    with pytest.raises(SearchAPIError, match="arxiv_pdf_max_bytes_invalid"):
        SearchAdapter(arxiv_pdf_max_bytes=MAX_PDF_BYTES + 1)

def test_fetch_arxiv_pdf_rejects_oversize_before_read(tmp_path, monkeypatch):
    policy = load_network_policy(
        {"network": {"mode": "strict", "proxy": {"mode": "direct"}}},
        config_dir=tmp_path,
    )
    adapter = SearchAdapter(rate_limit_delay=0.0, network_policy=policy)
    response = _PdfResponse(
        b"%PDF-1.7\n",
        url="https://arxiv.org/pdf/2401.00001",
    )
    response.headers["Content-Length"] = str(MAX_PDF_BYTES + 1)
    monkeypatch.setattr(
        "edara.search.arxiv_fulltext._open_live",
        lambda *args: (response, "direct"),
    )

    with pytest.raises(ArxivPdfError, match="pdf_too_large"):
        adapter.fetch_arxiv_pdf("2401.00001")

    assert response.read_sizes == []

def test_fetch_arxiv_pdf_rejects_truncated_content_length(tmp_path, monkeypatch):
    policy = load_network_policy(
        {"network": {"mode": "strict", "proxy": {"mode": "direct"}}},
        config_dir=tmp_path,
    )
    adapter = SearchAdapter(rate_limit_delay=0.0, network_policy=policy)
    response = _PdfResponse(
        b"%PDF-1.7\ntruncated",
        url="https://arxiv.org/pdf/2401.00001",
    )
    response.headers["Content-Length"] = str(len(response._data) + 10)
    monkeypatch.setattr(
        "edara.search.arxiv_fulltext._open_live",
        lambda *args: (response, "direct"),
    )

    with pytest.raises(ArxivPdfError, match="invalid_content_length"):
        adapter.fetch_arxiv_pdf("2401.00001")

def test_fetch_arxiv_pdf_retries_transient_provider_error(tmp_path, monkeypatch):
    policy = load_network_policy(
        {"network": {"mode": "strict", "proxy": {"mode": "direct"}}},
        config_dir=tmp_path,
    )
    adapter = SearchAdapter(rate_limit_delay=0.0, network_policy=policy)
    response = _PdfResponse(
        b"%PDF-1.7\ncomplete",
        url="https://arxiv.org/pdf/2401.00001",
    )
    calls = []

    def open_live(*args):
        calls.append(args)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                args[2], 503, "temporarily unavailable", {}, None
            )
        return response, "direct"

    monkeypatch.setattr("edara.search.arxiv_fulltext._open_live", open_live)
    monkeypatch.setattr("edara.search.arxiv_fulltext.time.sleep", lambda _: None)

    artifact = adapter.fetch_arxiv_pdf("2401.00001")

    assert artifact.data == response._data
    assert len(calls) == 2


def test_fetch_arxiv_pdf_preserves_rate_limit_diagnostic(tmp_path, monkeypatch):
    policy = load_network_policy(
        {"network": {"mode": "strict", "proxy": {"mode": "direct"}}},
        config_dir=tmp_path,
    )
    adapter = SearchAdapter(rate_limit_delay=0.0, network_policy=policy)
    calls = []

    def open_live(*args):
        calls.append(args)
        raise urllib.error.HTTPError(args[2], 429, "rate limited",
                                    {"Retry-After": "120"}, None)

    monkeypatch.setattr("edara.search.arxiv_fulltext._open_live", open_live)
    monkeypatch.setattr("edara.search.arxiv_fulltext.time.sleep",
                        lambda _: pytest.fail("Retry-After beyond this bounded call was ignored"))
    with pytest.raises(ArxivPdfError) as caught:
        adapter.fetch_arxiv_pdf("2401.00001")
    assert caught.value.category == "rate_limited"
    assert caught.value.http_status == 429
    assert caught.value.retry_after == "120"
    assert caught.value.phase == "response_headers"
    assert len(calls) == 1


def test_fetch_arxiv_pdf_honors_bounded_retry_after(tmp_path, monkeypatch):
    policy = load_network_policy(
        {"network": {"mode": "strict", "proxy": {"mode": "direct"}}},
        config_dir=tmp_path,
    )
    adapter = SearchAdapter(rate_limit_delay=0.0, network_policy=policy)
    response = _PdfResponse(b"%PDF-1.7\ncomplete", url="https://arxiv.org/pdf/2401.00001")
    calls, waits = [], []

    def open_live(*args):
        calls.append(args)
        if len(calls) == 1:
            raise urllib.error.HTTPError(args[2], 429, "rate limited",
                                        {"Retry-After": "2"}, None)
        return response, "direct"

    monkeypatch.setattr("edara.search.arxiv_fulltext._open_live", open_live)
    monkeypatch.setattr("edara.search.arxiv_fulltext.time.sleep", waits.append)
    assert adapter.fetch_arxiv_pdf("2401.00001").data == response._data
    assert waits == [2.0]

def test_arxiv_pdf_stream_deadline_prevents_slow_stream_hang():
    from edara.search.arxiv_fulltext import _stream_pdf

    response = _PdfResponse(
        b"%PDF-1.7\ncomplete", url="https://arxiv.org/pdf/2401.00001"
    )

    with pytest.raises(TimeoutError, match="pdf_stream_timeout"):
        _stream_pdf(response, 1024, deadline=0.0)

    assert response.read_sizes == []

def _search_policy_and_cache(tmp_path, mode):
    policy = load_network_policy({"network": {"mode": mode}}, config_dir=tmp_path)
    return policy, NetworkCache(policy.cache_root, max_age_seconds=600)

def test_search_cached_hit_does_not_open_transport(tmp_path, monkeypatch):
    policy, cache = _search_policy_and_cache(tmp_path, "cached")
    monkeypatch.setattr(
        cache,
        "read",
        lambda *args: {
            "body": {
                "results": [
                    {
                        "id": "https://openalex.org/WCACHED",
                        "display_name": "Cached title",
                        "authorships": [],
                        "publication_year": 2024,
                        "primary_location": {"source": {"display_name": "ICML"}},
                        "ids": {},
                        "abstract_inverted_index": {"cached": [0]},
                        "cited_by_count": 1,
                    }
                ],
            },
        },
    )
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        network_policy=policy,
        network_cache=cache,
    )
    monkeypatch.setattr(
        adapter,
        "_open_transport",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("opened")),
        raising=False,
    )

    papers = adapter._search_openalex("cached", 5, None, None)

    assert papers[0].provider_record_id == "WCACHED"

def test_search_cached_miss_fetches_and_populates_cache(tmp_path):
    policy, cache = _search_policy_and_cache(tmp_path, "cached")
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        network_policy=policy,
        network_cache=cache,
    )

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"results": []}).encode("utf-8")

    calls = []

    def open_transport(*args, **kwargs):
        calls.append(args[1])
        return Response()

    adapter._open_transport = open_transport

    assert adapter._search_openalex("refresh", 5, None, None) == []
    assert list(cache.root.rglob("*.json"))
    cache.write = lambda *args: (_ for _ in ()).throw(
        NetworkCacheError("write failed", category="cache_invalid")
    )
    with pytest.raises(SearchAPIError, match="cache_invalid"):
        adapter._search_openalex("second refresh", 5, None, None)
    assert len(calls) == 2

def test_search_offline_miss_opens_no_transport(tmp_path, monkeypatch):
    policy, cache = _search_policy_and_cache(tmp_path, "offline")
    adapter = SearchAdapter(
        rate_limit_delay=0.0,
        network_policy=policy,
        network_cache=cache,
    )
    monkeypatch.setattr(
        adapter,
        "_open_transport",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("opened")),
        raising=False,
    )

    with pytest.raises(SearchAPIError, match="cache_miss"):
        adapter._search_openalex("offline", 5, None, None)


def test_provider_health_isolated_by_operation_and_snapshot(tmp_path):
    policy, cache = _search_policy_and_cache(tmp_path, "cached")
    adapter = SearchAdapter(rate_limit_delay=0.0, network_policy=policy,
                            network_cache=cache, sources=("arxiv", "openalex"))
    adapter._health_journal.mark("arxiv", category="timeout", operation="fulltext",
                                 cooldown_seconds=600)
    assert adapter.provider_availability("arxiv", operation="search") == "healthy"
    assert adapter.provider_availability("arxiv", operation="fulltext") == "degraded"
    snapshot = adapter.availability_snapshot(("arxiv",), operation="fulltext")
    assert snapshot["operation"] == "fulltext"
    assert snapshot["providers"][0]["state"] == "degraded"


def test_search_provider_snapshot_matches_retrieval_contract(tmp_path):
    from edara.agent.retrieval_availability import validate_snapshot
    policy, cache = _search_policy_and_cache(tmp_path, "cached")
    adapter = SearchAdapter(rate_limit_delay=0.0, network_policy=policy,
                            network_cache=cache, sources=("arxiv",))
    adapter._health_journal.mark("arxiv", category="timeout", operation="search",
                                 cooldown_seconds=600)
    snapshot = adapter.availability_snapshot(("arxiv",), operation="search")
    validate_snapshot(snapshot)
    assert set(snapshot["providers"][0]) == {"provider", "state", "diagnostic"}


def test_provider_quarantine_expires_and_allows_probe(tmp_path):
    from edara.search.provider_health import ProviderHealthJournal

    now = [100.0]
    journal = ProviderHealthJournal(tmp_path / "provider-health.json", clock=lambda: now[0])
    journal.quarantine("openalex", category="authentication_required")
    assert journal.is_quarantined("openalex")
    assert journal.availability("openalex") == "quarantined"
    now[0] += 301
    assert not journal.is_quarantined("openalex")
    assert journal.availability("openalex") == "healthy"
    journal.mark("openalex", category="probe_ok", cooldown_seconds=1)
    assert journal.availability("openalex") == "degraded"


def test_provider_health_separates_endpoint_operation_keys(tmp_path):
    from edara.search.provider_health import ProviderHealthJournal

    journal = ProviderHealthJournal(tmp_path / "provider-health.json")
    journal.mark("openalex", endpoint="primary", operation="search",
                 category="timeout", cooldown_seconds=60)
    journal.mark("openalex", endpoint="mirror", operation="search",
                 category="timeout", cooldown_seconds=60)
    assert journal.availability("openalex", endpoint="primary") == "degraded"
    assert journal.availability("openalex", endpoint="mirror") == "degraded"
    assert len(journal.snapshot()["providers"]) == 2
