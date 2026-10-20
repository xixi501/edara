from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile
from edara.framework.p1a.client import BudgetExceeded, LiveModelClient, _parse_json_content
from edara.framework.p1a.db import now
from edara.framework.p1a.db import Database
from edara.framework.p1a.runner import SliceRunner
from edara.framework.providers.live import prepare_call


def _profile() -> ModelProfile:
    return ModelProfile(
        profile_id="p1a-test", account_id="test", rate_group="default",
        base_url="https://api.deepseek.com", model="deepseek-flash",
        credential_env="DEEPSEEK_API_KEY", context_window=128000, max_output_tokens=8192,
        context_margin=4096, capability_source="fixture", capability_verified=True,
        capability_basis="endpoint", model_family="deepseek",
        pricing=PriceProfile(version="fixture", input_microusd_per_million=300000,
            output_microusd_per_million=1200000, cached_input_microusd_per_million=6000,
            source_url="https://example.invalid/pricing", checked_on="2026-10-20", verified=True),
        parameters={"thinking": {"type": "disabled"}},
    )


def test_reservation_is_atomic_and_held_quotes_block_second_call(tmp_path: Path):
    db = Database(tmp_path / "research.db")
    profile = _profile()
    prepared = prepare_call(profile, [HumanMessage(content="fixture request")], [], output_limit=4096)
    budget = prepared.quote.cost_bound_microusd * 2 - 1
    client = LiveModelClient(db, profile, budget_microusd=budget)
    for job_id in ("job-a", "job-b"):
        db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                   (job_id, "paper-x", "atomize", "p1a", "running", "{}", now()))
    db.conn.commit()
    assert client.reserved() == 0
    client._reserve("call-a", "job-a", "atomize", prepared, "{}")
    assert client.reserved() == prepared.quote.cost_bound_microusd
    with pytest.raises(BudgetExceeded):
        client._reserve("call-b", "job-b", "atomize", prepared, "{}")
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1
    row = db.fetchone("SELECT phase, held_microusd FROM calls WHERE call_id='call-a'")
    assert row["phase"] == "prepared"
    assert row["held_microusd"] == prepared.quote.cost_bound_microusd
    db.close()


def test_live_missing_credential_creates_no_call(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    db = Database(tmp_path / "research.db")
    client = LiveModelClient(db, _profile(), budget_microusd=400_000)
    with pytest.raises(FrameworkError) as error:
        client.complete_json("system", "user", job_id="job-a", kind="atomize")
    assert error.value.code == "credential_missing"
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    db.close()


def test_restart_reconcile_closes_stale_dispatch_and_job(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    db = Database(workspace / "research.db")
    db.execute("INSERT INTO calls(call_id,job_id,kind,provider,model,phase,attempt,cost_microusd,held_microusd,created_at,updated_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("call-stale", "job-stale", "atomize", "live", "deepseek-flash", "dispatching", 1, 0, 123,
                now(), now()))
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,status,payload,created_at,started_at) VALUES(?,?,?,?,?,?,?)",
               ("job-stale", "paper-x", "atomize", "running", "{}", now(), now()))
    db.conn.commit()
    db.close()
    paper = tmp_path / "paper.md"
    paper.write_text("# T\n\n## Abstract\n\nA sentence.\n", encoding="utf-8")
    runner = SliceRunner(workspace, paper_path=paper, title="x", client=None)
    try:
        call = runner.db.fetchone("SELECT phase, held_microusd FROM calls WHERE call_id='call-stale'")
        job = runner.db.fetchone("SELECT status FROM jobs WHERE job_id='job-stale'")
        assert call["phase"] == "unknown"
        assert call["held_microusd"] == 123
        assert job["status"] == "blocked"
    finally:
        runner.close()


def test_json_fence_is_repaired_but_raw_is_preserved():
    assert _parse_json_content('```json\n{"verdict":"accepted"}\n```') == {"verdict": "accepted"}
    assert _parse_json_content('prefix {"score": 4} suffix') == {"score": 4}
