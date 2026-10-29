from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from edara.framework.flow.runner import run_existing
from edara.framework.flow.full import run_full

from tests.framework.test_p2_slice import _runner
from tests.framework.test_bench_adapter import _case


def test_flow_resumes_p2_through_p3_and_p4b(tmp_path):
    runner = _runner(tmp_path)
    try:
        p2 = runner.run()
        assert p2["status"] == "done"
    finally:
        runner.close()
    result = run_existing(tmp_path / "workspace", mode="fake", repeats=2)
    assert result["status"] == "done"
    assert result["p3"]["proposal_id"]
    assert result["p4b"]["verdict"] in {"provisional_positive", "inconclusive"}
    assert (tmp_path / "workspace" / "flow.json").exists()


def test_full_fake_row_pipeline(tmp_path):
    case = _case(tmp_path, refs=3)
    from edara.framework.bench.case import materialize
    materialize(case, pdf_root=tmp_path / "papers", output_dir=tmp_path / "row")
    result = run_full(tmp_path / "row" / "row.json", tmp_path / "full", mode="fake")
    assert result["status"] == "done"
    assert result["p3"]["proposal_id"]
    assert result["p4b"]["verdict"] in {"provisional_positive", "inconclusive"}


@pytest.mark.parametrize("module_name,command,function,extra", [
    ("edara.framework.flow.cli", "run", "run_existing", []),
    ("edara.framework.flow.cli", "full", "run_full", ["--row", "row.json", "--topic-contract", "topic.json"]),
    ("edara.framework.bench.cli", "run-row", "run_row", ["--row", "row.json", "--topic-contract", "topic.json"]),
])
def test_combined_cli_forwards_explicit_review_suite(tmp_path, monkeypatch, module_name, command, function, extra):
    module = importlib.import_module(module_name)
    captured = {}
    def run(*args, **kwargs):
        captured.update(kwargs)
        return {"status": "done"}
    monkeypatch.setattr(module, function, run)
    from tests.framework.test_p1a_live_ledger import _profile
    profile = _profile().model_dump(mode="json")
    for name in ("r1.json", "r2.json", "r3.json", "arbiter.json"):
        (tmp_path / name).write_text(json.dumps(profile), encoding="utf-8")
    (tmp_path / "topic.json").write_text('{"user_topic":"Explicit fixture"}', encoding="utf-8")
    extra = [str(tmp_path / item) if item.endswith(".json") else item for item in extra]
    flags = [command, "--workspace", "fixture", "--mode", "live", *extra]
    for path in ("r1.json", "r2.json", "r3.json"):
        flags += ["--review-model-config", str(tmp_path / path)]
    flags += ["--review-arbiter-model-config", str(tmp_path / "arbiter.json")]
    assert module.main(flags) == 0
    assert captured["review_model_configs"] == [profile, profile, profile]
    assert captured["review_arbiter_model_config"] == profile
    assert captured["execution_context"]["source"] == "cli"
    if extra:
        assert captured["topic_contract"] == {"user_topic": "Explicit fixture"}


def test_live_raw_row_requires_declared_contract_before_calls(tmp_path, monkeypatch):
    from edara.framework.bench.pipeline import run_row
    from edara.framework.domain.contracts import FrameworkError
    from edara.framework.p1a.client import LiveModelClient
    calls = []
    monkeypatch.setattr(LiveModelClient, "complete_json", lambda *args, **kwargs: calls.append(kwargs))
    with pytest.raises(FrameworkError) as error:
        run_row(tmp_path / "missing-row.json", tmp_path / "live", mode="live")
    assert error.value.code == "topic_contract_required"
    assert not calls
    assert not (tmp_path / "live" / "research.db").exists()


def test_raw_row_preserves_explicit_contract_scope_and_constraints(tmp_path):
    from edara.framework.bench.case import materialize
    from edara.framework.bench.pipeline import run_row
    from edara.framework.p1a.db import Database
    from edara.framework.research.service import ResearchService
    case = _case(tmp_path, refs=3)
    materialize(case, pdf_root=tmp_path / "papers", output_dir=tmp_path / "row")
    contract = {"user_topic": "Explicit fixture research", "rq_ids": ["rq-1", "rq-2"],
                "scope_rq_ids": ["rq-2"], "brief": {"research_questions": ["First question?", "Second question?"]},
                "required_rq_ids_by_stage": {stage: ["rq-2"] for stage in ("idea", "method", "proposal")},
                "user_constraints": ["Use only isolated fixture data."], "out_of_scope": ["External data collection"]}
    result = run_row(tmp_path / "row" / "row.json", tmp_path / "bound", mode="fake",
                     topic_contract=contract, include_p4b=False)
    assert result["status"] == "p3_done"
    db = Database(tmp_path / "bound" / "research.db")
    try:
        actual = ResearchService(db.conn).current_contract()["payload"]
        assert actual["scope_rq_ids"] == ["rq-2"]
        assert actual["required_rq_ids_by_stage"] == contract["required_rq_ids_by_stage"]
        assert actual["user_constraints"] == contract["user_constraints"]
        assert actual["exclusion"] == contract["out_of_scope"]
    finally:
        db.close()
