from __future__ import annotations

import base64
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import current_context, execution_scope, job_scope
from edara.framework.execution.service import RuntimeControlError, RuntimeService
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.store import has_table
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p2.models import MethodDraft
from edara.framework.policy.authoring import author_payload
from edara.framework.policy.entrypoints import finish_job, start_job
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.tree_engine import TreePipelineEngine
from edara.framework.research.models import ExecutionContext, VersionRequest
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import research, idea_request, approve, promotion


class HistoricalV1Client(LiveModelClient):
    """Freeze the pre-correction contract for this module's original receipt cases."""
    def _output_request(self, system, user, kind, output_contract=None):
        request = super()._output_request(system, user, kind, output_contract)
        if kind == 'output_correction':
            return request  # New field-recovery requests keep their own schema.
        value = request["output_contract"]
        request["output_contract"] = OutputContract.model_validate({
            **{key: item for key, item in value.items() if key != "correction_policy"},
            "version": "structured-output/v1"}).model_dump(mode="json", by_alias=True)
        return request


def _method(packet):
    if "upstream" in packet:
        assert packet["upstream"][0]["kind"] == "idea"
        ev_ids = [item["evidence_id"] for item in packet["evidence"]]
    else:
        assert packet.get("stage") == "method"
        ev_ids = list(packet.get("evidence_ids") or ())
    return {"title": "A prospective bounded method", "steps": ["Compare the supplied source-grounded conditions"],
            "validation": ["A null measured contrast would falsify the declared prediction"],
            "risks": ["No empirical result is asserted"],
            "required_evidence": ev_ids}


def _seed_design(db, scientific, contract, version):
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    science.sync_families()
    family = science.family_for(version["version_id"])
    for stage in ("method", "proposal"):
        science.register_problem(family, {"criterion": "research_design", "stage": stage,
                                          "rq_id": "rq-1", "required_action": "author_artifact"})
    return science


def _setup(research):
    db, scientific, contract = research
    idea = scientific.create_version(idea_request(contract))
    approve(db, scientific, idea)
    scientific.promote(promotion(scientific, idea))
    _seed_design(db, scientific, contract, idea)
    author = HistoricalV1Client(db, _profile(), budget_microusd=200_000, phase="p2")
    packet = {"upstream": [{"kind": "idea", "version_id": idea["version_id"], "payload": idea["payload"]}],
              "evidence": idea["evidence"], "output_schema": MethodDraft.model_json_schema()}
    return db, scientific, contract, idea, author, packet


def _transport(monkeypatch, db, *, initial="schema", repair="valid"):
    sent = []
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixture")

    async def send(prepared, profile):
        user = json.loads(prepared.body["messages"][-1]["content"])
        is_repair = "original_formal_content" in user or "origin_operation_id" in user
        sent.append({"request": user, "prepared": prepared, "repair": is_repair})
        boundary = repair if is_repair else initial
        if boundary == "unknown":
            raise FrameworkError("outcome_unknown", "The fixture request may have reached its provider")
        packet = user.get("packet", user)
        output = _method(packet) if boundary in {"valid", "pause", "null"} else {"title": "A malformed prospective method", "steps": "not a sequence"}
        if boundary == "null":
            output["risk_note"] = None
        content = "{not complete JSON" if boundary == "json" else json.dumps(output)
        raw = _raw(prepared, content=content)
        body = json.loads(base64.b64decode(raw.body_base64))
        body["choices"][0]["message"]["reasoning_content"] = "PRIVATE_PROVIDER_REASONING_MUST_NOT_BE_FORWARDED"
        body["private_metadata"] = "PRIVATE_PROVIDER_METADATA_MUST_NOT_BE_FORWARDED"
        raw = raw.model_copy(update={"body_base64": base64.b64encode(json.dumps(body).encode()).decode()})
        sent[-1]["raw"] = raw.model_dump(mode="json")
        if is_repair and boundary == "pause":
            context = current_context(db.conn)
            RuntimeService(db.conn).control(context["execution_id"], "pause",
                expected_control_revision=context["control_revision"], idempotency_key="pause-format-response",
                reason="Pause after the format repair response is available")
        return raw

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    return sent


@pytest.mark.parametrize("initial", ["schema", "json"])
def test_missing_scientific_content_blocks_without_buying_an_author_rewrite(research, monkeypatch, initial):
    db, _, _, _, author, packet = _setup(research)
    sent = _transport(monkeypatch, db, initial=initial)
    reviews_before = db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"]
    with execution_scope(db, kind="author-format-fixture", budget_microusd=200_000,
                         config={"fixture_model_config": _profile().model_dump(mode="json")}) as execution:
        job = start_job(db, kind="policy_author_method", phase="p2", payload={"packet": packet}, action_budget_microusd=100_000)
        with job_scope(db, job), pytest.raises(FrameworkError) as error:
            author_payload(db, author, packet, job_id=job, kind="method")
        assert error.value.code == "output_contract_blocked"
        finish_job(db, job, status="blocked", error=error.value)
        RuntimeService(db.conn).control(execution["execution_id"], "pause", expected_control_revision=0,
                                        idempotency_key="pause-blocked-author", reason="Pause after blocked author")
        RuntimeService(db.conn).finish(execution["execution_id"], "paused", error=error.value)
    assert RuntimeService(db.conn).get_execution(execution["execution_id"])["status"] == "paused"
    assert not has_table(db.conn, "research_tree_checkpoints") or not db.fetchone("SELECT 1 FROM research_tree_checkpoints")
    assert db.fetchone("SELECT 1 FROM execution_control_events WHERE action='pause'")
    assert len(sent) == 1 and not any(s["repair"] for s in sent)
    call = db.fetchone("SELECT * FROM calls WHERE kind='policy_author_method'")
    assert json.loads(call["response_json"]) == sent[0]["raw"]
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == reviews_before
    assert db.fetchone("SELECT status FROM jobs WHERE job_id=?", (call["job_id"],))["status"] == "blocked"


def test_unknown_original_author_response_never_starts_format_repair(research, monkeypatch):
    db, _, _, _, author, packet = _setup(research)
    sent = _transport(monkeypatch, db, initial="unknown")
    with pytest.raises(RuntimeControlError) as error:
        with execution_scope(db, kind="author-unknown-fixture", budget_microusd=200_000,
                             config={"fixture_model_config": _profile().model_dump(mode="json")}) as execution:
            job = start_job(db, kind="policy_author_method", phase="p2", payload={"packet": packet}, action_budget_microusd=100_000)
            with job_scope(db, job):
                author_payload(db, author, packet, job_id=job, kind="method")
    assert error.value.code == "outcome_unknown"
    assert RuntimeService(db.conn).get_execution(execution["execution_id"])["status"] == "waiting"
    assert len(sent) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='method'")["n"] == 0
    assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0


def test_empty_metadata_is_locally_processed_and_creates_one_unreviewed_method(research, monkeypatch):
    db, scientific, contract, idea, author, packet = _setup(research)
    sent = _transport(monkeypatch, db, initial="null")
    review_count = db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"]
    with execution_scope(db, kind="author-null-fixture", budget_microusd=200_000,
                         config={"fixture_model_config": _profile().model_dump(mode="json")}) as execution:
        job = start_job(db, kind="policy_author_method", phase="p2", payload={"packet": packet}, action_budget_microusd=100_000)
        with job_scope(db, job):
            payload = author_payload(db, author, packet, job_id=job, kind="method")
            scientific.create_version(VersionRequest(
                artifact_id="method-a", kind="method", expected_head=None,
                topic_contract_version=contract["version_id"], dependency_version_ids=(idea["version_id"],),
                idempotency_key="create-method-null", reason="Persist locally processed method",
                execution_context=ExecutionContext(source="test", actor="author", execution_id=execution["execution_id"], job_id=job),
                payload=payload,
            ))
        finish_job(db, job, result=payload)
    assert len(sent) == 1
    method = next(item for item in scientific.snapshot()["artifacts"] if item["kind"] == "method")
    assert method["eligibility"]["qualification"] == "undetermined"
    assert "risk_note" not in method["payload"]
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == review_count
    assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE processor_version LIKE 'structured-output-processing/%'")["n"] == 1
    assert json.loads(db.fetchone("SELECT response_json FROM calls WHERE kind='policy_author_method'")["response_json"]) == sent[0]["raw"]


def test_disabled_legacy_format_policy_still_blocks_missing_content_without_purchase(research, monkeypatch):
    db, _, _, _, author, packet = _setup(research)
    sent = _transport(monkeypatch, db)
    with execution_scope(db, kind="author-disabled-legacy", budget_microusd=200_000,
                         config={"fixture_model_config": _profile().model_dump(mode="json"),
                                 "author_format_repair": {"enabled": False}}) as execution:
        job = start_job(db, kind="policy_author_method", phase="p2", payload={"packet": packet}, action_budget_microusd=100_000)
        with job_scope(db, job), pytest.raises(FrameworkError) as error:
            author_payload(db, author, packet, job_id=job, kind="method")
        assert error.value.code == "output_contract_blocked"
        finish_job(db, job, status="blocked", error=error.value)
        RuntimeService(db.conn).finish(execution["execution_id"], "paused", error=error.value)
    assert RuntimeService(db.conn).get_execution(execution["execution_id"])["status"] == "paused"
    assert len(sent) == 1
    assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0


def test_reentering_the_same_author_slot_keeps_original_failure_and_does_not_rebuy(research, monkeypatch):
    db, _, _, _, author, packet = _setup(research)
    sent = _transport(monkeypatch, db)
    with execution_scope(db, kind="author-format-fixture", budget_microusd=200_000,
                         config={"fixture_model_config": _profile().model_dump(mode="json")}):
        job = start_job(db, kind="policy_author_method", phase="p2", payload={"packet": packet}, action_budget_microusd=100_000)
        original = None
        for _ in range(2):
            with job_scope(db, job), pytest.raises(FrameworkError) as error:
                author_payload(db, author, packet, job_id=job, kind="method")
            assert error.value.code == "output_contract_blocked"
            saved = dict(db.fetchone("SELECT * FROM calls WHERE kind='policy_author_method'"))
            if original is None:
                original = saved
            assert saved == original
        assert len(sent) == 1
        assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='author_format_repair'")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1


def test_tree_engine_authoring_stage_4_persists_method_via_live_client(research, monkeypatch):
    from edara.framework.research.fake import fake_reviewers
    db, scientific, contract = research
    author = LiveModelClient(db, _profile(), budget_microusd=200_000, phase="p2")
    sent = _transport(monkeypatch, db, initial="valid")
    engine = TreePipelineEngine(
        db.path.parent,
        db=db,
        mode="fake",
        budget_microusd=200_000,
        author_client=author,
        reviewers=fake_reviewers(db),
        config={"execution_profile": "linear_fast", "authorization_scope": "research_plan"},
        stage_adapters={
            "stage_0": lambda _eng, _ctx: {"contract": contract, "llm_calls": 0},
            "stage_1_2": lambda _eng, _c, _ctx: {
                "evidence_bundle_sha256": "bundle-sha",
                "admitted_evidence_ids": ["e1", "e2"],
                "contradictions": [],
                "llm_calls": 0,
            },
            "stage_3": lambda _eng, ctx: (lambda v: {
                "version": v,
                "review": (lambda a: {"status": "pass", **a})(approve(db, scientific, v, key="rev-s3-tree")),
                "llm_calls": 0,
            })(scientific.create_version(idea_request(contract, artifact="idea-tree", key="create-idea-tree"))),
            "stage_5": lambda _eng, ctx: (lambda v: {
                "version": v,
                "review": (lambda a: {"status": "pass", **a})(approve(db, scientific, v, key="rev-s5-tree")),
                "llm_calls": 0,
            })(scientific.create_version(VersionRequest(
                artifact_id="proposal-a", kind="proposal", expected_head=None,
                topic_contract_version=contract["version_id"],
                dependency_version_ids=(ctx["method"]["version_id"],),
                idempotency_key="prop-a", reason="Stage 5 proposal",
                execution_context=ctx["execution_context"],
                payload={
                    "title": "Bounded proposal", "problem": "Prospective problem statement.",
                    "gap": "Unresolved empirical gap.",
                    "idea": "Prospective mechanism contrast.",
                    "method": ctx["method"]["payload"]["steps"],
                    "validation": ctx["method"]["payload"]["validation"],
                    "rq_coverage": {"rq-1": "direct"},
                    "claims": [{"section": "method", "text": "Bounded prospective method", "evidence_ids": ["e1"]}],
                },
            ))),
            "stage_5b": lambda _eng, ctx: (lambda v: {
                "version": v,
                "review": (lambda a: {"status": "pass", **a})(approve(db, scientific, v, key="rev-s5b-tree")),
                "llm_calls": 0,
            })(scientific.create_version(VersionRequest(
                artifact_id="plan-a", kind="experiment_plan", expected_head=None,
                topic_contract_version=contract["version_id"],
                dependency_version_ids=(ctx["proposal"]["version_id"],),
                idempotency_key="plan-a", reason="Stage 5b plan",
                execution_context=ctx["execution_context"],
                payload={
                    "proposal_version_id": ctx["proposal"]["version_id"],
                    "mandate_version": PolicyScienceService(db.conn).mandate()["mandate_version"],
                    "rq_ids": ["rq-1"], "purpose": "exploratory",
                    "objective": "Measure contrast", "hypothesis": "Treatment beats baseline",
                    "conditions": ["baseline", "treatment"], "falsification": "No difference",
                    "independent_unit": "case_id", "sampling_plan": "n=10 per arm",
                    "sample_size_rationale": "Feasibility", "units": ["case_id"],
                    "randomization": "stratified", "protocol": [{"node_id": "n1", "kind": "compute", "purpose": "Run"}],
                    "analysis": {"estimand": "mean", "metrics": ["acc"], "independent_unit": "case_id",
                                 "aggregation": "mean", "missing_rule": "error", "uncertainty_method": "bootstrap",
                                 "interpretation_rules": ["report"]},
                    "resource_requirements": {"cpu": True}, "stop_conditions": ["budget"],
                    "decision_rules": ["delta > 0"], "dataset_split_id": "split-dev-v1",
                },
            ))),
        },
    )
    result = engine.run()
    assert result["status"] == "plan_reviewed"
    assert len(sent) == 1
    method = next(item for item in scientific.snapshot()["artifacts"] if item["kind"] == "method")
    assert method["payload"]["title"] == "A prospective bounded method"
