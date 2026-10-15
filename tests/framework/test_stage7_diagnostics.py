"""Read-only protocol-aware diagnostics never turn missing judgments into scores."""
from contextlib import contextmanager
import json
import sqlite3

import pytest

from edara.framework import cli
from edara.framework.domain.live import LiveRunConfig
from edara.framework.domain.materials import MaterialProtocol
from edara.framework.evaluation.diagnostics import diagnose, evaluation_summary
from edara.framework.evaluation.proposal import METRICS, project_proposal
from edara.framework.storage.science_sources import digest
from test_live_profile import public_case
from test_live_provider import config
from test_proposal_storage import completed


@pytest.fixture(scope="module")
def delivered(tmp_path_factory):
    return completed(tmp_path_factory.mktemp("stage7-diagnosis"))


def test_diagnose_counts_versions_reads_and_reviewers_without_consumption(delivered, monkeypatch):
    repo, calls, _ = delivered
    before = calls.rows()
    with repo.workspace.connection() as db:
        writes = db.execute("SELECT COUNT(*) FROM commits WHERE run_id=?", (repo.run_id,)).fetchone()[0]
        source_reviews, reviewers = db.execute("SELECT COUNT(*),COUNT(DISTINCT task_id) FROM science_reviews WHERE run_id=?", (repo.run_id,)).fetchone()
    monkeypatch.setattr(repo, "snapshot", lambda: pytest.fail("Diagnosis must not load raw model packets"))
    first = diagnose(repo)
    assert diagnose(repo) == first
    assert calls.rows() == before
    assert first["counts"]["source_review_entries"] == source_reviews
    assert first["counts"]["source_reviewer_tasks"] == reviewers < source_reviews
    assert first["counts"]["current_proposals_by_kind"]["manifest"] == 1
    assert first["counts"]["unique_spans_read"] > 0
    assert first["evaluation"]["valid_requests"] == 0
    assert all(row["scores"] is None for row in first["evaluation"]["items"])
    assert first["experiment_status"] == "not_run"
    assert all(row["task_id"] for row in first["proposals"])
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM commits WHERE run_id=?", (repo.run_id,)).fetchone()[0] == writes
    forbidden = {"raw_response", "request_ref", "response_ref", "reasoning_content", "private_reference_hash"}
    def keys(value):
        if isinstance(value, dict):
            return set(value) | set().union(*(keys(item) for item in value.values()))
        if isinstance(value, list):
            return set().union(*(keys(item) for item in value))
        return set()
    assert not forbidden.intersection(keys(first))


def test_diagnose_cli_replays_without_new_calls(delivered, capsys):
    repo, calls, _ = delivered
    count = len(calls.rows())
    assert cli.main(["diagnose", "--workspace", str(repo.workspace.root), "--run-id", repo.run_id]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["run_id"] == repo.run_id and result["diagnostic_sha256"]
    assert len(calls.rows()) == count


def test_projection_uses_frozen_material_protocol(delivered, monkeypatch):
    repo, _, _ = delivered
    manifest = next(row for row in repo.inspect("proposal") if row["kind"] == "manifest" and row["current"])
    with repo.workspace.connection() as db:
        topic = repo._goal(db, "method")["problem"]["question"]
    public = public_case(topic)
    frozen = LiveRunConfig(case_id=public["case_id"], public_case=public, public_case_sha256=digest(public),
        seed_sources=tuple(public["references"]), models=config().models,
        material_protocol=MaterialProtocol(initial_materials="user_provided", supplemental_search=True,
                                           required_reference_ids=("seed-1", "seed-2")))
    monkeypatch.setattr(repo, "live_config", lambda: frozen)
    projection = project_proposal(repo, manifest["artifact_id"], public)
    assert projection["material_protocol"] == frozen.material_protocol.model_dump(mode="json")
    assert projection["setting"] == frozen.setting
    assert projection["experiment_status"] == "not_run"


class EvaluationRows:
    run_id = "run-a"

    def __init__(self):
        self.workspace = self
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("CREATE TABLE tasks(run_id,task_id,data); CREATE TABLE evaluation_tasks(run_id,task_id);"
            "CREATE TABLE external_evaluations(run_id,judge_id,dimension,data);"
            "CREATE TABLE operations(run_id,task_id,phase,cost,hold); CREATE TABLE failures(run_id,task_id,code);")

    @contextmanager
    def connection(self):
        try:
            yield self.db
        finally:
            self.db.rollback()

    def add(self, judge, metric, score=None, *, phase="received", failure=None, other_run=False):
        run = "other-run" if other_run else self.run_id
        identity = f"{run}:evaluation:{judge}:{metric}"
        self.db.execute("INSERT INTO tasks VALUES (?,?,?)", (run, identity, "{}"))
        self.db.execute("INSERT INTO evaluation_tasks VALUES (?,?)", (run, identity))
        self.db.execute("INSERT INTO operations VALUES (?,?,?,?,?)", (run, identity, phase, None if phase == "outcome_unknown" else 5, 7 if phase == "outcome_unknown" else 0))
        if score is not None:
            self.db.execute("INSERT INTO external_evaluations VALUES (?,?,?,?)", (run, judge, metric, json.dumps({
                "score": score, "model_family": judge, "private_reference": "PRIVATE_MUST_NOT_APPEAR"})))
        if failure:
            self.db.execute("INSERT INTO failures VALUES (?,?,?)", (run, identity, failure))
        self.db.commit()


def score(metric, value):
    if metric == "topic_alignment":
        return {name: {"alignment": value, "comments": "PRIVATE_QUOTATION"} for name in ("motivation", "experiment_plan")}
    return {metric: {"rating": value, "explanation": "PRIVATE_QUOTATION"}}


def test_partial_evaluation_uses_six_denominator_and_preserves_unknown():
    repo = EvaluationRows()
    repo.add("judge_a", "topic_alignment", score("topic_alignment", 3))
    repo.add("judge_b", "motivation_similarity", phase="outcome_unknown")
    repo.add("judge_a", "experiment_plan_similarity", failure="invalid_model_output")
    repo.add("judge_b", "topic_alignment", score("topic_alignment", 5), other_run=True)
    result = evaluation_summary(repo)
    assert (result["prepared_requests"], result["valid_requests"], result["missing_requests"]) == (3, 1, 5)
    assert result["metered_microusd"] == 10 and result["reserved_microusd"] == 7
    assert result["unmetered_calls"] == 1
    assert {row["reason"] for row in result["items"]} >= {"outcome_unknown", "invalid_model_output", "not_prepared"}
    assert all(row["scores"] is None for row in result["items"] if row["status"] == "missing")
    assert all(row["absolute_difference"] is None for row in result["disagreement"])
    assert "PRIVATE" not in json.dumps(result)


def test_six_results_report_disagreement_without_a_total_quality_score():
    repo = EvaluationRows()
    for judge, value in (("judge_a", 3), ("judge_b", 5)):
        for metric in METRICS:
            repo.add(judge, metric, score(metric, value))
    result = evaluation_summary(repo)
    assert result["valid_requests"] == result["prepared_requests"] == 6
    assert result["missing_requests"] == 0
    assert all(set(row["absolute_difference"].values()) == {2} for row in result["disagreement"])
    assert "overall_score" not in result and "PRIVATE" not in json.dumps(result)


def test_invalid_saved_result_is_not_a_score():
    repo = EvaluationRows()
    repo.add("judge_a", "motivation_similarity", score("motivation_similarity", 0))
    result = evaluation_summary(repo)
    assert result["valid_requests"] == 0
    assert any(row["reason"] == "invalid_saved_score" and row["scores"] is None for row in result["items"])
