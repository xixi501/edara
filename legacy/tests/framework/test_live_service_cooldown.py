"""Public HTTP throttling shares atomic capture and admission, without a retry loop."""
import asyncio
from copy import deepcopy

import pytest

from edara.framework.domain.workspace import AdmissionWait
from edara.framework.storage import fulltexts, cooldowns
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.science_repository import create_science_run
from edara.framework.storage.workspace import Workspace, dump
from test_live_literature_authorization import repository, grant, service, Transport, prepared_request, QUOTE


class Clock:
    value = 1000.0

    def __call__(self):
        return self.value


class Throttled(Transport):
    async def search(self, provider, query):
        self.search_calls += 1
        return {"payload": {"provider": provider, "query": query, "raw": None,
                            "diagnostic": "http_status_429"},
            "raw_http": [{"request": {"method": "GET", "url": "https://export.arxiv.org/api/query"},
                "status_code": 429, "headers": {}, "body_base64": "", "body_complete": True}],
            "cost_microusd": 0}


def setup(tmp_path):
    repo = repository(tmp_path)
    clock = Clock()
    repo.workspace.clock = clock
    return repo, clock, grant(repo, "throttled-worker")


def deadline(repo):
    with repo.workspace.connection() as db:
        return db.execute("SELECT until FROM service_cooldowns WHERE operation_id='throttled'").fetchone()[0]


def another_campaign(repo):
    workspace = repo.workspace
    workspace.create_campaign("independent-campaign", 30_000_000)
    fulltexts.configure(workspace, "independent-campaign", 12, 15)
    other = create_science_run(workspace, "explicit-live-input", "independent-campaign", "fixture-account",
        settings=deepcopy(repo.runtime_settings()))
    with workspace.transaction() as db:
        db.execute("INSERT INTO live_configs VALUES (?,?)", (other.run_id, dump(repo.live_config())))
    return other


def test_throttled_capture_blocks_another_campaign_without_reserving_or_resending(tmp_path):
    repo, clock, task = setup(tmp_path)
    first = service(repo, Throttled())
    found = asyncio.run(first.search(task, "throttled", "arxiv", "first query"))
    assert found["status"] == "failed" and found["error"] == "http_status_429"
    assert deadline(repo) == 1300
    assert ResourceLedger(repo).row("throttled")["slot_active"] is False
    other = another_campaign(repo)
    other_task, transport = grant(other, "different-worker"), Transport()
    tool = service(other, transport)
    for _ in range(2):
        with pytest.raises(AdmissionWait) as wait:
            asyncio.run(tool.search(other_task, "different-query", "arxiv", "independent query"))
        assert wait.value.retry_at == 1300
    waiting = ResourceLedger(other).row("different-query")
    assert waiting["phase"] == "prepared" and waiting["send_count"] == 0
    assert waiting["reserved_microusd"] == 0 and not waiting["slot_active"]
    assert transport.search_calls == 0 and len(ResourceLedger(other).rows()) == 1
    assert ResourceLedger(other).summary()["provider_cooldowns"] == [
        {"account_id": "literature:arxiv", "retry_at": 1300}]
    clock.value = 1301
    assert asyncio.run(tool.search(other_task, "different-query", "arxiv", "independent query"))["status"] == "ok"
    assert transport.search_calls == 1
    # A saved 429 remains a failed service fact; replay cannot refresh its clock.
    assert asyncio.run(first.search(task, "throttled", "arxiv", "first query")) == found
    assert first.transport.search_calls == 1 and deadline(repo) == 1300


def test_capture_publishes_response_slot_release_and_cooldown_in_one_transaction(tmp_path, monkeypatch):
    repo, clock, task = setup(tmp_path)
    original, seen = cooldowns.record, []
    def inspect_atomic(db, operation, reference, observation):
        assert db.in_transaction
        assert db.execute("SELECT slot_active FROM operations WHERE operation_id='throttled'").fetchone()[0] == 0
        with repo.workspace.connection() as outside:
            # A separate reader still sees the old slot until the entire capture commits.
            seen.append(tuple(outside.execute("SELECT phase,slot_active FROM operations WHERE operation_id='throttled'").fetchone()))
            assert outside.execute("SELECT count(*) FROM service_cooldowns").fetchone()[0] == 0
        return original(db, operation, reference, observation)
    monkeypatch.setattr(cooldowns, "record", inspect_atomic)
    asyncio.run(service(repo, Throttled()).search(task, "throttled", "arxiv", "query"))
    assert seen == [("dispatching", 1)] and deadline(repo) == 1300


def test_saved_429_recovers_without_new_send_or_new_cooldown_and_unknown_stays_unknown(tmp_path):
    repo, clock, task = setup(tmp_path)
    ledger = ResourceLedger(repo)
    ledger.prepare("unknown-search", task, prepared_request("arxiv", "uncertain old query"), QUOTE, kind="search")
    assert ledger.claim("unknown-search").status == "granted"
    ledger.unknown("unknown-search", "Transport outcome unavailable")
    unknown = ledger.row("unknown-search")
    def crash(boundary, operation):
        if boundary == "after_response_saved":
            raise RuntimeError("raw 429 captured")
    transport = Throttled()
    tool = service(repo, transport)
    tool.calls = AsyncCalls(repo, fault=crash)
    with pytest.raises(RuntimeError, match="429 captured"):
        asyncio.run(tool.search(task, "throttled", "arxiv", "another query"))
    assert deadline(repo) == 1300
    assert ledger.row("throttled")["phase"] == "received_unsettled"
    assert ledger.claim("unknown-search").status == "unknown" and ledger.row("unknown-search") == unknown
    clock.value = 1050
    reopened = Workspace(repo.workspace.root, clock=clock).run(repo.run_id)
    recovered = service(reopened, transport)
    assert asyncio.run(recovered.search(reopened.task(task.task_id), "throttled", "arxiv", "another query"))["status"] == "failed"
    assert transport.search_calls == 1 and deadline(reopened) == 1300
    assert ResourceLedger(reopened).row("throttled")["cost_microusd"] == 0
    assert ResourceLedger(reopened).row("unknown-search") == unknown
