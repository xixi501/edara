"""Tree views read original versions and R2 liabilities without new state."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_tree
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.research_observation import tree_projection
from edara.framework.ui.server import create_app
from tests.framework.test_dfs_qualification import TREE_CONFIG, _chain
from tests.framework.test_execution_operations import _prepared, _raw
from tests.framework.test_research_versions import research, idea_request


def _tree(research):
    db, _, _ = research
    first, second = _chain(research, "A"), _chain(research, "B")
    research_tree.configure(db.conn, TREE_CONFIG)
    research_tree.sync(db.conn)
    research_tree.activate(db.conn, first[0]["version_id"], reason="Prioritize this prospective route",
        idempotency_key="start-route", priority=[first[0]["version_id"], second[0]["version_id"]])
    return first, second


def _operation(db, identity, *, target=None, unknown=False):
    job = start_job(db, kind="fixture-projection", phase="research", payload={"operation": identity,
        **({"target_version_id": target} if target else {})})
    operations = OperationService(db.conn)
    operations.initialize()
    profile, prepared = _prepared(user=identity)
    operations.prepare(identity, job_id=job, kind="fixture", profile=profile, prepared=prepared,
        request={"system": "system", "user": identity, "prepared": prepared.model_dump(mode="json")})
    operations.claim(identity)
    if unknown:
        operations.record_failure(identity, 1, FrameworkError("outcome_unknown", "Fixed lost-response fixture"))
    else:
        operations.capture_raw(identity, 1, _raw(prepared))
        operations.process_saved(identity)
    return operations.get(identity)["attempts"][0]


def test_tree_projection_distinguishes_branch_candidates_from_version_history(research):
    db, svc, contract = research
    first, second = _tree(research)
    root = research_tree.branch_for(db.conn, first[0]["version_id"])
    before = research_tree.view(db.conn)
    revised = svc.create_version(idea_request(contract, artifact=first[0]["artifact_id"], head=first[0]["version_id"],
        key="ordinary-revision", payload={**first[0]["payload"], "prediction": "A corrected prospective contrast for route A."}))
    assert research_tree.register_version(db.conn, revised) == root
    current = tree_projection(db.conn)
    assert len(current["branches"]) == len(before["branches"])
    assert current["active_branch_id"] == root
    branch = next(item for item in current["branches"] if item["branch_id"] == root)
    assert branch["version_ids"] == [first[0]["version_id"], revised["version_id"]]
    assert branch["current_version_ids"] == [revised["version_id"]]
    assert branch["qualifications"][revised["version_id"]]["qualification"] == "undetermined"
    alternate = next(item for item in current["branches"] if second[0]["version_id"] in item["version_ids"])
    assert alternate["status"] == "unexplored" and not alternate["active"]
    assert alternate["priority"] == 2


def test_branch_cost_projection_uses_original_r2_settled_hold_and_unknown(research):
    db, _, _ = research
    first, second = _tree(research)
    with execution_scope(db, kind="projection-fixture", budget_microusd=1_000_000):
        paid = _operation(db, "route-A-paid", target=first[0]["version_id"])
        shared = _operation(db, "shared-planning-paid")
        uncertain = _operation(db, "route-B-unknown", target=second[0]["version_id"], unknown=True)
    before = list(db.conn.iterdump())
    tree = tree_projection(db.conn)
    first_branch = next(item for item in tree["branches"] if first[0]["version_id"] in item["version_ids"])
    second_branch = next(item for item in tree["branches"] if second[0]["version_id"] in item["version_ids"])
    assert first_branch["costs"] == {"settled_microusd": paid["cost_microusd"], "hold_microusd": 0, "unknown_microusd": 0}
    assert second_branch["costs"] == {"settled_microusd": 0, "hold_microusd": uncertain["held_microusd"],
        "unknown_microusd": uncertain["held_microusd"]}
    topic = RuntimeService(db.conn).budget()
    assert topic["settled_cost_microusd"] == paid["cost_microusd"] + shared["cost_microusd"]
    assert topic["unknown_hold_microusd"] == uncertain["held_microusd"]
    assert sum(item["costs"]["settled_microusd"] for item in tree["branches"]) == paid["cost_microusd"]
    assert "shared planning" in first_branch["cost_scope"]
    assert list(db.conn.iterdump()) == before


def test_research_tree_http_reads_exact_persisted_tree_without_writes_or_workers(research, monkeypatch):
    db, _, _ = research
    first, second = _tree(research)
    before = list(db.conn.iterdump())
    expected = tree_projection(db.conn)
    app = create_app([db.path.parent])
    monkeypatch.setattr(app.state.policy_workers, "_start_thread", lambda *args: (_ for _ in ()).throw(AssertionError("GET cannot start work")))
    with TestClient(app) as client:
        run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
        for _ in range(2):
            response = client.get(f"/api/runs/{run_id}/research-tree")
            assert response.status_code == 200
            assert response.json() == json.loads(json.dumps(expected))
    assert expected["active_version_ids"] == [first[0]["version_id"]]
    assert next(item for item in expected["branches"] if second[0]["version_id"] in item["version_ids"])["state"] == "unexplored"
    assert list(db.conn.iterdump()) == before
