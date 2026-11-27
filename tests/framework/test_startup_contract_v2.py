import json
import sqlite3
from pathlib import Path

from edara.framework.policy.bootstrap import bootstrap
from edara.framework.topic.models import STARTUP_CONTRACT
from tests.framework.test_research_versions import approve, research  # noqa: F401
from tests.framework.test_ideabench import case  # noqa: F401


PLAN = {
    "topic": "Prospective 3D segmentation design",
    "problem_scope": ("Public 3D CT/MRI segmentation under a fixed annotation and training budget; "
                      "accuracy, parameter and FLOP trade-offs; no experiment execution."),
    "problem_questions": [
        "Which architectural design choices improve the accuracy-efficiency trade-off under matched training?",
        "Under what data conditions does the improvement persist?",
    ],
    "validation_requirements": [
        "Any comparative claim needs matched baselines and disclosed measurement conditions.",
        "Any claimed component needs a matched component ablation.",
    ],
    "optional_extensions": ["Additional modalities are optional."],
    "query_directions": [{"name": "large kernel segmentation", "queries": ["3D large kernel segmentation"]}],
    "inclusion": ["Use peer-reviewed or arXiv sources."],
    "exclusion": ["Do not claim unperformed experiments."],
    "min_papers": 3,
    "max_papers": 12,
}

AUDIT = {"verdict": "approve", "reason": "The contract separates problem scope from validation duties."}


class Stub:
    def __init__(self, values):
        self.values = list(values)
        self.calls = []

    def complete_json(self, system, user, *, job_id, kind):
        self.calls.append((kind, json.loads(user)))
        value = self.values.pop(0)
        return value


def _boot(tmp_path, *, plans, audits, user_request=None, **kwargs):
    planner = Stub(plans)
    auditor = Stub(audits)
    def bind(client):
        def factory(db, budget):
            client.db = db
            return client
        return factory
    result = bootstrap(tmp_path, user_request or PLAN["topic"], mode="fake",
                       planner_factory=bind(planner),
                       audit_factory=bind(auditor),
                       startup_contract_version=STARTUP_CONTRACT, **kwargs)
    return result, planner, auditor


def test_v2_bootstrap_separates_problem_scope_questions_and_validation(tmp_path):
    limited = {**PLAN, "problem_scope": "Design a future empirical study; do not execute it in this current round."}
    result, planner, auditor = _boot(tmp_path, plans=[limited], audits=[AUDIT])
    assert result["status"] == "bootstrapped"
    payload = result["contract"]["payload"]
    assert payload["startup_contract_version"] == STARTUP_CONTRACT
    assert payload["problem_scope"].startswith("Design a future empirical study")
    assert payload["required_rq_ids_by_stage"]["idea"] == ["rq-1"]
    assert payload["required_rq_ids_by_stage"]["method"] == ["rq-1", "rq-2"]
    assert payload["required_validation_ids_by_stage"]["idea"] == []
    assert payload["required_validation_ids_by_stage"]["method"] == ["val-1", "val-2"]
    assert [q["rq_id"] for q in payload["questions"]] == ["rq-1", "rq-2"]
    assert planner.calls[0][0] == "topic_plan_v2"
    assert auditor.calls[0][0] == "startup_audit"
    with sqlite3.connect(Path(result["workspace"]) / "research.db") as conn:
        kinds = conn.execute("SELECT kind FROM jobs ORDER BY rowid").fetchall()
    assert sorted(row[0] for row in kinds) == ["execution_root", "research_policy_change", "startup_audit", "topic_plan_v2"]


def test_v2_audit_revise_gets_one_planner_revision(tmp_path):
    revised = {**PLAN, "problem_scope": PLAN["problem_scope"] + " The claim remains prospective."}
    revise = {"verdict": "revise", "reason": "Clarify the problem scope.",
              "issues": [{"code": "scope_clarity", "message": "Clarify."}],
              "required_changes": ["Clarify the problem scope."]}
    result, planner, auditor = _boot(tmp_path, plans=[PLAN, revised], audits=[revise, AUDIT])
    assert result["status"] == "bootstrapped"
    assert len(result["startup_attempts"]) == 2
    assert [item["verdict"] for item in result["startup_attempts"]] == ["revise", "approve"]
    assert len(planner.calls) == 2 and len(auditor.calls) == 2
    assert result["contract"]["payload"]["problem_scope"].endswith("prospective.")


def test_v2_two_revisions_stop_without_contract(tmp_path):
    revise = {"verdict": "revise", "reason": "Still inconsistent.",
              "issues": [{"code": "scope_clarity", "message": "Clarify."}],
              "required_changes": ["Clarify the problem scope."]}
    result, planner, auditor = _boot(tmp_path, plans=[PLAN, PLAN], audits=[revise, revise])
    assert result["status"] == "startup_revision_required"
    assert len(result["startup_attempts"]) == 2
    assert result.get("contract") is None
    assert len(planner.calls) == 2 and len(auditor.calls) == 2


def _make_method(service, contract, idea, key, artifact=None):
    from edara.framework.research.models import VersionRequest

    return service.create_version(
        VersionRequest(
            artifact_id=artifact or f"method-{key}",
            kind="method",
            expected_head=None,
            topic_contract_version=contract["version_id"],
            dependency_version_ids=(idea["version_id"],),
            idempotency_key=key,
            reason="Design the selected qualified Idea",
            execution_context={"source": "test", "actor": "designer"},
            payload={
                "title": f"Bounded Method {key}",
                "steps": [f"Compare conditions under {key}"],
                "validation": [f"Estimate observable under {key}"],
                "required_evidence": ["e1"],
            },
        )
    )


def test_v2_review_packet_adds_validation_only_at_method_and_proposal(research):
    from edara.framework.policy.bootstrap import _brief_payload_v2
    from edara.framework.topic.models import StartupBriefV2
    from tests.framework.test_research_versions import idea_request

    db, service, _ = research
    brief = StartupBriefV2.model_validate({**PLAN, "min_papers": 3, "max_papers": 12})
    current = service.current_contract()
    contract = service.register_contract(_brief_payload_v2(brief), expected_version=current["version_id"])
    idea = service.create_version(idea_request(contract, key="v2-contract-idea"))
    assert approve(db, service, idea, key="v2-idea")["qualification"] == "eligible"
    method = _make_method(service, contract, idea, "v2-method")
    idea_packet = service.review_packet(idea["version_id"])
    method_packet = service.review_packet(method["version_id"])
    assert "validation:val-1" not in idea_packet["required_criteria"]
    assert "validation:val-1" in method_packet["required_criteria"]
    assert method_packet["topic"]["required_validation_ids"] == ["val-1", "val-2"]
    assert method_packet["topic"]["validation_requirements"][0]["validation_id"] == "val-1"


def test_v2_planner_prompt_and_fallback_use_problem_and_validation_fields():
    from edara.framework.topic.planner import TopicPlanner

    planner = TopicPlanner(startup_contract_version=STARTUP_CONTRACT)
    system, _ = planner.request("Prospective segmentation design")
    assert "problem_scope" in system and "validation_requirements" in system
    assert "scope_question_indices" not in system
    fallback = planner.plan("Prospective segmentation design")
    assert fallback.problem_questions and fallback.validation_requirements
    assert not hasattr(fallback, "scope_question_indices")


def test_v2_prompts_separate_current_execution_from_future_research_design():
    from edara.framework.policy.bootstrap import STARTUP_AUDIT_SYSTEM_V2
    from edara.framework.topic.planner import SYSTEM_V2

    assert "does not prohibit designing a future empirical experiment" in SYSTEM_V2
    assert "not a literature-only scope constraint" in STARTUP_AUDIT_SYSTEM_V2
    for prompt in (SYSTEM_V2, STARTUP_AUDIT_SYSTEM_V2):
        assert "literature-only" in prompt
        assert "explicitly" in prompt


def test_case_config_accepts_startup_contract_v2(case):
    from edara.framework.bench.ideabench_run import case_config

    config = case_config(case, {"startup_contract_version": STARTUP_CONTRACT}, mode="fake")
    assert config["startup_contract_version"] == STARTUP_CONTRACT
    assert config["scope_guidance_version"] is None


def test_explicit_literature_only_method_boundary_survives_fixed_planner_and_auditor(tmp_path):
    scope = "Research method is limited to literature synthesis; do not propose empirical experiments."
    plan = {**PLAN, "problem_scope": scope, "problem_questions": ["Which evidence-supported contradictions remain unresolved in the literature?"],
            "validation_requirements": ["Trace each synthesis claim to the supplied sources and disclose their limits."]}
    result, planner, auditor = _boot(tmp_path, user_request=scope, plans=[plan], audits=[AUDIT])
    assert result['status'] == 'bootstrapped'
    assert result['contract']['payload']['problem_scope'] == scope
    assert result['contract']['payload']['validation_requirements'][0]['text'] == plan['validation_requirements'][0]
    assert len(planner.calls) == len(auditor.calls) == 1


def test_v2_comparison_is_explicitly_frozen_by_bootstrap_and_runtime(tmp_path):
    from edara.framework.policy.runtime import freeze_runtime_config
    from edara.framework.experiments.responsibility import read_mandate
    config = {'protocol': 'candidate-comparison/v2'}
    result, _, _ = _boot(tmp_path, plans=[PLAN], audits=[AUDIT], idea_portfolio=config)
    with sqlite3.connect(Path(result['workspace']) / 'research.db') as conn:
        conn.row_factory = sqlite3.Row
        mandate = read_mandate(conn)
        assert mandate['idea_portfolio']['protocol'] == config['protocol']
        assert mandate['candidate_target'] == 2 and mandate['candidate_max'] == 3
        assert 'compare_candidates' in mandate['allowed_actions']
    frozen = freeze_runtime_config({'mode': 'fake', 'idea_portfolio': config})
    assert frozen['idea_portfolio'] == config
    assert 'idea_portfolio' not in freeze_runtime_config({'mode': 'fake'})


def test_v2_non_scoped_question_demotion_documented_and_deduplicated():
    from edara.framework.policy.bootstrap import STARTUP_AUDIT_SYSTEM_V2, _brief_payload_v2
    from edara.framework.topic.models import StartupBriefV2

    assert "plan.scope_rq_ids" in STARTUP_AUDIT_SYSTEM_V2
    assert "expected normalization is not optional_extension contamination" in STARTUP_AUDIT_SYSTEM_V2

    brief = StartupBriefV2.model_validate({
        **PLAN,
        "problem_questions": ["Primary question?", "Secondary optional question?"],
        "required_question_indices_by_stage": {"idea": [1], "method": [1], "proposal": [1]},
        "optional_extensions": ["Additional modalities are optional.", "Secondary optional question?"],
    })
    payload = _brief_payload_v2(brief)
    assert payload["scope_rq_ids"] == ["rq-1"]
    assert payload["optional_extensions"] == [
        "Additional modalities are optional.",
        "Secondary optional question?",
    ]

