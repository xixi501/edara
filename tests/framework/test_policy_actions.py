from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.p1a.db import now
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.entrypoints import start_job
from edara.framework.policy.models import PolicyDecision
from edara.framework.policy.science import PolicyScienceService
from edara.framework.research.fake import fake_reviewers
from edara.framework.research.store import digest
from edara.framework.scout.db import ensure_schema as ensure_scout
from tests.framework.test_research_versions import research, idea_request, approve


class Author:
    def __init__(self, db):
        self.db, self.packets = db, []

    def complete_json(self, system, user, *, job_id, kind):
        packet = json.loads(user)
        self.packets.append(packet)
        result = {"title": "A scoped candidate", "gap_id": packet["materials"][0]["id"],
                  "operator": "measurement", "mechanism": "Measure the declared source-grounded contrast.",
                  "prediction": "A prospective observable contrast remains testable.",
                  "falsifier": "The declared contrast fails to change the observable outcome.",
                  "evidence_ids": [item["evidence_id"] for item in packet["evidence"]],
                  "mechanism_ids": [], "rq_ids": packet["topic"]["required_rq_ids"]}
        identity = "fixture-" + digest([job_id, kind])[:24]
        self.db.execute("INSERT OR IGNORE INTO calls(call_id,job_id,kind,provider,model,phase,request_json,response_json,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (identity, job_id, kind, "fake", "fixture-author", "fake", user, json.dumps(result), now(), now()))
        self.db.conn.commit()
        return result


def configured(research):
    db, svc, contract = research
    science = PolicyScienceService(db.conn)
    science.initialize()
    mandate = science.ensure_mandate(contract["version_id"])
    science.sync_families()
    author = Author(db)
    dispatcher = Dispatcher(db.path.parent, mode="fake", p2_clients={"idea": author}, reviewers=fake_reviewers(db))
    return db, svc, contract, science, mandate, author, dispatcher


def decision(contract, mandate, action="author_artifact", **extra):
    values = {"action": action, "mandate_version": mandate["mandate_version"], "observation_id": "fixture-observation",
              "contract_version": contract["version_id"], "artifact_kind": "idea", "reason": "Address the declared research problem",
              "proposed_change": "Build one source-grounded contrast", "expected_information_or_resolution": "One explicit falsifiable candidate",
              "evidence_refs": ["e1", "e2"], "strategy": {"kind": "measurement", "mechanism": "Explicit contrast"},
              "budget_microusd": 1000, "parameters": {"gap_id": "g"}}
    return PolicyDecision.model_validate({**values, **extra})


def dispatch(db, dispatcher, command, *, key="fixture"):
    with execution_scope(db, kind="policy-action-test", budget_microusd=1000,
                         config={"mode": "fake", "policy_protocol": "research/v1"}):
        job = start_job(db, kind="policy_dispatch", phase="policy_dispatch",
                        payload={"step_id": key, "decision": command.model_dump(mode="json")}, action_budget_microusd=1000)
        dispatcher.set_execution_context({"source": "test", "actor": "fixture", "policy_step_id": key}, command)
        with job_scope(db, job):
            return dispatcher.dispatch(command)


def test_author_action_freezes_one_version_without_review_or_selection(research):
    db, svc, contract, science, mandate, author, dispatcher = configured(research)
    result = dispatch(db, dispatcher, decision(contract, mandate))
    assert result["status"] == "done" and result["eligibility"]["qualification"] == "undetermined"
    assert len(author.packets) == 1 and svc.current_selection() is None
    assert db.fetchone("SELECT COUNT(*) n FROM research_versions WHERE kind='idea'")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 1
    assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == 0
    assert len(science.observation()["families"]) == 1


def test_author_new_motivation_is_proposed_material_and_not_scientific_acceptance(research):
    db, svc, contract, _, mandate, author, dispatcher = configured(research)
    command = decision(contract, mandate, parameters={"motivation": {
        "claim": "The declared contrast is an open research motivation.", "reason": "Compare the supplied observations.", "rq_ids": ["rq-1"]}})
    result = dispatch(db, dispatcher, command)
    version = svc.get_version(result["version_id"])
    gap = db.fetchone("SELECT * FROM p2_gaps WHERE gap_id=?", (version["payload"]["gap_id"],))
    assert gap["status"] == "proposed" and "not independently established" in gap["reason"]
    assert author.packets[0]["materials"][0]["id"] == gap["gap_id"]
    assert svc.eligibility(version["version_id"])["qualification"] == "undetermined"


def test_stale_author_target_does_not_admit_or_call_model(research):
    db, svc, contract, science, mandate, author, dispatcher = configured(research)
    old = svc.create_version(idea_request(contract))
    svc.create_version(idea_request(contract, head=old["version_id"], key="changed",
                       payload={**old["payload"], "title": "Changed immutable revision"}))
    science.sync_families()
    command = decision(contract, mandate, target_version=old["version_id"], expected_head=old["version_id"])
    with pytest.raises(FrameworkError) as failure:
        dispatch(db, dispatcher, command)
    assert failure.value.code == "stale_snapshot" and not author.packets
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_admissions")["n"] == 0


def test_select_requires_qualification_and_explicit_comparison(research):
    db, svc, contract, science, mandate, _, dispatcher = configured(research)
    candidate = svc.create_version(idea_request(contract))
    science.sync_families()
    command = decision(contract, mandate, action="select_candidate", target_version=candidate["version_id"],
                       expected_head=candidate["version_id"], expected_selection_revision=0,
                       parameters={"comparison": [{"version_id": candidate["version_id"],
                           "reason": "Only the explicitly examined candidate", "criteria": [{"criterion": "testability",
                           "assessment": "An explicit falsifier exists; empirical validity remains unknown.", "evidence_refs": ["e1"]}]}]})
    with pytest.raises(FrameworkError) as failure:
        dispatch(db, dispatcher, command, key="unqualified")
    assert failure.value.code == "candidate_ineligible" and svc.current_selection() is None
    approve(db, svc, candidate)
    result = dispatch(db, dispatcher, command, key="qualified")
    assert result["promotion"]["version_id"] == candidate["version_id"]
    assert result["comparison"][0]["criteria"][0]["criterion"] == "testability"
    assert svc.current_selection()["version_id"] == candidate["version_id"]


def test_research_protocol_rejects_coarse_stage_dispatch(research):
    db, _, _, _, _, author, dispatcher = configured(research)
    with pytest.raises(FrameworkError) as failure:
        dispatch(db, dispatcher, PolicyDecision(action="dispatch", role="p2", reason="Try the old implicit stage"))
    assert failure.value.code == "legacy_policy_action" and not author.packets


def test_author_rejects_undelegated_evidence_even_if_it_exists(research):
    db, _, contract, _, mandate, author, dispatcher = configured(research)
    original = author.complete_json
    def hidden_reference(*args, **kwargs):
        return {**original(*args, **kwargs), "evidence_ids": ["e2"]}
    author.complete_json = hidden_reference
    with pytest.raises(FrameworkError) as failure:
        dispatch(db, dispatcher, decision(contract, mandate, evidence_refs=["e1"]))
    assert failure.value.code == "evidence_not_allowed"


@pytest.mark.parametrize("parameters,allowed", [({"queries": ["first contrast", "second contrast"]}, True),
    ({"queries": ["same contrast"] * 9}, False), ({"queries": ["contrast"], "max_results": 21}, False)])
def test_evidence_search_is_reference_only_and_checks_batch_authority_before_transport(research, parameters, allowed):
    db, svc, contract, science, mandate, _, dispatcher = configured(research)
    sent = []
    class Search:
        def search(self, query, *, max_results):
            sent.append((query, max_results))
            return []
    dispatcher.scout_search = Search()
    problem = science.observation()["problems"][0]["problem_id"]
    command = decision(contract, mandate, action="seek_evidence", artifact_kind=None,
                       problem_ids=[problem], parameters=parameters)
    if allowed:
        result = dispatch(db, dispatcher, command)
        assert len(sent) == 2 and result["scientific_acceptance"] is False
        assert result["literature_hits"] == [] and result["evidence"] == 0
    else:
        with pytest.raises(FrameworkError) as error:
            dispatch(db, dispatcher, command)
        assert error.value.code == "search_bounds_invalid" and not sent
    assert not svc.snapshot()["artifacts"] and svc.current_selection() is None


def _unadmitted_search_hit(db):
    ensure_scout(db)
    db.execute("INSERT INTO scout_queries(query_id,topic,query,source,status,result_count,created_at) VALUES(?,?,?,?,?,?,?)",
               ("diagnostic-query", "A controlled contrast", "controlled contrast evidence", "fixture-index", "done", 1, now()))
    db.execute("INSERT INTO scout_hits(hit_id,query_id,source,external_id,title,authors,year,url,abstract,status,dedupe_key,created_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               ("diagnostic-hit", "diagnostic-query", "fixture-index", "unread-source", "An unexamined search reference", "[]", "",
                "https://example.invalid/unread-source", "Discovery metadata only; full text has not been acquired.",
                "candidate", "fixture-index:unread-source", now()))
    db.conn.commit()
    return "diagnostic-hit"


def test_dispatcher_conclusion_can_bind_unadmitted_hit_as_diagnostic_reference(research):
    db, svc, contract, science, mandate, author, dispatcher = configured(research)
    hit = _unadmitted_search_hit(db)
    command = decision(contract, mandate, action="conclude", artifact_kind=None, evidence_refs=[hit],
        reason="The recorded search found metadata but yielded no admissible content for this question",
        parameters={"status": "inconclusive", "scope": {"level": "search", "query_ids": ["diagnostic-query"]},
                    "alternatives": ["Acquire and review the source before drawing a scientific conclusion"],
                    "unresolved": ["The full text and its relevance remain unexamined"],
                    "limitations": ["Discovery metadata is not scientific evidence"],
                    "reopen_conditions": ["An admissible full-text evidence record becomes available"]})
    from tests.framework.policy_test_control import ControlledPolicyLoop as PolicyLoop
    from tests.framework.test_policy_research_loop import ObservingPolicy
    policy = ObservingPolicy(lambda observation: command.model_dump(mode="json"))
    loop = PolicyLoop(db.path.parent, policy, dispatcher, mode="fake", audit_model=policy,
                      max_steps=1, budget_microusd=1000)
    assert loop.run()["status"] == "inconclusive"
    step = db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=?", (loop.run_id,))
    audit = db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (step["audit_job_id"],))
    assert len(policy.audited) == 1 and audit["status"] == "done"
    assert json.loads(audit["result"])["verdict"] == "approve"
    result = json.loads(step["result_json"])
    assert result["status"] == "inconclusive" and result["empirically_validated"] is False
    assert result["stage_qualification"] is None
    reference = result["reference_bindings"][0]
    assert reference["reference"] == reference["id"] == hit
    assert reference["kind"] == "search_metadata" and reference["role"] == "diagnostic_reference"
    assert reference["observed_status"] == "candidate" and reference["fingerprint"]
    admission = json.loads(db.fetchone("SELECT data_json FROM policy_science_admissions")["data_json"])
    assert admission["decision"]["action"] == "conclude"
    assert admission["input_snapshot"]["evidence"] == []
    stored = json.loads(db.fetchone("SELECT data_json FROM policy_science_conclusions")["data_json"])
    assert stored["reference_bindings"] == result["reference_bindings"]
    assert not author.packets and db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    assert not svc.snapshot()["artifacts"] and svc.current_selection() is None
    assert db.fetchone("SELECT admission_status FROM scout_hits WHERE hit_id=?", (hit,))["admission_status"] is None


def test_dispatcher_never_uses_diagnostic_hit_as_author_or_assessor_evidence(research):
    db, svc, contract, science, mandate, author, dispatcher = configured(research)
    hit = _unadmitted_search_hit(db)
    class ForbiddenAssessor:
        def complete_json(self, *args, **kwargs):
            pytest.fail("Unadmitted metadata must be rejected before invoking the evidence assessor")
    dispatcher.evidence_assessor = ForbiddenAssessor()
    problem = science.observation()["problems"][0]["problem_id"]
    for action in ("author_artifact", "assess_evidence"):
        command = decision(contract, mandate, action=action, evidence_refs=[hit], problem_ids=[problem],
                           artifact_kind="idea" if action == "author_artifact" else None)
        with pytest.raises(FrameworkError) as refused:
            dispatch(db, dispatcher, command, key="reject-diagnostic-" + action)
        assert refused.value.code == "evidence_reference_invalid"
    assert not author.packets
    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] == 0
    assert db.fetchone("SELECT COUNT(*) n FROM policy_science_admissions")["n"] == 0
    assert not svc.snapshot()["artifacts"] and svc.current_selection() is None
