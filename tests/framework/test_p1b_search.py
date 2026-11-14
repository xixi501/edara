from __future__ import annotations

from edara.framework.p1b.models import WorkItem
from edara.framework.p1b.search import FakeSearchClient, parse_arxiv

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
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
    works = parse_arxiv(ATOM)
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
    from edara.framework.p1b import search as p1b_search
    from edara.framework.providers.live import tcp_keepalive_socket_options

    captured = {}

    class RecordingTransport(httpx.MockTransport):
        def __init__(self, **kwargs):
            captured["transport_kwargs"] = kwargs
            super().__init__(lambda request: httpx.Response(200, content=ATOM.encode()))

    real_client = httpx.Client

    def recording_client(*args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return real_client(*args, **kwargs)

    monkeypatch.setattr(p1b_search.httpx, "HTTPTransport", RecordingTransport)
    monkeypatch.setattr(p1b_search.httpx, "Client", recording_client)

    works = p1b_search.ArxivSearchClient(timeout=45.0).search("radiance fields")
    assert len(works) == 1
    assert captured["transport_kwargs"]["socket_options"] == tcp_keepalive_socket_options()
    assert captured["timeout"].connect == 30.0
    assert captured["timeout"].write == 45.0
    assert captured["timeout"].pool == 30.0
    assert captured["timeout"].read == 45.0
