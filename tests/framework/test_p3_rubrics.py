from __future__ import annotations

import json
from pathlib import Path

import pytest

from edara.framework.p1a.db import Database
from edara.framework.p3.db import ensure_schema
from edara.framework.p3.rubrics import LEVELS, RubricLearner, RubricRegistry, seed_v1


def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "research.db")
    ensure_schema(db)
    seed_v1(db)
    return db


def test_v1_has_fourteen_criteria_and_is_active(tmp_path):
    db = _db(tmp_path)
    registry = RubricRegistry(db)
    active = registry.active()
    criteria = registry.criteria(active["version"])
    assert active["version"] == "v1"
    assert len(criteria) == 14
    assert {item["criterion_id"] for item in criteria} == {
        "prb-01", "prb-02", "bas-01", "bas-02", "att-01", "att-02", "dat-01", "dat-02",
        "ana-01", "ana-02", "res-01", "res-02", "val-01", "val-02",
    }
    db.close()


def test_rubric_evaluation_requires_every_criterion(tmp_path):
    db = _db(tmp_path)
    registry = RubricRegistry(db)
    with pytest.raises(ValueError):
        registry.evaluate("p", "v1", "reviewer", "accepted", [{"criterion_id": "prb-01",
                                                                 "level": "stage_adequate", "note": "x"}])
    ratings = [{"criterion_id": item["criterion_id"], "level": "stage_adequate", "note": "x", "evidence_ids": []}
               for item in registry.criteria("v1")]
    result = registry.evaluate("p", "v1", "reviewer", "accepted", ratings)
    assert result["ratings"] == 14
    assert db.fetchone("SELECT COUNT(*) n FROM rubric_evaluations")["n"] == 1
    db.close()


def test_rubric_levels_are_constrained(tmp_path):
    db = _db(tmp_path)
    registry = RubricRegistry(db)
    ratings = [{"criterion_id": item["criterion_id"], "level": "stage_adequate", "note": "x"}
               for item in registry.criteria("v1")]
    ratings[0]["level"] = "excellent"
    with pytest.raises(ValueError):
        registry.evaluate("p", "v1", "reviewer", "accepted", ratings)
    db.close()


def test_rubric_candidate_activation_preserves_history(tmp_path):
    db = _db(tmp_path)
    registry = RubricRegistry(db)
    criteria = registry.criteria("v1")
    version = registry.create_candidate(scope_key="default", parent_version="v1", criteria=criteria,
                                        rationale="fixture candidate", supporting_runs=["run-1"])
    assert version != "v1"
    assert registry.active()["version"] == "v1"
    with pytest.raises(ValueError):
        registry.activate(version=version, scope_key="default", validation={})
    result = registry.activate(version=version, scope_key="default", validation={"win_rate": 0.7})
    assert result["previous"] == "v1"
    assert registry.active()["version"] == version
    assert db.fetchone("SELECT status FROM rubric_versions WHERE version='v1'")["status"] == "retired"
    assert db.fetchone("SELECT COUNT(*) n FROM rubric_versions")["n"] == 2
    db.close()


def test_rubric_candidate_requires_supporting_runs(tmp_path):
    db = _db(tmp_path)
    registry = RubricRegistry(db)
    with pytest.raises(ValueError):
        registry.create_candidate(scope_key="default", parent_version="v1",
                                  criteria=registry.criteria("v1"), rationale="x", supporting_runs=[])
    db.close()


def test_all_levels_are_declared():
    assert "well_supported" in LEVELS
    assert "pending" in LEVELS
    assert "not_applicable" in LEVELS


def test_rubric_learner_proposes_without_auto_activation(tmp_path):
    db = _db(tmp_path)
    registry = RubricRegistry(db)
    ratings = [{"criterion_id": item["criterion_id"], "level": "stage_adequate", "note": "x"}
               for item in registry.criteria("v1")]
    ratings[0]["level"] = "major_gap"
    ratings[1]["level"] = "not_met"
    first = registry.evaluate("p1", "v1", "reviewer", "accepted_with_limits", ratings)
    second = registry.evaluate("p2", "v1", "reviewer", "accepted_with_limits", ratings)
    learner = RubricLearner(db)
    learner.record(evaluation_id=first["evaluation_id"], proposal_id="p1", scope_key="default",
                   rubric_version="v1", outcome="accepted_with_limits", outcome_source="fixture")
    learner.record(evaluation_id=second["evaluation_id"], proposal_id="p2", scope_key="default",
                   rubric_version="v1", outcome="accepted_with_limits", outcome_source="fixture")
    result = learner.propose()
    assert result["status"] == "proposed"
    assert result["activated"] is False
    assert len(result["focus"]) >= 1
    assert registry.active()["version"] == "v1"
    assert db.fetchone("SELECT COUNT(*) n FROM rubric_proposals")["n"] == 1
    db.close()
