"""Offline need accounting: a renamed query or source is not fresh authority."""
from __future__ import annotations

import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.policy import atom_evidence as atoms
from tests.framework.test_research_versions import research


def target(db, *, atom_id="e1", requested_need="support", **bounds):
    return atoms.make_target(atoms.atom_binding(db.conn, atom_id), requested_need,
                             "Sources measuring the same mechanism under explicit conditions", bounds)


def card(*, source="source-sha", quote="Observed a bounded effect.", relation="contradicts",
         verdict="accepted_with_limits", **extra):
    return {"source_identity": source, "quote": quote, "actual_relation": relation,
            "review_verdict": verdict, "review_id": "review-1", "requested_need": "support",
            "independence": "not_established", "limitations": ["Single observed setting"], **extra}


def complete(db, value, job, *, cards=(), failures=()):
    return atoms.finish_round(db.conn, value, job,
        {"status": "done", "cards": list(cards), "acquisition_failures": list(failures)})


def fixed_operation(db, *, job="round", operation="op-1", user="user"):
    """Exercise the real R2 ledger without constructing or sending an HTTP client."""
    import base64
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.domain.live import RawModelResponse
    from edara.framework.execution.operations import OperationService
    from edara.framework.p1a.db import now
    from edara.framework.providers.live import prepare_call
    from tests.framework.test_p1a_live_ledger import _profile

    service = OperationService(db.conn)
    service.initialize()
    db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
               (job, "fixture", "model", "fixture", "running", "{}", now()))
    db.conn.commit()
    profile = _profile()
    prepared = prepare_call(profile, [SystemMessage(content="system"), HumanMessage(content=user)], [], output_limit=4096)
    service.prepare(operation, job_id=job, kind="fixture", profile=profile, prepared=prepared,
                    request={"system": "system", "user": user, "prepared": prepared.model_dump(mode="json")})

    def raw(*, usage=True):
        body = {"model": profile.model, "choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": '{"answer":"fixture"}'}}]}
        if usage:
            body["usage"] = {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}
        return RawModelResponse(status_code=200, headers={}, request_fingerprint=prepared.request_fingerprint,
                                body_base64=base64.b64encode(json.dumps(body).encode()).decode())

    return service, raw


def test_exact_atom_binding_includes_scientific_target_and_rejects_changed_hash(research):
    db, _, _ = research
    payload = {"mechanism": "Perturb a shared mediator", "conditions": ["Fixed exposure"],
               "measurement": ["Observed response"]}
    with db.transaction() as conn:
        conn.execute("UPDATE evidence SET payload=? WHERE evidence_id='e1'", (json.dumps(payload),))
    value = target(db)
    assert {key: value[key] for key in payload} == payload
    assert value["proposition"] == "A bounded effect was observed."
    assert atoms.validate_target(db.conn, value) == value
    with pytest.raises(FrameworkError) as error:
        atoms.validate_target(db.conn, {**value, "atom_sha256": "different-content"})
    assert error.value.code == "atom_evidence_target_stale"


def test_need_identity_survives_query_job_scope_and_content_hash_changes(research):
    db, _, _ = research
    value = target(db)
    changed = atoms.make_target({**atoms.atom_binding(db.conn, "e1"), "atom_sha256": "new-version"},
        "support", "A differently worded scope", {"max_rounds": 7})
    assert changed["need_id"] == value["need_id"]
    atoms.begin_round(db.conn, value, "original-job", ["query A"])
    complete(db, value, "original-job")
    reworded = {**value, "search_scope": "A differently worded scope"}
    with pytest.raises(FrameworkError) as error:
        atoms.begin_round(db.conn, reworded, "renamed-job", ["query B"])
    assert error.value.code == "atom_evidence_need_conflict"
    assert atoms.need_state(db.conn, value)["rounds"] == 1
    assert target(db, requested_need="boundary")["need_id"] != value["need_id"]


def test_round_recovery_reuses_original_inputs_without_incrementing_counts(research):
    db, _, _ = research
    value = target(db)
    first = atoms.begin_round(db.conn, value, "round-1", ["query A", "query B"])
    assert atoms.begin_round(db.conn, value, "round-1", ["query A", "query B"]) == first
    with pytest.raises(FrameworkError) as error:
        atoms.begin_round(db.conn, value, "round-1", ["replacement query"])
    assert error.value.code == "atom_evidence_round_conflict"
    original = complete(db, value, "round-1", cards=[card()])
    assert complete(db, value, "round-1", cards=[card(source="another-sha")]) == original
    state = atoms.need_state(db.conn, value)
    assert (state["rounds"], state["queries"]) == (1, 2)
    assert db.fetchone("SELECT COUNT(*) n FROM policy_evidence_facts")["n"] == 1


@pytest.mark.parametrize("wait_reason", ["technical", "unknown"])
def test_unfinished_round_cannot_escape_under_new_job(research, wait_reason):
    db, _, _ = research
    value = target(db)
    atoms.begin_round(db.conn, value, "original-round", ["query A"])
    with db.transaction() as conn:
        conn.execute("UPDATE policy_evidence_rounds SET status=?,result_json=? WHERE job_id=?",
                     (wait_reason, json.dumps({"wait_reason": wait_reason}), "original-round"))
    with pytest.raises(FrameworkError) as error:
        atoms.begin_round(db.conn, value, "escape-round", ["reworded query"])
    assert error.value.code == "atom_evidence_stopped"
    state = atoms.need_state(db.conn, value)
    assert (state["stop_reason"], state["pending_job_id"]) == ("recover_original_round", "original-round")
    assert state["consecutive_no_progress"] == 0
    assert state["rounds"] == 1
    assert atoms.begin_round(db.conn, value, "original-round", ["query A"])["job_id"] == "original-round"


def test_default_three_round_limit_preserves_reviewed_counterevidence(research):
    db, _, _ = research
    value = target(db)
    for index in range(3):
        job = "round-" + str(index)
        atoms.begin_round(db.conn, value, job, ["query " + str(index)])
        result = complete(db, value, job, cards=[card(source="source-" + str(index))])
        assert result["new_fact_count"] == 1
        assert result["cards"][0]["actual_relation"] == "contradicts"
        assert not result["support_gap_closed"]
        assert result["scientific_sufficiency"] == "not_determined"
    with pytest.raises(FrameworkError) as error:
        atoms.begin_round(db.conn, value, "round-four", ["new wording"])
    assert error.value.code == "atom_evidence_stopped"
    state = atoms.need_state(db.conn, value)
    assert (state["rounds"], state["queries"], state["consecutive_no_progress"], state["stop_reason"]) == (3, 3, 0, "round_limit")
    assert state["costs"] == {"settled_microusd": 0, "hold_microusd": 0, "unknown_microusd": 0}


def test_default_two_no_progress_rounds_stop_without_inventing_four_relations(research):
    db, _, _ = research
    value = target(db)
    for index in range(2):
        job = "empty-" + str(index)
        atoms.begin_round(db.conn, value, job, ["query " + str(index)])
        assert complete(db, value, job)["new_fact_count"] == 0
    state = atoms.need_state(db.conn, value)
    assert (state["rounds"], state["consecutive_no_progress"], state["stop_reason"]) == (2, 2, "no_new_facts")
    observation = atoms.observation(db.conn)[0]
    assert all(not entry["result"]["cards"] for entry in observation["history"])
    assert observation["scientific_sufficiency"] == "not_determined"
    assert not observation["support_gap_closed"]


def test_acquisition_failure_is_not_a_scientific_no_progress_judgment(research):
    db, _, _ = research
    value = target(db)
    atoms.begin_round(db.conn, value, "empty", ["query A"])
    complete(db, value, "empty")
    atoms.begin_round(db.conn, value, "unavailable", ["query B"])
    complete(db, value, "unavailable", failures=[{"hit_id": "h", "reason": "access_unavailable"}])
    state = atoms.need_state(db.conn, value)
    assert state["consecutive_no_progress"] == 0
    assert state["stop_reason"] is None
    assert state["scientific_sufficiency"] == "not_determined"


def test_repeated_source_quote_and_relation_do_not_create_progress(research):
    db, _, _ = research
    value = target(db)
    counts = []
    for index in range(3):
        job = "renamed-" + str(index)
        atoms.begin_round(db.conn, value, job, ["wording " + str(index)])
        result = complete(db, value, job, cards=[card(review_id="review-" + str(index), reason="new explanation " + str(index))])
        counts.append(result["new_fact_count"])
    assert counts == [1, 0, 0]
    state = atoms.need_state(db.conn, value)
    assert state["consecutive_no_progress"] == 2
    assert state["stop_reason"] == "no_new_facts"
    assert db.fetchone("SELECT COUNT(*) n FROM policy_evidence_facts")["n"] == 1
    stored = json.loads(db.fetchone("SELECT card_json FROM policy_evidence_facts")["card_json"])
    assert stored["review_id"] == "review-0"
    assert stored["independence"] == "not_established"


@pytest.mark.parametrize("relation,verdict", [("supports", "not_reviewed"), ("contradicts", "rejected"),
                                           ("bounds", "insufficient"), ("insufficient", "accepted")])
def test_unreviewed_rejected_or_insufficient_relationship_is_not_progress(research, relation, verdict):
    db, _, _ = research
    value = target(db)
    atoms.begin_round(db.conn, value, "round", ["query"])
    result = complete(db, value, "round", cards=[card(relation=relation, verdict=verdict)])
    assert result["new_fact_count"] == 0
    assert len(result["cards"]) == 1
    assert not result["support_gap_closed"]


@pytest.mark.parametrize("first,duplicate", [
    ({"doi": "10.1234/CASE"}, {"url": "https://doi.org/10.1234/case"}),
    ({"external_id": "arxiv:2401.01234v1"}, {"url": "https://arxiv.org/abs/2401.01234v5"}),
    ({"url": "https://arxiv.org/pdf/math/0301234v1"}, {"external_id": "arxiv:math/0301234v2"}),
])
def test_same_source_aliases_and_arxiv_versions_consume_one_read(research, first, duplicate):
    db, _, _ = research
    value = target(db, max_reads=2)
    atoms.begin_round(db.conn, value, "round-1", ["query"])
    initial = atoms.reserve_read(db.conn, value, {"hit_id": "hit-1", **first}, "round-1")
    alias = atoms.reserve_read(db.conn, value, {"hit_id": "hit-2", **duplicate}, "round-1")
    assert alias == initial
    assert atoms.need_state(db.conn, value)["reads"] == 1


def test_read_and_query_allowances_accumulate_across_rounds(research):
    db, _, _ = research
    value = target(db, max_reads=2, max_queries=3)
    atoms.begin_round(db.conn, value, "round-1", ["first", "second"])
    atoms.reserve_read(db.conn, value, {"hit_id": "h1", "doi": "10.1234/one"}, "round-1")
    complete(db, value, "round-1", cards=[card()])
    with pytest.raises(FrameworkError) as error:
        atoms.begin_round(db.conn, value, "round-2", ["third", "fourth"])
    assert error.value.code == "atom_evidence_query_limit"
    atoms.begin_round(db.conn, value, "round-2", ["third"])
    atoms.reserve_read(db.conn, value, {"hit_id": "h2", "doi": "10.1234/two"}, "round-2")
    with pytest.raises(FrameworkError) as error:
        atoms.reserve_read(db.conn, value, {"hit_id": "h3", "doi": "10.1234/three"}, "round-2")
    assert error.value.code == "atom_evidence_read_limit"
    state = atoms.need_state(db.conn, value)
    assert (state["rounds"], state["queries"], state["reads"]) == (2, 3, 2)


def test_round_completion_cannot_publish_facts_into_another_need(research):
    db, _, _ = research
    first, second = target(db), target(db, atom_id="e2")
    atoms.begin_round(db.conn, first, "first-round", ["first query"])
    atoms.begin_round(db.conn, second, "second-round", ["second query"])
    with pytest.raises(FrameworkError):
        atoms.reserve_read(db.conn, second, {"hit_id": "crossed-read", "doi": "10.1234/crossed"}, "first-round")
    with pytest.raises(FrameworkError):
        complete(db, second, "first-round", cards=[card()])
    assert atoms.need_state(db.conn, first)["pending_job_id"] == "first-round"
    assert atoms.need_state(db.conn, second)["pending_job_id"] == "second-round"
    assert db.fetchone("SELECT COUNT(*) n FROM policy_evidence_facts")["n"] == 0


@pytest.mark.parametrize("unknown_kind", ["transport", "billing"])
def test_need_costs_preserve_r2_unknown_hold(research, unknown_kind):
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService

    db, _, _ = research
    value = target(db)
    with execution_scope(db, kind="atom-evidence-fixture", budget_microusd=100_000):
        service, raw = fixed_operation(db)
        atoms.begin_round(db.conn, value, "round", ["query"])
        service.claim("op-1")
        if unknown_kind == "transport":
            service.record_failure("op-1", 1, FrameworkError("response_lost", "HTTP outcome unavailable"))
        else:
            service.capture_raw("op-1", 1, raw(usage=False))
            service.process_saved("op-1")
        authoritative = RuntimeService(db.conn).budget()
        state = atoms.need_state(db.conn, value)
        assert state["costs"]["hold_microusd"] == authoritative["outstanding_hold_microusd"] > 0
        assert state["costs"]["unknown_microusd"] == authoritative["unknown_hold_microusd"] > 0
        assert state["stop_reason"] == "recover_original_round"
        assert len(service.get("op-1")["attempts"]) == 1


def test_need_costs_accumulate_settled_r2_facts_without_new_budget(research):
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService

    db, _, _ = research
    value = target(db)
    with execution_scope(db, kind="atom-evidence-fixture", budget_microusd=100_000):
        service, raw = fixed_operation(db)
        atoms.begin_round(db.conn, value, "round", ["query"])
        service.claim("op-1")
        service.capture_raw("op-1", 1, raw())
        service.process_saved("op-1")
        complete(db, value, "round", cards=[card()])
        original_cost = atoms.need_state(db.conn, value)["costs"]["settled_microusd"]
        service, raw = fixed_operation(db, job="second-round", operation="op-2", user="different query")
        atoms.begin_round(db.conn, value, "second-round", ["different query"])
        service.claim("op-2")
        service.capture_raw("op-2", 1, raw())
        service.process_saved("op-2")
        complete(db, value, "second-round", cards=[card(source="second-source")])
        state, budget = atoms.need_state(db.conn, value), RuntimeService(db.conn).budget()
        assert state["costs"]["settled_microusd"] == budget["settled_cost_microusd"] > original_cost > 0
        assert budget["limit_microusd"] == 100_000
        assert (state["rounds"], state["queries"]) == (2, 2)
        assert len(service.get("op-1")["attempts"]) == 1
        assert len(service.get("op-2")["attempts"]) == 1
