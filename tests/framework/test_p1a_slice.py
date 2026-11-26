from __future__ import annotations

import json
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.client import BudgetExceeded, FakeModelClient
from edara.framework.p1a.runner import SliceRunner

FIXTURE = Path("tests/fixtures/p1a/paper.md")


class ScriptedClient(FakeModelClient):
    def __init__(self, db, *, empty_results=False):
        self.empty_results = empty_results
        super().__init__(db, atomizer=self.atomize, linker=self.link)

    def atomize(self, prompt: str) -> dict:
        data = json.loads(prompt)
        title = data["section_title"]
        if title == "Abstract":
            return {"atoms": [{
                "claim": "A hierarchical semantic field combines Gaussian primitives with SAM-derived masks.",
                "mechanism": "hierarchical semantic field",
                "conditions": ["indoor fixture"],
                "effect": "language grounding",
                "limitations": ["fixture only"],
                "quote": "We introduce a hierarchical semantic field for 3D language grounding."
            }], "statements": []}
        if title == "Method":
            return {"atoms": [{
                "claim": "The method builds a SAM hierarchy and assigns language features to Gaussians.",
                "mechanism": "hierarchical SAM tree",
                "conditions": ["multi-view masks"],
                "effect": "language features on 3D Gaussians",
                "limitations": ["fixture only"],
                "quote": "Our method builds a hierarchical SAM tree and assigns language features to 3D Gaussians."
            }], "statements": []}
        if title == "Results":
            if self.empty_results:
                return {"atoms": [], "statements": []}
            return {"atoms": [{
                "claim": "This claim has a quote that does not exist.",
                "mechanism": "invalid fixture",
                "conditions": [],
                "effect": "none",
                "limitations": [],
                "quote": "This sentence is not present in the fixture paper."
            }], "statements": [{
                "claim": "Boundary mIoU improves by 12 points on the fixture benchmark.",
                "dataset": "fixture benchmark",
                "metric": "boundary mIoU",
                "baseline": "fixture baseline",
                "result": "+12 points",
                "conditions": ["indoor fixture"],
                "limitations": ["indoor only"],
                "quote": "On the fixture benchmark, the method improves boundary mIoU by 12 points over the baseline."
            }]}
        return {"atoms": [], "statements": []}

    def link(self, prompt: str) -> dict:
        data = json.loads(prompt)
        atoms = data.get("atoms", [])
        statements = data.get("statements", [])
        if not atoms or not statements:
            return {"relations": []}
        return {"relations": [{
            "atom_id": atoms[0]["evidence_id"],
            "statement_id": statements[0]["evidence_id"],
            "relation": "supports",
            "reason": "The fixture result is consistent with the fixture mechanism.",
            "conditions": ["fixture"],
        }]}


class UnknownClient(ScriptedClient):
    def atomize(self, prompt: str) -> dict:
        raise FrameworkError("outcome_unknown", "fixture transport ambiguity")


class BudgetClient(ScriptedClient):
    def atomize(self, prompt: str) -> dict:
        raise BudgetExceeded("fixture budget exceeded")


def _runner(tmp_path: Path, client) -> SliceRunner:
    paper = tmp_path / "paper.md"
    paper.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    runner = SliceRunner(tmp_path / "workspace", paper_path=paper, title="Fixture Paper", client=None,
                         max_sections=3)
    runner.client = client(runner.db)
    return runner


def test_evidence_map_partial_admission_and_quote_gate(tmp_path):
    runner = _runner(tmp_path, ScriptedClient)
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["counts"]["admitted"] == 3
        assert result["counts"]["rejected"] == 1
        assert result["counts"]["relations"] == 1
        assert result["cost_microusd"] == 0
        map_path = tmp_path / "workspace" / "evidence_map.md"
        assert map_path.exists()
        text = map_path.read_text(encoding="utf-8")
        assert "hierarchical semantic field" in text
        assert "quote_missing" in text
        rejected = runner.db.fetchone("SELECT * FROM evidence WHERE status='rejected'")
        assert rejected is not None
        review_ev = runner.db.fetchone(
            "SELECT payload FROM events WHERE kind='review_recorded' AND json_extract(payload,'$.target_id')=? ORDER BY rowid DESC LIMIT 1",
            (rejected["evidence_id"],),
        )
        assert review_ev is not None
        review = json.loads(review_ev["payload"])
        assert review["verdict"] == "rejected"
        assert "quote_missing" in json.dumps(review["findings"])
        assert runner.db.fetchone("SELECT COUNT(*) n FROM evidence WHERE status='admitted'")["n"] == 3
    finally:
        runner.close()


def test_coverage_gap_is_non_blocking(tmp_path):
    runner = _runner(tmp_path, lambda db: ScriptedClient(db, empty_results=True))
    try:
        result = runner.run()
        assert result["status"] == "done"
        assert result["counts"]["admitted"] == 2
        cov_ev = runner.db.fetchone(
            "SELECT payload FROM events WHERE kind='review_recorded' "
            "AND json_extract(payload,'$.target_kind')='paper' "
            "AND json_extract(payload,'$.verdict')='accepted_with_limits' ORDER BY rowid DESC LIMIT 1"
        )
        assert cov_ev is not None
        coverage = json.loads(cov_ev["payload"])
        assert "coverage_gap" in json.dumps(coverage["findings"])
        assert result["counts"]["reviews"] >= 3
    finally:
        runner.close()


def test_unknown_stops_without_map(tmp_path):
    runner = _runner(tmp_path, UnknownClient)
    try:
        from edara.framework.execution.service import RuntimeService
        with pytest.raises(FrameworkError) as failure:
            runner.run()
        assert failure.value.code == "outcome_unknown"
        execution_id = failure.value.execution_id
        assert execution_id and RuntimeService(runner.db.conn).get_execution(execution_id)["status"] == "waiting"
        assert not (tmp_path / "workspace" / "evidence_map.md").exists()
        assert runner.db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 0
        assert runner.db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='atomize'")["n"] == 1
    finally:
        runner.close()


def test_budget_exceeded_stops(tmp_path):
    runner = _runner(tmp_path, BudgetClient)
    try:
        from edara.framework.execution.service import RuntimeService
        with pytest.raises(BudgetExceeded) as failure:
            runner.run()
        execution_id = failure.value.execution_id
        assert execution_id and RuntimeService(runner.db.conn).get_execution(execution_id)["status"] == "waiting"
        assert not (tmp_path / "workspace" / "evidence_map.md").exists()
        assert runner.db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 0
        assert runner.db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='atomize'")["n"] == 1
    finally:
        runner.close()


def test_cli_fake_run(tmp_path, capsys):
    from edara.framework.p1a.cli import main
    paper = tmp_path / "paper.md"
    paper.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    code = main(["run", "--workspace", str(tmp_path / "workspace"), "--paper", str(paper),
                 "--title", "Fixture Paper", "--mode", "fake", "--max-sections", "3"])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "done"
    assert output["counts"]["admitted"] >= 2
    assert (tmp_path / "workspace" / "evidence_map.md").exists()


class EmptyClient(ScriptedClient):
    def atomize(self, prompt: str) -> dict:
        return {"atoms": [], "statements": []}


def test_empty_extraction_is_incomplete_not_done(tmp_path):
    runner = _runner(tmp_path, EmptyClient)
    try:
        result = runner.run()
        assert result["status"] == "incomplete"
        assert result["counts"]["admitted"] == 0
        assert (tmp_path / "workspace" / "evidence_map.md").exists()
    finally:
        runner.close()


def test_mode_mismatch_is_rejected(tmp_path):
    from edara.framework.domain.contracts import FrameworkError
    paper = tmp_path / "paper.md"
    paper.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    first = SliceRunner(tmp_path / "workspace", paper_path=paper, title="Fixture", client=None, max_sections=1)
    first.close()
    with pytest.raises(FrameworkError) as error:
        SliceRunner(tmp_path / "workspace", paper_path=paper, title="Fixture", client=None, mode="live")
    assert error.value.code == "workspace_mode_mismatch"


class AmbiguousClient(ScriptedClient):
    def atomize(self, prompt: str) -> dict:
        return {"atoms": [{
            "claim": "A repeated sentence is ambiguous.",
            "mechanism": "fixture",
            "conditions": [],
            "effect": "none",
            "limitations": [],
            "quote": "Same sentence."
        }], "statements": []}


def test_ambiguous_quote_is_rejected(tmp_path):
    paper = tmp_path / "paper.md"
    paper.write_text("# T\n\n## Abstract\n\nSame sentence. Same sentence.\n", encoding="utf-8")
    runner = SliceRunner(tmp_path / "workspace", paper_path=paper, title="Ambiguous", client=None, max_sections=1)
    runner.client = AmbiguousClient(runner.db)
    try:
        result = runner.run()
        assert result["status"] == "incomplete"
        assert result["counts"]["rejected"] == 1
        review_ev = runner.db.fetchone(
            "SELECT payload FROM events WHERE kind='review_recorded' AND json_extract(payload,'$.target_kind')='evidence' ORDER BY rowid DESC LIMIT 1"
        )
        assert "quote_missing" in json.dumps(json.loads(review_ev["payload"])["findings"])
    finally:
        runner.close()


class TableClient(ScriptedClient):
    def atomize(self, prompt: str) -> dict:
        data = json.loads(prompt)
        if data["section_title"] != "Abstract":
            return {"atoms": [], "statements": []}
        return {"atoms": [], "statements": [{
            "claim": "A table row is not a prose result.",
            "dataset": "", "metric": "", "baseline": "", "result": "",
            "conditions": [], "limitations": [],
            "quote": "/ Overall / 18.0% / 54.8% / 80.3% /"
        }]}


def test_table_row_quote_is_rejected(tmp_path):
    paper = tmp_path / "paper.md"
    paper.write_text("# T\n\n## Abstract\n\n/ Overall / 18.0% / 54.8% / 80.3% /\n", encoding="utf-8")
    runner = SliceRunner(tmp_path / "workspace", paper_path=paper, title="Table", client=None, max_sections=1)
    runner.client = TableClient(runner.db)
    try:
        result = runner.run()
        assert result["status"] == "incomplete"
        assert result["counts"]["rejected"] == 1
        review_ev = runner.db.fetchone(
            "SELECT payload FROM events WHERE kind='review_recorded' AND json_extract(payload,'$.target_kind')='evidence' ORDER BY rowid DESC LIMIT 1"
        )
        assert "quote_not_support" in json.dumps(json.loads(review_ev["payload"])["findings"])
    finally:
        runner.close()
