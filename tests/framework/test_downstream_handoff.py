"""Tests for decoupled downstream experiment handoff export and reopen feedback ingestion."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

from edara.framework.experiments.downstream_handoff import (
    FEEDBACK_SCHEMA,
    HANDOFF_SCHEMA,
    export_handoff,
    ingest_downstream_feedback,
    ingest_feedback_cli,
)
from edara.framework.policy import reopening
from edara.framework.policy.science import PolicyScienceService
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_dfs_qualification import _chain
from tests.framework.test_research_versions import research


def test_downstream_handoff_export_and_feedback_unlocks_qualified_reopen(research, tmp_path):
    db, service, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    science.ensure_mandate(contract["version_id"])
    chain = _chain(research, "A")
    proposal = chain[2]
    assert service.eligibility(proposal["version_id"])["qualification"] == "eligible"

    # Wait a tiny tick so response timestamp is strictly after review bundle finished_at
    time.sleep(0.01)

    handoff_file = tmp_path / "handoff.json"
    handoff = export_handoff(db.path.parent, handoff_file)
    assert handoff["schema_version"] == HANDOFF_SCHEMA
    assert handoff["source_stage"] == "proposal"
    assert handoff["source_version_id"] == proposal["version_id"]
    assert handoff["qualification"] == "eligible"
    assert handoff["empirically_validated"] is False
    assert handoff_file.is_file()

    # Before feedback: 0 reopen candidates on qualified proposal
    assert reopening.candidates(db.conn, proposal["version_id"]) == []

    # Ingest downstream experiment feedback via CLI helper
    feedback_payload = {
        "schema_version": FEEDBACK_SCHEMA,
        "handoff_sha256": handoff["handoff_sha256"],
        "target_version_id": proposal["version_id"],
        "execution_status": "succeeded",
        "summary": "Controlled ablation shows latency overhead exceeds bound above 64k context; revise scope condition.",
        "observed_metrics": {"accuracy_delta": 0.042, "latency_ratio_64k": 1.38},
        "claims": [
            {
                "claim_id": "obs-1",
                "rq_ids": list(contract["payload"].get("scope_rq_ids") or ["rq-1"]),
                "text": "Accuracy gain holds (+4.2%) below 32k, bounded above 64k.",
                "relation": "bounds",
                "metric_summary": {"accuracy_delta": 0.042},
            }
        ],
        "affected_fields": [sorted(reopening.editable_fields("proposal"))[0]],
        "recommended_action": "revise_proposal",
    }
    fb_file = tmp_path / "feedback.json"
    import json
    fb_file.write_text(json.dumps(feedback_payload), encoding="utf-8")

    receipt = ingest_feedback_cli(db.path.parent, fb_file, idempotency_key="ds-fb-1")
    assert receipt["status"] == "recorded"
    assert receipt["empirically_validated"] is False
    assert any(c["trigger_ref"] == receipt["response_id"] and c["trigger_kind"] == "user_change" for c in receipt["reopen_candidates"])

    # Also verify HTTP endpoints on workbench server
    ws = Workspace(db.path.parent)
    with TestClient(create_app([db.path.parent])) as client:
        http_handoff = client.get(f"/api/runs/{ws.run_id}/downstream-handoff").json()
        assert http_handoff["handoff_sha256"] == handoff["handoff_sha256"]
        # Idempotent replay over HTTP returns the exact same response_id
        http_fb = client.post(
            f"/api/runs/{ws.run_id}/downstream-feedback",
            json={"feedback": feedback_payload, "idempotency_key": "ds-fb-1"},
        )
        assert http_fb.status_code == 200, http_fb.text
        assert http_fb.json()["response_id"] == receipt["response_id"]
