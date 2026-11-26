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
from edara.framework.research.models import VersionRequest
from edara.framework.ui.server import create_app
from tests.framework.test_execution_operations import _prepared, _raw
from tests.framework.test_research_versions import approve, idea_request, research

TREE_CONFIG = {
    "mode": "fake",
    "authorization_scope": "research_preparation",
    "research_tree": {"protocol": "priority-dfs/v1", "completion_target": "preparation_ready"},
}


def _chain(research, label):
    db, svc, contract = research
    first = idea_request(contract, artifact="idea-" + label, key="idea-" + label)
    idea = svc.create_version(
        first.model_copy(
            update={"payload": {**first.payload, "prediction": "Observe the controlled outcome under route " + label}}
        )
    )
    assert approve(db, svc, idea)["qualification"] == "eligible"
    method = svc.create_version(
        VersionRequest(
            artifact_id="method-" + label,
            kind="method",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(idea["version_id"],),
            idempotency_key="method-" + label,
            reason="Design this exact qualified Idea",
            execution_context={"source": "test", "actor": "designer"},
            payload={
                "title": "Bounded method",
                "steps": ["Compare the conditions under route " + label],
                "validation": ["Estimate the declared observable."],
                "required_evidence": ["e1"],
            },
        )
    )
    assert approve(db, svc, method)["qualification"] == "eligible"
    proposal = svc.create_version(
        VersionRequest(
            artifact_id="proposal-" + label,
            kind="proposal",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(method["version_id"],),
            idempotency_key="proposal-" + label,
            reason="Present this exact reviewed Method",
            execution_context={"source": "test", "actor": "editor"},
            payload={
                "title": "Bounded prospective comparison",
                "problem": "The contrast remains unresolved.",
                "gap": "A controlled comparison is missing.",
                "idea": "Compare the declared conditions.",
                "method": method["payload"]["steps"],
                "validation": method["payload"]["validation"],
                "rq_coverage": {"rq-1": "direct"},
                "claims": [
                    {
                        "section": "problem",
                        "text": "The source observation motivates this comparison.",
                        "evidence_ids": ["e1"],
                    }
                ],
            },
        )
    )
    assert approve(db, svc, proposal)["qualification"] == "eligible"
    return idea, method, proposal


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
    current = research_tree.view(db.conn)
    assert len(current["branches"]) == len(before["branches"])
    assert current["active_branch_id"] == root
    branch = next(item for item in current["branches"] if item["branch_id"] == root)
    assert branch["version_ids"] == [first[0]["version_id"], revised["version_id"]]
    assert branch["current_version_ids"] == [revised["version_id"]]
    assert branch["qualifications"][revised["version_id"]]["qualification"] == "undetermined"
    alternate = next(item for item in current["branches"] if second[0]["version_id"] in item["version_ids"])
    assert alternate["state"] == "unexplored" and alternate["branch_id"] != current["active_branch_id"]
    assert alternate["priority"] == 2


def test_branch_cost_projection_uses_original_r2_settled_hold_and_unknown(research):
    db, _, _ = research
    first, second = _tree(research)
    with execution_scope(db, kind="projection-fixture", budget_microusd=1_000_000):
        paid = _operation(db, "route-A-paid", target=first[0]["version_id"])
        shared = _operation(db, "shared-planning-paid")
        uncertain = _operation(db, "route-B-unknown", target=second[0]["version_id"], unknown=True)
    before = list(db.conn.iterdump())
    ops = OperationService(db.conn)
    paid_op = ops.get("route-A-paid")
    uncertain_op = ops.get("route-B-unknown")
    assert paid_op["attempts"][0]["cost_microusd"] == paid["cost_microusd"]
    assert paid_op["attempts"][0]["held_microusd"] == 0
    assert uncertain_op["attempts"][0]["cost_microusd"] == 0
    assert uncertain_op["attempts"][0]["held_microusd"] == uncertain["held_microusd"]
    unresolved = OperationService.unresolved_operations(db.conn)
    assert any(item["operation_id"] == "route-B-unknown" for item in unresolved)
    assert not any(item["operation_id"] == "route-A-paid" for item in unresolved)
    topic = RuntimeService(db.conn).budget()
    assert topic["settled_cost_microusd"] == paid["cost_microusd"] + shared["cost_microusd"]
    assert topic["unknown_hold_microusd"] == uncertain["held_microusd"]
    assert list(db.conn.iterdump()) == before


def test_research_tree_http_reads_exact_persisted_tree_without_writes_or_workers(research, monkeypatch):
    db, _, _ = research
    first, second = _tree(research)
    before = list(db.conn.iterdump())
    expected = {**research_tree.view(db.conn), "enabled": True}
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
