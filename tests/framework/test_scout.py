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


def test_work_item_optional_fields_and_legacy_sqlite_roundtrip():
    legacy = {
        "source": "openalex",
        "external_id": "https://openalex.org/W1",
        "title": "Legacy Row",
        "authors": "Ada Lovelace",
        "year": "2024",
        "url": "https://example.org/w1",
        "abstract": "Saved abstract",
    }
    roundtrip = WorkItem.model_validate(legacy).model_dump(mode="json")
    assert roundtrip == legacy

    enriched = WorkItem(
        **legacy,
        citation_count=0,
        open_pdf_url="https://example.org/w1.pdf",
        publication_date="2024-05-01",
        doi="10.1000/w1",
    )
    dumped = enriched.model_dump(mode="json")
    assert dumped["citation_count"] == 0
    assert dumped["open_pdf_url"] == "https://example.org/w1.pdf"
    assert dumped["publication_date"] == "2024-05-01"
    assert dumped["doi"] == "10.1000/w1"


def test_parse_arxiv_populates_extended_metadata_fields():
    works = parse_arxiv(ATOM_FEED)
    assert works[0].publication_date == "2023-02-08"
    assert works[0].open_pdf_url == "https://arxiv.org/pdf/2302.04222v1"


def test_unified_default_sources_and_profiles_verifier_alias_isolation(tmp_path):
    from edara.framework.scout.sources import DEFAULT_SEARCH_SOURCES, AsyncMultiSearchClient
    from edara.framework.scout import cli as scout_cli
    from edara.framework.policy import cli as policy_cli
    from edara.framework.ui import cli as ui_cli
    from edara.framework.ui.profiles import ExecutionSettings, ProfileStore

    expected = ",".join(DEFAULT_SEARCH_SOURCES)
    assert DEFAULT_SEARCH_SOURCES == ("arxiv", "openalex", "crossref", "semantic_scholar")
    assert ExecutionSettings().supplement_source == expected
    assert scout_cli._parser().parse_args(["run", "--workspace", str(tmp_path), "--topic", "t"]).sources == expected
    assert policy_cli._parser().parse_args(["run", "--workspace", str(tmp_path)]).supplement_source == expected
    assert ui_cli._parser().parse_args([]).supplement_source == expected

    # Verify resolve_execution does not emit verifier_model_config / audit_model_config from fast_extract.
    from tests.framework.test_p1a_live_ledger import _profile
    store = ProfileStore(tmp_path / "root")
    base_model = _profile().model_dump(mode="json")
    m1 = store.save_model("fast", {**base_model, "profile_id": "fast", "model": "m-fast", "model_family": "fam-a"},
                          expected_version=None, idempotency_key="m1")["version_id"]
    m2 = store.save_model("author", {**base_model, "profile_id": "author", "model": "m-auth", "model_family": "fam-b"},
                          expected_version=None, idempotency_key="m2")["version_id"]
    ep = store.save_execution("exec1", {
        "mode": "fake",
        "roles": {"fast_extract": m1, "author_reasoning": m2},
    }, expected_version=None, idempotency_key="ep1")["version_id"]
    resolved = store.resolve_execution(ep, purpose="policy")
    assert "fast_extract_model_config" in resolved and "coverage_model_config" in resolved
    assert "verifier_model_config" not in resolved
    assert "audit_model_config" not in resolved

    # scout.cli --mode live uses build_default_multi_search_client across all 4 default sources.
    captured_clients = []
    class RecordingRunner:
        def __init__(self, workspace, client, **kwargs):
            captured_clients.append(client)
            self.db = type("DB", (), {"research_execution_context": None, "execution_cli_arguments": None})()
        def run(self, topic, query=None):
            return {"status": "done", "hits": 0}
        def close(self):
            pass

    import edara.framework.scout.cli as cli_mod
    orig_runner = cli_mod.ScoutRunner
    cli_mod.ScoutRunner = RecordingRunner
    try:
        rc = scout_main(["run", "--workspace", str(tmp_path), "--topic", "t", "--mode", "live"])
        assert rc == 0
    finally:
        cli_mod.ScoutRunner = orig_runner
    assert isinstance(captured_clients[0], AsyncMultiSearchClient)
    assert [c.source for c in captured_clients[0].clients] == list(DEFAULT_SEARCH_SOURCES)


def test_arxiv_coordinator_serializes_cross_loop_and_mixed_sync_async():
    import asyncio
    import threading
    import time
    import httpx
    from edara.framework.scout.sources import _ArxivCoordinator

    coord = _ArxivCoordinator()
    active = 0
    max_active = 0
    starts: list[float] = []
    state_lock = threading.Lock()
    min_interval = 0.06
    paper_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<feed xmlns="http://www.w3.org/2005/Atom">'
        b'<entry><id>http://arxiv.org/abs/2302.04222v1</id>'
        b'<title>Coordinator Test Paper</title>'
        b'<summary>Coordinator check.</summary>'
        b'<published>2023-02-08T00:00:00Z</published></entry></feed>'
    )

    def sync_handler(request):
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
            starts.append(time.monotonic())
        time.sleep(0.015)
        with state_lock:
            active -= 1
        return httpx.Response(200, content=paper_xml)

    async def async_handler(request):
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
            starts.append(time.monotonic())
        await asyncio.sleep(0.015)
        with state_lock:
            active -= 1
        return httpx.Response(200, content=paper_xml)

    sync_client = ArxivSearchClient(
        transport=httpx.MockTransport(sync_handler),
        min_interval_seconds=min_interval,
        _coordinator=coord,
    )
    async_client = ArxivSearchClient(
        transport=httpx.MockTransport(async_handler),
        min_interval_seconds=min_interval,
        _coordinator=coord,
    )

    errors: list[BaseException] = []

    def run_sync_worker(idx: int):
        try:
            works = sync_client.search(f"sync query {idx}")
            assert len(works) == 1
        except BaseException as exc:
            errors.append(exc)

    def run_async_loop_worker(idx: int):
        try:
            works = asyncio.run(async_client.asearch(f"async loop query {idx}"))
            assert len(works) == 1
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=run_async_loop_worker, args=(0,)),
        threading.Thread(target=run_sync_worker, args=(0,)),
        threading.Thread(target=run_async_loop_worker, args=(1,)),
        threading.Thread(target=run_sync_worker, args=(1,)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not errors
    assert max_active == 1
    assert len(starts) == 4
    gaps = [starts[i] - starts[i - 1] for i in range(1, len(starts))]
    assert all(gap >= min_interval - 0.005 for gap in gaps), f"Expected >= {min_interval}s spacing, got {gaps}"


def test_cli_entrypoints_offline_and_module_main(tmp_path, monkeypatch, capsys):
    import os
    import subprocess
    import sys
    import httpx
    from edara.framework.policy import cli as policy_cli
    from edara.framework.scout import cli as scout_cli
    from edara.framework.ui import cli as ui_cli
    from edara.framework.scout.sources import _ArxivCoordinator, build_default_multi_search_client

    src_root = str(Path(__file__).resolve().parents[2] / "src")
    env = {**os.environ, "PYTHONPATH": src_root + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else "")}

    # Subprocess -m --help checks (including policy.cli __main__ guard).
    policy_help = subprocess.run(
        [sys.executable, "-m", "edara.framework.policy.cli", "run", "--help"],
        capture_output=True, text=True, env=env, timeout=30,
    )
    assert policy_help.returncode == 0
    assert "--supplement-source" in policy_help.stdout

    for mod in ("edara.framework.scout.cli", "edara.framework.ui.cli"):
        res = subprocess.run(
            [sys.executable, "-m", mod, "--help"],
            capture_output=True, text=True, env=env, timeout=30,
        )
        assert res.returncode == 0
        assert res.stdout.strip()

    # scout/cli.py offline checks: invalid source, missing topic, live with MockTransport, admit missing hit-id.
    ws_scout = tmp_path / "scout_ws"
    assert scout_cli.main(["run", "--workspace", str(ws_scout), "--topic", "t", "--mode", "live", "--sources", "bogus"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "unknown_source"

    assert scout_cli.main(["run", "--workspace", str(ws_scout), "--mode", "fake"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "input_required"

    assert scout_cli.main(["admit", "--workspace", str(ws_scout), "--mode", "fake"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "input_required"

    def mock_builder(*, sources=(), disabled_sources=(), timeout=30.0):
        client = build_default_multi_search_client(sources=sources, disabled_sources=disabled_sources, timeout=timeout)
        transport = httpx.MockTransport(lambda req: (
            httpx.Response(200, content=b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>'
                                       b'<id>http://arxiv.org/abs/2401.12345v1</id><title>CLI Live Paper</title>'
                                       b'<summary>OK</summary><published>2024-01-01T00:00:00Z</published></entry></feed>')
            if "arxiv.org" in req.url.host
            else httpx.Response(200, json={"results": []})
        ))
        for child in client.clients:
            child.transport = transport
            child.min_interval_seconds = 0
            if hasattr(child, "_coordinator"):
                child._coordinator = _ArxivCoordinator()
        return client

    monkeypatch.setattr(scout_cli, "build_default_multi_search_client", mock_builder)
    assert scout_cli.main(["run", "--workspace", str(ws_scout), "--topic", "test", "--mode", "live", "--sources", "arxiv,openalex"]) == 0
    scout_out = json.loads(capsys.readouterr().out)
    assert scout_out["status"] in {"done", "partial"}
    db = Database(ws_scout / "research.db")
    try:
        assert db.fetchone("SELECT COUNT(*) n FROM scout_hits")["n"] >= 1
    finally:
        db.close()

    # policy/cli.py offline checks: supplement_source default/custom forwarding & retired policy loop.
    seen_configs = []
    class FakeEngine:
        def __init__(self, workspace, config, execution_id=None):
            seen_configs.append(dict(config))
        def run(self):
            return {"status": "inconclusive"}
        def close(self):
            pass

    monkeypatch.setattr(policy_cli, "build_tree_engine", FakeEngine)
    assert policy_cli.main(["run", "--workspace", str(tmp_path / "p1"), "--mode", "fake"]) == 0
    capsys.readouterr()
    assert seen_configs[-1]["supplement_source"] == "arxiv,openalex,crossref,semantic_scholar"

    assert policy_cli.main(["run", "--workspace", str(tmp_path / "p2"), "--mode", "fake", "--supplement-source", "arxiv,openalex"]) == 0
    capsys.readouterr()
    assert seen_configs[-1]["supplement_source"] == "arxiv,openalex"

    assert policy_cli.main(["run", "--workspace", str(tmp_path / "p3"), "--engine", "policy"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "policy_loop_retired"

    # ui/cli.py offline checks: missing uvicorn -> 2; --readonly + --policy-model-config forwards supplement_source.
    cfg_path = tmp_path / "policy_model.json"
    cfg_path.write_text('{"provider": "fake", "model": "fake"}', encoding="utf-8")
    captured_ui = {}
    monkeypatch.setattr("uvicorn.run", lambda app, host, port, log_level: captured_ui.update(
        read_only=app.state.read_only, policy_defaults=dict(app.state.policy_defaults), host=host, port=port, log_level=log_level
    ))
    assert ui_cli.main(["--workspace", str(tmp_path / "ui_ws"), "--readonly", "--policy-model-config", str(cfg_path)]) == 0
    capsys.readouterr()
    assert captured_ui["read_only"] is True
    assert captured_ui["policy_defaults"]["supplement_source"] == "arxiv,openalex,crossref,semantic_scholar"
    assert (captured_ui["host"], captured_ui["port"], captured_ui["log_level"]) == ("127.0.0.1", 8765, "warning")

    monkeypatch.setitem(sys.modules, "uvicorn", None)
    assert ui_cli.main([]) == 2
    assert "ui dependencies missing" in capsys.readouterr().err.lower()


def test_plan_queries_cleans_verbose_colon_subtitled_titles():
    verbose = "Keep the Cost Down: A Review on Methods to Optimize Memory Consumption"
    queries = plan_queries(verbose, max_queries=4)
    assert queries
    # Verbose colon-subtitled title should not emit colloquial meta prefix verbatim as the primary query.
    assert not queries[0].lower().startswith("keep the cost down")
    assert any("memory" in q.lower() for q in queries)
    # Short direct titles preserve exact first query.
    short_queries = plan_queries("graph neural networks", max_queries=3)
    assert short_queries[0] == "graph neural networks"
