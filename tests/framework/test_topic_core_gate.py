"""Core publication/Gate checks through captured R2 fixed HTTP responses.

Source rows are explicit fixture material; no accepted core/review/assessment
record is inserted directly. Target trace projection is a fixed boundary input,
covered separately by test_topic_core_materials and real-snapshot read checks.
"""
from copy import deepcopy
import hashlib
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.store import canonical, digest
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.p1a.agents import RuleReviewer
from edara.framework.policy import topic_core as core, research_rounds
from edara.framework.policy import topic_core_contracts as contracts
from edara.framework.policy.atom_evidence import atom_binding
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.research.models import ExecutionContext
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_run_requirements import NoHits, choose
from tests.framework.test_policy_research_loop import ObservingPolicy, run_policy
from tests.framework.test_research_rounds import research, make_round_request, start_round, policy_config
from tests.framework.test_research_versions import idea_request


ATOMS = ("e1", "e2", "e3")


def _prepare_sources(db):
    for index, identity in enumerate(ATOMS, 1):
        section = "s" if index == 1 else "s" + str(index)
        quote = f"Source mechanism {index} has its own measured conditional effect."
        text_sha = hashlib.sha256(quote.encode()).hexdigest()
        if index == 1:
            db.execute("UPDATE sections SET text=?,text_sha256=?,selected=1,atomized=1 WHERE section_id='s'",
                       (quote, text_sha))
        else:
            db.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) VALUES(?,?,?,?,?,?,1,1,?)",
                       (section, "p", index, "Result " + str(index), quote, text_sha, now()))
        job = "source-extraction-" + identity
        db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                   (job, "p", "atomize", "p1a", "done", canonical({"section_id": section, "text_sha256": text_sha}), now()))
        payload = canonical({"mechanism": "Mechanism " + str(index), "conditions": ["Condition " + str(index)],
                             "measurement": ["Response " + str(index)]})
        if index <= 2:
            db.execute("UPDATE evidence SET section_id=?,claim=?,quote=?,quote_start=0,quote_end=?,payload=?,job_id=? WHERE evidence_id=?",
                       (section, quote, quote, len(quote), payload, job, identity))
        else:
            db.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (identity, "p", section, "atom", quote, payload, quote, 0, len(quote),
                        "admitted", "accepted_with_limits", job, now()))
    db.execute("INSERT OR REPLACE INTO meta VALUES('map_written:p','1')")
    db.conn.commit()
    RuleReviewer(db).run("p")


def _trace(target):
    identity, sha = target["atom_id"], digest(target)
    return {"queries": [{"query_ref": "query-" + identity, "job_id": "query-" + identity,
                         "target_sha256": sha, "status": "done", "query": "Frozen target query", "hit_ids": ["source-" + identity]}],
            "reads": [{"read_ref": "read-" + identity, "job_id": "read-" + identity,
                       "target_sha256": sha, "status": "done", "source_ref": "source-" + identity, "paper_id": "p"}],
            "facts": [{"fact_ref": "fact-" + identity, "evidence_id": "statement-" + identity,
                       "target_sha256": sha, "actual_relation": "bounds", "review_id": "critic-" + identity,
                       "limitations": ["Only the measured source setting"]}],
            "reviews": [{"review_ref": "critic-" + identity, "review_id": "critic-" + identity,
                         "target_sha256": sha, "target_kind": "cross_relation", "reviewer": "independent-critic/v1",
                         "verdict": "accepted_with_limits"}],
            "candidate_dispositions": [{"disposition_ref": "disposition-" + identity,
                         "target_sha256": sha, "hit_id": "source-" + identity, "canonical_hit_id": "source-" + identity,
                         "query_refs": ["query-" + identity], "relevant": True, "reason": "Frozen direct source",
                         "screen_job_id": "screen-" + identity, "screen_result_sha256": digest(identity)}],
            "assessments": [], "pending": False, "unknown": False, "technical_failures": [], "limitations": []}


class Harness:
    def __init__(self, db, service, contract, receipt, client, outputs, traces):
        self.db, self.service, self.contract, self.receipt = db, service, contract, receipt
        self.client, self.outputs, self.traces = client, outputs, traces

    def response(self, operation, packet, *, verdict=None):
        material = packet["review_packet"]["artifact"]
        if operation == "paper_selection":
            return {"items": [{"candidate_id": c["candidate_id"], "verdict": "accepted",
                               "reason": "Read the frozen source", "limitations": []} for c in material["candidates"]]}
        if operation == "core_draft":
            return {"items": [{"atom_id": a["atom_id"], "role": "core", "reason": "A distinct source mechanism",
                               "rq_ids": packet["review_packet"]["allowed_rq_ids"], "limitations": []}
                              for a in material["atoms"]], "merges": [], "coverage_gaps": []}
        if operation == "core_review":
            outcome = verdict or "accepted"
            return {"verdict": outcome, "findings": [
                {"criterion": criterion, "atom_ids": ATOMS, "verdict": outcome,
                 "reason": "Independent scoped source-semantic finding", "source_refs": ["p"]}
                for criterion in contracts.CRITERIA]}
        trace = material["exploration"]
        outcome = verdict or "sufficient"
        return {"atom_id": material["target"]["atom_id"], "verdict": outcome,
                "query_refs": [v["query_ref"] for v in trace["queries"]],
                "read_refs": [v["read_ref"] for v in trace["reads"]],
                "fact_refs": [v["fact_ref"] for v in trace["facts"]] if outcome == "sufficient" else [],
                "review_refs": [v["review_ref"] for v in trace["reviews"]] if outcome == "sufficient" else [],
                "reason": "Independent target exploration judgment",
                "developments": ["Observed technical variation"], "applicability": ["The stated source conditions"],
                "limitations": ["GAP MUST NOT BE CLAIMED AS AN OBSERVED RESULT"] if outcome == "gap" else ["Keep the measured boundary"],
                "gap": {"explored_scope": "The target within the cited searches",
                        "exploration_basis": "The original search and read receipts have been examined",
                        "unresolved_question": "What would generalize beyond the source condition?",
                        "not_established": ["No new experimental outcome is established"]} if outcome == "gap" else None,
                "next_searches": ["Resolve the remaining source question"] if outcome == "needs_more" else []}

    def capture(self, operation, target_id=None, *, verdict=None, packet=None, role=None):
        packet = packet or core.action_packet(self.db.conn, operation, target_id)
        result = self.response(operation, packet, verdict=verdict)
        job = start_job(self.db, kind=core.ROLES[operation], phase="topic_core",
                        payload={"operation": operation, "packet": packet, "sequence": len(self.outputs)})
        self.outputs.append(result)
        with job_scope(self.db, job):
            actual = self.client.complete_json(core.SYSTEMS[operation], canonical(packet), job_id=job,
                kind=core.ROLES[operation],
                output_contract=OutputContract(role=role or core.ROLES[operation], schema=contracts.output_schema(operation, packet), semantic_validator=core.ROLES[operation] + "/v1"))
        return packet, actual, job, self.client.last_call_id

    def publish(self, operation, target_id=None, *, verdict=None):
        packet, result, job, call = self.capture(operation, target_id, verdict=verdict)
        with job_scope(self.db, job):
            receipt = core.record_output(self.db.conn, operation=operation, packet=packet,
                                         result=result, job_id=job, call_id=call)
            finish_job(self.db, job, result=receipt)
        return receipt

    def portfolio(self, *, review=True):
        self.publish("paper_selection")
        draft = self.publish("core_draft")
        if review:
            self.publish("core_review", draft["record_id"])
        return draft

    def ready(self):
        self.portfolio()
        for identity in ATOMS:
            self.publish("core_exploration", identity)
        return core.require_ready(self.db.conn)


@pytest.fixture
def harness(research, monkeypatch):
    db, service, contract = research
    _prepare_sources(db)
    request = make_round_request(db, service, contract)
    receipt = start_round(db, research_rounds.preview(db.conn, request))
    result, _ = run_policy(db, ObservingPolicy(choose), steps=1, scout_search=NoHits(),
                           policy_config=policy_config(receipt))
    assert result["run_requirements"]["search_completed"]
    assert core.topic_search(db.conn)["completed"]
    outputs, sends = [], []
    async def send(prepared, profile):
        sends.append(prepared.request_fingerprint)
        return _raw(prepared, content=canonical(outputs[-1]), model=profile.model)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-fixed-http")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    traces = {identity: _trace(atom_binding(db.conn, identity)) for identity in ATOMS}
    monkeypatch.setattr("edara.framework.policy.topic_core_materials.exploration_materials",
                        lambda conn, round_id, target, **kwargs: deepcopy(traces[target["atom_id"]]))
    client = LiveModelClient(db, _profile(), budget_microusd=1_000_000, phase="topic_core")
    with execution_scope(db, kind="core-fixture", config=policy_config(receipt), budget_microusd=1_000_000):
        yield Harness(db, service, contract, receipt, client, outputs, traces)
    assert len(sends) == len(outputs)


def assert_blocked(harness):
    with pytest.raises(FrameworkError) as error:
        core.require_ready(harness.db.conn)
    assert error.value.code == "topic_core_not_ready"


@pytest.mark.parametrize('verdict', ['sufficient', 'gap', 'needs_more', 'technical_wait'])
def test_original_exploration_opinion_recovers_without_rebuy(harness, monkeypatch, verdict):
    from edara.framework.execution.output import record_semantic_failure
    harness.portfolio()
    original_response = harness.response
    def response(operation, packet, **kwargs):
        value = original_response(operation, packet, **kwargs)
        if operation == 'core_exploration':
            value.update(fact_refs=[f['fact_ref'] for f in packet['review_packet']['artifact']['exploration']['facts']],
                         review_refs=[])
            if verdict in {'needs_more', 'technical_wait'}:
                value['gap'] = original_response(operation, packet, verdict='gap')['gap']
        return value
    monkeypatch.setattr(harness, 'response', response)
    packet, value, job, call = harness.capture('core_exploration', 'e1', verdict=verdict)
    current = contracts.validate_exploration
    def legacy(raw, packet):
        result = current(raw, packet)
        if result.gap and result.verdict != 'gap':
            raise FrameworkError('topic_core_contract_invalid', 'Only a gap conclusion may publish a scoped gap')
        if result.fact_refs and not result.review_refs:
            raise FrameworkError('topic_core_contract_invalid', 'Scientific facts require their independent relation Review')
        return result
    with job_scope(harness.db, job):
        with monkeypatch.context() as old:
            old.setattr(contracts, 'validate_exploration', legacy)
            with pytest.raises(FrameworkError) as error:
                core.record_output(harness.db.conn, operation='core_exploration', packet=packet,
                                   result=value, job_id=job, call_id=call)
            failure = record_semantic_failure(harness.db.conn, call, error.value, 'topic-core-consumer/v1')
            finish_job(harness.db, job, status='blocked', error=failure)
        tables = ('execution_attempts', 'execution_raw_responses', 'execution_processing')
        before = {name: [dict(r) for r in harness.db.fetchall('SELECT * FROM ' + name)] for name in tables}
        calls = harness.db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        pending = core.unpublished_output(harness.db.conn, 'core_exploration', packet)
        assert pending['call_id'] == call and pending['model_calls_required'] == 0
        assert pending['result'] == value
        result = core.record_output(harness.db.conn, operation='core_exploration', packet=packet,
                                    result=pending['result'], job_id=job, call_id=call)
        finish_job(harness.db, job, result=result)
    assert result['status'] == verdict
    assert harness.db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == calls
    for name, rows in before.items():
        after = [dict(r) for r in harness.db.fetchall('SELECT * FROM ' + name)]
        assert all(row in after for row in rows)
    projection = core.projection(harness.db.conn)
    assert projection['counts']['reviewed'] == (1 if verdict in {'sufficient', 'gap'} else 0)
    member = next(m for m in projection['members'] if m['atom_id'] == 'e1')
    assert member['state'] == verdict
    assert member['assessment']['gap'] == value['gap']
    if verdict in {'needs_more', 'technical_wait'}:
        assert projection['counts']['gap'] == 0 and not projection['usable_for_idea']
        assert all(o.get('target_id') != 'e1' for o in projection['operations'])
    assert_blocked(harness)  # Two other cores remain unreviewed.


def test_no_core_or_unreviewed_draft_blocks_idea(harness):
    assert_blocked(harness)
    harness.portfolio(review=False)
    assert_blocked(harness)
    with pytest.raises(FrameworkError) as blocked:
        harness.service.create_version(idea_request(harness.contract, key="unreviewed-idea"))
    assert blocked.value.code == "topic_core_not_ready"
    assert harness.db.fetchone("SELECT count(*) n FROM research_versions")["n"] == 0


def test_one_ready_core_cannot_stand_in_for_the_independent_portfolio(harness):
    harness.portfolio()
    harness.publish("core_exploration", "e3")
    projection = core.projection(harness.db.conn)
    assert projection["counts"]["required"] == 3 and projection["counts"]["reviewed"] == 1
    assert_blocked(harness)


def test_all_core_assessments_open_authoring_without_requiring_all_core_citations(harness):
    ready = harness.ready()
    assert ready["usable_for_idea"] and ready["counts"]["reviewed"] == 3
    from edara.framework.p2.agents import P2GapFinder
    gap_output = {"gaps": [{"motif": "measurement_gap",
        "claim": "A new within-round comparison remains to be tested.",
        "evidence_ids": ["e2", "e3"], "mechanism_ids": [], "conditions": [],
        "reason": "The independently assessed source boundary motivates this prospective comparison.",
        "rq_ids": ["rq-1"]}]}
    harness.outputs.append(gap_output)
    job = start_job(harness.db, kind="p2_gaps", phase="p2", payload={"purpose": "new scoped author fixture"})
    with job_scope(harness.db, job):
        generated = P2GapFinder(harness.db, harness.client).run(["p"], job)
        finish_job(harness.db, job, result=generated)
    assert generated["gaps"] == 1
    gap_id = harness.db.fetchone("SELECT gap_id FROM p2_gaps WHERE gap_id<>'g' ORDER BY rowid DESC LIMIT 1")["gap_id"]
    original = idea_request(harness.contract, key="subset-author").model_dump(mode="json")
    original["payload"].update(gap_id=gap_id, evidence_ids=["e3"])
    original["payload"]["title"] = "A prospective contrast from one reviewed core"
    from edara.framework.research.models import VersionRequest
    version = harness.service.create_version(VersionRequest.model_validate(original))
    assert [e["evidence_id"] for e in version["evidence"]] == ["e3"]
    assert version["provenance"]["core_set_id"] == ready["core_set_id"]


def test_supplementary_evidence_units_do_not_expand_frozen_core(harness):
    ready = harness.ready()
    db = harness.db
    db.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,job_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("supplement-only", "p", "s", "atom", "A newly extracted source unit", "{}", "Source mechanism 1 has its own measured conditional effect.",
                "admitted", "accepted_with_limits", "source-extraction-e1", now()))
    db.conn.commit()
    projected = core.projection(db.conn)
    assert projected["core_set_id"] == ready["core_set_id"]
    assert {m["atom_id"] for m in projected["members"]} == set(ATOMS)
    assert projected["counts"]["required"] == 3
    with pytest.raises(FrameworkError):
        core.action_packet(db.conn, "core_exploration", "supplement-only")


def test_fidelity_round_limit_and_zero_hits_do_not_create_automatic_sufficiency(harness):
    harness.portfolio()
    for trace in harness.traces.values():
        trace.update(reads=[], facts=[], reviews=[], candidate_dispositions=[], stop_reason="round_limit")
        for query in trace["queries"]:
            query["hit_ids"] = []
    assert_blocked(harness)
    assert core.projection(harness.db.conn)["counts"]["reviewed"] == 0
    harness.publish("core_exploration", "e1", verdict="gap")
    assert core.projection(harness.db.conn)["counts"]["gap"] == 1
    assert_blocked(harness)


def test_independent_gap_limitation_reaches_author_context(harness):
    harness.portfolio()
    for identity in ATOMS:
        harness.publish("core_exploration", identity, verdict="gap")
    assert core.require_ready(harness.db.conn)["counts"]["gap"] == 3
    assert "GAP MUST NOT BE CLAIMED AS AN OBSERVED RESULT" in json.dumps(core.author_context(harness.db.conn))


@pytest.mark.parametrize("changed", ["unknown", "pending", "technical_failures"])
def test_new_technical_wait_or_unknown_overrides_prior_ready_assessment(harness, changed):
    harness.ready()
    harness.traces["e2"][changed] = [{"reason": "unfinished required work"}] if changed == "technical_failures" else True
    assert_blocked(harness)
    assert next(m for m in core.projection(harness.db.conn)["members"] if m["atom_id"] == "e2")["state"] == "technical_wait"


@pytest.mark.parametrize("changed", ["query", "fact"])
def test_new_search_or_fact_invalidates_old_assessment_snapshot(harness, changed):
    harness.ready()
    trace = harness.traces["e2"]
    if changed == "query":
        trace["queries"].append({**trace["queries"][0], "query_ref": "new-query", "job_id": "new-query", "query": "New search"})
    else:
        trace["facts"].append({**trace["facts"][0], "fact_ref": "new-fact", "evidence_id": "new-statement"})
    assert_blocked(harness)
    assert core.projection(harness.db.conn)["counts"]["reviewed"] == 2


def test_structured_partial_limitations_do_not_crash_or_disappear(harness):
    harness.traces["e1"]["limitations"] = [{"query_ref": "query-e1", "partial_source_errors": [{"source": "unavailable"}]}]
    harness.ready()
    assert "partial_source_errors" in json.dumps(core.author_context(harness.db.conn))


@pytest.mark.parametrize("defect", ["role", "packet_hash", "round", "result", "fabricated_scope"])
def test_record_publication_requires_original_role_scope_hash_round_and_result(harness, defect):
    packet = core.action_packet(harness.db.conn, "paper_selection")
    role = "topic_core_draft" if defect == "role" else None
    if defect == "round":
        packet["round_id"] = "round-other"
    elif defect == "fabricated_scope":
        packet["review_packet"]["artifact"]["candidates"][0]["title"] = "A fabricated candidate title"
    if defect in {"round", "fabricated_scope"}:
        packet["packet_sha256"] = digest({k: v for k, v in packet.items() if k not in {"packet_id", "packet_sha256"}})
        packet["packet_id"] = "topic-core-packet-" + packet["packet_sha256"][:24]
    packet, result, job, call = harness.capture("paper_selection", packet=packet, role=role)
    if defect == "packet_hash":
        packet["packet_sha256"] = "0" * 64
    elif defect == "result":
        result["items"][0]["reason"] = "Caller replacement not in the saved response"
    with job_scope(harness.db, job), pytest.raises(FrameworkError):
        core.record_output(harness.db.conn, operation="paper_selection", packet=packet,
                           result=result, job_id=job, call_id=call)
    assert not core.records(harness.db.conn, kind="paper_selection")


def test_independent_core_revision_verdict_does_not_open_gate(harness):
    draft = harness.portfolio(review=False)
    harness.publish("core_review", draft["record_id"], verdict="needs_revision")
    assert core.approved_set(harness.db.conn) is None
    assert core.projection(harness.db.conn)["stage"] == "core_revision"
    assert_blocked(harness)


def test_assessment_cannot_publish_another_core_using_the_same_saved_call(harness):
    harness.portfolio()
    packet, result, job, call = harness.capture("core_exploration", "e1")
    other = core.action_packet(harness.db.conn, "core_exploration", "e2")
    replacement = harness.response("core_exploration", other)
    with job_scope(harness.db, job), pytest.raises(FrameworkError):
        core.record_output(harness.db.conn, operation="core_exploration", packet=other,
                           result=replacement, job_id=job, call_id=call)
    assert not core.records(harness.db.conn, kind="core_exploration")


def test_changed_source_content_invalidates_the_frozen_core_target(harness):
    harness.ready()
    harness.db.execute("UPDATE evidence SET claim=? WHERE evidence_id='e2'",
                       ("A changed source assertion after the portfolio was frozen",))
    harness.db.conn.commit()
    assert_blocked(harness)
    member = next(m for m in core.projection(harness.db.conn)["members"] if m["atom_id"] == "e2")
    assert member["state"] == "technical_wait"
    assert "topic_core_source_changed" in member["blocking_reasons"]
