"""Constraint origin/scope is explicit; changing a contract never rewrites history."""
from copy import deepcopy
import json
import sqlite3

import pytest

from edara.framework.policy.bootstrap import _brief_payload, bootstrap
from edara.framework.research.service import contract_payload
from edara.framework.research.store import canonical, digest
from edara.framework.topic.models import CONSTRAINT_POLICY, TopicBrief, project_constraints
from tests.framework.test_policy_bootstrap import PLAN, factories
from tests.framework.test_research_versions import research, idea_request
from tests.framework.test_workbench_api import client_for, contract_request, dump


def raw_contract(contract):
    payload = contract["payload"]
    return {"topic": payload["topic"], "rq_ids": [q["rq_id"] for q in payload["questions"]],
            "research_questions": [q["question"] for q in payload["questions"]],
            "scope_rq_ids": payload["scope_rq_ids"], "required_rq_ids_by_stage": payload["required_rq_ids_by_stage"]}


def test_new_bootstrap_keeps_screening_suggestions_out_of_user_design_constraints(tmp_path):
    calls = []
    plan = {**PLAN, "inclusion": ["Papers that report their measurement settings."],
            "exclusion": ["Papers without enough source metadata."]}
    result = bootstrap(tmp_path, "Compare a prospective resource allocation design", idempotency_key="origins",
        user_constraints=["Use a concrete allocation scenario."], out_of_scope=["No real wagering operation."],
        **factories(calls, plan=plan))
    payload = result["contract"]["payload"]
    assert payload["constraint_policy_version"] == CONSTRAINT_POLICY
    assert payload["user_constraints"] == ["Use a concrete allocation scenario."]
    assert payload["exclusion"] == ["No real wagering operation."]
    suggestions = [r for r in payload["constraint_records"] if r["origin"] == "planner"]
    assert len(suggestions) == 2
    assert all(r["strength"] == "advisory" and r["applies_to"] == ["source_selection"] for r in suggestions)
    assert all(r["source_ref"].startswith("job:" + result["planner_job_id"] + ":") for r in suggestions)
    user = [r for r in payload["constraint_records"] if r["origin"] == "user"]
    assert all(r["source_ref"].startswith("execution:" + result["execution_id"] + ":startup_request:") for r in user)
    assert not any("Papers" in r for r in project_constraints(payload, "idea")["user_constraints"])
    assert result["mandate"]["target_stage"] == "proposal"
    replay = bootstrap(tmp_path, "Compare a prospective resource allocation design", idempotency_key="origins",
        user_constraints=["Use a concrete allocation scenario."], out_of_scope=["No real wagering operation."])
    assert replay == result and len(calls) == 2
    with sqlite3.connect(result["workspace"] + "/research.db") as conn:
        config = json.loads(conn.execute("SELECT config_json FROM execution_state WHERE execution_id=?", (result["execution_id"],)).fetchone()[0])
        assert config["constraint_policy_version"] == CONSTRAINT_POLICY


def test_contract_brief_fallback_is_advisory_and_legacy_normalization_is_exact():
    brief = TopicBrief.model_validate(PLAN)
    raw = {"user_topic": brief.topic, "brief": brief.model_dump(mode="json"), "rq_ids": ["rq-1", "rq-2"]}
    current = contract_payload(raw)
    assert current["user_constraints"] == [] and current["exclusion"] == []
    assert {r["text"] for r in current["constraint_records"]} == set(brief.inclusion + brief.exclusion)
    assert all(r["origin"] == "planner" for r in current["constraint_records"])
    old_brief = _brief_payload(brief, ["Explicit user condition"], ["Explicit exclusion"], legacy_constraints=True)
    assert "constraint_records" not in old_brief
    assert old_brief["user_constraints"] == ["Explicit user condition", *brief.inclusion]
    old = contract_payload(old_brief, legacy_constraints=True)
    assert set(old) == {"topic", "questions", "scope_rq_ids", "required_rq_ids_by_stage", "user_constraints", "exclusion"}
    assert old["exclusion"] == ["Explicit exclusion", *brief.exclusion]


def test_per_stage_review_projection_and_legacy_packet_hash_survive_new_contract(research):
    db, service, initial = research
    legacy = service.register_contract({**raw_contract(initial), "user_constraints": ["Frozen legacy condition"]},
        expected_version=initial["version_id"], legacy_constraints=True)
    old_version = service.create_version(idea_request(legacy))
    original_packet = service.review_packet(old_version["version_id"])
    original_contract_row = dict(db.fetchone("SELECT * FROM research_contracts WHERE version_id=?", (legacy["version_id"],)))
    scoped = {"text": "Declare the full proposal boundary", "kind": "requirement", "origin": "user", "strength": "required",
              "applies_to": ["proposal"], "source_ref": "explicit-human-fixture"}
    current = service.register_contract({**raw_contract(initial), "constraint_records": [scoped],
        "brief": {"research_questions": [q["question"] for q in initial["payload"]["questions"]],
                  "inclusion": ["Source papers should define the analyzed construct"]}}, expected_version=legacy["version_id"])
    request = idea_request(current, head=old_version["version_id"], key="new-contract-version")
    new_version = service.create_version(request)
    packet = service.review_packet(new_version["version_id"])
    assert packet["topic"]["user_constraints"] == [] and packet["topic"]["constraint_records"] == []
    assert project_constraints(current["payload"], "proposal")["user_constraints"] == [scoped["text"]]
    assert "Source papers" not in canonical(packet)
    assert service.review_packet(old_version["version_id"]) == original_packet
    assert digest(service.review_packet(old_version["version_id"])) == digest(original_packet)
    assert dict(db.fetchone("SELECT * FROM research_contracts WHERE version_id=?", (legacy["version_id"],))) == original_contract_row
    assert service._contract(legacy["version_id"])["content_hash"] == digest(legacy["payload"])


def test_constraint_preview_is_pure_and_save_binds_human_origin_without_changing_old_payload(research):
    db, service, initial = research
    client, prefix = client_for(db.path.parent)
    command = contract_request(initial["version_id"], key="constraint-edit")
    command["payload"]["constraint_records"] = [{"text": "Specify allocation units", "kind": "requirement",
        "origin": "user", "strength": "required", "applies_to": ["method", "proposal"], "source_ref": "untrusted-client-claim"}]
    before = dump(db.path)
    preview = client.post(prefix + "/topic-contract/preview", json=command)
    assert preview.status_code == 200, preview.text
    assert dump(db.path) == before
    records = preview.json()["payload"]["constraint_records"]
    scoped = next(r for r in records if r["text"] == "Specify allocation units")
    assert scoped["source_ref"] == "workbench-contract:constraint-edit:constraint_records:0"
    assert scoped["applies_to"] == ["method", "proposal"]
    saved = client.post(prefix + "/topic-contract/versions", json=command)
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"]["version_id"] == preview.json()["proposed_version_id"]
    assert saved.json()["version"]["payload"] == preview.json()["payload"]
    assert service._contract(initial["version_id"]) == initial
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] == 0


@pytest.mark.parametrize("origin", ["planner", "reviewer"])
def test_http_cannot_invent_planner_or_reviewer_source(research, origin):
    db, _, initial = research
    client, prefix = client_for(db.path.parent)
    command = contract_request(initial["version_id"])
    command["payload"]["constraint_records"] = [{"text": "Fake authority", "kind": "requirement", "origin": origin,
        "strength": "advisory", "applies_to": ["source_selection"], "source_ref": "job:invented"}]
    before = dump(db.path)
    response = client.post(prefix + "/topic-contract/preview", json=command)
    assert response.status_code == 422, response.text
    assert dump(db.path) == before


def test_flat_human_edit_preserves_unchanged_planner_source_record(research):
    db, service, initial = research
    current = service.register_contract({**raw_contract(initial), "brief": {
        "research_questions": [q["question"] for q in initial["payload"]["questions"]],
        "inclusion": ["Prefer source papers with inspectable methods"]}}, expected_version=initial["version_id"])
    original = deepcopy(current["payload"]["constraint_records"])
    client, prefix = client_for(db.path.parent)
    command = contract_request(current["version_id"], key="preserve-source")
    preview = client.post(prefix + "/topic-contract/preview", json=command)
    assert preview.status_code == 200, preview.text
    assert [r for r in preview.json()["payload"]["constraint_records"] if r["origin"] == "planner"] == original
    assert "Prefer source" not in str(preview.json()["payload"]["user_constraints"])


def test_author_and_evidence_packets_apply_object_scope_but_legacy_topic_wire_is_unchanged(research):
    from edara.framework.research.service import ResearchService
    db, service, initial = research
    current = service.register_contract({**raw_contract(initial), "constraint_records": [
        {"text": "State the mechanism in the Idea", "kind": "requirement", "origin": "user", "strength": "required",
         "applies_to": ["idea"], "source_ref": "input:idea"},
        {"text": "Specify proposal-level validation", "kind": "requirement", "origin": "user", "strength": "required",
         "applies_to": ["proposal"], "source_ref": "input:proposal"},
        {"text": "Prefer papers with labeled mechanisms", "kind": "requirement", "origin": "planner", "strength": "advisory",
         "applies_to": ["source_selection"], "source_ref": "brief:fixture"}]}, expected_version=initial["version_id"])
    assert project_constraints(current["payload"], "idea")["user_constraints"] == ["State the mechanism in the Idea"]
    assert project_constraints(current["payload"], None)["user_constraints"] == []
    idea = service.create_version(idea_request(current))
    packet = service.review_packet(idea["version_id"])
    assert packet["topic"]["user_constraints"] == ["State the mechanism in the Idea"]
    assert "Prefer papers" not in canonical(packet)
    legacy = {**initial, "payload": contract_payload({**raw_contract(initial), "user_constraints": ["Original flat condition"],
        "out_of_scope": ["Original exclusion"]}, legacy_constraints=True)}
    assert project_constraints(legacy["payload"], "idea")["user_constraints"] == ["Original flat condition"]
    assert project_constraints(legacy["payload"], None)["user_constraints"] == ["Original flat condition"]


def test_source_admission_does_not_turn_planner_screening_suggestions_into_hard_gates(research, tmp_path):
    from edara.framework.execution.context import execution_scope
    from edara.framework.scout.sources import FakeSearchClient
    from edara.framework.scout.admission import AdmissionRunner
    from edara.framework.scout.fake import heuristic_search
    from edara.framework.scout.runner import ScoutRunner
    from edara.framework.topic.planner import TopicPlanner
    db, service, initial = research
    brief = TopicBrief.model_validate({**PLAN,
        "inclusion": ["Prefer papers containing a detailed allocation mechanism."],
        "exclusion": ["Prefer to omit short methodological notes."]})
    TopicPlanner.save(db, brief, model="offline-screening-fixture")
    current = service.register_contract({**raw_contract(initial), "brief": {
        **brief.model_dump(mode="json"), "research_questions": [q["question"] for q in initial["payload"]["questions"]]}},
        expected_version=initial["version_id"])
    assert current["payload"]["user_constraints"] == []
    scout = ScoutRunner(db.path.parent, FakeSearchClient(heuristic_search), mode="fake", max_queries=1, max_results=2)
    try:
        with execution_scope(db, kind="fixture-discovery", config={"mode": "fake"}, budget_microusd=100_000):
            scout.run("中文研究问题", ["中文证据"])
        hit = [dict(r) for r in db.fetchall("SELECT * FROM scout_hits ORDER BY hit_id")][0]
    finally:
        scout.close()
    doc = tmp_path / "source.md"
    doc.write_text("## Observations\n\nThe bounded observation compares the declared allocation conditions over independent units.\n", encoding="utf-8")
    runner = AdmissionRunner(db.path.parent)
    try:
        result = runner.run(hit["hit_id"], document=doc, mode="fake")
        assert result["status"] == "admitted" and result["evidence"] > 0
        assert result["scientific_acceptance"] is False
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_review_bundles")["n"] == 0
    finally:
        runner.close()


def test_legacy_title_edit_preserves_unknown_origin_until_explicit_human_revision(research):
    db, service, initial = research
    legacy = service.register_contract({**raw_contract(initial), "user_constraints": ["A mixed historical condition"],
        "out_of_scope": ["A historical exclusion"]}, expected_version=initial["version_id"], legacy_constraints=True)
    client, prefix = client_for(db.path.parent)
    command = contract_request(legacy["version_id"], key="legacy-title-only")
    command["payload"] = {**deepcopy(legacy["payload"]), "topic": "A renamed research topic"}
    before = dump(db.path)
    preview = client.post(prefix + "/topic-contract/preview", json=command)
    assert preview.status_code == 200, preview.text
    assert dump(db.path) == before
    payload = preview.json()["payload"]
    records = payload["constraint_records"]
    assert len(records) == 2 and {r["origin"] for r in records} == {"legacy_unspecified"}
    assert all(r["applies_to"] == ["legacy_unscoped"] and
               r["source_ref"].startswith("contract:" + legacy["version_id"] + ":") for r in records)
    for kind in (None, "idea", "method", "proposal"):
        projected = project_constraints(payload, kind)
        assert projected["user_constraints"] == legacy["payload"]["user_constraints"]
        assert projected["exclusion"] == legacy["payload"]["exclusion"]
        assert all(r["origin"] == "legacy_unspecified" for r in projected["constraint_records"])
    saved = client.post(prefix + "/topic-contract/versions", json=command)
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"]["payload"] == payload
    assert service._contract(legacy["version_id"]) == legacy
    # Explicitly replacing one record is a new user statement. The untouched
    # historical exclusion remains unknown; no bulk attribution is performed.
    revised = deepcopy(command)
    revised.update(expected_version=saved.json()["version"]["version_id"], idempotency_key="clarify-one-condition")
    revised["payload"] = deepcopy(payload)
    revised["payload"]["constraint_records"][0] = {"text": "A clarified design condition", "kind": "requirement",
        "origin": "user", "strength": "required", "applies_to": ["method"]}
    revised["payload"]["user_constraints"] = ["A clarified design condition"]
    explicit = client.post(prefix + "/topic-contract/preview", json=revised)
    assert explicit.status_code == 200, explicit.text
    clarified = explicit.json()["payload"]["constraint_records"]
    assert clarified[0]["origin"] == "user" and clarified[0]["source_ref"].startswith("workbench-contract:clarify-one-condition:")
    assert clarified[1] == records[1]
