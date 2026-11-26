from __future__ import annotations

import json
from contextvars import Context

import pytest
from fastapi.testclient import TestClient

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.service import RuntimeControlError, RuntimeService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.tree_engine import TreePipelineEngine
from edara.framework.research.models import VersionRequest
from edara.framework.ui.server import create_app
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research, idea_request, approve, promotion


def _seed_design(db, scientific, contract, version):
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    family = science.family_for(version["version_id"])
    for stage in ("method", "proposal"):
        science.register_problem(
            family,
            {"criterion": "research_design", "stage": stage, "rq_id": "rq-1", "required_action": "author_artifact"},
        )
    return science


def _method_payload():
    return {
        "title": "A prospective bounded method",
        "steps": ["Allocate comparison conditions across source-grounded observation units."],
        "validation": ["A null contrast on held-out units would falsify the prospective prediction."],
        "risks": ["No empirical experiment has been performed."],
    }


@pytest.mark.parametrize("boundary", ["edit", "pause", "stop", "unknown"])
def test_human_edit_reobserves_only_at_an_authorized_safe_boundary(research, monkeypatch, boundary):
    db, scientific, contract = research
    first = scientific.create_version(idea_request(contract))
    approve(db, scientific, first)
    scientific.promote(promotion(scientific, first))
    _seed_design(db, scientific, contract, first)

    client = TestClient(create_app([db.path.parent]))
    run = client.get("/api/runs").json()["runs"][0]["run_id"]
    profile = _profile()
    monkeypatch.setenv(profile.credential_env, "offline-fixture")
    author = LiveModelClient(db, profile, budget_microusd=100_000, phase="p2")
    sent, edits, stage5_seen = [], [], []

    engine_holder: dict[str, TreePipelineEngine] = {}

    async def send(prepared, configured):
        packet = json.loads(prepared.body["messages"][-1]["content"])
        assert packet["stage"] == "method"
        assert packet["idea"] == first["payload"]
        sent.append(prepared.request_fingerprint)
        request = idea_request(
            contract,
            head=first["version_id"],
            key="human-edit-during-author",
            payload={
                **first["payload"],
                "falsifier": "The human explicitly changes the prospective falsification condition.",
            },
        ).model_dump(mode="json")
        request["execution_context"] = {"source": "human", "actor": "researcher"}
        saved = Context().run(client.post, f"/api/runs/{run}/artifacts/{first['artifact_id']}/versions", json=request)
        assert saved.status_code == 200, saved.text
        edits.append(saved.json())
        eng = engine_holder["engine"]
        if boundary in {"pause", "stop"}:
            runtime = RuntimeService(db.conn)
            execution = runtime.get_execution(eng.execution_id)
            runtime.control(
                eng.execution_id,
                boundary,
                expected_control_revision=execution["control_revision"],
                idempotency_key="human-control-" + boundary,
                reason="The user controls the original run.",
            )
        if boundary == "unknown":
            raise FrameworkError("outcome_unknown", "The original request might have reached its provider.")
        return _raw(prepared, content=json.dumps(_method_payload()))

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)

    def stage_5_adapter(_eng, ctx):
        stage5_seen.append(ctx["method"]["version_id"])
        proposal = scientific.create_version(
            VersionRequest(
                artifact_id="proposal-reobserve",
                kind="proposal",
                expected_head=None,
                topic_contract_version=contract["version_id"],
                dependency_version_ids=(ctx["method"]["version_id"],),
                idempotency_key="prop-reobserve",
                reason="Stage 5 proposal",
                execution_context=ctx["execution_context"],
                payload={
                    "title": "Bounded proposal",
                    "problem": "Prospective problem statement.",
                    "gap": "Unresolved empirical gap.",
                    "idea": "Prospective mechanism contrast.",
                    "method": ctx["method"]["payload"]["steps"],
                    "validation": ctx["method"]["payload"]["validation"],
                    "rq_coverage": {"rq-1": "direct"},
                    "claims": [{"section": "method", "text": "Bounded prospective method", "evidence_ids": ["e1"]}],
                },
            )
        )
        return {"version": proposal, "review": {"status": "pass"}, "llm_calls": 0}

    engine = TreePipelineEngine(
        db.path.parent,
        db=db,
        mode="fake",
        budget_microusd=100_000,
        author_client=author,
        config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
        stage_adapters={
            "stage_0": lambda _eng, _ctx: {"contract": contract, "llm_calls": 0},
            "stage_1_2": lambda _eng, _c, _ctx: {
                "evidence_bundle_sha256": "bundle-sha",
                "admitted_evidence_ids": ["e1", "e2"],
                "contradictions": [],
                "llm_calls": 0,
            },
            "stage_3": lambda _eng, _ctx: {"version": first, "review": {"status": "pass"}, "llm_calls": 0},
            "stage_5": stage_5_adapter,
            "stage_5b": lambda _eng, ctx: {
                "version": scientific.create_version(
                    VersionRequest(
                        artifact_id="plan-reobserve",
                        kind="experiment_plan",
                        expected_head=None,
                        topic_contract_version=contract["version_id"],
                        dependency_version_ids=(ctx["proposal"]["version_id"],),
                        idempotency_key="plan-reobserve",
                        reason="Stage 5b plan",
                        execution_context=ctx["execution_context"],
                        payload={
                            "proposal_version_id": ctx["proposal"]["version_id"],
                            "mandate_version": PolicyScienceService(db.conn).mandate()["mandate_version"],
                            "rq_ids": ["rq-1"],
                            "purpose": "exploratory",
                            "objective": "Measure contrast",
                            "hypothesis": "Treatment beats baseline",
                            "conditions": ["baseline", "treatment"],
                            "falsification": "No difference",
                            "independent_unit": "case_id",
                            "sampling_plan": "n=10 per arm",
                            "sample_size_rationale": "Feasibility",
                            "units": ["case_id"],
                            "randomization": "stratified",
                            "protocol": [{"node_id": "n1", "kind": "compute", "purpose": "Run"}],
                            "analysis": {
                                "estimand": "mean",
                                "metrics": ["acc"],
                                "independent_unit": "case_id",
                                "aggregation": "mean",
                                "missing_rule": "error",
                                "uncertainty_method": "bootstrap",
                                "interpretation_rules": ["report"],
                            },
                            "resource_requirements": {"cpu": True},
                            "stop_conditions": ["budget"],
                            "decision_rules": ["delta > 0"],
                            "dataset_split_id": "split-dev-v1",
                        },
                    )
                ),
                "review": {"status": "pass"},
                "llm_calls": 0,
            },
        },
    )
    engine_holder["engine"] = engine

    if boundary == "edit":
        with pytest.raises(FrameworkError) as err:
            engine.run()
        assert err.value.code == "dependency_stale"
    elif boundary in {"pause", "stop"}:
        with pytest.raises(RuntimeControlError) as err:
            engine.run()
        assert err.value.code == {"pause": "runtime_paused", "stop": "runtime_stopped"}[boundary]
    else:
        with pytest.raises(RuntimeControlError) as err:
            engine.run()
        assert err.value.code == "outcome_unknown"

    runtime = RuntimeService(db.conn)
    assert len(sent) == 1
    assert scientific.head(first["artifact_id"])["version_id"] == edits[0]["version_id"]
    assert not any(v["kind"] == "method" for v in scientific.snapshot()["artifacts"])
    after = runtime.get_execution(engine.execution_id)

    if boundary == "edit":
        wb = client.get(f"/api/runs/{run}/workbench-state").json()
        wb_ideas = [v for v in wb["research"]["artifacts"] if v["artifact_id"] == first["artifact_id"]]
        assert wb_ideas[0]["version_id"] == edits[0]["version_id"]
        assert wb_ideas[0]["eligibility"]["qualification"] == "undetermined"
        assert not stage5_seen
    elif boundary in {"pause", "stop"}:
        assert after["desired_control"] == boundary
        assert not stage5_seen
    else:
        assert runtime.budget()["unknown_hold_microusd"] > 0
    assert not db.fetchone("SELECT 1 FROM execution_control_events WHERE action='resume'")


@pytest.mark.parametrize("boundary", ["edit", "pause", "stop"])
def test_contract_http_edit_atomically_updates_mandate_and_prevents_old_dispatch(research, boundary):
    db, scientific, contract = research
    first = scientific.create_version(idea_request(contract))
    approve(db, scientific, first)
    scientific.promote(promotion(scientific, first))
    science = _seed_design(db, scientific, contract, first)
    original_mandate = science.mandate()

    client = TestClient(create_app([db.path.parent]))
    run_id = client.get("/api/runs").json()["runs"][0]["run_id"]
    edits = []
    stage4_dispatched = []
    engine_holder: dict[str, TreePipelineEngine] = {}

    def edit_during_stage_3(eng, _ctx):
        payload = {
            **contract["payload"],
            "user_constraints": [
                *contract["payload"]["user_constraints"],
                "A human explicitly narrows the admissible claims to these observations.",
            ],
        }
        request = {
            "payload": payload,
            "expected_version": contract["version_id"],
            "idempotency_key": "contract-edit-during-stage",
            "reason": "Change the actual human research constraints",
            "execution_context": {"source": "human", "actor": "researcher"},
        }
        saved = Context().run(client.post, f"/api/runs/{run_id}/topic-contract/versions", json=request)
        assert saved.status_code == 200, saved.text
        edits.append(saved.json())
        current = edits[0]["version"]["version_id"]
        assert scientific.current_contract()["version_id"] == current
        assert science.mandate()["topic_contract_version"] == current
        assert science.mandate()["version_id"] != original_mandate["version_id"]
        event = json.loads(
            db.fetchone("SELECT payload FROM events WHERE kind='workbench_contract_saved' AND reference=?", (current,))[
                "payload"
            ]
        )
        assert event == {
            "source": "human",
            "job_id": edits[0]["job_id"],
            "previous_version": contract["version_id"],
            "version_id": current,
        }
        local = RuntimeService(db.conn).get_execution(event["job_id"])
        assert local["source"] == "human" and local["config"]["mode"] == "local" and local["status"] == "completed"
        if boundary in {"pause", "stop"}:
            execution = RuntimeService(db.conn).get_execution(eng.execution_id)
            RuntimeService(db.conn).control(
                eng.execution_id,
                boundary,
                expected_control_revision=execution["control_revision"],
                idempotency_key="contract-edit-" + boundary,
                reason="The user retains control over the original execution.",
            )
        return {"version": first, "review": {"status": "pass"}, "llm_calls": 0}

    def stage_4_adapter(eng, ctx):
        stage4_dispatched.append(
            {
                "live_contract": scientific.current_contract()["version_id"],
                "live_mandate": science.mandate()["version_id"],
            }
        )
        raise FrameworkError("contract_edit_reobserve", "Stop before authoring method on stale contract snapshot")

    calls_before = db.fetchone("SELECT COUNT(*) n FROM calls")["n"]
    engine = TreePipelineEngine(
        db.path.parent,
        db=db,
        mode="fake",
        budget_microusd=100_000,
        config={"execution_profile": "tree_research", "authorization_scope": "research_plan"},
        stage_adapters={
            "stage_0": lambda _eng, _ctx: {"contract": contract, "llm_calls": 0},
            "stage_1_2": lambda _eng, _c, _ctx: {
                "evidence_bundle_sha256": "bundle-sha",
                "admitted_evidence_ids": ["e1", "e2"],
                "contradictions": [],
                "llm_calls": 0,
            },
            "stage_3": edit_during_stage_3,
            "stage_4": stage_4_adapter,
        },
    )
    engine_holder["engine"] = engine
    if boundary == "edit":
        with pytest.raises(FrameworkError) as err:
            engine.run()
        assert err.value.code == "contract_edit_reobserve"
    else:
        result = engine.run()

    assert len(edits) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == calls_before
    assert not any(item["kind"] == "method" for item in scientific.snapshot()["artifacts"])
    if boundary == "edit":
        assert len(stage4_dispatched) == 1
        assert stage4_dispatched[0]["live_contract"] == edits[0]["version"]["version_id"]
        assert stage4_dispatched[0]["live_mandate"] == edits[0]["mandate"]["version_id"]
        wb = client.get(f"/api/runs/{run_id}/workbench-state").json()
        assert wb["research"]["topic_contract"]["version_id"] == edits[0]["version"]["version_id"]
        assert wb["policy"]["mandate"]["version_id"] == edits[0]["mandate"]["version_id"]
    else:
        assert not stage4_dispatched
        assert result["status"] == boundary
        assert RuntimeService(db.conn).get_execution(engine.execution_id)["desired_control"] == boundary
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='workbench_contract_saved'")["n"] == 1
    assert not db.fetchone("SELECT 1 FROM execution_control_events WHERE action='resume'")
