"""Free public GET closure releases a slot, never its unknown outcome or identity."""
import asyncio
from copy import deepcopy
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import RetrievalPolicy
from edara.framework.providers.live_literature import LiveLiteratureTransport, ClosedPublicGet
from edara.framework.storage import public_get, fulltexts
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.science_repository import create_science_run
from edara.framework.storage.workspace import dump
from test_live_literature_authorization import repository, grant, service, Transport, QUOTE, prepared_request


class Broken(httpx.AsyncBaseTransport):
    def __init__(self, close_fails=False):
        self.requests, self.closed, self.close_fails = [], False, close_fails

    async def handle_async_request(self, request):
        self.requests.append(request)
        raise httpx.RemoteProtocolError("response unavailable", request=request)

    async def aclose(self):
        if self.close_fails:
            raise httpx.RemoteProtocolError("close unconfirmed")
        self.closed = True


def setup(tmp_path, monkeypatch, *, enabled=True, close_fails=False):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(release_closed_public_get_slots=enabled))
    task = grant(repo, "worker")
    network = Broken(close_fails)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: network)
    tool = service(repo, LiveLiteratureTransport(repo.live_config().retrieval))
    return repo, task, tool, network


def test_actual_closed_transport_keeps_unknown_but_releases_only_its_slot_and_replays(tmp_path, monkeypatch):
    repo, task, tool, network = setup(tmp_path, monkeypatch)
    result = asyncio.run(tool.search(task, "lost", "arxiv", "a public query"))
    assert result["status"] == "outcome_unknown" and result["retryable"] is False
    assert network.closed and len(network.requests) == 1
    assert network.requests[0].method == "GET" and "authorization" not in network.requests[0].headers
    ledger = ResourceLedger(repo)
    first = ledger.row("lost")
    assert first["phase"] == "outcome_unknown" and not first["slot_active"]
    assert first["send_count"] == 1 and first["cost_microusd"] is None and first["reserved_microusd"] == 0
    assert first["response"] is None and first["public_get_slot_release"]["released_resource"] == "account_slot_only"
    assert asyncio.run(tool.search(task, "lost", "arxiv", "a public query")) == result
    assert ledger.row("lost") == first and len(network.requests) == 1
    assert repo.inspect("search") == []  # Unknown is not an empty search receipt.
    assert asyncio.run(tool.search(task, "renamed", "arxiv", " A  PUBLIC QUERY "))["status"] == "blocked_previous_unknown"
    assert len(ledger.rows()) == 1 and len(network.requests) == 1
    other = service(repo, Transport())
    assert asyncio.run(other.search(task, "independent", "arxiv", "a different scientific query"))["status"] == "ok"


@pytest.mark.parametrize("enabled,close_fails", [(False, False), (True, True)])
def test_absent_opt_in_or_unconfirmed_close_keeps_account_slot(tmp_path, monkeypatch, enabled, close_fails):
    repo, task, tool, network = setup(tmp_path, monkeypatch, enabled=enabled, close_fails=close_fails)
    with pytest.raises(FrameworkError) as failed:
        asyncio.run(tool.search(task, "lost", "arxiv", "query"))
    assert failed.value.code == "outcome_unknown"
    row = ResourceLedger(repo).row("lost")
    assert row["phase"] == "outcome_unknown" and row["slot_active"]
    assert public_get.receipt(repo, "lost") is None and len(network.requests) == 1


def test_renamed_request_in_another_run_and_prepared_racer_cannot_send(tmp_path, monkeypatch):
    repo, task, tool, _ = setup(tmp_path, monkeypatch)
    ledger = ResourceLedger(repo)
    ledger.prepare("prepared-racer", task, prepared_request("arxiv", "same query"), QUOTE, kind="search")
    assert asyncio.run(tool.search(task, "original", "arxiv", "same query"))["status"] == "outcome_unknown"
    with pytest.raises(FrameworkError) as conflict:
        ledger.claim("prepared-racer")
    assert conflict.value.code == "prior_unknown_request" and ledger.row("prepared-racer")["send_count"] == 0
    repo.workspace.create_campaign("another-campaign", 30_000_000)
    fulltexts.configure(repo.workspace, "another-campaign", 12, 15)
    other = create_science_run(repo.workspace, "explicit-live-input", "another-campaign", "fixture-account",
        settings=deepcopy(repo.runtime_settings()))
    with repo.workspace.transaction() as db:
        db.execute("INSERT INTO live_configs VALUES (?,?)", (other.run_id, dump(repo.live_config())))
    task_b, transport = grant(other, "new-worker"), Transport()
    result = asyncio.run(service(other, transport).search(task_b, "new-run-query", "arxiv", "SAME QUERY"))
    assert result["status"] == "blocked_previous_unknown" and transport.search_calls == 0
    assert ResourceLedger(other).rows() == [] and public_get.receipt(other, "original") is None


def test_legacy_reconciliation_requires_explicit_operator_evidence_and_is_idempotent(tmp_path, monkeypatch):
    repo, task, tool, _ = setup(tmp_path, monkeypatch, enabled=False)
    with pytest.raises(ClosedPublicGet) as lost:
        asyncio.run(tool.search(task, "legacy", "arxiv", "query"))
    # Simulate a pre-index legacy request; its saved request, fee and unknown stay intact.
    with repo.workspace.transaction() as db:
        db.execute("DELETE FROM public_get_keys WHERE operation_id='legacy'")
    ledger = ResourceLedger(repo)
    before = ledger.row("legacy")
    operator = {"authorization": "Explicit test operator authorization", "evidence_sha256": "a" * 64}
    with pytest.raises(FrameworkError):
        public_get.reconcile_stopped(repo, "legacy", lost.value.proof, operator)
    repo.pause(True)
    receipt = public_get.reconcile_stopped(repo, "legacy", lost.value.proof, operator)
    after = ledger.row("legacy")
    assert {k: v for k, v in after.items() if k not in {"slot_active", "public_get_slot_release"}} == {
        k: v for k, v in before.items() if k != "slot_active"}
    assert not after["slot_active"] and after["phase"] == "outcome_unknown"
    assert public_get.reconcile_stopped(repo, "legacy", lost.value.proof, operator) == receipt
    assert ledger.claim("legacy").status == "unknown"
    ledger.unknown("legacy", "Reopening cannot erase the existing receipt")
    assert ledger.row("legacy") == after


@pytest.mark.parametrize("mutation", ["model", "summary", "subject", "job", "decisions", "paid", "unconfirmed", "wrong_url"])
def test_exception_cannot_release_nonpublic_or_unbound_calls(tmp_path, monkeypatch, mutation):
    repo, task, tool, _ = setup(tmp_path, monkeypatch, enabled=False)
    with pytest.raises(ClosedPublicGet) as lost:
        asyncio.run(tool.search(task, "protected", "arxiv", "query"))
    repo.pause(True)
    proof = deepcopy(lost.value.proof)
    with repo.workspace.transaction() as db:
        if mutation in {"model", "summary", "subject", "job", "decisions"}:
            db.execute("UPDATE operations SET kind=? WHERE operation_id='protected'", (mutation,))
        elif mutation == "paid":
            quote = QUOTE.model_copy(update={"cost_bound_microusd": 60})
            db.execute("UPDATE operations SET quote=?,hold=60 WHERE operation_id='protected'", (dump(quote),))
    if mutation == "unconfirmed": proof["local_transport_closed"] = False
    if mutation == "wrong_url": proof["urls"] = ["https://api.deepseek.com/chat/completions"]
    before = ResourceLedger(repo).row("protected")
    with pytest.raises(FrameworkError):
        public_get.reconcile_stopped(repo, "protected", proof,
            {"authorization": "Only a free public GET", "evidence_sha256": "a" * 64})
    assert ResourceLedger(repo).row("protected") == before and public_get.receipt(repo, "protected") is None


def test_unknown_pdf_keeps_fulltext_reservation_and_does_not_retry_same_url(tmp_path):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(release_closed_public_get_slots=True))
    task = grant(repo, "worker")
    class LostPdf(Transport):
        async def fetch(self, source_id, url):
            self.fetch_calls += 1
            raise ClosedPublicGet(url, "RemoteProtocolError")
    transport = LostPdf()
    tool = service(repo, transport)
    found = asyncio.run(tool.search(task, "lookup", "arxiv", "source query"))
    result = asyncio.run(tool.acquire(task, "pdf", found["search_id"], 0))
    assert result["status"] == "outcome_unknown"
    assert ResourceLedger(repo).summary()["retrieval"]["pending"] == 1
    assert asyncio.run(tool.acquire(task, "new-pdf-id", found["search_id"], 0))["status"] == "blocked_previous_unknown"
    assert transport.fetch_calls == 1 and not repo.inspect("document")


EXIT_CHILD = r'''
import asyncio,os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
sys.path.insert(0,str(Path(sys.argv[1]).parent/'tests'/'framework'))
from offline_guard import install_network_guard
install_network_guard()
from edara.framework.storage.workspace import Workspace
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.providers.live_literature import ClosedPublicGet,search_url
from test_live_literature_authorization import service,Transport
repo=Workspace(Path(sys.argv[2])).run(sys.argv[3]);task=repo.task(sys.argv[4])
class Closed(Transport):
    async def search(self,provider,query):
        raise ClosedPublicGet(search_url(repo.live_config().retrieval,provider,query),'RemoteProtocolError')
def fault(boundary,operation):
    if boundary=='after_public_get_closed':os._exit(88)
tool=service(repo,Closed());tool.calls=AsyncCalls(repo,fault=fault)
asyncio.run(tool.search(task,'interrupted','arxiv','one interrupted query'))
'''


def test_process_exit_after_closure_receipt_replays_unknown_without_sending(tmp_path):
    repo = repository(tmp_path, retrieval=RetrievalPolicy(release_closed_public_get_slots=True))
    task = grant(repo, "worker")
    child = subprocess.run([sys.executable, "-c", EXIT_CHILD, str(Path(__file__).resolve().parents[2] / "src"),
        str(repo.workspace.root), repo.run_id, task.task_id], capture_output=True, text=True, timeout=45)
    assert child.returncode == 88, child.stdout + child.stderr
    ledger = ResourceLedger(repo)
    before = ledger.row("interrupted")
    assert before["phase"] == "outcome_unknown" and before["slot_active"] is False
    assert before["send_count"] == 1 and before["response"] is None
    transport = Transport()
    result = asyncio.run(service(repo, transport).search(task, "interrupted", "arxiv", "one interrupted query"))
    assert result["status"] == "outcome_unknown" and transport.search_calls == 0
    assert ledger.row("interrupted") == before
