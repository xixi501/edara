"""Phase 3 M3.2 Gate Suite: /v2 downstream experiment handoff & result-feedback protocol."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest, transaction
from edara.framework.experiments import (
    responsibility,
    science as exp_science,
    store as exp_store,
)
from edara.framework.experiments.downstream_handoff import (
    FEEDBACK_SCHEMA,
    FEEDBACK_SCHEMA_V1,
    HANDOFF_SCHEMA,
    MetricsManifestRef,
    _normalize_scalar,
    build_handoff,
    export_handoff,
    ingest_downstream_feedback,
    ingest_feedback_cli,
    sign_metrics_manifest,
)
from edara.framework.experiments.models import AnalysisDefinition
from edara.framework.p1a.db import now
from edara.framework.policy import reopening, tree_store
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research.models import VersionRequest
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_research_versions import approve, idea_request, research


def _grant_experiment_mandate(db, contract) -> dict:
    m = _ensure_mandate(db.conn, contract["version_id"])
    if "experiment_plan" not in m.get("allowed_artifact_kinds", ()):
        pol = responsibility.MandatePolicy.model_validate(
            {k: m[k] for k in responsibility.MandatePolicy.model_fields if k in m}
        ).model_dump(mode="json")
        pol.update(
            active=True,
            authorization_scope="full_research",
            target_stage="writing_ready",
            allowed_actions=list(dict.fromkeys([*m["allowed_actions"], *responsibility.EXPERIMENT_ACTIONS])),
            allowed_artifact_kinds=list(dict.fromkeys([*m["allowed_artifact_kinds"], *responsibility.EXPERIMENT_KINDS])),
        )
        with transaction(db.conn):
            m = responsibility.save_mandate(
                db.conn,
                {**pol, "topic_contract_version": contract["version_id"]},
                m["mandate_version"],
            )
    return m


def _plan_payload(proposal_version_id: str, mandate_version: str, **overrides) -> dict:
    payload = {
        "proposal_version_id": proposal_version_id,
        "mandate_version": mandate_version,
        "rq_ids": ["rq-1"],
        "purpose": "exploratory",
        "dataset_split_id": "split-dev-v1",
        "objective": "Measure paired accuracy delta over baseline.",
        "hypothesis": "Calibrated routing improves accuracy by >= 2%.",
        "alternative_explanations": ["Seed variance across runs"],
        "conditions": ["baseline", "calibrated_routing"],
        "falsification": "Refuted if accuracy gain < 2% on paired items.",
        "independent_unit": "item",
        "sampling_plan": "n=100 paired items per condition",
        "sample_size_rationale": "Power > 0.8 for paired delta",
        "units": ["u-accuracy"],
        "randomization": "stratified_by_seed",
        "seeds": [0, 1, 2],
        "protocol": [
            {
                "node_id": "eval-1",
                "kind": "compute",
                "purpose": "Evaluate baseline vs treatment across seeds to control seed variance",
                "dependencies": [],
            }
        ],
        "data": [],
        "analysis": AnalysisDefinition(
            estimand="Mean accuracy delta",
            metrics=("accuracy",),
            independent_unit="item",
            aggregation="mean",
            missing_rule="error",
            uncertainty_method="bootstrap",
            interpretation_rules=("Accept if delta >= 2% and p < 0.05",),
        ).model_dump(mode="json"),
        "resource_requirements": {"model_api": [], "compute": [], "access": []},
        "stop_conditions": ["budget_exhausted"],
        "decision_rules": ["Accept if accuracy gain >= 2% and p < 0.05"],
    }
    payload.update(overrides)
    return payload


def _chain(research_fixture, label: str, *, with_plan: bool = False, split_id: str = "split-dev-v1"):
    db, svc, contract = research_fixture
    mandate = _grant_experiment_mandate(db, contract)
    exp_store.initialize(db.conn)
    tree_store.ensure_tree_schema(db.conn)
    RuntimeService(db.conn).initialize()

    first = idea_request(contract, artifact="idea-" + label, key="idea-" + label)
    idea = svc.create_version(
        first.model_copy(
            update={
                "payload": {
                    **first.payload,
                    "prediction": "Observe the controlled outcome under route " + label,
                }
            }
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
            execution_context={"source": "test", "actor": "fixture"},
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

    plan = None
    if with_plan:
        plan = svc.create_version(
            VersionRequest(
                artifact_id="plan-" + label,
                kind="experiment_plan",
                expected_head=None,
                topic_contract_version=contract["version_id"],
                dependency_version_ids=(proposal["version_id"],),
                idempotency_key="plan-" + label,
                reason="Design controlled experiment for qualified proposal",
                execution_context={"source": "test", "actor": "designer"},
                payload=_plan_payload(proposal["version_id"], mandate["mandate_version"], dataset_split_id=split_id),
            )
        )
        assert approve(db, svc, plan)["qualification"] == "eligible"

    return {"idea": idea, "method": method, "proposal": proposal, "plan": plan, "mandate": mandate}


def _make_ro_manifest(
    ro_root: Path,
    *,
    manifest_id: str = "man-1",
    metrics: dict | None = None,
    exit_code: int = 0,
    stdout_text: str = "metric accuracy_delta=0.042\n",
    hmac_key: bytes | None = None,
    private_key_pem: bytes | None = None,
    collector_origin: str = "host_sandbox",
    verification_status: str = "verified",
) -> MetricsManifestRef:
    ro_root.mkdir(parents=True, exist_ok=True)
    stdout_rel = f"logs/{manifest_id}.stdout"
    manifest_rel = f"manifests/{manifest_id}.json"
    stdout_file = ro_root / stdout_rel
    stdout_file.parent.mkdir(parents=True, exist_ok=True)
    stdout_file.write_bytes(stdout_text.encode("utf-8"))
    stdout_sha = hashlib.sha256(stdout_file.read_bytes()).hexdigest()

    metrics_dict = metrics if metrics is not None else {"accuracy_delta": 0.042, "latency_ratio_64k": 1.38}
    stored_doc = {
        "manifest_id": manifest_id,
        "raw_stdout_relpath": stdout_rel,
        "raw_stdout_sha256": stdout_sha,
        "exit_code": exit_code,
        "metrics": _normalize_scalar(metrics_dict),
    }
    manifest_file = ro_root / manifest_rel
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_bytes(json.dumps(stored_doc, sort_keys=True).encode("utf-8"))
    manifest_sha = hashlib.sha256(manifest_file.read_bytes()).hexdigest()

    ref_kwargs = {
        "manifest_id": manifest_id,
        "manifest_sha256": manifest_sha,
        "raw_stdout_sha256": stdout_sha,
        "exit_code": exit_code,
        "metrics": metrics_dict,
        "verification_status": verification_status,
        "collector_origin": collector_origin,
        "artifact_store_relpath": manifest_rel,
    }
    sig = None
    if hmac_key is not None or private_key_pem is not None:
        sig = sign_metrics_manifest(ref_kwargs, hmac_key=hmac_key, private_key_pem=private_key_pem)
    return MetricsManifestRef(**ref_kwargs, attestation_signature=sig)


def test_downstream_handoff_v2_export_and_v1_feedback_coercion(research, tmp_path):
    db, service, contract = research
    chain = _chain(research, "A", with_plan=True)
    plan = chain["plan"]

    handoff_file = tmp_path / "handoff.json"
    handoff = export_handoff(db.path.parent, handoff_file)
    assert handoff["schema_version"] == HANDOFF_SCHEMA
    assert handoff["source_stage"] == "experiment_plan"
    assert handoff["source_version_id"] == plan["version_id"]
    assert handoff["qualification"] == "eligible"
    assert handoff["empirically_validated"] is False
    assert isinstance(handoff["upstream_lineage"], list) and len(handoff["upstream_lineage"]) == 4
    assert [u["kind"] for u in handoff["upstream_lineage"]] == ["idea", "method", "proposal", "experiment_plan"]
    assert handoff["lineage"]["lineage_id"] == handoff["lineage_id"]
    assert handoff["manifest_verification_policy"]["default_mode"] == "host_signed_manifest"
    assert handoff["manifest_verification_policy"]["tier_b"]["tag"] == "[UNVERIFIED_EXTERNAL_FEEDBACK]"
    assert handoff_file.is_file()

    assert reopening.candidates(db.conn, plan["version_id"]) == []

    # Legacy /v1 payload coerces cleanly and remains quarantined in Tier B
    v1_payload = {
        "schema_version": FEEDBACK_SCHEMA_V1,
        "handoff_sha256": handoff["handoff_sha256"],
        "target_version_id": plan["version_id"],
        "execution_status": "succeeded",
        "summary": "Legacy /v1 feedback observation without attestation.",
        "observed_metrics": {"accuracy_delta": 0.042},
        "claims": [
            {
                "claim_id": "obs-v1",
                "rq_ids": ["rq-1"],
                "text": "Observed delta 0.042 in unverified external run.",
                "relation": "bounds",
                "metric_summary": {"accuracy_delta": 0.042},
            }
        ],
        "affected_fields": ["sampling_plan"],
        "recommended_action": "revise_plan",
    }
    fb_file = tmp_path / "feedback_v1.json"
    fb_file.write_text(json.dumps(v1_payload), encoding="utf-8")

    # HTTP /downstream-handoff before feedback matches exported sha256; /downstream-feedback idempotent replay
    ws = Workspace(db.path.parent)
    with TestClient(create_app([db.path.parent])) as client:
        http_handoff = client.get(f"/api/runs/{ws.run_id}/downstream-handoff").json()
        assert http_handoff["schema_version"] == HANDOFF_SCHEMA
        assert http_handoff["handoff_sha256"] == handoff["handoff_sha256"]

    receipt = ingest_feedback_cli(db.path.parent, fb_file, idempotency_key="ds-v1-coerce")
    assert receipt["tier"] == "B"
    assert receipt["status"] == "awaiting_user_confirmation"
    assert receipt["empirically_validated"] is False
    assert receipt["reason"].startswith("[UNVERIFIED_EXTERNAL_FEEDBACK]")
    assert receipt["trigger_kind"] == "user_change"

    with TestClient(create_app([db.path.parent])) as client:
        http_fb = client.post(
            f"/api/runs/{ws.run_id}/downstream-feedback",
            json={"feedback": v1_payload, "idempotency_key": "ds-v1-coerce"},
        )
        assert http_fb.status_code == 200, http_fb.text
        assert http_fb.json()["trigger_id"] == receipt["trigger_id"]


def test_tier_a_hmac_pubkey_ro_store_attestation_and_decimal_numeric_lock(research, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    db, service, contract = research
    chain = _chain(research, "TierA", with_plan=True)
    plan = chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    hmac_key = b"host-secret-hmac-key-2026"
    ro_root = tmp_path / "ro_artifacts"
    manifest = _make_ro_manifest(
        ro_root,
        manifest_id="man-hmac-1",
        metrics={"accuracy_delta": Decimal("0.04200"), "p_value": "0.001"},
        exit_code=0,
        hmac_key=hmac_key,
    )

    fb_supported = {
        "schema_version": FEEDBACK_SCHEMA,
        "handoff_sha256": handoff["handoff_sha256"],
        "target_version_id": plan["version_id"],
        "outcome": "supported",
        "execution_status": "succeeded",
        "failure_attribution": "none",
        "recommended_action": "complete",
        "summary": "Confirmed accuracy_delta=0.042 with exit code 0.",
        "observed_metrics": {"accuracy_delta": 0.042},
        "claims": [
            {
                "claim_id": "c-sup-1",
                "rq_ids": ["rq-1"],
                "text": "Accuracy improved by 0.042 (p=0.001).",
                "relation": "supports",
                "metric_summary": {"accuracy_delta": 0.042},
            }
        ],
        "metrics_manifest": manifest.model_dump(mode="json"),
    }
    res_hmac = ingest_downstream_feedback(
        db.conn,
        fb_supported,
        idempotency_key="tier-a-hmac-1",
        hmac_key=hmac_key,
        artifact_store_root=ro_root,
    )
    assert res_hmac["tier"] == "A"
    assert res_hmac["status"] == "completed"
    assert res_hmac["empirically_validated"] is True
    assert res_hmac["outcome_disposition"] == "positive_supported"
    assert res_hmac["wakeup_executed"] is False
    assert res_hmac["manifest_fact_id"]
    assert res_hmac["exposure_receipt_id"]
    manifests = exp_store.values(db.conn, "result_manifests", plan_version_id=plan["version_id"])
    assert len(manifests) == 1 and manifests[0]["empirically_validated"] is True

    # Ed25519 asymmetric pubkey attestation
    priv = ed25519.Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pub_manifest = _make_ro_manifest(
        ro_root,
        manifest_id="man-ed25519-1",
        metrics={"accuracy_delta": 0.055},
        exit_code=0,
        private_key_pem=priv_pem,
        collector_origin="external_attested",
    )
    res_pub = ingest_downstream_feedback(
        db.conn,
        {
            **fb_supported,
            "summary": "Pubkey attested delta 0.055.",
            "observed_metrics": {"accuracy_delta": 0.055},
            "claims": [
                {
                    "claim_id": "c-sup-2",
                    "rq_ids": ["rq-1"],
                    "text": "Pubkey verified gain of 0.055.",
                    "relation": "supports",
                    "metric_summary": {"accuracy_delta": 0.055},
                }
            ],
            "metrics_manifest": pub_manifest.model_dump(mode="json"),
        },
        idempotency_key="tier-a-pub-1",
        public_key_pem=pub_pem,
        artifact_store_root=ro_root,
    )
    assert res_pub["tier"] == "A"
    assert res_pub["empirically_validated"] is True

    # Tampered signature / tampered RO file / path traversal -> tampered_metrics_manifest
    bad_sig_manifest = {**manifest.model_dump(mode="json"), "attestation_signature": "0" * 64}
    with pytest.raises(FrameworkError) as err_sig:
        ingest_downstream_feedback(
            db.conn,
            {**fb_supported, "metrics_manifest": bad_sig_manifest},
            idempotency_key="tamper-sig",
            hmac_key=hmac_key,
            artifact_store_root=ro_root,
        )
    assert err_sig.value.code == "tampered_metrics_manifest"

    traversal_manifest = {**manifest.model_dump(mode="json"), "artifact_store_relpath": "../escape.json"}
    with pytest.raises(FrameworkError) as err_trav:
        ingest_downstream_feedback(
            db.conn,
            {**fb_supported, "metrics_manifest": traversal_manifest},
            idempotency_key="tamper-trav",
            hmac_key=hmac_key,
            artifact_store_root=ro_root,
        )
    assert err_trav.value.code == "tampered_metrics_manifest"

    # Fabricated unattested number in summary or observed_metrics -> numeric_lock_mismatch
    with pytest.raises(FrameworkError) as err_num_text:
        ingest_downstream_feedback(
            db.conn,
            {**fb_supported, "summary": "Claimed accuracy_delta=0.999 without manifest support."},
            idempotency_key="num-lock-summary",
            hmac_key=hmac_key,
            artifact_store_root=ro_root,
        )
    assert err_num_text.value.code == "numeric_lock_mismatch"

    with pytest.raises(FrameworkError) as err_num_metric:
        ingest_downstream_feedback(
            db.conn,
            {**fb_supported, "observed_metrics": {"accuracy_delta": 0.999}},
            idempotency_key="num-lock-metric",
            hmac_key=hmac_key,
            artifact_store_root=ro_root,
        )
    assert err_num_metric.value.code == "numeric_lock_mismatch"


def test_tier_b_isolation_closes_plan_protocol_and_core_hypothesis_bypasses(research):
    db, service, contract = research
    chain = _chain(research, "TierB", with_plan=True)
    plan = chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    versions_before = db.conn.execute("SELECT COUNT(*) FROM research_versions").fetchone()[0]
    branches_before = db.conn.execute("SELECT COUNT(*) FROM research_tree_branches").fetchone()[0]

    # Inline manifest with NO host signature/RO store is downgraded to Tier B
    inline_unverified = {
        "manifest_id": "inline-fake",
        "manifest_sha256": "a" * 64,
        "raw_stdout_sha256": "b" * 64,
        "exit_code": 0,
        "metrics": {"accuracy_delta": 0.042},
        "verification_status": "verified",
        "collector_origin": "external_attested",
    }
    cases = [
        ("tier-b-plan", "plan_protocol", "revise_current_plan", ["sampling_plan"], plan["version_id"], "experiment_plan", inline_unverified),
        ("tier-b-hypothesis", "core_hypothesis", "reopen_upstream", ["prediction"], chain["idea"]["version_id"], "idea", None),
        ("tier-b-method", "method_design", "reopen_upstream", ["steps"], chain["method"]["version_id"], "method", None),
    ]
    for ikey, attr, action, fields, exp_target, exp_kind, man in cases:
        res = ingest_downstream_feedback(
            db.conn,
            {
                "schema_version": FEEDBACK_SCHEMA,
                "handoff_sha256": handoff["handoff_sha256"],
                "target_version_id": plan["version_id"],
                "outcome": "falsified",
                "execution_status": "succeeded",
                "failure_attribution": attr,
                "recommended_action": action,
                "summary": f"Unverified {attr} feedback should never auto-fork.",
                "affected_fields": fields,
                **({"metrics_manifest": man} if man is not None else {}),
            },
            idempotency_key=ikey,
        )
        assert res["tier"] == "B"
        assert res["status"] == "awaiting_user_confirmation"
        assert res["empirically_validated"] is False
        assert res["trigger_kind"] == "user_change"
        assert res["resolved_target_kind"] == exp_kind
        assert res["resolved_target_version_id"] == exp_target
        assert res["wakeup_executed"] is False
        assert "[UNVERIFIED_EXTERNAL_FEEDBACK]" in res["reason"]
        trg = tree_store.get_reopen_trigger(db.conn, res["trigger_id"])
        assert trg is not None
        assert trg["trigger_kind"] == "user_change"
        assert not trg["empirically_validated"]
        assert not tree_store.is_reopen_trigger_confirmed(db.conn, res["trigger_id"])

        # Explicit user confirmation writes execution_commands(kind='reopen_trigger_confirmed')
        tree_store.confirm_reopen_trigger(
            db.conn,
            trigger_id=res["trigger_id"],
            actor="human-reviewer",
            idempotency_key=f"confirm-{ikey}",
            reason="Verified externally by human",
        )
        assert tree_store.is_reopen_trigger_confirmed(db.conn, res["trigger_id"])

    assert db.conn.execute("SELECT COUNT(*) FROM research_versions").fetchone()[0] == versions_before
    assert db.conn.execute("SELECT COUNT(*) FROM research_tree_branches").fetchone()[0] == branches_before


def test_stale_snapshot_idempotency_conflict_and_attribution_tuple_validation(research):
    db, service, contract = research
    chain = _chain(research, "Guards", with_plan=True)
    plan = chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    base = {
        "schema_version": FEEDBACK_SCHEMA,
        "handoff_sha256": handoff["handoff_sha256"],
        "target_version_id": plan["version_id"],
        "outcome": "inconclusive",
        "execution_status": "partial",
        "failure_attribution": "plan_protocol",
        "recommended_action": "revise_current_plan",
        "summary": "Needs larger sample size.",
        "affected_fields": ["sampling_plan"],
    }

    # Stale handoff_sha256
    with pytest.raises(FrameworkError) as err_stale:
        ingest_downstream_feedback(db.conn, {**base, "handoff_sha256": "0" * 64}, idempotency_key="stale-sha")
    assert err_stale.value.code == "stale_snapshot"

    # Tuple validation matrix + alias normalization
    bad_tuples = [
        {"outcome": "supported", "execution_status": "succeeded", "failure_attribution": "none", "recommended_action": "revise_plan"},
        {"outcome": "inconclusive", "execution_status": "partial", "failure_attribution": "none", "recommended_action": "reopen_upstream"},
        {"outcome": "infra_error", "execution_status": "infra_error", "failure_attribution": "execution_infra", "recommended_action": "revise_method"},
        {"outcome": "failed_execution", "execution_status": "failed", "failure_attribution": "plan_protocol", "recommended_action": "revise_idea"},
        {"outcome": "falsified", "execution_status": "succeeded", "failure_attribution": "method_design", "recommended_action": "complete"},
        {"outcome": "falsified", "execution_status": "succeeded", "failure_attribution": "core_hypothesis", "recommended_action": "revise_current_plan"},
    ]
    for idx, bad in enumerate(bad_tuples):
        with pytest.raises(FrameworkError) as err_tup:
            ingest_downstream_feedback(db.conn, {**base, **bad}, idempotency_key=f"bad-tuple-{idx}")
        assert err_tup.value.code == "invalid_attribution_action_tuple"

    # Alias normalization (method_architecture -> method_design, idea_hypothesis -> core_hypothesis)
    r_alias = ingest_downstream_feedback(
        db.conn,
        {
            **base,
            "failure_attribution": "method_architecture",
            "recommended_action": "reopen_upstream",
            "affected_fields": ["steps"],
        },
        idempotency_key="alias-1",
    )
    assert r_alias["resolved_target_kind"] == "method"
    # Replay same key succeeds; different payload raises idempotency_conflict
    assert ingest_downstream_feedback(
        db.conn,
        {
            **base,
            "failure_attribution": "method_architecture",
            "recommended_action": "reopen_upstream",
            "affected_fields": ["steps"],
        },
        idempotency_key="alias-1",
    )["trigger_id"] == r_alias["trigger_id"]
    with pytest.raises(FrameworkError) as err_idem:
        ingest_downstream_feedback(db.conn, {**base, "summary": "Different payload same key"}, idempotency_key="alias-1")
    assert err_idem.value.code == "idempotency_conflict"

    # Superseding artifact head makes older plan version return stale_snapshot
    newer_plan = service.create_version(
        VersionRequest(
            artifact_id=plan["artifact_id"],
            kind="experiment_plan",
            expected_head=plan["version_id"],
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(chain["proposal"]["version_id"],),
            idempotency_key="plan-v2-supersede",
            reason="Revise sampling plan",
            execution_context={"source": "test", "actor": "designer"},
            payload={
                **plan["payload"],
                "sampling_plan": "n=200 paired items",
                "exposed_result_ids": [r_alias["exposure_receipt_id"]],
            },
        )
    )
    assert newer_plan["version_id"] != plan["version_id"]
    with pytest.raises(FrameworkError) as err_head:
        ingest_downstream_feedback(db.conn, base, idempotency_key="stale-head")
    assert err_head.value.code == "stale_snapshot"


def test_execution_infra_two_strike_escalation(research):
    db, service, contract = research
    chain = _chain(research, "Infra", with_plan=True)
    plan = chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    rt = RuntimeService(db.conn)
    with execution_scope(db, kind="policy", config={"mode": "fake"}, budget_microusd=100_000) as exc:
        with transaction(db.conn):
            b = tree_store.insert_branch(
                db.conn,
                branch_id="branch-infra-1",
                execution_id=exc["execution_id"],
                round_id="default",
                artifact_id=plan["artifact_id"],
                kind="experiment_plan",
                fork_reason="initial",
                origin_version_id=plan["version_id"],
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-infra-1",
                branch_id=b["branch_id"],
                execution_id=exc["execution_id"],
                round_id="default",
                stage="stage_5b",
                stage_status="waiting_downstream",
                version_id=plan["version_id"],
                stage_dependency_digest=digest([plan["version_id"]]),
            )
            db.conn.execute(
                "UPDATE execution_state SET active_branch_id=?, tree_status='waiting_downstream' WHERE execution_id=?",
                (b["branch_id"], exc["execution_id"]),
            )
        handoff_infra = build_handoff(db.conn, target_version_id=plan["version_id"])
        infra_fb = {
            "schema_version": FEEDBACK_SCHEMA,
            "handoff_sha256": handoff_infra["handoff_sha256"],
            "target_version_id": plan["version_id"],
            "branch_id": b["branch_id"],
            "outcome": "infra_error",
            "execution_status": "infra_error",
            "failure_attribution": "execution_infra",
            "recommended_action": "retry_infra_only",
            "failure_stage": "container_boot",
            "summary": "CUDA container image registry timed out.",
        }
        strike1 = ingest_downstream_feedback(db.conn, infra_fb, idempotency_key="infra-s1")
        assert strike1["status"] == "retry_infra_allowed"
        assert strike1["strike_count"] == 1
        assert strike1["scientific_reopen"] is False
        assert db.conn.execute("SELECT COUNT(*) FROM reopen_triggers").fetchone()[0] == 0

        strike2 = ingest_downstream_feedback(db.conn, infra_fb, idempotency_key="infra-s2")
        assert strike2["status"] == "execution_paused_infra"
        assert strike2["blocking_diagnostic"] == "infra_retry_exhausted"
        assert strike2["strike_count"] == 2
        assert strike2["scientific_reopen"] is False
        assert db.conn.execute("SELECT COUNT(*) FROM reopen_triggers").fetchone()[0] == 0
        row = rt.get_execution(exc["execution_id"])
        assert row["tree_status"] == "blocked"
        assert row["error"] == "infra_retry_exhausted"


def test_r1_dependency_resolution_spoof_rejection_editable_fields_and_4d_circuit_breakers(research):
    db, service, contract = research
    chain = _chain(research, "CB", with_plan=True)
    plan = chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    # Spoofed resolved_target_kind mismatch -> invalid_reopen_target
    with pytest.raises(FrameworkError) as err_spoof:
        ingest_downstream_feedback(
            db.conn,
            {
                "schema_version": FEEDBACK_SCHEMA,
                "handoff_sha256": handoff["handoff_sha256"],
                "target_version_id": plan["version_id"],
                "outcome": "falsified",
                "execution_status": "succeeded",
                "failure_attribution": "core_hypothesis",
                "recommended_action": "reopen_upstream",
                "resolved_target_kind": "method",
                "summary": "Attempt to spoof target kind.",
                "affected_fields": ["prediction"],
            },
            idempotency_key="spoof-target",
        )
    assert err_spoof.value.code == "invalid_reopen_target"

    # Non-editable field -> invalid_affected_fields
    with pytest.raises(FrameworkError) as err_field:
        ingest_downstream_feedback(
            db.conn,
            {
                "schema_version": FEEDBACK_SCHEMA,
                "handoff_sha256": handoff["handoff_sha256"],
                "target_version_id": plan["version_id"],
                "outcome": "falsified",
                "execution_status": "succeeded",
                "failure_attribution": "core_hypothesis",
                "recommended_action": "reopen_upstream",
                "summary": "Request invalid non-editable field.",
                "affected_fields": ["nonexistent_immutable_field"],
            },
            idempotency_key="bad-field",
        )
    assert err_field.value.code == "invalid_affected_fields"

    # Seed tree execution with tight circuit breakers (max_branches=3, depth=3, per_lineage_reopen_limit=2)
    with execution_scope(
        db,
        kind="policy",
        config={
            "mode": "fake",
            "execution_profile": "tree_research",
            "tree_limits": {"max_branches_per_run": 3, "max_backtrack_depth": 2, "per_lineage_reopen_limit": 2},
        },
        budget_microusd=100_000,
    ) as exc:
        with transaction(db.conn):
            b0 = tree_store.insert_branch(
                db.conn,
                branch_id="cb-branch-0",
                execution_id=exc["execution_id"],
                round_id="default",
                artifact_id=plan["artifact_id"],
                kind="experiment_plan",
                fork_reason="initial",
                origin_version_id=plan["version_id"],
            )
            db.conn.execute("UPDATE execution_state SET active_branch_id=? WHERE execution_id=?", (b0["branch_id"], exc["execution_id"]))
        handoff_cb = build_handoff(db.conn, target_version_id=plan["version_id"])
        base_fb = {
            "schema_version": FEEDBACK_SCHEMA,
            "handoff_sha256": handoff_cb["handoff_sha256"],
            "target_version_id": plan["version_id"],
            "branch_id": b0["branch_id"],
            "outcome": "falsified",
            "execution_status": "succeeded",
            "failure_attribution": "method_design",
            "recommended_action": "reopen_upstream",
            "summary": "First unconsumed trigger on steps.",
            "affected_fields": ["steps"],
        }
        ingest_downstream_feedback(db.conn, base_fb, idempotency_key="cb-first")
        # Duplicate unconsumed trigger -> reopen_circuit_breaker_tripped
        with pytest.raises(FrameworkError) as err_dup:
            ingest_downstream_feedback(db.conn, base_fb, idempotency_key="cb-dup")
        assert err_dup.value.code == "reopen_circuit_breaker_tripped"

        # Add 2 child branches (same lineage, fork_reason="review_finding") -> hits max_branches=3 AND depth=2 AND reopen_limit=2
        with transaction(db.conn):
            b1 = tree_store.insert_branch(
                db.conn,
                branch_id="cb-branch-1",
                execution_id=exc["execution_id"],
                round_id="default",
                parent_branch_id=b0["branch_id"],
                artifact_id="method-CB",
                kind="method",
                fork_reason="review_finding",
                lineage_id=b0["lineage_id"],
            )
            tree_store.insert_branch(
                db.conn,
                branch_id="cb-branch-2",
                execution_id=exc["execution_id"],
                round_id="default",
                parent_branch_id=b1["branch_id"],
                artifact_id="proposal-CB",
                kind="proposal",
                fork_reason="review_finding",
                lineage_id=b0["lineage_id"],
            )
        with pytest.raises(FrameworkError) as err_limit:
            ingest_downstream_feedback(
                db.conn,
                {**base_fb, "affected_fields": ["validation"], "summary": "Trips branch cap."},
                idempotency_key="cb-limit",
            )
        assert err_limit.value.code == "reopen_circuit_breaker_tripped"


def test_dataset_split_inheritance_exposure_receipts_and_confirmatory_evaluation_reused(research):
    db, svc, contract = research
    chain = _chain(research, "Split", with_plan=True, split_id="split-eval-locked")
    plan = chain["plan"]
    proposal = chain["proposal"]
    mandate = chain["mandate"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    # Feedback omits dataset_split_id -> inherits split-eval-locked from ExperimentPlan
    res = ingest_downstream_feedback(
        db.conn,
        {
            "schema_version": FEEDBACK_SCHEMA,
            "handoff_sha256": handoff["handoff_sha256"],
            "target_version_id": plan["version_id"],
            "outcome": "inconclusive",
            "execution_status": "partial",
            "failure_attribution": "plan_protocol",
            "recommended_action": "revise_current_plan",
            "summary": "Observed split outcome but sample size underpowered.",
            "affected_fields": ["sampling_plan"],
        },
        idempotency_key="split-inherit-1",
    )
    assert res["dataset_split_id"] == "split-eval-locked"
    exposures = exp_store.values(db.conn, "external_exposure_receipts", plan_version_id=plan["version_id"])
    assert len(exposures) == 1
    assert exposures[0]["dataset_split_id"] == "split-eval-locked"
    assert exposures[0]["id"] == res["exposure_receipt_id"]

    # Subsequent handoff reports both exposed_result_ids and exposed_dataset_split_ids
    handoff2 = build_handoff(db.conn, target_version_id=plan["version_id"])
    assert res["exposure_receipt_id"] in handoff2["exposed_result_ids"]
    assert "split-eval-locked" in handoff2["exposed_dataset_split_ids"]

    # Attempting confirmatory ExperimentPlan reusing the same dataset_split_id fails evaluation_reused
    with pytest.raises(FrameworkError) as err_reused:
        svc.create_version(
            VersionRequest(
                artifact_id="plan-confirmatory",
                kind="experiment_plan",
                expected_head=None,
                topic_contract_version=contract["version_id"],
                dependency_version_ids=(proposal["version_id"],),
                idempotency_key="plan-conf-reuse",
                reason="Confirmatory test reusing exposed split",
                execution_context={"source": "test", "actor": "designer"},
                payload=_plan_payload(
                    proposal["version_id"],
                    mandate["mandate_version"],
                    purpose="confirmatory",
                    dataset_split_id="split-eval-locked",
                    exposed_result_ids=[res["exposure_receipt_id"]],
                    validation_independence="Held-out confirmatory benchmark evaluation.",
                ),
            )
        )
    assert err_reused.value.code == "evaluation_reused"


def test_tier_a_full_8step_tree_pipeline_engine_wakeup(research, tmp_path):
    db, svc, contract = research
    chain = _chain(research, "Wakeup", with_plan=True)
    idea, method, proposal, plan = chain["idea"], chain["method"], chain["proposal"], chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    rt = RuntimeService(db.conn)
    exec_rec = rt.submit(
        {"kind": "policy", "policy_run_id": "ds-wakeup-run"},
        idempotency_key="ds-wakeup-exec",
        source="cli",
        actor="tester",
        budget_microusd=100_000,
        config={"mode": "fake", "execution_profile": "tree_research", "research_tree": {"protocol": "priority-dfs/v1"}},
    )
    owner = rt.claim_owner("wakeup-owner", ttl_seconds=60)
    started = rt.start(exec_rec["execution_id"], owner)
    rt.control(
        exec_rec["execution_id"],
        "pause",
        expected_control_revision=started["control_revision"],
        idempotency_key="ds-wakeup-pause",
        reason="Pause for downstream waiting simulation",
    )
    rt.release(owner)

    with transaction(db.conn):
        b0 = tree_store.insert_branch(
            db.conn,
            branch_id="wakeup-root",
            execution_id=exec_rec["execution_id"],
            round_id="default",
            artifact_id=plan["artifact_id"],
            kind="experiment_plan",
            fork_reason="initial",
            origin_version_id=plan["version_id"],
        )
        c0 = tree_store.insert_checkpoint(
            db.conn,
            checkpoint_id="wakeup-ckpt-0",
            branch_id=b0["branch_id"],
            execution_id=exec_rec["execution_id"],
            round_id="default",
            stage="stage_5b",
            stage_status="waiting_downstream",
            version_id=plan["version_id"],
            stage_dependency_digest=digest([idea["version_id"], method["version_id"], proposal["version_id"], plan["version_id"]]),
        )
        handoff = build_handoff(db.conn, target_version_id=plan["version_id"])
        db.conn.execute(
            "INSERT INTO jobs(job_id,execution_id,paper_id,kind,phase,status,payload,error,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("wakeup-wait-job", exec_rec["execution_id"], "research", "policy_experiment_plan", "policy", "blocked", "{}", "execution_waiting", now()),
        )
        db.conn.execute(
            "UPDATE execution_state SET active_branch_id=?, tree_status='waiting_downstream' WHERE execution_id=?",
            (b0["branch_id"], exec_rec["execution_id"]),
        )

    hmac_key = b"wakeup-tier-a-hmac-key"
    manifest = _make_ro_manifest(
        tmp_path / "wakeup_ro",
        manifest_id="man-wakeup-1",
        metrics={"accuracy_delta": 0.015},
        exit_code=0,
        hmac_key=hmac_key,
    )
    res = ingest_downstream_feedback(
        db.conn,
        {
            "schema_version": FEEDBACK_SCHEMA,
            "handoff_sha256": handoff["handoff_sha256"],
            "target_version_id": plan["version_id"],
            "branch_id": b0["branch_id"],
            "checkpoint_id": c0["checkpoint_id"],
            "outcome": "falsified",
            "execution_status": "succeeded",
            "failure_attribution": "method_design",
            "recommended_action": "reopen_upstream",
            "summary": "Tier A observed accuracy_delta=0.015 below threshold; method steps require adjustment.",
            "observed_metrics": {"accuracy_delta": 0.015},
            "affected_fields": ["steps"],
            "metrics_manifest": manifest.model_dump(mode="json"),
        },
        idempotency_key="tier-a-wakeup-1",
        hmac_key=hmac_key,
        artifact_store_root=tmp_path / "wakeup_ro",
        auto_wakeup=True,
    )

    assert res["tier"] == "A"
    assert res["status"] == "reopen_triggered"
    assert res["empirically_validated"] is True
    assert res["trigger_kind"] == "experiment_feedback"
    assert res["resolved_target_kind"] == "method"
    assert res["resolved_target_version_id"] == method["version_id"]
    assert res["wakeup_executed"] is True
    assert res["branch_id"] != b0["branch_id"]
    assert res["checkpoint_id"] is not None

    # Child fork branch & checkpoint persisted; origin design superseded; waiting job unsuspended
    child_ckpt = tree_store.get_checkpoint(db.conn, res["checkpoint_id"])
    assert child_ckpt is not None
    assert child_ckpt["branch_id"] == res["branch_id"]
    assert child_ckpt["parent_checkpoint_id"] == c0["checkpoint_id"]
    assert child_ckpt["stage"] == "stage_4"
    assert child_ckpt["reopen_trigger_id"] == res["trigger_id"]
    resolutions = exp_store.values(db.conn, "design_resolutions", plan_version_id=plan["version_id"])
    assert len(resolutions) == 1
    assert resolutions[0]["disposition"] == "superseded_by_upstream"
    assert resolutions[0]["upstream_trigger_id"] == res["trigger_id"]
    forked_branch = tree_store.get_branch(db.conn, res["branch_id"])
    assert forked_branch["parent_branch_id"] == b0["branch_id"]
    assert forked_branch["fork_reason"] == "experiment_feedback"
    assert forked_branch["kind"] == "method"
    assert forked_branch["lineage_id"] == b0["lineage_id"]
    job_row = db.conn.execute("SELECT status FROM jobs WHERE job_id='wakeup-wait-job'").fetchone()
    assert job_row[0] != "blocked"


def test_decimal_numeric_lock_list_tuple_recursion_and_rsa_attestation(research, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    db, svc, contract = research
    chain = _chain(research, "ListLock", with_plan=True)
    plan = chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    ro_root = tmp_path / "list_lock_ro"
    hmac_key = b"list-lock-hmac-key"
    manifest = _make_ro_manifest(
        ro_root,
        manifest_id="man-list-1",
        metrics={"acc": 0.5, "scores": [0.5, Decimal("0.250")]},
        exit_code=0,
        hmac_key=hmac_key,
    )
    base_supported = {
        "schema_version": FEEDBACK_SCHEMA,
        "handoff_sha256": handoff["handoff_sha256"],
        "target_version_id": plan["version_id"],
        "outcome": "supported",
        "execution_status": "succeeded",
        "failure_attribution": "none",
        "recommended_action": "complete",
        "summary": "Attested accuracy 0.50 and score 0.25.",
        "observed_metrics": {"scores": [0.5, "0.25"], "nested": [{"pair": (0.5, "0.250")}]},
        "metrics_manifest": manifest.model_dump(mode="json"),
    }
    ok_res = ingest_downstream_feedback(
        db.conn,
        base_supported,
        idempotency_key="list-lock-ok",
        hmac_key=hmac_key,
        artifact_store_root=ro_root,
    )
    assert ok_res["tier"] == "A"
    assert ok_res["outcome_disposition"] == "positive_supported"

    # Unattested numbers nested in list, tuple, dict-inside-list, and claim.metric_summary must be rejected
    bad_metric_payloads = [
        {"observed_metrics": {"unattested_list": [0.999, 0.888]}},
        {"observed_metrics": {"unattested_tuple": (0.5, 0.999)}},
        {"observed_metrics": {"nested": [{"vals": ("0.999",)}]}},
        {
            "claims": [
                {
                    "claim_id": "c-list-bad",
                    "rq_ids": ["rq-1"],
                    "text": "Attested 0.50.",
                    "relation": "supports",
                    "metric_summary": {"scores": (0.5, 0.888)},
                }
            ]
        },
    ]
    for idx, override in enumerate(bad_metric_payloads):
        with pytest.raises(FrameworkError) as err_num:
            ingest_downstream_feedback(
                db.conn,
                {**base_supported, **override},
                idempotency_key=f"list-lock-bad-{idx}",
                hmac_key=hmac_key,
                artifact_store_root=ro_root,
            )
        assert err_num.value.code == "numeric_lock_mismatch"

    # RSA asymmetric public-key attestation
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_priv_pem = rsa_priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    rsa_pub_pem = rsa_priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    rsa_manifest = _make_ro_manifest(
        ro_root,
        manifest_id="man-rsa-1",
        metrics={"acc": 0.75},
        exit_code=0,
        private_key_pem=rsa_priv_pem,
        collector_origin="external_attested",
    )
    rsa_res = ingest_downstream_feedback(
        db.conn,
        {
            **base_supported,
            "summary": "RSA attested accuracy 0.75.",
            "observed_metrics": {"acc": [0.75]},
            "metrics_manifest": rsa_manifest.model_dump(mode="json"),
        },
        idempotency_key="rsa-pub-ok",
        public_key_pem=rsa_pub_pem,
        artifact_store_root=ro_root,
    )
    assert rsa_res["tier"] == "A"
    assert rsa_res["empirically_validated"] is True


def test_scientific_reopen_requires_non_empty_affected_fields_and_rejects_none_on_failure(research):
    db, svc, contract = research
    chain = _chain(research, "Iter2Guards", with_plan=True)
    plan = chain["plan"]
    handoff = build_handoff(db.conn, target_version_id=plan["version_id"])

    # Empty affected_fields=() on scientific reopens raises invalid_affected_fields
    reopen_cases = [
        ("plan_protocol", "revise_current_plan"),
        ("method_design", "reopen_upstream"),
        ("core_hypothesis", "reopen_upstream"),
    ]
    for idx, (attr, action) in enumerate(reopen_cases):
        with pytest.raises(FrameworkError) as err_empty:
            ingest_downstream_feedback(
                db.conn,
                {
                    "schema_version": FEEDBACK_SCHEMA,
                    "handoff_sha256": handoff["handoff_sha256"],
                    "target_version_id": plan["version_id"],
                    "outcome": "falsified",
                    "execution_status": "succeeded",
                    "failure_attribution": attr,
                    "recommended_action": action,
                    "summary": f"Scientific reopen {attr} without affected_fields.",
                    "affected_fields": [],
                },
                idempotency_key=f"empty-fields-{idx}",
            )
        assert err_empty.value.code == "invalid_affected_fields"

    # failure_attribution='none' with non-supported outcome raises invalid_attribution_action_tuple
    for idx, (bad_outcome, exec_status) in enumerate(
        [
            ("falsified", "succeeded"),
            ("inconclusive", "partial"),
            ("failed_execution", "failed"),
        ]
    ):
        with pytest.raises(FrameworkError) as err_none:
            ingest_downstream_feedback(
                db.conn,
                {
                    "schema_version": FEEDBACK_SCHEMA,
                    "handoff_sha256": handoff["handoff_sha256"],
                    "target_version_id": plan["version_id"],
                    "outcome": bad_outcome,
                    "execution_status": exec_status,
                    "failure_attribution": "none",
                    "recommended_action": "complete",
                    "summary": f"Invalid none attribution on {bad_outcome}.",
                },
                idempotency_key=f"none-on-{idx}",
            )
        assert err_none.value.code == "invalid_attribution_action_tuple"
