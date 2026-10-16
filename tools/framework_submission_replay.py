"""Offline read-only replay of historically rejected model submissions.

Zero writes, zero network, zero model calls. The workspace is opened through a
read-only ``Workspace`` subclass (``file:...?mode=ro&immutable=1`` plus
``PRAGMA query_only=ON`` and a refusing ``transaction``), every blob is checked
against its recorded size and sha256 before use, and no capability that writes
(``submit``/``put``/``decide``/``report_failure``) is called. ``verify_source_version``
is deliberately not used: a run frozen under an older source identity can still be
re-judged by today's gates, and ``runs.source_version`` is only recorded next to the
current ``source_version()``.

Each case reports the historical failure code, the code today's source would raise,
the gate that stopped it, and the complete diagnostics. The report carries
``report_sha256`` sealing every other field.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ScienceDraft
from edara.framework.domain.science_output import validate_draft
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.storage.blobs import canonical
from edara.framework.storage.format_repair import scientific_object
from edara.framework.storage.review_diagnostics import diagnose, require_request_sources
from edara.framework.storage.source_review_feedback import SHAPE_CODES, SOURCE_CODES, _original, _reply, _shape
from edara.framework.storage.synthesis_feedback import _extract_original, _synthesis_original
from edara.framework.storage.workspace import Workspace
from edara.framework.version import source_version

SCHEMA = "edara.historical-submission-replay/v1"
SYNTHESIS_CODES = {"unreviewed_evidence"}
REPLAY_CODES = tuple(sorted(SOURCE_CODES | SHAPE_CODES | SYNTHESIS_CODES))
# ScienceDraft work kinds: the science worker's response gate and shape contract
# cover exactly these. Proposal, policy, report and study rounds have their own
# contracts and are reported without a re-judgment.
REPLAY_WORK_KINDS = {"review", "extract", "synthesize", "acquire", "resolve_gap"}

# The gate each rejection code stops at. Nothing here grants a retry or a verdict.
GATES = {
    "invalid_model_output": "draft_shape",
    "review_shape": "draft_shape",
    "scope_violation": "draft_shape",
    "unauthorized": "role_boundary",
    "scientific_change_in_format_repair": "format_repair",
    "format_repair_ineligible": "format_repair",
    "format_repair_exhausted": "format_repair",
    "unbound_package": "request_delivery",
    "unread_artifact": "request_delivery",
    "unread_source": "request_delivery",
    "review_scope": "submission_scope",
    "review_coverage": "review_coverage",
    "review_source_declaration": "source_declaration",
    "uncertain_source": "source_quality",
    "unreviewed_evidence": "evidence_adoption",
    "unbound_source": "submission_binding",
}


def gate_of(code):
    return GATES.get(code, "other") if code else None


class ReadOnlyWorkspace(Workspace):
    """A v6 workspace with no reachable write path."""

    def open_connection(self):
        db = sqlite3.connect((self.root / "application.sqlite").as_uri() + "?mode=ro&immutable=1",
                             uri=True, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db

    @contextlib.contextmanager
    def connection(self):
        db = self.open_connection()
        try:
            yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def transaction(self):
        raise FrameworkError("read_only", "Historical submission replay never opens a write transaction")
        yield  # pragma: no cover - a generator holds a yield to become a context manager


def file_digest(path):
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 22), b""):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def read_blob(repo, ref):
    """Read one immutable blob only after its recorded size and sha256 hold."""
    if ref.run_id != repo.run_id:
        raise FrameworkError("unauthorized", "Blob belongs to another run")
    raw = (repo.root / "blobs" / (ref.sha256 + ".json")).read_bytes()
    if len(raw) != ref.size_bytes or hashlib.sha256(raw).hexdigest() != ref.sha256:
        raise FrameworkError("corrupt_state", "Immutable blob failed its content check")
    return raw, json.loads(raw)


def provider_body(repo, db, operation_id):
    """The exact provider HTTP body captured for one operation, when it was captured."""
    row = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (operation_id,)).fetchone()
    if row is None:
        return None
    ref = ScopedBlob.model_validate_json(row[0])
    _, value = read_blob(repo, ref)
    body = base64.b64decode(value["body_base64"], validate=True)
    return {"raw_response_ref": ref.model_dump(mode="json"), "raw_response_blob_sha256": ref.sha256,
            "status_code": value["status_code"], "body_bytes": len(body),
            "body_sha256": hashlib.sha256(body).hexdigest()}


def historical_diagnostics(message):
    """The diagnostic list the recorded failure message already carries, if any."""
    _, separator, tail = message.partition(": ")
    if not separator or not tail.lstrip().startswith("["):
        return None
    try:
        value = json.loads(tail)
    except ValueError:
        return None
    return value if isinstance(value, list) else None


def draft_parse(payload):
    try:
        return ScienceDraft.model_validate(payload), True
    except (ValueError, TypeError):
        return None, False


def verdict(code, gate, diagnostics=(), *, parses=False, kind=None, notes=(), status="judged"):
    return {"code": code, "gate": gate, "draft_parses": parses, "draft_kind": kind,
            "diagnostics": list(diagnostics), "notes": list(notes), "status": status}


def draft_gate(payload, task, package):
    """Today's typed-draft contract for one submission payload, or None when it holds."""
    _, parses = draft_parse(payload)
    try:
        validated = validate_draft(payload, task, material_coverage=bool(package.material_coverage),
                                   eligible_evidence_ids=package.eligible_evidence_ids)
    except FrameworkError as error:
        if error.code == "invalid_model_output" and package.acquisition_intent is not None:
            return None  # BoundReport hands back a recorded ToolMessage; no failure is recorded here.
        return verdict(error.code, gate_of(error.code), parses=parses, notes=[str(error)])
    return verdict(None, None, parses=True, kind=validated.kind)


def judge_review(repo, db, task, package, payload, response_row):
    """Re-run today's source-review gate: shape, delivery, then the exact diagnostics."""
    if payload is None:
        return verdict("invalid_model_output", "response_parse",
                       notes=["The saved response holds no complete review submission object."])
    draft, parses = draft_parse(payload)
    try:
        shape = _shape(repo, db, task, package, payload)
    except FrameworkError as error:
        return verdict(error.code, gate_of(error.code), parses=parses, notes=[str(error)])
    if shape is None:
        return verdict("review_scope", "submission_scope", parses=parses,
                       notes=["The payload declares an object or span outside the original package grant; "
                              "today's _shape refuses to read it as structural rework."])
    if shape:
        return verdict(shape[0].code, "draft_shape", parses=parses,
                       diagnostics=[item.model_dump(mode="json") for item in shape],
                       notes=["Today's structural validation still rejects this payload before any judgment."])
    if draft.kind != "review":
        return verdict("unauthorized", "role_boundary", parses=True, kind=draft.kind,
                       notes=["The saved draft kind is not the authorized 'review'."])
    try:
        require_request_sources(repo, package, response_row)
    except FrameworkError as error:
        return verdict(error.code, gate_of(error.code), parses=True, kind=draft.kind, notes=[str(error)])
    try:
        defects = diagnose(repo, db, task, package, draft)
    except FrameworkError as error:
        return verdict(error.code, gate_of(error.code), parses=True, kind=draft.kind, notes=[str(error)])
    if not defects:
        return verdict(None, None, parses=True, kind=draft.kind,
                       notes=["Today's gate would commit this saved submission as a recorded review."])
    return verdict(defects[0].code, gate_of(defects[0].code), parses=True, kind=draft.kind,
                   diagnostics=[item.model_dump(mode="json") for item in defects],
                   notes=["First diagnostic in today's order, the code require_valid raises."])


def judge_shape(payload, task, package):
    """Today's shape gate for author work kinds, without the adoption lineage."""
    if payload is None:
        return verdict("invalid_model_output", "response_parse",
                       notes=["The saved response holds no complete submission object."])
    outcome = draft_gate(payload, task, package)
    if outcome is None:
        outcome = verdict(None, "worker_response", status="no_submission",
                          notes=["An incomplete acquisition report is returned to the worker as a recorded tool "
                                 "message instead of a failure, so nothing was recorded here."])
    if outcome["code"] is None and outcome["status"] == "judged":
        outcome["notes"].append("Today's shape gate accepts this payload; the adoption lineage is only "
                                "replayed when a saved correction binding is found.")
    return outcome


def submission_payload(repo, row, work_kind, message=None):
    """Today's own reading of one saved response. Nothing is repaired or invented here."""
    if work_kind == "review":
        return _reply(repo, row), "source_review_feedback._reply", None
    try:
        return scientific_object(message if message is not None else saved_message(repo, row)), \
            "format_repair.scientific_object", None
    except FrameworkError as error:
        return None, "format_repair.scientific_object", error


def saved_message(repo, row):
    """The saved assistant message of one operation, rebuilt without any model call."""
    from langchain_core.messages import messages_from_dict
    _, value = read_blob(repo, ScopedBlob.model_validate_json(row["response_ref"]))
    return messages_from_dict([value])[0]


def response_gate(repo, db, task, message):
    """Today's response gate for one saved message, replayed without its writes.

    This mirrors runtime.science.validate_batch and format_repair.repair only where
    no write is needed: a saved message that is not one complete authorized draft
    either fails here, or the format-correction lane preserves that same code. A
    well-formed local read batch is returned as ``no_submission`` because admitting
    it records tool identities, which a read-only replay must not do.
    """
    from edara.framework.storage.readonly_tools import LOCAL_READ_INPUTS, authorize_read
    calls = list(message.tool_calls)
    if message.invalid_tool_calls or not calls:
        return verdict("invalid_model_output", "worker_response",
                       notes=["A science worker must return valid typed tool calls."])
    if len(calls) > 1:
        from edara.framework.runtime.science import TOOL_INPUTS
        names = {call["name"] for call in calls}
        if (message.response_metadata.get("response_protocol") != "single_action_json/v1"
                and names <= LOCAL_READ_INPUTS.keys() and names <= TOOL_INPUTS.keys()):
            return verdict(None, "worker_response", status="no_submission",
                           notes=["The saved response is one well-formed local read batch. Today's gate admits "
                                  "it by recording tool identities, which this replay does not do, so no "
                                  "submission code can be derived offline."])
        return verdict("invalid_model_output", "worker_response",
                       notes=["Only local reads may be batched; every other tool requires exactly one call. "
                              "The format-correction lane preserves this code."])
    call = calls[0]
    if not call.get("id"):
        return verdict("invalid_model_output", "worker_response",
                       notes=["A tool call requires a stable identity."])
    if call["name"] != "ScienceDraft":
        try:
            if call["name"] in LOCAL_READ_INPUTS:
                authorize_read(repo, db, task, call["name"], call["args"])
            else:
                from edara.framework.runtime.science import authorize
                authorize(task, repo, call["name"], call["args"])
        except FrameworkError as error:
            return verdict(error.code, gate_of(error.code), notes=[str(error)])
        return verdict(None, "worker_response", status="no_submission",
                       notes=["The saved response is the authorized tool call " + repr(call["name"])
                              + ", not a submission, so no submission code can be derived offline."])
    package = repo.package(task)
    return draft_gate(call["args"], task, package)


def resolve_feedback(repo, db, task):
    """Today's saved-correction resolver for one failed task, when the defect is bound."""
    if task.work_kind == "review":
        return _original(repo, db, task.task_id), "source_review_feedback._original"
    if task.work_kind == "synthesize":
        return _synthesis_original(repo, db, task.task_id), "synthesis_feedback._synthesis_original"
    if task.work_kind == "extract":
        return _extract_original(repo, db, task.task_id), "synthesis_feedback._extract_original"
    return None, None


def replayed_feedback(feedback):
    """The judgment today's resolver already derived from the saved submission."""
    diagnostics = [item.model_dump(mode="json") for item in getattr(feedback, "diagnostics", ())]
    if not diagnostics and feedback.work_kind == "extract":
        diagnostics = list(feedback.field_errors)
    if not diagnostics and feedback.work_kind == "synthesize":
        diagnostics = [{"artifact_id": key, "code": "unreviewed_evidence"}
                       for key in feedback.ineligible_artifact_ids]
    code = feedback.code
    notes = ["Re-judged by " + type(feedback).__name__ + " with today's source gates."]
    if getattr(feedback, "category", None):
        notes.append("Feedback category " + repr(feedback.category) + ".")
    return verdict(code, gate_of(code), diagnostics=diagnostics, notes=notes)


def candidate_operations(repo, db, task_id):
    """Saved responses a recorded failure may refer to, excluding format corrections."""
    repairs = {row["operation_id"] for row in db.execute(
        "SELECT operation_id FROM format_repairs WHERE run_id=? AND task_id=?", (repo.run_id, task_id))}
    rows = [row for row in db.execute(
        "SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' AND phase='received' "
        "AND response_ref IS NOT NULL ORDER BY rowid", (repo.run_id, task_id))
        if row["operation_id"] not in repairs]
    if not rows:
        return [], "No saved model response without a format correction is available."
    if len(rows) == 1:
        return rows, None
    return rows, ("A recorded failure can refer to any of several saved responses: "
                  + repr([row["operation_id"] for row in rows]))


def judge_row(repo, db, task, package, row):
    """Today's own reading and re-judgment of one saved response."""
    message = saved_message(repo, row)
    payload, extraction, error = submission_payload(repo, row, task.work_kind, message)
    gate = response_gate(repo, db, task, message)
    if gate is not None:
        return payload, extraction, gate
    if payload is None and error is not None:
        return payload, extraction, verdict(error.code, gate_of(error.code), notes=[str(error)])
    if task.work_kind == "review":
        return payload, extraction, judge_review(repo, db, task, package, payload, row)
    return payload, extraction, judge_shape(payload, task, package)


def replay_case(workspace, repos, entry, current):
    run_id, task_id, historical = entry["run_id"], entry["task_id"], entry["code"]
    case = {"run_id": run_id, "run_index": entry["run_index"], "task_id": task_id, "operation_id": None,
            "role": entry["role"], "work_kind": entry["work_kind"], "target_id": entry["target_id"],
            "resolver": None, "extraction": None, "replay_status": "not_replayable",
            "response_ref": None, "response_blob_sha256": None, "response_blob_bytes": None,
            "response_blob_verified": False, "raw_response_ref": None, "provider_body_sha256": None,
            "provider_body_bytes": None, "payload_sha256": None, "payload_bytes": None,
            "draft_parses": False, "draft_kind": None,
            "historical_failure_code": historical, "historical_failure_message": entry["message"],
            "historical_diagnostics": historical_diagnostics(entry["message"]),
            "replayed_code": None, "replayed_gate": None, "replayed_diagnostics": [],
            "replayed_notes": [], "stopped_gate": gate_of(historical),
            "run_source_version": entry["source_version"], "current_source_version": current,
            "source_version_differs": entry["source_version"] != current, "verdict_agrees": None,
            "case_error": None}
    try:
        repo = repos.get(run_id)
        if repo is None:
            repo = repos[run_id] = workspace.run(run_id)
        with workspace.connection() as db:
            task = repo._task(db, task_id)
            case["role"], case["work_kind"], case["target_id"] = task.role, task.work_kind, task.target_id
            package = None
            try:
                package = repo._package(db, task)
            except (FrameworkError, ValueError) as error:
                case["replayed_notes"].append("Saved package unavailable: " + str(error))
            feedback, resolver = None, None
            try:
                feedback, resolver = resolve_feedback(repo, db, task)
            except FrameworkError as error:
                case["replayed_notes"].append("Saved-correction resolver raised: " + str(error))
            payload, extraction, judged, row = None, None, None, None
            replayable = task.work_kind in REPLAY_WORK_KINDS and package is not None
            if feedback is not None:
                row = repo._operation(db, feedback.original_operation_id, task_id)
                case["resolver"] = resolver
                payload = getattr(feedback, "original_payload", None)
                if payload is None:
                    payload, extraction, _ = submission_payload(repo, row, task.work_kind)
                judged = replayed_feedback(feedback)
            else:
                rows, note = candidate_operations(repo, db, task_id)
                if note:
                    case["replayed_notes"].append(note)
                if rows and not replayable:
                    row = rows[-1]
                    payload, extraction, error = submission_payload(repo, row, task.work_kind)
                    if error is not None:
                        case["replayed_notes"].append("Extraction of the saved response: "
                                                      + error.code + ": " + str(error))
                elif rows:
                    attempts = [(row,) + judge_row(repo, db, task, package, row) for row in rows]
                    matching = [item for item in attempts if item[3]["code"] == historical]
                    row, payload, extraction, judged = matching[0] if matching else attempts[-1]
                    if len(attempts) > 1:
                        case["replayed_notes"].append(
                            "Per-response current codes: "
                            + repr([[item[0]["operation_id"], item[3]["code"]] for item in attempts]))
            if row is None:
                case["replayed_notes"].append("No saved submission response is available for this task.")
                return case
            ref = ScopedBlob.model_validate_json(row["response_ref"])
            raw, _ = read_blob(repo, ref)
            case["operation_id"] = row["operation_id"]
            case["response_ref"] = ref.model_dump(mode="json")
            case["response_blob_sha256"] = ref.sha256
            case["response_blob_bytes"] = len(raw)
            case["response_blob_verified"] = True
            body = provider_body(repo, db, row["operation_id"])
            if body is not None:
                case["raw_response_ref"] = body["raw_response_ref"]
                case["provider_body_sha256"] = body["body_sha256"]
                case["provider_body_bytes"] = body["body_bytes"]
            case["extraction"] = extraction
            if judged is not None and case["resolver"] is None:
                case["resolver"] = ("direct_review_replay" if task.work_kind == "review"
                                    else "direct_shape_replay")
            if payload is not None:
                encoded = canonical(payload)
                case["payload_sha256"], case["payload_bytes"] = hashlib.sha256(encoded).hexdigest(), len(encoded)
            if not replayable:
                if package is None:
                    case["replayed_notes"].append("The saved package is unavailable today, so no re-judgment "
                                                  "is attempted; only the historical code is reported.")
                else:
                    case["replayed_notes"].append("Work kind " + repr(task.work_kind) + " has no submission "
                                                  "re-judgment path in the current source; only the historical "
                                                  "code is reported.")
                return case
            case["replay_status"] = judged["status"]
            case["replayed_code"] = judged["code"]
            case["replayed_gate"] = judged["gate"]
            case["replayed_diagnostics"] = judged["diagnostics"]
            case["replayed_notes"].extend(judged["notes"])
            case["draft_parses"] = judged["draft_parses"]
            case["draft_kind"] = judged["draft_kind"]
            case["verdict_agrees"] = judged["code"] == historical if judged["status"] == "judged" else None
    except (FrameworkError, ValueError, KeyError) as error:
        case["case_error"] = type(error).__name__ + ": " + str(error)
    return case


def selection(workspace, run_id, task_id):
    """Failure rows whose code belongs to the source-review, shape or synthesis lanes."""
    with workspace.connection() as db:
        if run_id and not db.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone():
            raise FrameworkError("invalid_run", "Run does not belong to this workspace: " + str(run_id))
        rows = [dict(row) for row in db.execute(
            "SELECT f.run_id,f.task_id,f.code,f.message,r.source_version,"
            "(SELECT COUNT(*) FROM runs r2 WHERE r2.rowid<=r.rowid) AS run_index,"
            "json_extract(t.data,'$.role') AS role, json_extract(t.data,'$.work_kind') AS work_kind,"
            "json_extract(t.data,'$.target_id') AS target_id "
            "FROM failures f JOIN tasks t ON t.run_id=f.run_id AND t.task_id=f.task_id "
            "JOIN runs r ON r.run_id=f.run_id ORDER BY run_index, f.task_id")]
        scanned = db.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
    return [row for row in rows if row["code"] in REPLAY_CODES
            and (not run_id or row["run_id"] == run_id) and (not task_id or row["task_id"] == task_id)], scanned


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", type=Path, required=True,
                        help="v6 workspace directory holding application.sqlite; opened read-only")
    parser.add_argument("--output", type=Path, default=None,
                        help="JSON report path; defaults to a fresh file under the system temp directory")
    parser.add_argument("--run-id", default=None, help="restrict the scan to one run")
    parser.add_argument("--task-id", default=None,
                        help="restrict the scan to one task; its 32-hex run prefix supplies the run")
    args = parser.parse_args(argv)
    run_id, task_id = args.run_id, args.task_id
    prefix = (task_id or "").split(":", 1)[0]
    if task_id and not run_id and len(prefix) == 32 and all(key in "0123456789abcdef" for key in prefix):
        run_id = prefix
    if args.output is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        output = Path(tempfile.gettempdir()) / "edara-submission-replay" / ("submission-replay-" + stamp + ".json")
    else:
        output = args.output
    database = args.workspace / "application.sqlite"
    size_before, sha_before = file_digest(database)
    workspace = ReadOnlyWorkspace(args.workspace)
    current = source_version()
    entries, scanned = selection(workspace, run_id, task_id)
    repos, cases = {}, []
    for entry in entries:
        cases.append(replay_case(workspace, repos, entry, current))
    size_after, sha_after = file_digest(database)
    replay_states = {state: sum(1 for case in cases if case["replay_status"] == state)
                     for state in ("judged", "no_submission", "not_replayable")}
    wal = database.parent / (database.name + "-wal")
    report = {
        "schema_version": SCHEMA,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "workspace": {"root": str(workspace.root), "database": str(database),
                      "schema": workspace.identity["schema_version"], "mode": workspace.identity["mode"],
                      "workspace_id": workspace.identity["workspace_id"]},
        "replay_contract": {
            "access": "sqlite3.connect(file:<database>?mode=ro&immutable=1, uri=True) over a read-only "
                      "Workspace subclass with PRAGMA query_only=ON and a refusing transaction()",
            "writes": 0, "model_calls": 0, "network_calls": 0,
            "not_called": ["submit", "put", "decide", "report_failure", "verify_source_version", "transaction"],
            "blob_binding": "every blob is checked against its recorded size_bytes and sha256 before use",
            "resolvers": ["source_review_feedback._original/_shape/_reply",
                          "synthesis_feedback._synthesis_original/_extract_original",
                          "review_diagnostics.diagnose/require_request_sources",
                          "format_repair.scientific_object", "domain.science_output.validate_draft"],
            "verdict_agrees": "true when today's first stopping code equals the recorded failure code; the "
                              "recorded code can come from a later lane (format correction, correction "
                              "lineages), so a difference is a signal to read that case, not by itself a "
                              "behavior change",
            "gate_map": GATES},
        "database_integrity": {
            "path": str(database), "size_bytes_before": size_before, "sha256_before": sha_before,
            "size_bytes_after": size_after, "sha256_after": sha_after,
            "unchanged": size_before == size_after and sha_before == sha_after,
            "wal_bytes": wal.stat().st_size if wal.exists() else 0},
        "selection": {"run_id": run_id, "task_id": task_id, "replay_codes": list(REPLAY_CODES),
                      "scanned_failure_rows": scanned, "matched_failure_rows": len(cases),
                      "note": "selection is by failure code; run_index is the 1-based position of the run in "
                              "this workspace, the project's attempt numbering"},
        "current_source_version": current,
        "counts": {"cases": len(cases), **replay_states,
                   "agrees": sum(1 for case in cases if case["verdict_agrees"] is True),
                   "disagrees": sum(1 for case in cases if case["verdict_agrees"] is False),
                   "undetermined": sum(1 for case in cases if case["verdict_agrees"] is None),
                   "case_errors": sum(1 for case in cases if case["case_error"]),
                   "source_version_differs": sum(1 for case in cases if case["source_version_differs"])},
        "cases": cases,
    }
    report["report_sha256"] = hashlib.sha256(canonical(report)).hexdigest()
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(canonical(report))
    except OSError as error:
        print("Cannot write " + str(output) + ": " + str(error) + "; pass --output with a writable path",
              file=sys.stderr)
        return 2
    print(json.dumps({"schema_version": SCHEMA, "output": str(output),
                      "report_sha256": report["report_sha256"],
                      "database_unchanged": report["database_integrity"]["unchanged"],
                      "model_calls": 0, "cases": len(cases),
                      "verdicts": {case["task_id"]: [case["historical_failure_code"], case["replayed_code"]]
                                   for case in cases}}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
