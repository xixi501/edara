"""Explicit source-reference interpretation reaches the original Core gate without a new vote."""
from copy import deepcopy
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.correction import consumed_output_receipt
from edara.framework.execution.operations import OperationService
from edara.framework.execution.store import transaction
from edara.framework.policy import topic_core as core
from edara.framework.policy.cli import main
from edara.framework.policy.entrypoints import start_job, finish_job
from tests.framework.test_source_review_reference_recovery import reference_factory
from tests.framework.test_research_rounds import research


def original_evidence(case):
    conn = case.db.conn
    result = {}
    for table in ("calls", "execution_operations", "execution_raw_responses",
                  "execution_attempts", "execution_settlements"):
        field = "call_id" if table == "calls" else "operation_id"
        result[table] = [dict(row) for row in conn.execute(
            f"SELECT * FROM {table} WHERE {field}=? ORDER BY rowid", (case.operation_id,))]
    result["failures"] = [dict(row) for row in conn.execute(
        "SELECT * FROM execution_processing WHERE operation_id=? AND status='invalid' ORDER BY rowid",
        (case.operation_id,))]
    result["original_job"] = dict(conn.execute(
        "SELECT * FROM jobs WHERE job_id=?", (case.original_job,)).fetchone())
    return result


@pytest.mark.parametrize("verdict", ["accepted", "needs_revision"])
def test_cli_interpretation_preserves_original_source_review_and_core_gate(reference_factory, capsys, verdict):
    case = reference_factory(verdict=verdict)
    db = case.db
    original = original_evidence(case)
    assert original["failures"]
    sends = list(case.sends)
    assert core.approved_sources(db.conn) is None
    with pytest.raises(FrameworkError) as blocked:
        core.unpublished_output(db.conn, "core_sources_review", case.packet)
    assert blocked.value.code == "topic_core_output_pending"

    arguments = ["--workspace", str(db.path.parent), "--operation", case.operation_id]
    before = db.conn.total_changes
    assert main(["output-recovery-preview", *arguments]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["status"] == "ready"
    assert preview["model_calls_required_for_recovery"] == 0
    assert db.conn.total_changes == before
    # Preview grants no interpretation or scientific publication.
    with pytest.raises(FrameworkError):
        core.unpublished_output(db.conn, "core_sources_review", case.packet)
    recover = ["output-recover", *arguments, "--raw-id", case.raw_id,
        "--expected-request-hash", case.request_hash,
        "--idempotency-key", "source-reference-integration:" + case.operation_id]
    assert main(recover) == 0
    execution = json.loads(capsys.readouterr().out)
    assert execution["status"] == "completed"
    assert main(recover) == 0
    assert json.loads(capsys.readouterr().out)["execution_id"] == execution["execution_id"]

    expected = deepcopy(case.raw_body)
    expected.pop("packet_id", None)
    for finding in expected["findings"]:
        finding["candidate_ids"] = [case.target_id if item == case.alias_id else item
                                    for item in finding["candidate_ids"]]
    receipt = consumed_output_receipt(db.conn, case.operation_id)
    assert receipt["result"] == expected
    assert receipt["raw_result"] == case.raw_body
    assert receipt["source_reference_interpretation"]["scope"] == "source_selection_review_only"
    assert receipt["source_reference_interpretation"]["version_not_established"] is True
    assert core.approved_sources(db.conn) is None
    pending = core.unpublished_output(db.conn, "core_sources_review", case.packet)
    assert pending["call_id"] == case.operation_id and pending["model_calls_required"] == 0
    assert pending["result"] == expected

    with execution_scope(db, kind="source-review-reference-consumer", config=case.config, budget_microusd=0):
        consumer = start_job(db, kind=core.ROLES["core_sources_review"], phase="topic_core",
            payload={"recovery_of": case.original_job})
        with job_scope(db, consumer):
            operations = OperationService(db.conn)
            with transaction(db.conn):
                operations._binding(operations.get(case.operation_id), consumer, publish=True)
            changed = deepcopy(expected)
            changed["findings"][0]["reason"] += " A different scientific opinion."
            with pytest.raises(FrameworkError) as rejected:
                core.record_output(db.conn, operation="core_sources_review", packet=case.packet,
                    result=changed, job_id=consumer, call_id=case.operation_id)
            assert rejected.value.code == "topic_core_output_mismatch"
            published = core.record_output(db.conn, operation="core_sources_review", packet=case.packet,
                result=pending["result"], job_id=consumer, call_id=case.operation_id)
            assert core.record_output(db.conn, operation="core_sources_review", packet=case.packet,
                result=pending["result"], job_id=consumer, call_id=case.operation_id)["replayed"]
            finish_job(db, consumer, result=published)
    records = core.records(db.conn, kind="core_sources_review")
    assert len(records) == 1 and records[0]["call_id"] == case.operation_id
    assert records[0]["result"] == expected and records[0]["status"] == verdict
    assert (core.approved_sources(db.conn) is not None) == (verdict == "accepted")
    assert core.approved_set(db.conn) is None  # Source review does not qualify technical atoms.
    assert consumed_output_receipt(db.conn, case.operation_id)["result"] == expected
    assert case.sends == sends
    assert original_evidence(case) == original
