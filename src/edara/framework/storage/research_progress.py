"""Append-only scientific work admission alongside the unchanged v6 base tables.

Only explicit new Proposal creation installs this extension. Identity and progress
do not depend on run IDs, artifact labels, review prose or the number of revisions.
Money, model/tool allowances and uncertain requests remain owned by their ledgers.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
import stat

from ..domain.contracts import FrameworkError
from ..domain.failures import engineering_failure_category
from .science_sources import digest
from .workspace import dump


VERSION = "edara.research-progress/v1"
KEY = "extension:research-progress"
DDL = (
    "CREATE TABLE IF NOT EXISTS research_lineages(lineage_id TEXT PRIMARY KEY, "
    "campaign_id TEXT NOT NULL REFERENCES campaigns,target_id TEXT NOT NULL,problem_hash TEXT NOT NULL,"
    "version TEXT NOT NULL,UNIQUE(campaign_id,target_id))",
    "CREATE TABLE IF NOT EXISTS research_run_bindings(run_id TEXT NOT NULL REFERENCES runs,target_id TEXT NOT NULL,"
    "lineage_id TEXT NOT NULL REFERENCES research_lineages,binding_kind TEXT NOT NULL "
    "CHECK(binding_kind IN ('historical','current')),predecessor_run_id TEXT REFERENCES runs,PRIMARY KEY(run_id,target_id))",
    "CREATE TABLE IF NOT EXISTS research_revisions(run_id TEXT NOT NULL,task_id TEXT NOT NULL,"
    "lineage_id TEXT NOT NULL REFERENCES research_lineages,kind TEXT NOT NULL,fingerprint TEXT NOT NULL,"
    "admission TEXT NOT NULL,result TEXT,PRIMARY KEY(run_id,task_id),UNIQUE(lineage_id,fingerprint),"
    "FOREIGN KEY(run_id,task_id) REFERENCES tasks)",
    "CREATE TABLE IF NOT EXISTS research_synthesis_corrections(lineage_id TEXT NOT NULL REFERENCES research_lineages,"
    "defect_key TEXT NOT NULL,run_id TEXT NOT NULL,task_id TEXT NOT NULL,original_task_id TEXT NOT NULL,"
    "PRIMARY KEY(lineage_id,defect_key),FOREIGN KEY(run_id,task_id) REFERENCES tasks)",
)


def installed(db):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (KEY,)).fetchone()
    if row is not None and row[0] != VERSION:
        raise FrameworkError("unsupported_progress", "Research progress extension version differs")
    return row is not None


def install(db):
    """Called in the explicit new-run transaction; never by read/status paths."""
    installed(db)
    for statement in DDL:
        db.execute(statement)
    db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (KEY, VERSION))
    db.execute("INSERT OR IGNORE INTO metadata VALUES ('extension:synthesis-correction','edara.synthesis-correction/v1')")
    db.execute("INSERT OR IGNORE INTO metadata VALUES ('extension:author-correction','edara.author-correction/v1')")


def failed_control_predecessor(workspace, db, run_id):
    """Read-only proof for the observed, settled root-Policy truncation case.

    No run state, response, bill or checkpoint is changed. The explicit bind
    separately checks that the old controller no longer owns its run lock.
    """
    from .proposal_repository import ProposalRepository
    from ..domain.live import PreparedModelCall, RawModelResponse, Metering
    from ..domain.workspace import ScopedBlob
    from ..providers.live import parse_response, verify_prepared_call, _canonical, _json
    from .live_binding import config_for
    from .source_review_feedback import states as source_states
    from .synthesis_feedback import states as author_states

    if not installed(db) or not db.execute(
            "SELECT 1 FROM research_run_bindings WHERE run_id=? AND binding_kind='current'", (run_id,)).fetchone():
        return None
    prior = ProposalRepository(workspace, run_id, verify=False)
    info = prior._info(db)
    if not info["paused"] or info["stopped"]:
        return None
    root = prior._task(db, run_id + ":policy")
    if root.role != "policy" or root.parent_task_id is not None:
        return None
    failures = {row["task_id"]: row["code"] for row in db.execute("SELECT task_id,code FROM failures WHERE run_id=?", (run_id,))}
    if failures.get(root.task_id) != "model_output_truncated":
        return None
    handled = set()
    for row in db.execute("SELECT target_id FROM questions WHERE run_id=?", (run_id,)):
        for state in (*source_states(prior, db, row[0]), *author_states(prior, db, row[0])):
            if state["status"] == "handled":
                handled.add(state["original_task_id"])
    if set(failures) - handled != {root.task_id}:
        return None
    tasks = [json.loads(row[0]) for row in db.execute("SELECT data FROM tasks WHERE run_id=?", (run_id,))]
    completed = {row[0] for row in db.execute("SELECT task_id FROM commits WHERE run_id=?", (run_id,))}
    if any(task["task_id"] != root.task_id and (task["role"] == "policy" or task["task_id"] not in completed | handled) for task in tasks):
        return None
    if db.execute("SELECT 1 FROM operations WHERE run_id=? AND (phase NOT IN ('received','not_sent') "
            "OR hold<>0 OR slot_active<>0 OR (phase='received' AND cost IS NULL))", (run_id,)).fetchone():
        return None
    if db.execute("SELECT 1 FROM attempts a JOIN operations o USING(operation_id) WHERE o.run_id=? "
                  "AND a.phase NOT IN ('received','not_sent')", (run_id,)).fetchone():
        return None
    for table in ("jobs", "study_jobs"):
        if any(json.loads(row[0]).get("status") not in {"succeeded", "failed", "cancelled"}
               for row in db.execute(f"SELECT observation FROM {table} WHERE run_id=?", (run_id,))):
            return None
    operation = db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' ORDER BY rowid DESC LIMIT 1",
                            (run_id, root.task_id)).fetchone()
    if (operation is None or operation["phase"] != "received" or operation["response_ref"] is not None
            or operation["send_count"] < 1 or operation["campaign_id"] != info["campaign_id"]
            or db.execute("SELECT 1 FROM consumption WHERE operation_id=?", (operation["operation_id"],)).fetchone()):
        return None
    raw_row = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (operation["operation_id"],)).fetchone()
    meter_row = db.execute("SELECT data FROM operation_metering WHERE operation_id=?", (operation["operation_id"],)).fetchone()
    if raw_row is None or meter_row is None:
        return None
    try:
        request = prior.blobs.get(ScopedBlob.model_validate_json(operation["request_ref"]))
        raw = RawModelResponse.model_validate(prior.blobs.get(ScopedBlob.model_validate_json(raw_row[0])))
        prepared = PreparedModelCall.model_validate(request["prepared_call"])
        meter = Metering.model_validate_json(meter_row[0])
        humans = [message["data"]["content"] for message in request.get("messages", ()) if message.get("type") == "human"]
        observation = _json(humans[0]) if len(humans) == 1 else {}
        wire = base64.b64decode(prepared.wire_base64, validate=True)
        if (not isinstance(observation, dict) or not isinstance(observation.get("observation"), dict)
                or observation.get("role") != "policy" or observation.get("goal") != root.goal
                or observation.get("observation", {}).get("run_id") != run_id
                or prepared.account_id != operation["account_id"] or prepared.rate_group != operation["rate_group"]
                or operation["account_id"] != root.account_id or operation["rate_group"] != root.rate_group
                or prepared.quote.model_dump(mode="json") != json.loads(operation["quote"])
                or raw.request_fingerprint != prepared.request_fingerprint or wire != _canonical(prepared.body)
                or meter.status != "metered" or meter.cost_microusd != operation["cost"]
                or meter.pricing_version != prepared.quote.pricing_version):
            return None
        config = config_for(prior, db)
        if workspace.identity["mode"] == "live" and config is None:
            return None
        if config is not None:
            profile = config.models["policy"]
            from langchain_core.messages import messages_from_dict
            if profile.capacity_policy and not isinstance(request.get("capacity_parameters"), dict):
                return None
            verify_prepared_call(profile, prepared, messages=messages_from_dict(request["messages"]),
                tools=request.get("tools", []), parameters=request.get("capacity_parameters"))
            if request.get("model_identity") != f"edara-live:{profile.profile_id}:{profile.model}":
                return None
    except (KeyError, TypeError, ValueError, AttributeError, FrameworkError):
        return None
    try:
        parse_response(raw, prepared=prepared)
    except FrameworkError as error:
        if error.code != "model_output_truncated":
            return None
    else:
        return None
    return {"schema_version": "edara.failed-control-predecessor/v1", "predecessor_run_id": run_id,
        "source_version": info["source_version"], "root_task_id": root.task_id, "failure_code": failures[root.task_id],
        "failed_operation_id": operation["operation_id"], "request_ref": json.loads(operation["request_ref"]),
        "raw_response_ref": json.loads(raw_row[0]), "request_fingerprint": prepared.request_fingerprint,
        "metering": json.loads(meter_row[0]), "cost_microusd": operation["cost"], "send_count": operation["send_count"],
        "handled_failure_task_ids": sorted(set(failures) & handled), "completed_child_task_ids": sorted(completed - {root.task_id})}


def settled_engineering_predecessor(workspace, db, run_id):
    """Read-only proof that a settled paused engineering failure may hand off.

    This covers paused root-Policy engineering failures that are not the
    observed truncation case.  It never changes the failed run; the successor's
    explicit binding transaction marks the old run historical.
    """

    from .proposal_repository import ProposalRepository
    from .source_review_feedback import states as source_states
    from .synthesis_feedback import states as author_states

    if not installed(db) or not db.execute(
            "SELECT 1 FROM research_run_bindings WHERE run_id=? AND binding_kind='current'", (run_id,)).fetchone():
        return None
    prior = ProposalRepository(workspace, run_id, verify=False)
    info = prior._info(db)
    if not info["paused"] or info["stopped"]:
        return None
    root = prior._task(db, run_id + ":policy")
    if root.role != "policy" or root.parent_task_id is not None:
        return None
    failures = {row["task_id"]: row["code"] for row in db.execute("SELECT task_id,code FROM failures WHERE run_id=?", (run_id,))}
    failure_code = failures.get(root.task_id)
    if failure_code == "model_output_truncated":
        # The truncation case has a stronger raw-response/metering proof; never
        # fall back to the broader settled-engineering path.
        return None
    category = engineering_failure_category(failure_code)
    if category is None:
        return None
    handled = set()
    for row in db.execute("SELECT target_id FROM questions WHERE run_id=?", (run_id,)):
        for state in (*source_states(prior, db, row[0]), *author_states(prior, db, row[0])):
            if state["status"] == "handled":
                handled.add(state["original_task_id"])
    if set(failures) - handled != {root.task_id}:
        return None
    if db.execute("SELECT 1 FROM operations WHERE run_id=? AND (phase NOT IN ('received','not_sent') "
            "OR hold<>0 OR slot_active<>0 OR (phase='received' AND cost IS NULL))", (run_id,)).fetchone():
        return None
    if db.execute("SELECT 1 FROM operations WHERE run_id=? AND phase='outcome_unknown'", (run_id,)).fetchone():
        return None
    if db.execute("SELECT 1 FROM attempts a JOIN operations o USING(operation_id) WHERE o.run_id=? "
            "AND a.phase NOT IN ('received','not_sent')", (run_id,)).fetchone():
        return None
    for table in ("jobs", "study_jobs"):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        if any(json.loads(row[0]).get("status") not in {"succeeded", "failed", "cancelled"}
               for row in db.execute(f"SELECT observation FROM {table} WHERE run_id=?", (run_id,))):
            return None
    observation = prior.observe()
    if observation.pending_task_ids:
        return None
    completed = {row[0] for row in db.execute("SELECT task_id FROM commits WHERE run_id=?", (run_id,))}
    return {"schema_version": "edara.settled-control-predecessor/v1", "kind": "engineering",
            "predecessor_run_id": run_id, "source_version": info["source_version"], "root_task_id": root.task_id,
            "failure_code": failure_code, "engineering_category": category,
            "handled_failure_task_ids": sorted(set(failures) & handled),
            "completed_child_task_ids": sorted(completed - {root.task_id}), "pending_task_ids": []}


@contextmanager
def _existing_owner_lock(workspace, run_id):
    """Probe/hold the original OS lock without creating or writing its file."""
    path = workspace.root / "runs" / run_id / "owner.lock"
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400 or info.st_size == 0):
            raise OSError("Original owner lock is absent or not a regular nonempty file")
        handle = path.open("rb", buffering=0)
    except OSError as error:
        raise FrameworkError("research_predecessor_unavailable", "The predecessor lacks an inspectable original owner lock") from error
    locked = False
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as error:
            raise FrameworkError("run_owned", "The predecessor is still owned by another process") from error
        yield
    finally:
        if locked:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _confirmed_transport_wait(workspace, db, row, request, saved_task):
    """A recorded pre-HTTP connect failure, not an ordinary pause or free retry."""
    from langchain_core.messages import messages_from_dict
    from ..domain.live import LiveRunConfig, PreparedModelCall
    from ..domain.workspace import Task
    from ..providers.live import verify_prepared_call
    from .live_binding import select_profile
    from .resources import confirmed_unsent_diagnostic

    diagnostic = confirmed_unsent_diagnostic(row["diagnostic"])
    if (workspace.identity["mode"] != "live" or row["phase"] != "not_sent" or
            row["kind"] not in {"model", "summary"} or row["send_count"] < 1 or diagnostic is None or
            saved_task.get("work_kind") == "external_evaluation"):
        return None
    latest = db.execute("SELECT operation_id FROM operations WHERE run_id=? AND task_id=? ORDER BY rowid DESC LIMIT 1",
                        (row["run_id"], row["task_id"])).fetchone()
    if latest is None or latest[0] != row["operation_id"]:
        return None
    attempt = db.execute("SELECT number,phase,diagnostic FROM attempts WHERE operation_id=? ORDER BY number DESC LIMIT 1",
                         (row["operation_id"],)).fetchone()
    if (attempt is None or attempt["number"] != row["send_count"] or attempt["phase"] != "not_sent" or
            attempt["diagnostic"] != row["diagnostic"] or
            db.execute("SELECT 1 FROM operation_metering WHERE operation_id=?", (row["operation_id"],)).fetchone()):
        raise FrameworkError("research_predecessor_unavailable", "Unsent transport proof differs from its original attempt")
    retry = diagnostic.get("confirmed_unsent_recovery")
    if retry is not None and retry["failed_send_count"] != row["send_count"]:
        raise FrameworkError("research_predecessor_unavailable", "Unsent recovery metadata belongs to a different attempt")
    try:
        config_row = db.execute("SELECT data FROM live_configs WHERE run_id=?", (row["run_id"],)).fetchone()
        if config_row is None or request.get("task") != saved_task or request.get("provider_mode") != "live":
            raise ValueError("No exact frozen live task request")
        config = LiveRunConfig.model_validate_json(config_row[0])
        task = Task.model_validate(saved_task)
        purpose, profile = select_profile(config, task, request.get("model_identity"))
        prepared = PreparedModelCall.model_validate(request["prepared_call"])
        if (request.get("purpose") != purpose or (row["kind"] == "summary") != (purpose == "summary") or
                prepared.quote.model_dump(mode="json") != json.loads(row["quote"]) or
                prepared.account_id != row["account_id"] or prepared.rate_group != row["rate_group"]):
            raise ValueError("Prepared transport request has different authority or price")
        verify_prepared_call(profile, prepared, messages=messages_from_dict(request["messages"]),
                             tools=request["tools"], parameters=request.get("capacity_parameters"))
    except (KeyError, TypeError, ValueError, FrameworkError) as error:
        raise FrameworkError("research_predecessor_unavailable", "Unsent transport request lacks its exact frozen binding") from error
    return {"operation_id": row["operation_id"], "task_id": row["task_id"], "code": "not_sent",
            "send_count": row["send_count"], "diagnostic": diagnostic,
            "request_fingerprint": prepared.request_fingerprint}


def _paused_branch_proof(workspace, db, run_id):
    """Freeze an explicitly selected engineering branch; preserve every fact."""
    from ..domain.live import PreparedModelCall, RawModelResponse
    from ..domain.workspace import ScopedBlob
    from .run_repository import RunBlobs
    from .blobs import check_root

    def unavailable(reason):
        raise FrameworkError("research_predecessor_unavailable", reason)

    info = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if (info is None or not info["paused"] or info["stopped"] or not installed(db) or
            not db.execute("SELECT 1 FROM research_run_bindings WHERE run_id=? AND binding_kind='current'", (run_id,)).fetchone()):
        unavailable("Explicit paused handoff requires the current paused, unfinished predecessor")
    tasks = [dict(row) for row in db.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY task_id", (run_id,))]
    task_data = {row["task_id"]: json.loads(row["data"]) for row in tasks}
    failures = [dict(row) for row in db.execute("SELECT * FROM failures WHERE run_id=? ORDER BY task_id", (run_id,))]
    if any(row["task_id"] not in task_data for row in failures):
        unavailable("Predecessor failure lost its original task binding")
    commits = {row["task_id"]: json.loads(row["data"]) for row in db.execute("SELECT task_id,data FROM commits WHERE run_id=?", (run_id,))}
    handled = set()
    for row in db.execute("SELECT t.data AS task_data,p.data AS package_data,c.data AS receipt_data FROM tasks t "
                          "JOIN commits c ON c.run_id=t.run_id AND c.task_id=t.task_id "
                          "LEFT JOIN packages p ON p.run_id=t.run_id AND p.task_id=t.task_id WHERE t.run_id=?", (run_id,)):
        if json.loads(row["receipt_data"]).get("status") != "recorded":
            continue
        successor = json.loads(row["task_data"])
        if successor.get("correction_of"):
            handled.add(successor["correction_of"])
        package = json.loads(row["package_data"]) if row["package_data"] else {}
        for name in ("submission_feedback", "author_feedback", "synthesis_feedback", "review_submission_feedback"):
            feedback = package.get(name)
            if isinstance(feedback, dict) and feedback.get("original_task_id"):
                handled.add(feedback["original_task_id"])
                handled.update(feedback.get("ancestor_task_ids", ()))
    engineering = [{"task_id": row["task_id"], "code": row["code"],
                    "category": engineering_failure_category(row["code"])} for row in failures
                   if engineering_failure_category(row["code"]) is not None
                   and row["task_id"] not in commits and row["task_id"] not in handled
                   and not next(item["cancelled"] for item in tasks if item["task_id"] == row["task_id"])]
    for table in ("jobs", "study_jobs"):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        if any(json.loads(row[0]).get("status") not in {"succeeded", "failed", "cancelled"}
               for row in db.execute(f"SELECT observation FROM {table} WHERE run_id=?", (run_id,))):
            unavailable("Predecessor still has an active or unresolved external job")
    blobs = RunBlobs(check_root(workspace.root / "runs" / run_id / "blobs"), run_id)
    operations, transport_waits = [], []
    pending_tasks = {row["task_id"] for row in tasks if not row["cancelled"] and row["task_id"] not in commits
                     and row["task_id"] not in {failure["task_id"] for failure in failures} and row["task_id"] not in handled}
    for row in db.execute("SELECT * FROM operations WHERE run_id=? ORDER BY operation_id", (run_id,)):
        if row["slot_active"] or row["phase"] in {"dispatching", "outcome_unknown"}:
            unavailable("Predecessor has an active send slot or an unresolved send outcome")
        if row["phase"] not in {"prepared", "not_sent", "received", "received_unsettled"}:
            unavailable("Predecessor operation phase is not eligible for a paused handoff")
        if row["task_id"] not in task_data or row["campaign_id"] != info["campaign_id"]:
            unavailable("Predecessor operation lost its original task or campaign binding")
        try:
            request = blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
            if request.get("task") is not None and request["task"] != task_data[row["task_id"]]:
                unavailable("Predecessor request differs from its saved task")
            raw_row = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (row["operation_id"],)).fetchone()
            raw_ref = json.loads(raw_row[0]) if raw_row else None
            if row["response_ref"]:
                blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
            if raw_ref is not None:
                raw = RawModelResponse.model_validate(blobs.get(ScopedBlob.model_validate(raw_ref)))
                prepared = PreparedModelCall.model_validate(request["prepared_call"])
                if (raw.request_fingerprint != prepared.request_fingerprint or
                        prepared.quote.model_dump(mode="json") != json.loads(row["quote"]) or
                        prepared.account_id != row["account_id"] or prepared.rate_group != row["rate_group"]):
                    unavailable("Predecessor raw response differs from its original prepared request")
                from ..providers.live import _canonical
                if base64.b64decode(prepared.wire_base64, validate=True) != _canonical(prepared.body):
                    unavailable("Predecessor saved wire does not match its prepared body")
            if row["phase"] in {"prepared", "not_sent"}:
                if row["hold"] or row["cost"] is not None or row["response_ref"] or raw_ref:
                    unavailable("An unsent predecessor operation has conflicting response or fee facts")
                if row["phase"] == "prepared" and row["send_count"]:
                    unavailable("A prepared predecessor operation already records a send")
                if row["phase"] == "not_sent" and row["task_id"] in pending_tasks:
                    transport = _confirmed_transport_wait(workspace, db, row, request, task_data[row["task_id"]])
                    if transport is not None:
                        transport_waits.append(transport)
            else:
                if row["send_count"] < 1 or not (row["response_ref"] or raw_ref):
                    unavailable("A received predecessor operation lacks its original captured response")
                if row["phase"] == "received" and (row["cost"] is None or row["hold"]):
                    unavailable("A settled predecessor operation has conflicting fee facts")
                if row["phase"] == "received_unsettled":
                    if row["cost"] is not None or row["hold"] != json.loads(row["quote"])["cost_bound_microusd"]:
                        unavailable("The unconfirmed predecessor fee must retain its original full reservation")
                    if workspace.identity["mode"] == "live" and row["kind"] in {"model", "summary"} and raw_ref is None:
                        unavailable("An unsettled live model operation requires its original raw HTTP response")
        except (KeyError, TypeError, ValueError, OSError) as error:
            raise FrameworkError("research_predecessor_unavailable", "Predecessor request or response evidence is incomplete") from error
        operations.append({key: row[key] for key in ("operation_id", "task_id", "phase", "send_count", "hold", "cost", "slot_active")}
                          | {"request_ref": json.loads(row["request_ref"]),
                             "response_ref": json.loads(row["response_ref"]) if row["response_ref"] else None,
                             "raw_response_ref": raw_ref})
    if not engineering and not transport_waits:
        unavailable("Paused handoff requires an unresolved engineering failure or a proven pending pre-HTTP connect wait")
    pending = [row["task_id"] for row in tasks if not row["cancelled"] and row["task_id"] not in commits
               and row["task_id"] not in {failure["task_id"] for failure in failures}
               and task_data[row["task_id"]]["role"] != "policy"]
    return {"schema_version": "edara.paused-branch-handoff/v1", "predecessor_run_id": run_id,
            "source_version": info["source_version"], "engineering_failures": engineering,
            **({"transport_waits": transport_waits} if transport_waits else {}),
            "owner_lock_checked": True, "pending_task_ids": pending,
            "task_rows_sha256": digest(tasks), "failure_rows_sha256": digest(failures),
            "operations": operations, "held_microusd": sum(row["hold"] for row in operations),
            "spent_microusd": sum(row["cost"] or 0 for row in operations),
            "pending_tasks_inherited": False, "original_facts_changed": False}


def predecessor_eligibility(workspace, db, predecessor_run_id=None, *, campaign_id, problem, target_id="method",
                            handoff_paused_predecessor=False, new_run_id=None, _owner_locked=False):
    """One read-only eligibility check for preparation and atomic admission."""
    if type(handoff_paused_predecessor) is not bool:
        raise FrameworkError("research_identity_conflict", "Paused handoff must be an explicit boolean")
    if handoff_paused_predecessor and predecessor_run_id is None:
        raise FrameworkError("research_predecessor_required", "Paused handoff requires an exact predecessor run")
    campaign = campaign_id
    if not db.execute("SELECT 1 FROM campaigns WHERE campaign_id=?", (campaign,)).fetchone():
        raise FrameworkError("invalid_budget", "Predecessor check requires an existing campaign")
    problem_hash = digest(problem)
    lineage = "research-" + digest([campaign, target_id])
    extension = installed(db)
    previous = db.execute("SELECT problem_hash,version FROM research_lineages WHERE lineage_id=?", (lineage,)).fetchone() if extension else None
    if previous and tuple(previous) != (problem_hash, VERSION):
        raise FrameworkError("research_identity_conflict", "A campaign research problem cannot be replaced by a new run")
    # Existing immutable runs join by their original problem, without editing
    # their goals, tasks, judgments or accounting. Active runs cannot overlap.
    rows = db.execute("SELECT g.run_id,g.data,r.paused,r.stopped FROM proposal_goals g JOIN runs r USING(run_id) "
        "WHERE r.campaign_id=? AND g.target_id=?", (campaign, target_id)).fetchall()
    compatible = [row for row in rows if digest(json.loads(row["data"])["problem"]) == problem_hash]
    bindings = ({row["run_id"]: row["binding_kind"] for row in db.execute(
        "SELECT run_id,binding_kind FROM research_run_bindings WHERE lineage_id=?", (lineage,))} if extension else {})
    historical = [row for row in compatible if row["run_id"] != new_run_id and row["run_id"] not in bindings]
    candidate = next((row for row in compatible if row["run_id"] == predecessor_run_id), None)
    failed_control = (failed_control_predecessor(workspace, db, predecessor_run_id)
                      if candidate is not None and not candidate["stopped"] else None)
    settled = (settled_engineering_predecessor(workspace, db, predecessor_run_id)
               if candidate is not None and not candidate["stopped"] and failed_control is None else None)
    qualified = failed_control or settled
    kind = "failed_control" if failed_control else "settled_engineering" if settled else "stopped" if candidate and candidate["stopped"] else None
    if candidate is not None and not candidate["stopped"] and qualified is None and handoff_paused_predecessor:
        with nullcontext() if _owner_locked else _existing_owner_lock(workspace, predecessor_run_id):
            qualified = _paused_branch_proof(workspace, db, predecessor_run_id)
        kind = "paused_engineering"
    eligible_predecessor = candidate is not None and (candidate["stopped"] or qualified is not None)
    if historical and not eligible_predecessor:
        raise FrameworkError("research_predecessor_required", "Importing historical scientific work requires an explicit stopped predecessor of this problem")
    if predecessor_run_id is not None and not eligible_predecessor:
        raise FrameworkError("research_identity_conflict", "The predecessor is not stopped or a qualified settled engineering pause of this campaign problem")
    if (any(not row["paused"] and not row["stopped"] for row in historical)
            or any(row["run_id"] != new_run_id and bindings.get(row["run_id"]) == "current" and not row["stopped"]
                   and not (qualified is not None and row["run_id"] == predecessor_run_id) for row in compatible)):
        raise FrameworkError("research_lineage_active", "The same campaign research problem already has an active run")
    if qualified is not None and not _owner_locked and kind != "paused_engineering":
        with _existing_owner_lock(workspace, predecessor_run_id):
            pass
    return {"schema_version": "edara.predecessor-eligibility/v1", "campaign_id": campaign,
            "target_id": target_id, "lineage_id": lineage, "predecessor_run_id": predecessor_run_id,
            "handoff_paused_predecessor": handoff_paused_predecessor, "predecessor_kind": kind,
            "proof": qualified, "historical_run_ids": sorted(row["run_id"] for row in historical)}


def bind(repo, db, target_id, problem, *, predecessor_run_id=None, handoff_paused_predecessor=False,
         expected_predecessor_eligibility=None):
    install(db)
    campaign = repo._info(db)["campaign_id"]
    eligibility = predecessor_eligibility(repo.workspace, db, predecessor_run_id, campaign_id=campaign,
        problem=problem, target_id=target_id, handoff_paused_predecessor=handoff_paused_predecessor, new_run_id=repo.run_id)
    # Hold the original lock while recomputing the proof and writing all three
    # handoff facts. The caller's same SQLite transaction commits them together.
    guard = _existing_owner_lock(repo.workspace, predecessor_run_id) if eligibility["proof"] is not None else nullcontext()
    with guard:
        if eligibility["proof"] is not None:
            eligibility = predecessor_eligibility(repo.workspace, db, predecessor_run_id, campaign_id=campaign,
                problem=problem, target_id=target_id, handoff_paused_predecessor=handoff_paused_predecessor,
                new_run_id=repo.run_id, _owner_locked=True)
        if expected_predecessor_eligibility is not None and eligibility != expected_predecessor_eligibility:
            raise FrameworkError("predecessor_snapshot_changed", "Predecessor facts differ from the sealed launch qualification")
        return _bind_eligible(repo, db, target_id, problem, eligibility)


def _bind_eligible(repo, db, target_id, problem, eligibility):
    campaign, lineage = eligibility["campaign_id"], eligibility["lineage_id"]
    predecessor_run_id, qualified = eligibility["predecessor_run_id"], eligibility["proof"]
    db.execute("INSERT OR IGNORE INTO research_lineages VALUES (?,?,?,?,?)",
               (lineage, campaign, target_id, digest(problem), VERSION))
    for run_id in eligibility["historical_run_ids"]:
        db.execute("INSERT INTO research_run_bindings VALUES (?,?,?,'historical',?)",
                   (run_id, target_id, lineage, predecessor_run_id))
    if qualified is not None:
        changed = db.execute("UPDATE research_run_bindings SET binding_kind='historical' WHERE run_id=? AND lineage_id=? AND binding_kind='current'",
                             (predecessor_run_id, lineage)).rowcount
        if changed != 1:
            raise FrameworkError("research_identity_conflict", "Predecessor execution binding changed before handoff")
        prefix = {"failed_control": "failed-control-predecessor:", "settled_engineering": "settled-control-predecessor:",
                  "paused_engineering": "paused-branch-predecessor:"}[eligibility["predecessor_kind"]]
        db.execute("INSERT INTO metadata VALUES (?,?)", (prefix + repo.run_id, dump(qualified)))
    db.execute("INSERT INTO research_run_bindings VALUES (?,?,?,'current',?)", (repo.run_id, target_id, lineage, predecessor_run_id))
    return lineage


def lineage_for(repo, db, target_id):
    if not installed(db):
        return None
    row = db.execute("SELECT lineage_id FROM research_run_bindings WHERE run_id=? AND target_id=?",
                     (repo.run_id, target_id)).fetchone()
    return row[0] if row else None


def require_current_execution(repo, db):
    """Imported history remains readable, but new code cannot resume its sends."""
    if installed(db) and db.execute(
            "SELECT 1 FROM research_run_bindings WHERE run_id=? AND binding_kind='historical'",
            (repo.run_id,)).fetchone():
        raise FrameworkError("historical_run", "Historical research runs are read-only under the current execution protocol")


def revision_history(repo, db, goal_lineage_id):
    """Run-local scientific revision history for Proposal and Study consumers."""
    result = [dict(row) for row in db.execute("SELECT run_id,task_id,kind,record FROM proposal_revisions "
        "WHERE run_id=? AND lineage_id=? ORDER BY rowid", (repo.run_id, goal_lineage_id))]
    if installed(db):
        result.extend({"run_id": row["run_id"], "task_id": row["task_id"], "kind": row["kind"],
                       "record": row["result"] or dump({"status": "authorized"})}
            for row in db.execute("SELECT r.* FROM research_revisions r JOIN tasks t USING(run_id,task_id) "
                "WHERE r.run_id=? AND json_extract(t.data,'$.goal_lineage_id')=? ORDER BY r.rowid",
                (repo.run_id, goal_lineage_id)))
    return result


def _materials(db, run_id):
    """Content bindings ignore storage identities; source bytes/positions remain."""
    records = {row["artifact_id"]: json.loads(row["data"]) for table in ("science_artifacts", "proposal_artifacts")
        for row in db.execute(f"SELECT artifact_id,data FROM {table} WHERE run_id=?", (run_id,))}
    references = {}
    for row in db.execute("SELECT data FROM documents WHERE run_id=?", (run_id,)):
        doc = json.loads(row[0])
        document = {"raw_sha256": doc["raw"]["sha256"], "parser": doc["parser"]}
        references[doc["document_id"]] = digest(document)
        for span in doc["spans"]:
            references[span["span_id"]] = digest({"document": document, "span": {
                key: value for key, value in span.items() if key not in {"run_id", "document_id", "span_id"}}})
    for row in db.execute("SELECT source_id,work_key FROM sources WHERE run_id=?", (run_id,)):
        references[row["source_id"]] = digest({"source": row["work_key"]})
    visiting = set()
    excluded = {"title", "key", "atom_key", "statement_key", "target_id", "question_revision", "evidence_revision"}
    unordered = {"span_ids", "evidence_ids", "material_uses", "conditions", "limitations", "scope", "target_context"}

    def normalize(value, key=""):
        if isinstance(value, dict):
            return {name: normalize(child, name) for name, child in value.items() if name not in excluded}
        if isinstance(value, (tuple, list)):
            values = [normalize(child, key) for child in value]
            return sorted(values, key=digest) if key in unordered else values
        if isinstance(value, str):
            if value in records:
                return content(value)
            return references.get(value, value)
        return value

    def content(identity):
        if identity in references:
            return references[identity]
        if identity in visiting:
            raise FrameworkError("corrupt_state", "Scientific progress material references contain a cycle")
        visiting.add(identity)
        record = records[identity]
        references[identity] = digest({"kind": record["kind"], "data": normalize(record["data"])})
        visiting.remove(identity)
        return references[identity]

    # Review prose is not scientific material. Only original design and source
    # content are hashed; findings get their own obligation projection below.
    bindings = {key: content(key) for key, record in records.items()
                if record["kind"] in {"candidate", "method", "plan", "atom", "statement", "relation"}}
    obligations = {}
    from ..design.rules import _path
    for key, record in records.items():
        obligations[key] = [{"affected": bindings.get(f["artifact_id"], f["artifact_id"]),
            "criterion_id": f.get("criterion_id"), "locations": [list(path) for path in sorted({_path(location,
                root_kind=records.get(f["artifact_id"], {}).get("kind")) for location in f["locations"]})],
            "required_action": f.get("required_action", "revise")}
            for f in record["data"].get("findings", ()) if f.get("blocking", True)]
    return records, bindings, obligations


def action_binding(progress, kind, inputs, *, frozen_evidence=None):
    originals = sorted({progress["materials"][key] for key in inputs
        if progress["kinds"].get(key) in ({"candidate"} if kind == "revise_candidate" else {"method", "plan"})})
    obligations = {digest(finding): finding for key in inputs for finding in progress["obligations"].get(key, ())}
    if frozen_evidence is not None:
        evidence = frozen_evidence
    elif kind == "revise_proposal":
        candidates = [key for key in inputs if progress["kinds"].get(key) == "candidate"]
        if len(candidates) != 1:
            raise FrameworkError("revision_scope", "Linked revision progress requires its one authorized candidate")
        evidence = progress["candidate_evidence"][candidates[0]]
    else:
        evidence = progress["evidence"]
    value = {"kind": kind, "originals": originals, "evidence": evidence,
             "obligations": [obligations[key] for key in sorted(obligations)]}
    return value, digest(value)


def canonical_admission(value):
    """Interpret historical qualified paths without rewriting saved admissions."""
    findings = []
    for finding in value["obligations"]:
        locations = [path[1:] if path and path[0] in {"candidate", "method", "plan"} else path
                     for path in finding["locations"]]
        findings.append({**finding, "locations": sorted({tuple(path) for path in locations})})
    return {**value, "obligations": sorted({digest(f):f for f in findings}.values(), key=digest)}


def progress_view(repo, db, target_id, evidence_view):
    lineage = lineage_for(repo, db, target_id)
    if lineage is None:
        return None
    records, bindings, obligations = _materials(db, repo.run_id)
    evidence_ids = set(evidence_view.artifact_ids) | set(evidence_view.counterevidence_ids)
    value = {"version": VERSION, "lineage_id": lineage, "materials": bindings,
        "kinds": {key: record["kind"] for key, record in records.items()}, "obligations": obligations,
        "evidence": sorted({bindings[key] for key in evidence_ids}), "candidate_evidence": {}, "attempts": []}
    # Match ProposalContext._make_proposal_package: candidate revision may
    # consider all current evidence, whereas Method/Plan repair receives the
    # projection for the exact selected candidate's material uses.
    for key, candidate in records.items():
        if candidate["kind"] != "candidate":
            continue
        atoms = {use["atom_id"] for use in candidate["data"]["material_uses"]}
        projected = repo._evidence_view(db, target_id, atoms)
        value["candidate_evidence"][key] = sorted({bindings[identity] for identity in
            (*projected.artifact_ids, *projected.counterevidence_ids)})
    for row in db.execute("SELECT * FROM research_revisions WHERE lineage_id=? ORDER BY rowid", (lineage,)):
        value["attempts"].append({"run_id": row["run_id"], "task_id": row["task_id"],
            "kind": row["kind"], "fingerprint": row["fingerprint"],
            "status": "awaiting_independent_review" if row["result"] else "authorized"})
        canonical = digest(canonical_admission(json.loads(row["admission"])))
        if canonical != row["fingerprint"]:
            value["attempts"][-1]["canonical_fingerprint"] = canonical
    # Bind old fixed-quota admissions to their original saved inputs. Merely
    # joining a new run cannot erase a legacy scientific attempt.
    for row in db.execute("SELECT r.* FROM proposal_revisions r JOIN proposal_goals g USING(run_id,lineage_id) "
        "JOIN research_run_bindings b ON b.run_id=g.run_id AND b.target_id=g.target_id WHERE b.lineage_id=?",
        (lineage,)):
        saved_task = db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?", (row["run_id"], row["task_id"])).fetchone()
        saved_package = db.execute("SELECT package_id,data FROM packages WHERE run_id=? AND task_id=?", (row["run_id"], row["task_id"])).fetchone()
        if saved_task is None or saved_package is None:
            raise FrameworkError("corrupt_state", "Historical scientific revision lacks its frozen task/package")
        task, package = json.loads(saved_task[0]), json.loads(saved_package["data"])
        if (task.get("run_id") != row["run_id"] or task.get("task_id") != row["task_id"]
                or package.get("run_id") != row["run_id"] or package.get("task_id") != row["task_id"]
                or package.get("package_id") != saved_package["package_id"] or task.get("package_id") != saved_package["package_id"]
                or task.get("work_kind") != ("revise_candidate" if row["kind"] == "candidate" else "revise_proposal")):
            raise FrameworkError("corrupt_state", "Historical scientific revision package is not bound to its saved owner")
        old_records, old_bindings, old_obligations = _materials(db, row["run_id"])
        old = {"materials": old_bindings, "kinds": {key: r["kind"] for key, r in old_records.items()},
               "obligations": old_obligations}
        frozen_evidence = sorted({old_bindings[key] for key in
            (*package["evidence_view"]["artifact_ids"], *package["evidence_view"].get("counterevidence_ids", ()))})
        _, fingerprint = action_binding(old, task["work_kind"], task["input_artifact_ids"], frozen_evidence=frozen_evidence)
        value["attempts"].append({"run_id": row["run_id"], "task_id": row["task_id"], "kind": row["kind"],
                                  "fingerprint": fingerprint, "status": "legacy"})
    return value


def revision_allowed(proposal, kind, inputs):
    progress = proposal.get("revision_progress")
    if progress is None:
        return not proposal["candidate_revision_used" if kind == "revise_candidate" else "proposal_revision_used"]
    value, fingerprint = action_binding(progress, kind, inputs)
    return bool(value["originals"]) and not any(fingerprint in {row["fingerprint"], row.get("canonical_fingerprint")} for row in progress["attempts"])


def reserve(repo, db, task, proposal):
    if not revision_allowed(proposal, task.work_kind, task.input_artifact_ids):
        raise FrameworkError("revision_no_progress", "The same scientific content, obligations and evidence already authorized this action")
    kind = "candidate" if task.work_kind == "revise_candidate" else "proposal"
    progress = proposal.get("revision_progress")
    if progress is None:
        db.execute("INSERT INTO proposal_revisions VALUES (?,?,?,?,?)",
                   (repo.run_id, task.goal_lineage_id, kind, task.task_id, dump({"status": "authorized"})))
        return
    binding, fingerprint = action_binding(progress, task.work_kind, task.input_artifact_ids)
    if db.execute("SELECT 1 FROM research_revisions WHERE lineage_id=? AND fingerprint=?",
                  (progress["lineage_id"], fingerprint)).fetchone():
        raise FrameworkError("revision_no_progress", "This scientific action was admitted after the observed progress view")
    if any(digest(canonical_admission(json.loads(row[0]))) == fingerprint for row in db.execute(
            "SELECT admission FROM research_revisions WHERE lineage_id=?", (progress["lineage_id"],))):
        raise FrameworkError("revision_no_progress", "An equivalent historical field-path spelling already authorized this work")
    db.execute("INSERT INTO research_revisions VALUES (?,?,?,?,?,?,NULL)",
        (repo.run_id, task.task_id, progress["lineage_id"], kind, fingerprint, dump(binding)))


def record(repo, db, task, result):
    if installed(db):
        row = db.execute("SELECT result FROM research_revisions WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
        if row is not None:
            if row[0] is not None and row[0] != dump(result):
                raise FrameworkError("identity_conflict", "Scientific revision outcome cannot be replaced")
            db.execute("UPDATE research_revisions SET result=? WHERE run_id=? AND task_id=?", (dump(result), repo.run_id, task.task_id))
            return
    kind = "candidate" if task.work_kind == "revise_candidate" else "proposal"
    row = db.execute("SELECT task_id FROM proposal_revisions WHERE run_id=? AND lineage_id=? AND kind=?",
                     (repo.run_id, task.goal_lineage_id, kind)).fetchone()
    if row is None or row[0] != task.task_id:
        raise FrameworkError("revision_exhausted", "This task does not own a scientific revision admission")
    db.execute("UPDATE proposal_revisions SET record=? WHERE run_id=? AND lineage_id=? AND kind=?",
               (dump(result), repo.run_id, task.goal_lineage_id, kind))
