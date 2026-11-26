"""One Topic ledger, explicit source carryover, and 32-table research-round scope helpers."""
from __future__ import annotations

import json
import uuid

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.experiments import responsibility
from edara.framework.p1a.db import Database, now
from edara.framework.policy import research_rounds as rounds
from edara.framework.policy import tree_store
from edara.framework.policy.bootstrap import _ensure_mandate, bootstrap
from edara.framework.research.models import ExecutionContext
from edara.framework.research.service import ResearchService
from edara.framework.ui.research_api import round_start_32t
from tests.framework.test_policy_bootstrap import factories
from tests.framework.test_research_versions import approve, idea_request, promotion

CAP = 1_000_000


def liability_rows(conn, operation_id):
    return {
        "operation": [dict(r) for r in conn.execute("SELECT * FROM execution_operations WHERE operation_id=? ORDER BY rowid", (operation_id,))],
        "attempts": [dict(r) for r in conn.execute("SELECT * FROM execution_attempts WHERE operation_id=? ORDER BY rowid", (operation_id,))],
        "raw": [dict(r) for r in conn.execute("SELECT * FROM execution_raw_responses WHERE operation_id=? ORDER BY rowid", (operation_id,))],
        "settlements": [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM execution_commands WHERE kind='operation_settlement' AND json_extract(result_json,'$.operation_id')=? ORDER BY rowid",
                (operation_id,),
            )
        ],
        "processing": [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM execution_commands WHERE kind='operation_processing' AND json_extract(result_json,'$.operation_id')=? ORDER BY rowid",
                (operation_id,),
            )
        ],
        "call": [dict(r) for r in conn.execute("SELECT * FROM events WHERE kind='fake_call' AND reference=? ORDER BY rowid", (operation_id,))],
    }


def captured_rejection(db, *, budget=CAP):
    import base64
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.domain.live import RawModelResponse
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.providers.live import prepare_call
    from edara.framework.storage.legacy_ro_adapter import describe
    from tests.framework.test_p1a_live_ledger import _profile

    profile = _profile()
    plan_cfg = {
        "mode": "fake",
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "plan_reviewed"},
    }
    configuration = {**plan_cfg, "profile": profile.model_dump(mode="json")}
    operation_id = "retained-test-" + uuid.uuid4().hex
    runtime = RuntimeService(db.conn)
    with execution_scope(db, kind="policy", source="cli", actor="fixture-user", config=configuration, budget_microusd=budget) as execution:
        _ensure_mandate(db.conn, ResearchService(db.conn).current_contract()["version_id"])
        job = start_job(db, kind="policy", phase="policy", payload={"fixture": "original rejected request"})
        prepared = prepare_call(
            profile,
            [SystemMessage(content="A fixed rejected policy request"), HumanMessage(content="Original oversized fixture input")],
            [],
            output_limit=4096,
        )
        request = {
            "system": "A fixed rejected policy request",
            "user": "Original oversized fixture input",
            "prepared": prepared.model_dump(mode="json"),
        }
        operations = OperationService(db.conn)
        operations.initialize()
        operations.prepare(operation_id, job_id=job, kind="policy_selection", profile=profile, prepared=prepared, request=request)
        operations.claim(operation_id)
        error = {
            "error": {
                "type": "invalid_request_error",
                "code": "invalid_request_error",
                "message": "This model's maximum context length is 100 tokens. However, you requested 200 tokens. Please reduce the length of the messages or completion.",
            }
        }
        raw = RawModelResponse(
            status_code=400,
            headers={},
            request_fingerprint=prepared.request_fingerprint,
            body_base64=base64.b64encode(json.dumps(error).encode()).decode(),
        )
        operations.capture_raw(operation_id, 1, raw)
        with pytest.raises(FrameworkError):
            operations.process_saved(operation_id)
        db.execute("UPDATE jobs SET status='failed' WHERE job_id=?", (job,))
        db.conn.commit()
        runtime.finish(execution["execution_id"], "failed", error="Captured context rejection; billing remains unconfirmed")
    value = describe(db.conn, operation_id)
    assert OperationService(db.conn).get(operation_id)["processing"]["error_code"] == "model_context_exceeded"
    return {
        "execution_id": execution["execution_id"],
        "operation_id": operation_id,
        "held_microusd": value["held_microusd"],
        "descriptor": value,
        "rows": liability_rows(db.conn, operation_id),
    }


def authorized_config(db, predecessor, operation_id, cap=CAP, **extra):
    from edara.framework.storage.legacy_ro_adapter import describe

    plan_cfg = {
        "mode": "fake",
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "plan_reviewed"},
    }
    return {
        **plan_cfg,
        "engineering_predecessor_execution_id": predecessor,
        "retained_billing_liabilities": {
            "protocol": "retained-rejected-billing/v1",
            "authorization_id": "explicit-fixture-user-authorization",
            "authorization_sha256": "a" * 64,
            "topic_budget_limit_microusd": cap,
            "operations": [describe(db.conn, operation_id)],
        },
        **extra,
    }


def pending_zero_cost_operation(db, *, kind, round_id=None):
    from langchain_core.messages import HumanMessage, SystemMessage
    from edara.framework.execution.operations import OperationService
    from edara.framework.policy.entrypoints import start_job
    from edara.framework.providers.live import prepare_call
    from tests.framework.test_p1a_live_ledger import _profile

    profile = _profile().model_copy(
        update={
            "pricing": _profile().pricing.model_copy(
                update={"input_microusd_per_million": 0, "output_microusd_per_million": 0, "cached_input_microusd_per_million": 0}
            )
        }
    )
    identity = "future-" + uuid.uuid4().hex
    with execution_scope(
        db,
        kind="pending-fixture",
        config={"mode": "fake", "profile": profile.model_dump(mode="json"), **({"round_id": round_id} if round_id else {})},
        budget_microusd=CAP,
    ) as execution:
        job = start_job(db, kind="model", phase="fixture", payload={"identity": identity})
        prepared = prepare_call(profile, [SystemMessage(content="Future independent request"), HumanMessage(content=identity)], [], output_limit=100)
        request = {"system": "Future independent request", "user": identity, "prepared": prepared.model_dump(mode="json")}
        ops = OperationService(db.conn)
        ops.prepare(identity, job_id=job, kind="fixture", profile=profile, prepared=prepared, request=request)
        ops.claim(identity)
        ops.record_failure(identity, 1, FrameworkError("response_lost", "Unknown delivery"))
        RuntimeService(db.conn).finish(execution["execution_id"], "failed", error="Retained future uncertainty fixture")
    return identity


@pytest.fixture
def research(tmp_path):
    from pathlib import Path

    manifest = bootstrap(
        tmp_path / "bootstrapped",
        "A bounded research-round fixture",
        mode="fake",
        budget_microusd=CAP,
        evidence_search_policy=None,
        **factories([]),
    )
    db = Database(Path(manifest["workspace"]) / "research.db")
    service = ResearchService(db.conn)
    tree_store.ensure_tree_schema(db.conn)
    contract = service.current_contract()
    stamp = now()
    with db.transaction() as conn:
        conn.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)", ("p", "Paper", "fixture", "raw-hash", "fixture", "fake", "parsed", stamp))
        conn.execute(
            "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
            ("s", "p", 1, "Result", "Observed a bounded effect.", "section-hash", stamp),
        )
        for identity in ("e1", "e2"):
            conn.execute(
                "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (identity, "p", "s", "atom", "A bounded effect was observed.", "{}", "Observed a bounded effect.", "admitted", "accepted_with_limits", stamp),
            )
        gap_data = {
            "gap_id": "g",
            "motif": "missing_bridge",
            "claim": "The bridge has not been evaluated.",
            "evidence_ids": ["e1", "e2"],
            "mechanism_ids": [],
            "conditions": [],
            "reason": "A comparison is missing.",
            "rq_ids": ["rq-1"],
        }
        conn.execute(
            "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
            ("material:gap:g", digest(gap_data), "research_material", "fixture", json.dumps({"kind": "gap", "id": "g", "data": gap_data}), stamp),
        )
    yield db, service, contract
    db.close()


def initialize(db, service, contract):
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    if not runtime.budget()["initialized"]:
        runtime.open_budget(CAP, idempotency_key="round-fixture-budget")
    tree_store.ensure_tree_schema(db.conn)
    mandate = _ensure_mandate(db.conn, contract["version_id"])
    return runtime, mandate


def make_round_request(db, service, contract, *, predecessor=None, authorization=None, paper_ids=("p",)):
    runtime, mandate = initialize(db, service, contract)
    previous = runtime.get_execution(predecessor) if predecessor else None
    papers = []
    for pid in paper_ids:
        row = db.fetchone("SELECT paper_id, raw_sha256 FROM papers WHERE paper_id=?", (pid,))
        papers.append({"paper_id": pid, "raw_sha256": row["raw_sha256"] if row else "raw-hash"})
    return {
        "expected_round_id": rounds.active_id(db.conn),
        "topic_contract_version": contract["version_id"],
        "expected_topic_contract_version": contract["version_id"],
        "mandate_version": mandate["mandate_version"],
        "expected_mandate_version": mandate["mandate_version"],
        "predecessor_execution_id": predecessor,
        "expected_control_revision": previous["control_revision"] if previous else None,
        "evidence_search_policy": rounds.POLICY,
        "material_carryover": {"paper_ids": list(paper_ids), "document_sha256s": []},
        "materials": {"papers": papers, "documents": []},
        "retained_billing_liabilities": authorization,
        "created_at": now(),
        "reason": "Rebuild the source-first research scope without inheriting scientific outputs.",
    }


def start_round(db, request_or_preview, *, key="round-start", contract_binding_version=None):
    payload = dict(request_or_preview)
    if "previous_round_id" not in payload:
        payload["previous_round_id"] = rounds.active_id(db.conn)
    if "previous_selection" not in payload:
        payload["previous_selection"] = ResearchService(db.conn).current_selection()
    if "materials" not in payload:
        pids = (payload.get("material_carryover") or {}).get("paper_ids") or []
        papers = []
        for pid in pids:
            row = db.fetchone("SELECT paper_id, raw_sha256 FROM papers WHERE paper_id=?", (pid,))
            if row:
                papers.append({"paper_id": pid, "raw_sha256": row["raw_sha256"]})
        payload["materials"] = {"papers": papers, "documents": []}
    if "topic_contract_version" not in payload and "expected_topic_contract_version" in payload:
        payload["topic_contract_version"] = payload["expected_topic_contract_version"]
    if "created_at" not in payload:
        payload["created_at"] = now()
    receipt = round_start_32t(db.conn, payload, idempotency_key=key, execution_context={"source": "cli", "actor": "fixture-user"})
    if contract_binding_version and receipt.get("processing_policy") == rounds.FRESH_PROCESSING:
        with db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (
                    f"round-contract:{receipt['round_id']}",
                    digest({"round_id": receipt["round_id"], "contract_version": contract_binding_version}),
                    "research_round_contract",
                    "round-contract-fixture",
                    canonical({"round_id": receipt["round_id"], "contract_version": contract_binding_version}),
                    now(),
                ),
            )
    return receipt


def policy_config(receipt):
    return {
        "mode": "fake",
        "round_id": receipt["round_id"],
        "evidence_search_policy": receipt.get("evidence_search_policy", rounds.POLICY),
        "authorization_scope": "research_plan",
        "research_tree": {"protocol": "tree-pipeline/v2", "completion_target": "plan_reviewed"},
        "retained_billing_liabilities": receipt.get("retained_billing_liabilities"),
    }


def test_round_32t_helpers_read_active_carried_and_processing_scope(research):
    db, service, contract = research
    assert rounds.active(db.conn) is None
    assert rounds.active_id(db.conn) is None
    assert rounds.list_rounds(db.conn) == []
    assert rounds.scope_id(db.conn) is None
    assert rounds.read_scope_key(db.conn) == ("active",)

    req = make_round_request(db, service, contract)
    req["original_inputs"] = [{"document_sha256": "doc-sha-1", "title": "Seed"}]
    receipt = start_round(db, req, key="r1")
    assert rounds.active_id(db.conn) == receipt["round_id"]
    assert rounds.get(db.conn, receipt["round_id"]) == receipt
    assert rounds.effective_policy(db.conn) == rounds.POLICY
    assert rounds.processing_scope(db.conn) is None
    assert rounds.original_inputs(db.conn) == [{"document_sha256": "doc-sha-1", "title": "Seed"}]
    assert rounds.carried_materials(db.conn)["papers"] == [{"paper_id": "p", "raw_sha256": "raw-hash"}]
    assert rounds.contract_version(db.conn) == contract["version_id"]

    fresh_req = {**make_round_request(db, service, contract, paper_ids=()), "processing_policy": rounds.FRESH_PROCESSING}
    fresh_receipt = start_round(db, fresh_req, key="r2", contract_binding_version="rtc-fresh-test")
    assert rounds.active_id(db.conn) == fresh_receipt["round_id"]
    assert len(rounds.list_rounds(db.conn)) == 2
    assert rounds.processing_scope(db.conn) == fresh_receipt["round_id"]
    assert rounds.contract_version(db.conn) == "rtc-fresh-test"
    assert rounds.processing_scope(db.conn, round_id=receipt["round_id"]) is None


def test_version_predicate_and_historical_scope_handle_null_and_round_ids(research):
    db, service, contract = research
    assert rounds.version_predicate(db.conn) == ("1", ())
    receipt = start_round(db, make_round_request(db, service, contract), key="r1")
    assert rounds.version_predicate(db.conn, "rv") == ("json_extract(rv.provenance_json,'$.round_id') IS ?", (receipt["round_id"],))
    with rounds.historical_scope(db.conn, None):
        assert rounds.active_id(db.conn) == receipt["round_id"]
        assert rounds.scope_id(db.conn) is None
        assert rounds.read_scope_key(db.conn) == ("selected", None)
        assert rounds.version_predicate(db.conn, "rv") == ("json_extract(rv.provenance_json,'$.round_id') IS ?", (None,))
        assert rounds.contract_version(db.conn) == contract["version_id"]
    assert rounds.scope_id(db.conn) == receipt["round_id"]
    assert rounds.read_scope_key(db.conn) == ("active",)


def test_round_isolates_old_versions_selection_and_nested_read_scope(research):
    from edara.framework.execution.read_scope import read_scope

    db, service, contract = research
    runtime, _ = initialize(db, service, contract)
    with execution_scope(db, kind="policy", source="cli", actor="fixture-user", config={"mode": "fake"}, budget_microusd=CAP) as old_exec:
        runtime.finish(old_exec["execution_id"], result={"status": "done"})
    old = service.create_version(idea_request(contract))
    old_qualification = approve(db, service, old)
    service.promote(promotion(service, old))
    tree_store.insert_branch(
        db.conn,
        branch_id="branch-old-1",
        execution_id=old_exec["execution_id"],
        round_id="default",
        parent_branch_id=None,
        artifact_id=old["artifact_id"],
        kind="idea",
        fork_reason="initial",
        origin_version_id=old["version_id"],
    )
    receipt = start_round(db, make_round_request(db, service, contract), key="r-isolate")
    assert service.snapshot()["artifacts"] == []
    assert service.current_selection() is None
    assert service.eligibility(old["version_id"]) == old_qualification
    assert tree_store.list_branches(db.conn, old_exec["execution_id"], round_id=receipt["round_id"]) == []

    with read_scope(db.conn):
        assert service.snapshot()["candidates"] == []
        with rounds.historical_scope(db.conn, None):
            assert service.snapshot()["candidates"][0]["version_id"] == old["version_id"]
            assert service.current_selection()["version_id"] == old["version_id"]
            assert service.eligibility(old["version_id"]) == old_qualification
        assert service.snapshot()["candidates"] == []
        assert rounds.scope_id(db.conn) == receipt["round_id"]

    with rounds.historical_scope(db.conn, None):
        with pytest.raises(FrameworkError, match="Historical R1 projections"):
            service.create_version(
                idea_request(contract).model_copy(
                    update={"execution_context": ExecutionContext(source="human", actor="user", round_id=receipt["round_id"])}
                )
            )
    with pytest.raises(FrameworkError, match="Historical heads|historical heads"):
        service.create_version(idea_request(contract, head=old["version_id"], key="revise-old"))
    with pytest.raises(FrameworkError, match="another research round"):
        service._context(ExecutionContext(source="human", actor="user"))


def test_source_scope_allows_carried_evidence_and_blocks_unbound_gap(research):
    db, service, contract = research
    receipt = start_round(db, make_round_request(db, service, contract), key="r-source")
    assert rounds.allows_paper(db.conn, "p", round_id=receipt["round_id"])
    assert not rounds.allows_paper(db.conn, "p", round_id="round-unknown")
    assert rounds.allows_evidence(db.conn, "e1")
    assert not rounds.allows_gap(db.conn, "g")
    with pytest.raises(FrameworkError) as error:
        rounds.require_source_scope(db.conn, [service._evidence("e1")], [service._material("gap", "g")])
    assert error.value.code == "research_round_gap_unbound"
    assert rounds.allows_gap(db.conn, "g", round_id=None)


def test_filter_collection_and_execution_round_isolation(research):
    db, service, contract = research
    runtime, _ = initialize(db, service, contract)
    with execution_scope(db, kind="policy", source="cli", actor="fixture-user", config={"mode": "fake"}, budget_microusd=CAP) as pre_exec:
        runtime.finish(pre_exec["execution_id"], result={"status": "done"})
    receipt = start_round(db, make_round_request(db, service, contract), key="r-filter")
    with execution_scope(db, kind="policy", source="cli", actor="fixture-user", config=policy_config(receipt), budget_microusd=CAP) as cur_exec:
        assert rounds.execution_round(db.conn, cur_exec["execution_id"]) == receipt["round_id"]
        assert rounds.require_active_execution(db.conn, cur_exec) == receipt["round_id"]
        with pytest.raises(FrameworkError, match="Historical executions"):
            rounds.require_active_execution(db.conn, pre_exec)
        runtime.finish(cur_exec["execution_id"], result={"status": "done"})

    execs = runtime.executions()
    active_filtered = rounds.filter_collection(db.conn, "executions", execs)
    assert [e["execution_id"] for e in active_filtered] == [cur_exec["execution_id"]]
    with rounds.historical_scope(db.conn, None):
        hist_filtered = rounds.filter_collection(db.conn, "executions", execs)
        hist_ids = {e["execution_id"] for e in hist_filtered}
        assert pre_exec["execution_id"] in hist_ids
        assert cur_exec["execution_id"] not in hist_ids
    assert len(rounds.filter_collection(db.conn, "evidence", [{"evidence_id": "e1"}])) == 1
    assert len(rounds.filter_collection(db.conn, "gaps", [{"gap_id": "g"}])) == 0


def test_validate_config_and_validate_submission_enforce_round_bindings(research):
    db, service, contract = research
    assert rounds.validate_config({"evidence_search_policy": rounds.POLICY, "round_id": "round-abc"}) == "round-abc"
    with pytest.raises(FrameworkError, match="stored start receipt"):
        rounds.validate_config({"round_id": "bad-round"})
    with pytest.raises(FrameworkError, match="Start a research round"):
        rounds.validate_config({"evidence_search_policy": rounds.POLICY}, require_round=True)
    with pytest.raises(FrameworkError, match="core-source paper limit"):
        rounds.validate_config({"source_selection_policy": {"protocol": "topic-core-sources/v1", "max_sources": 99}})
    with pytest.raises(FrameworkError, match="legacy_continuation_retired|retired in v2"):
        rounds.validate_submission(db.conn, {"kind": "policy"}, {"mainline_transition": True})

    receipt = start_round(db, make_round_request(db, service, contract), key="r-val")
    rounds.validate_submission(db.conn, {"kind": "policy"}, policy_config(receipt))
    with pytest.raises(FrameworkError) as err_inactive:
        rounds.validate_submission(db.conn, {"kind": "policy"}, {**policy_config(receipt), "round_id": "round-wrong"})
    assert err_inactive.value.code == "research_round_inactive"
    with pytest.raises(FrameworkError) as err_rev:
        rounds.validate_submission(db.conn, {"kind": "research_review"}, {"round_id": "round-wrong"})
    assert err_rev.value.code == "research_round_changed"
    with pytest.raises(FrameworkError) as err_pol:
        rounds.validate_submission(db.conn, {"kind": "policy"}, {**policy_config(receipt), "processing_policy": rounds.FRESH_PROCESSING})
    assert err_pol.value.code == "research_round_policy_conflict"

    fresh_req = {**make_round_request(db, service, contract, paper_ids=()), "processing_policy": rounds.FRESH_PROCESSING}
    fresh_receipt = start_round(db, fresh_req, key="r-fresh-no-contract")
    with pytest.raises(FrameworkError) as err_startup:
        rounds.validate_submission(
            db.conn,
            {"kind": "policy"},
            {**policy_config(fresh_receipt), "processing_policy": rounds.FRESH_PROCESSING},
        )
    assert err_startup.value.code == "research_round_startup_required"
