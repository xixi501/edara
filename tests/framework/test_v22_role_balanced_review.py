"""E-DARA v2.2 Step 2 Tests: stage-rubrics/v11 3-seat role-balanced blind review & v10 replay invariance."""
from __future__ import annotations

import json

import pytest

from edara.framework.design import rubrics as design_rubrics
from edara.framework.domain.contracts import FrameworkError
from edara.framework.research import reviews, rubrics as research_rubrics
from edara.framework.research.fake import FakeStageClient
from edara.framework.research.models import ExecutionContext, ReviewRequest
from edara.framework.research.policy import LEGACY_POLICY, PLAN_POLICY
from tests.framework.test_research_versions import (
    idea_request,
    research,
)


def _adopt_rubric(service, protocol: str, key: str):
    preview = service.review_policy_preview(PLAN_POLICY, rubric_policy=protocol)
    assert preview["applicable"], preview
    return service.apply_review_policy(
        preview,
        idempotency_key=key,
        execution_context=ExecutionContext(source="test", actor="tester"),
    )


def test_stage_rubrics_v10_invariance_and_v11_spec_projection():
    # v10 remains strictly frozen and free of v11 role keys
    assert design_rubrics.SPEC["schema_version"] == "edara.stage-rubrics/v10"
    assert "panel_role_protocol" not in design_rubrics.SPEC["stage_policy"]
    v10_prompts = reviews._freeze_prompts({"rubric_protocol": research_rubrics.PREFLIGHT_PROTOCOL})["prompts"]
    assert "reviewer_roles" not in v10_prompts

    # v11 declares review-panel-roles/v1 and calibrated acceptance questions
    assert research_rubrics.ROLE_BALANCED_PROTOCOL == "stage-rubrics/v11"
    assert design_rubrics.V11_SPEC["schema_version"] == "edara.stage-rubrics/v11"
    assert design_rubrics.V11_SPEC["stage_policy"]["panel_role_protocol"] == "review-panel-roles/v1"
    assert design_rubrics.V11_SPEC["stage_policy"]["reviewer_seat_roles"] == [
        "novelty_advocate",
        "rigor_falsifiability",
        "feasibility_pilot_auditor",
    ]
    assert "conservative_collapse" in design_rubrics.V11_QUESTIONS["idea"]["prb-02"]
    assert "unnecessary_pilot_shortcut" in design_rubrics.V11_QUESTIONS["experiment_plan"]["res-02"]

    v11_prompts = reviews._freeze_prompts({"rubric_protocol": research_rubrics.ROLE_BALANCED_PROTOCOL})["prompts"]
    assert set(v11_prompts["reviewer_roles"]) == set(reviews.REVIEWER_SEAT_ROLES)
    assert "ROLE-BALANCED ARBITRATION" in v11_prompts["arbiter"]["text"]
    for role_name in reviews.REVIEWER_SEAT_ROLES:
        assert f"PANEL ROLE LENS [{role_name}]" in v11_prompts["reviewer_roles"][role_name]["text"]


def test_v11_staged_rubrics_and_three_seat_role_balanced_blind_bundle(research):
    db, service, contract = research
    idea = service.create_version(idea_request(contract, artifact="idea-roles", key="idea-roles"))

    # Part A: LEGACY_POLICY (research-stage/v1, exact live TreePipelineEngine path) + review-panel-roles/v1 -> 3 distinct seats
    captured_calls: list[dict] = []

    class _RecordingClient(FakeStageClient):
        def __init__(self, idx: int):
            super().__init__(db, verdict="pass")
            self._idx = idx

        def complete_json(self, system, user, *, job_id, kind):
            captured_calls.append({"idx": self._idx, "system": system, "user": json.loads(user)})
            return super().complete_json(system, user, job_id=job_id, kind=kind)

    panel = [
        reviews.Reviewer(reviewer_id="rev-0", model_family="fam-a", config_hash="cfg-0", client=_RecordingClient(0)),
        reviews.Reviewer(reviewer_id="rev-1", model_family="fam-b", config_hash="cfg-1", client=_RecordingClient(1)),
        reviews.Reviewer(reviewer_id="rev-2", model_family="fam-c", config_hash="cfg-2", client=_RecordingClient(2)),
    ]
    policy = service.review_policy(
        idea["version_id"],
        reviewers=[r.descriptor() for r in panel],
        author_model_family="fam-author",
        require_cross_family=True,
        panel_role_protocol=reviews.PANEL_ROLE_PROTOCOL,
    )
    bundle = service.prepare_review(
        ReviewRequest(
            version_id=idea["version_id"],
            expected_head=idea["version_id"],
            expected_topic_contract_version=contract["version_id"],
            idempotency_key="rev-roles-idea",
            mode="fake",
            execution_context={"source": "test", "actor": "tester"},
        ),
        policy,
    )
    assessment = reviews.run_bundle(db, bundle["bundle_id"], panel)
    assert assessment["status"] == "pass"
    assert len(captured_calls) == 3

    # 1. Strict blind invariance: all 3 seats received byte-identical ReviewPacket
    assert captured_calls[0]["user"]["packet"] == captured_calls[1]["user"]["packet"]
    assert captured_calls[1]["user"]["packet"] == captured_calls[2]["user"]["packet"]

    # 2. Distinct frozen role lenses assigned deterministically to each seat
    assert "PANEL ROLE LENS [novelty_advocate]" in captured_calls[0]["system"]
    assert "PANEL ROLE LENS [rigor_falsifiability]" in captured_calls[1]["system"]
    assert "PANEL ROLE LENS [feasibility_pilot_auditor]" in captured_calls[2]["system"]

    # 3. Audit trail in jobs.payload records seat_role and _receipt_problem passes
    saved_bundle = reviews.get_bundle(db.conn, bundle["bundle_id"])
    attempts = reviews._attempts(db.conn, bundle["bundle_id"])
    assert reviews._receipt_problem(db.conn, saved_bundle, attempts) is None

    seat_roles_in_jobs = {}
    for att in attempts:
        jrow = db.fetchone("SELECT payload FROM jobs WHERE job_id=?", (att["job_id"],))
        seat_roles_in_jobs[att["reviewer_id"]] = json.loads(jrow["payload"]).get("seat_role")
    assert seat_roles_in_jobs == {
        "rev-0": "novelty_advocate",
        "rev-1": "rigor_falsifiability",
        "rev-2": "feasibility_pilot_auditor",
    }

    # 4. Tampering with a frozen role prompt hash is rejected
    tampered = json.loads(json.dumps(saved_bundle))
    tampered["policy"]["prompts"]["reviewer_roles"]["novelty_advocate"]["sha256"] = "0" * 64
    with pytest.raises(FrameworkError) as exc:
        reviews._frozen_system(tampered, "reviewer", reviewer_id="rev-0")
    assert exc.value.code == "review_policy_unbound"

    # Part B: Adopting stage-rubrics/v11 under PLAN_POLICY injects v11 canonical rubrics + preflight-audit/v3
    _adopt_rubric(service, research_rubrics.ROLE_BALANCED_PROTOCOL, key="adopt-v11")
    req_v11 = idea_request(contract, artifact="idea-v11", key="idea-v11")
    idea_v11 = service.create_version(
        req_v11.model_copy(update={"payload": {**req_v11.payload, "prediction": "Distinct v11 rubric hypothesis prediction."}})
    )
    pkt_v11 = service.review_packet(idea_v11["version_id"])
    assert pkt_v11["canonical_rubrics"]["protocol"] == "stage-rubrics/v11"
    assert pkt_v11["preflight_audit"]["protocol"] == "preflight-audit/v3"
