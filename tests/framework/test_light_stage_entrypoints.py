from __future__ import annotations

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p2.state import review_stage
from edara.framework.research.fake import fake_reviewers
from tests.framework.test_research_versions import research, idea_request, promotion
from tests.framework.test_light_review_core import enable


@pytest.mark.parametrize("light,expected", [(True, [1, 2, 5]), (False, [3, 6, 9])])
def test_stage_adapters_use_the_same_review_counts_as_r1(research, light, expected):
    db, service, contract = research
    if light:
        enable(service)
    idea = service.create_version(idea_request(contract))
    first = review_stage(db, idea, reviewers=fake_reviewers(db), mode="fake")
    assert first["eligibility"]["qualification"] == "eligible"
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == expected[0]
    service.promote(promotion(service, idea))
    method = service.create_version({"artifact_id": "method-stage", "kind": "method", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [idea["version_id"]],
        "idempotency_key": "stage-method", "reason": "Design the exact selected contrast",
        "execution_context": {"source": "test", "actor": "designer"},
        "payload": {"title": "Contrast method", "steps": ["Assign units to the contrasting conditions."],
                    "validation": ["Compare the declared observable."], "required_evidence": ["e1"]}})
    assert review_stage(db, method, reviewers=fake_reviewers(db), mode="fake")["eligibility"]["qualification"] == "eligible"
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == expected[1]
    proposal = service.create_version({"artifact_id": "proposal-stage", "kind": "proposal", "expected_head": None,
        "topic_contract_version": contract["version_id"], "dependency_version_ids": [method["version_id"]],
        "idempotency_key": "stage-proposal", "reason": "Describe the reviewed comparison",
        "execution_context": {"source": "test", "actor": "editor"},
        "payload": {"title": "Prospective contrast", "problem": "The contrast remains unresolved.",
                    "gap": "No controlled contrast is available.", "idea": "Measure the two contrasting conditions.",
                    "method": method["payload"]["steps"], "validation": method["payload"]["validation"],
                    "rq_coverage": {"rq-1": "direct"}, "claims": [{"section": "problem",
                        "text": "A bounded observation motivates the design.", "evidence_ids": ["e1"]}]}})
    result = review_stage(db, proposal, reviewers=fake_reviewers(db), mode="fake")
    assert result["review_completed"] and result["completed_reviewers"] == 3
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == expected[2]


def test_light_stage_live_client_uses_one_slot_without_arbiter(research, monkeypatch):
    from edara.framework.execution.context import execution_scope
    from edara.framework.research.service import ResearchService
    from tests.framework.test_research_recovery import _live_suite, _mock_review_transport
    db, service, contract = research
    enable(service)
    idea = service.create_version(idea_request(contract))
    sent = _mock_review_transport(monkeypatch, db)
    orig_review_policy = ResearchService.review_policy
    monkeypatch.setattr(
        ResearchService,
        "review_policy",
        lambda self, version_id, **kwargs: orig_review_policy(
            self, version_id, **{**kwargs, "author_model_family": kwargs.get("author_model_family") or "author-fixture"}
        ),
    )
    with execution_scope(db, kind="research_review", budget_microusd=100_000):
        result = review_stage(db, idea, reviewers=_live_suite(db), arbiter=None, mode="live")
    assert result["completed_reviewers"] == 1
    assert len(sent) == 1


def test_legacy_live_stage_still_requires_arbiter_before_any_send(research, monkeypatch):
    from tests.framework.test_research_recovery import _live_suite, _mock_review_transport
    db, service, contract = research
    idea = service.create_version(idea_request(contract))
    sent = _mock_review_transport(monkeypatch, db)
    with pytest.raises(FrameworkError) as error:
        review_stage(db, idea, reviewers=_live_suite(db), arbiter=None, mode="live")
    assert error.value.code == "review_config_required"
    assert sent == []
