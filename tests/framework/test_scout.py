from __future__ import annotations

import json
from pathlib import Path

from edara.framework.p1a.db import Database
from edara.framework.scout.models import WorkItem
from edara.framework.scout.sources import ArxivSearchClient, FakeSearchClient, parse_arxiv
from edara.framework.scout.cli import main as scout_main
from edara.framework.scout.fake import heuristic_search
from edara.framework.scout.admission import AdmissionRunner, _pdf_url
from edara.framework.scout.runner import ScoutRunner, plan_queries


def test_plan_queries_is_bounded(tmp_path):
    queries = plan_queries("The topic of this paper is 3D language field modeling.", max_queries=3)
    assert len(queries) == 3
    assert all("3D language field modeling" in query for query in queries)


def test_scout_deduplicates_and_never_admits_evidence(tmp_path):
    client = FakeSearchClient(heuristic_search)
    runner = ScoutRunner(tmp_path, client, mode="fake", max_results=4, max_queries=2)
    try:
        result = runner.run("3D language field modeling")
        assert result["status"] == "done"
        assert result["hits"] == 2
        assert result["evidence"] == 0
        assert runner.db.fetchone("SELECT COUNT(*) n FROM scout_hits")["n"] == 2
        assert runner.db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='reference_use'")["n"] == 2
        assert runner.db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    finally:
        runner.close()


def test_scout_cli_fake(tmp_path, capsys):
    result = scout_main(["run", "--workspace", str(tmp_path), "--topic", "graph neural networks",
                         "--mode", "fake", "--max-queries", "2"])
    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["evidence"] == 0
    assert scout_main(["status", "--workspace", str(tmp_path)]) == 0
    assert scout_main(["references", "--workspace", str(tmp_path)]) == 0


def test_admit_reference_to_p1a_evidence(tmp_path):
    from tests.framework.test_p1a_slice import FIXTURE
    scout = ScoutRunner(tmp_path, FakeSearchClient(heuristic_search), mode="fake", max_queries=1)
    try:
        result = scout.run("graph neural networks")
        hit = scout.db.fetchone("SELECT * FROM scout_hits LIMIT 1")
    finally:
        scout.close()
    assert result["references"] == 2
    admission = AdmissionRunner(tmp_path)
    try:
        output = admission.run(hit["hit_id"], document=FIXTURE, mode="fake")
        assert output["status"] == "admitted"
        assert output["evidence"] > 0
        row = admission.db.fetchone("SELECT status,admitted_paper_id FROM scout_hits WHERE hit_id=?", (hit["hit_id"],))
        assert row["status"] == "admitted"
        assert row["admitted_paper_id"] == output["paper_id"]
        assert admission.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE status='admitted'")["n"] > 0
    finally:
        admission.close()


def test_arxiv_pdf_url_uses_https():
    assert _pdf_url("http://arxiv.org/abs/2311.00382v1") == "https://arxiv.org/pdf/2311.00382v1"
    assert _pdf_url("http://arxiv.org/abs/2311.00382v1", redirect=True) == "https://arxiv.org/pdf/2311.00382v1"


ATOM_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2302.04222v1</id>
    <title>LERF: Language Embedded Radiance Fields</title>
    <summary>We propose a language embedded radiance field.</summary>
    <published>2023-02-08T18:00:00Z</published>
    <author><name>Justin Kerr</name></author>
    <author><name>Chung Min Kim</name></author>
  </entry>
</feed>
"""


def test_parse_arxiv_entry():
    works = parse_arxiv(ATOM_FEED)
    assert len(works) == 1
    work = works[0]
    assert work.source == "arxiv"
    assert work.external_id == "2302.04222v1"
    assert work.title.startswith("LERF")
    assert work.authors == "Justin Kerr, Chung Min Kim"
    assert work.year == "2023"
    assert work.url.startswith("http://arxiv.org/abs/2302.04222")


def test_fake_search_records_queries():
    fixture = WorkItem(source="fixture", external_id="x", title="X", url="https://example.invalid/x")
    client = FakeSearchClient({"gap query": [fixture]})
    assert client.search("gap query") == [fixture]
    assert client.queries == ["gap query"]


def test_arxiv_search_configures_keepalive_transport_and_bounded_timeout(monkeypatch):
    import httpx
    from edara.framework.scout import sources as scout_sources
    from edara.framework.providers.live import tcp_keepalive_socket_options

    captured = {}

    class RecordingTransport(httpx.MockTransport):
        def __init__(self, **kwargs):
            captured["transport_kwargs"] = kwargs
            super().__init__(lambda request: httpx.Response(200, content=ATOM_FEED.encode()))

    real_client = httpx.Client

    def recording_client(*args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return real_client(*args, **kwargs)

    monkeypatch.setattr(scout_sources.httpx, "HTTPTransport", RecordingTransport)
    monkeypatch.setattr(scout_sources.httpx, "Client", recording_client)

    works = ArxivSearchClient(timeout=45.0).search("radiance fields")
    assert len(works) == 1
    assert captured["transport_kwargs"]["socket_options"] == tcp_keepalive_socket_options()
    assert captured["timeout"].connect == 30.0
    assert captured["timeout"].write == 45.0
    assert captured["timeout"].pool == 30.0
    assert captured["timeout"].read == 45.0
