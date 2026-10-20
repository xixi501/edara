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
