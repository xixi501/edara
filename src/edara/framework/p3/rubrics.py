"""Versioned 14-rubric registry and outcome-driven learning surface.

The frozen v1 criteria are copied from `design/rubrics_data.py`. New versions
are explicit candidates with supporting runs and validation; activation can
retire an old assignment but never deletes old criteria or evaluations.
P3 does not auto-activate learned rubrics.
"""
from __future__ import annotations

import hashlib
import json

from ..design.rubrics_data import SPEC
from ..p1a.db import Database, now


LEVELS = ("not_met", "major_gap", "stage_adequate", "well_supported", "pending", "not_applicable")


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def seed_v1(db: Database) -> None:
    row = db.fetchone("SELECT 1 FROM rubric_versions WHERE version='v1'")
    if row is None:
        db.execute("INSERT INTO rubric_versions(version,parent_version,scope_key,criteria_json,status,rationale,"
                   "supporting_runs,validation,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                   ("v1", None, "default", _canonical(SPEC["criteria"]), "active",
                    "Frozen P222-X1 normative Rubrics v1; do not edit in place.", _canonical([]), None, now()))
    assignment = db.fetchone("SELECT 1 FROM rubric_assignments WHERE scope_key='default'")
    if assignment is None:
        db.execute("INSERT INTO rubric_assignments(scope_key,version,updated_at) VALUES(?,?,?)",
                   ("default", "v1", now()))
    db.conn.commit()


class RubricRegistry:
    def __init__(self, db: Database):
        self.db = db
        seed_v1(db)

    def active(self, scope_key: str = "default") -> dict:
        assignment = self.db.fetchone("SELECT version FROM rubric_assignments WHERE scope_key=?", (scope_key,))
        version = assignment["version"] if assignment else "v1"
        row = self.db.fetchone("SELECT * FROM rubric_versions WHERE version=?", (version,))
        if row is None:
            raise RuntimeError(f"Active rubric version {version} is missing")
        return dict(row)

    def criteria(self, version: str | None = None) -> list[dict]:
        row = self.db.fetchone("SELECT * FROM rubric_versions WHERE version=?", (version or self.active()["version"],))
        if row is None:
            raise RuntimeError(f"Rubric version {version} is missing")
        return json.loads(row["criteria_json"])

    def evaluate(self, proposal_id: str, version: str, reviewer: str, verdict: str,
                 ratings: list[dict]) -> dict:
        criteria = self.criteria(version)
        expected = [item["criterion_id"] for item in criteria]
        by_id = {item.get("criterion_id"): item for item in ratings if isinstance(item, dict)}
        if set(by_id) != set(expected):
            missing = sorted(set(expected) - set(by_id))
            extra = sorted(set(by_id) - set(expected))
            raise ValueError(f"Rubric ratings must cover exactly the active criteria; missing={missing}, extra={extra}")
        for criterion_id, item in by_id.items():
            if item.get("level") not in LEVELS:
                raise ValueError(f"Invalid rubric level for {criterion_id}: {item.get('level')}")
        evaluation_id = "rubeval-" + _sha(_canonical({"proposal": proposal_id, "version": version,
                                                       "ratings": ratings, "verdict": verdict}))[:24]
        self.db.execute("INSERT OR IGNORE INTO rubric_evaluations(evaluation_id,proposal_id,rubric_version,"
                        "reviewer,verdict,ratings_json,created_at) VALUES(?,?,?,?,?,?,?)",
                        (evaluation_id, proposal_id, version, reviewer, verdict, _canonical(ratings), now()))
        self.db.conn.commit()
        return {"evaluation_id": evaluation_id, "rubric_version": version, "ratings": len(ratings)}

    def record_observation(self, *, evaluation_id: str, proposal_id: str, scope_key: str,
                           rubric_version: str, outcome: str, outcome_source: str,
                           topic: str | None = None) -> str:
        observation_id = "rubobs-" + _sha(_canonical({
            "evaluation": evaluation_id, "proposal": proposal_id, "outcome": outcome,
            "source": outcome_source, "topic": topic,
        }))[:20]
        self.db.execute("INSERT OR IGNORE INTO rubric_observations(observation_id,evaluation_id,proposal_id,"
                        "scope_key,rubric_version,topic,outcome,outcome_source,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (observation_id, evaluation_id, proposal_id, scope_key, rubric_version, topic,
                         outcome, outcome_source, now()))
        self.db.conn.commit()
        return observation_id

    def analyze_outcomes(self, scope_key: str = "default", min_observations: int = 2) -> dict:
        rows = self.db.fetchall(
            "SELECT o.*, e.ratings_json FROM rubric_observations o "
            "JOIN rubric_evaluations e ON e.evaluation_id=o.evaluation_id "
            "WHERE o.scope_key=? ORDER BY o.rowid", (scope_key,))
        if len(rows) < min_observations:
            return {"status": "insufficient_data", "observations": len(rows),
                    "required": min_observations, "activated": False}
        counts = {}
        for row in rows:
            for rating in json.loads(row["ratings_json"]):
                bucket = counts.setdefault(rating["criterion_id"], {"total": 0, "weak": 0})
                bucket["total"] += 1
                if rating["level"] in {"not_met", "major_gap"}:
                    bucket["weak"] += 1
        focus = [{"criterion_id": key, "weak": value["weak"], "total": value["total"]}
                 for key, value in sorted(counts.items(), key=lambda item: item[1]["weak"], reverse=True)
                 if value["weak"] > 0][:3]
        if not focus:
            return {"status": "no_weak_criteria", "observations": len(rows), "activated": False}
        proposal_id = "rubriclearn-" + _sha(_canonical({"scope": scope_key, "focus": focus,
                                                         "observations": len(rows)}))[:20]
        change = {"focus_criteria": focus,
                  "suggested_action": "Inspect these criteria on linked proposals; propose a versioned criteria change only with held-out validation."}
        self.db.execute("INSERT OR IGNORE INTO rubric_proposals(proposal_id,scope_key,parent_version,change_type,"
                        "change_json,rationale,supporting_runs,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (proposal_id, scope_key, self.active(scope_key)["version"], "outcome_analysis",
                         _canonical(change), "Observed weak rubric criteria across recorded outcomes.",
                         _canonical([row["proposal_id"] for row in rows]), "proposed", now()))
        self.db.conn.commit()
        return {"status": "proposed", "proposal_id": proposal_id, "observations": len(rows),
                "focus": focus, "activated": False}

    def create_candidate(self, *, scope_key: str, parent_version: str, criteria: list[dict],
                         rationale: str, supporting_runs: list[str]) -> str:
        if not supporting_runs:
            raise ValueError("A rubric candidate requires supporting runs")
        parent = self.db.fetchone("SELECT * FROM rubric_versions WHERE version=?", (parent_version,))
        if parent is None:
            raise ValueError("Parent rubric version is missing")
        version = "v" + _sha(_canonical({"parent": parent_version, "scope": scope_key,
                                           "criteria": criteria, "runs": supporting_runs}))[:12]
        self.db.execute("INSERT OR IGNORE INTO rubric_versions(version,parent_version,scope_key,criteria_json,status,"
                        "rationale,supporting_runs,validation,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (version, parent_version, scope_key, _canonical(criteria), "draft", rationale,
                         _canonical(supporting_runs), None, now()))
        proposal_id = "rubricprop-" + version
        self.db.execute("INSERT OR IGNORE INTO rubric_proposals(proposal_id,scope_key,parent_version,change_type,"
                        "change_json,rationale,supporting_runs,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (proposal_id, scope_key, parent_version, "criteria_update", _canonical(criteria),
                         rationale, _canonical(supporting_runs), "proposed", now()))
        self.db.conn.commit()
        return version

    def activate(self, *, version: str, scope_key: str, validation: dict) -> dict:
        row = self.db.fetchone("SELECT * FROM rubric_versions WHERE version=?", (version,))
        if row is None:
            raise ValueError("Rubric version is missing")
        if row["status"] != "draft":
            raise ValueError("Only a draft rubric version can be activated")
        if not validation:
            raise ValueError("Rubric activation requires validation evidence")
        previous = self.active(scope_key)["version"]
        with self.db.transaction() as conn:
            # Retiring is global only for the default scope. A sandbox/topic
            # assignment must not retire the default v1 standard.
            if scope_key == "default" and previous != version:
                conn.execute("UPDATE rubric_versions SET status='retired' WHERE version=?", (previous,))
            conn.execute("UPDATE rubric_versions SET status='active', validation=? WHERE version=?",
                         (_canonical(validation), version))
            conn.execute("INSERT INTO rubric_assignments(scope_key,version,updated_at) VALUES(?,?,?) "
                         "ON CONFLICT(scope_key) DO UPDATE SET version=excluded.version, updated_at=excluded.updated_at",
                         (scope_key, version, now()))
        self.db.conn.commit()
        self.db.event("p3", "rubric_activated", version,
                      {"scope": scope_key, "previous": previous, "validation": validation})
        return {"scope": scope_key, "version": version, "previous": previous}

    def revert(self, *, scope_key: str, to_version: str = "v1") -> dict:
        """Revert a non-default assignment without touching the default version."""
        current = self.active(scope_key)["version"]
        target = self.db.fetchone("SELECT * FROM rubric_versions WHERE version=?", (to_version,))
        if target is None:
            raise ValueError("Target rubric version is missing")
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO rubric_assignments(scope_key,version,updated_at) VALUES(?,?,?) "
                         "ON CONFLICT(scope_key) DO UPDATE SET version=excluded.version, updated_at=excluded.updated_at",
                         (scope_key, to_version, now()))
            if scope_key != "default" and current != to_version:
                conn.execute("UPDATE rubric_versions SET status='draft' WHERE version=? AND scope_key!=?", (current, "default"))
        self.db.conn.commit()
        self.db.event("p3", "rubric_reverted", current, {"scope": scope_key, "to": to_version})
        return {"scope": scope_key, "from": current, "to": to_version}


class RubricLearner:
    """Outcome-driven rubric learning surface; never auto-activates a version."""

    def __init__(self, db: Database):
        self.registry = RubricRegistry(db)

    def record(self, **kwargs) -> str:
        return self.registry.record_observation(**kwargs)

    def propose(self, scope_key: str = "default", min_observations: int = 2) -> dict:
        return self.registry.analyze_outcomes(scope_key=scope_key, min_observations=min_observations)

    def create_candidate(self, **kwargs) -> str:
        return self.registry.create_candidate(**kwargs)

    def activate(self, **kwargs) -> dict:
        return self.registry.activate(**kwargs)
