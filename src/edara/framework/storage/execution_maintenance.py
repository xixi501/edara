"""Explicit same-run maintenance of the execution binding and unsent allowance.

No graph, request, scientific result or accounting record is reconstructed here.
The paused preview is sealed against the existing database and checkpoints.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import stat
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..version import source_version, _runtime_dependencies
from .blobs import canonical
from .run_repository import dump
from .research_progress import _existing_owner_lock, require_current_execution

VERSION = "edara.execution-maintenance/v1"
PREFIX = "execution-maintenance:"
# Only the audited execution changes in this maintenance are eligible. A new
# scientific/schema/parser change must use the full X40 compatibility workflow.
EXECUTION_FILES = {
    "framework/cli.py", "framework/context/recorded.py",
    "framework/storage/readonly_tools.py", "framework/storage/resources.py",
    "framework/storage/run_repository.py", "framework/storage/science_repository.py",
    "framework/storage/execution_maintenance.py",
    "framework/storage/extraction_scope.py", "framework/storage/science_submission.py",
    "framework/storage/model_recovery_adapter.py", "framework/storage/live_calls.py",
    "framework/providers/live.py", "framework/runtime/host.py", "framework/runtime/science.py",
    "framework/runtime/proposal.py", "framework/version.py",
    "framework/providers/recovery_policy.py",
    "framework/storage/policy_context.py", "framework/storage/research_memory.py",
    # Removed paths remain explicit migration inputs, never runtime imports.
    "agent/model_recovery.py", "llm/transfer_diagnostics.py", "artifacts.py", "errors.py",
}


def sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def inventory(root):
    root = Path(root)
    paths = [* (root / "framework").rglob("*.py"), *(root / n for n in ("artifacts.py", "path_utils.py", "errors.py"))]
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}


def runtime_identity():
    return {"python": list(sys.version_info[:3]), "dependencies": _runtime_dependencies()}


def _source_proof(specification):
    """Authenticate original bytes without importing or executing the old package."""
    expected = specification.get("from_source")
    runtime = specification.get("original_runtime")
    if not isinstance(expected, str) or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
        raise FrameworkError("source_version_mismatch", "A valid original source identity is required")
    if runtime != runtime_identity():
        raise FrameworkError("maintenance_ineligible", "Dependency or Python changes require the full compatibility workflow")
    declared_root = specification.get("original_source_root")
    if declared_root is None:
        if expected != source_version():
            raise FrameworkError("maintenance_ineligible", "Cross-source maintenance requires original_source_root")
        root = Path(__file__).parents[2]
    elif isinstance(declared_root, str) and declared_root and Path(declared_root).is_absolute():
        root = Path(declared_root)
    else:
        raise FrameworkError("unsafe_path", "Original source root must be an explicit absolute package directory")

    def checked(path):
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise FrameworkError("unsafe_path", "Original source path escapes its package")
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise FrameworkError("unsafe_path", "Original source paths cannot traverse filesystem links")
        return path

    try:
        # Check ancestors before resolving the package root, including junctions.
        for path in (root, *root.parents):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise FrameworkError("unsafe_path", "Original source root cannot traverse filesystem links")
        root = root.resolve(strict=True)
        framework = checked(root / "framework")
        if not root.is_dir() or not framework.is_dir():
            raise FrameworkError("unsafe_path", "Original source root must contain the framework package")
        entries = [checked(path) for path in framework.rglob("*")]
        paths = [path for path in entries if path.suffix == ".py" and path.is_file()]
        paths.extend(checked(root / name) for name in ("artifacts.py", "path_utils.py", "errors.py"))
        contents = {path: path.read_bytes() for path in sorted(paths)}

        def identity():
            digest = hashlib.sha256(json.dumps(runtime, sort_keys=True).encode("utf-8"))
            for path, raw in sorted(contents.items()):
                name = path.relative_to(root).as_posix().encode("utf-8")
                digest.update(len(name).to_bytes(8, "big"))
                digest.update(name)
                digest.update(len(raw).to_bytes(8, "big"))
                digest.update(raw)
            return digest.hexdigest()

        layout = "framework"
        if identity() != expected:
            for name in ("agent/model_recovery.py", "llm/transfer_diagnostics.py"):
                path = root / name
                checked(path.parent)
                contents[checked(path)] = path.read_bytes()
            layout = "framework_with_legacy_recovery"
            if identity() != expected:
                raise FrameworkError("source_version_mismatch", "Original source bytes do not match from_source")
    except FrameworkError:
        raise
    except (OSError, RuntimeError) as error:
        raise FrameworkError("source_version_mismatch", "Original source bytes are unavailable or invalid") from error
    verified = {path.relative_to(root).as_posix(): hashlib.sha256(raw).hexdigest()
                for path, raw in sorted(contents.items())}
    if specification.get("original_inventory") != verified:
        raise FrameworkError("source_version_mismatch", "Original inventory does not match the authenticated source bytes")
    return verified, {"schema_version": "edara.execution-source-proof/v1", "source_root": str(root),
        "source_version": expected, "runtime": runtime, "layout": layout,
        "inventory_sha256": sha(verified), "file_count": len(verified)}


def _get(db, key):
    row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _snapshot(repo, db):
    # A whole-workspace digest deliberately rejects concurrent budget/state
    # changes; the preview stores hashes, never credentials or source contents.
    database = hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()
    checkpoint = repo.root / "checkpoints.sqlite"
    if checkpoint.exists():
        with sqlite3.connect(checkpoint.as_uri() + "?mode=ro", uri=True) as connection:
            connection.execute("PRAGMA query_only=ON")
            checkpoint_hash = hashlib.sha256("\n".join(connection.iterdump()).encode()).hexdigest()
    else:
        checkpoint_hash = None
    return {"database": database, "checkpoint": checkpoint_hash}


def _catalog_screening_guard(repo, db, task_id):
    """Prove a saved execution-feedback defect without reopening its failed task."""
    from langchain_core.messages import AIMessage, messages_from_dict
    from ..domain.workspace import ScopedBlob
    from ..domain.science_output import validate_draft
    from ..runtime.science import _catalog_screening_ids, _source_read_problem
    from .worker_delivery import verified_worker_request

    task = repo._task(db, task_id)
    failure = db.execute("SELECT * FROM failures WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    row = db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' ORDER BY rowid DESC LIMIT 1",
                     (repo.run_id, task_id)).fetchone()
    if (task.work_kind not in {"acquire", "extract"} or task.role != "evidence" or not failure
            or failure["code"] != "scope_violation"
            or failure["message"] != "Source screening exceeds this task's source grant"
            or repo.is_cancelled(task_id)
            or db.execute("SELECT 1 FROM commits WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
            or not row or row["phase"] != "received" or row["cost"] is None or row["hold"]
            or not row["response_ref"]):
        raise FrameworkError("maintenance_ineligible", "Catalogue feedback needs its exact uncommitted, settled author failure")
    if verified_worker_request(repo, task, row, db=db) is None:
        raise FrameworkError("maintenance_ineligible", "Catalogue feedback needs the original normal worker request and response")
    response = messages_from_dict([repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))])[0]
    if (not isinstance(response, AIMessage) or response.invalid_tool_calls or len(response.tool_calls) != 1
            or response.tool_calls[0]["name"] != "ScienceDraft"):
        raise FrameworkError("maintenance_ineligible", "Catalogue feedback needs a complete saved ScienceDraft")
    package = repo._package(db, task)
    draft = validate_draft(response.tool_calls[0]["args"], task,
        material_coverage=bool(package.material_coverage), scientific_coverage=bool(package.scientific_coverage_contract),
        eligible_evidence_ids=package.eligible_evidence_ids)
    sources = _catalog_screening_ids(task, package, draft, repo._documents(db, task))
    if not sources:
        raise FrameworkError("maintenance_ineligible", "Saved draft has no frozen unavailable catalogue screening defect")
    # Whole-draft authorization still rejects a foreign source hidden alongside
    # a known catalogue item. Reading/mapping feedback remains the worker's job.
    _source_read_problem(task, repo, draft)
    return {"task_id": task_id, "failure": dict(failure), "operation_id": row["operation_id"],
            "request_ref": row["request_ref"], "response_ref": row["response_ref"],
            "send_count": row["send_count"], "cost_microusd": row["cost"],
            "package_sha256": sha(package.model_dump(mode="json")), "catalog_source_ids": list(sources)}


def _module_mapping_guard(repo, db, task_id):
    """Deploy author feedback only; never replay or edit the failed draft."""
    from langchain_core.messages import AIMessage, messages_from_dict, message_to_dict
    from ..domain.workspace import ScopedBlob
    from ..domain.science_output import validate_draft
    from ..runtime.science import _source_read_problem, _catalog_screening_ids
    from .science_submission import extraction_mapping_diagnostics, extraction_module_structure
    from .worker_delivery import verified_worker_request

    task = repo._task(db, task_id)
    failure = failure_state(db, repo.run_id, task_id)
    current = failure['current_failure'] if failure else None
    row = db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' ORDER BY rowid DESC LIMIT 1",
                     (repo.run_id,task_id)).fetchone()
    if (task.work_kind != 'extract' or task.role != 'evidence' or current != {
            'code':'unbound_artifact', 'message':'Every newly extracted scientific object needs an explicit module mapping'}
            or repo.is_cancelled(task_id)
            or db.execute('SELECT 1 FROM commits WHERE run_id=? AND task_id=?',(repo.run_id,task_id)).fetchone()
            or not row or row['phase'] != 'received' or row['cost'] is None or row['hold'] or not row['response_ref']):
        raise FrameworkError('maintenance_ineligible','Module feedback requires its exact settled, uncommitted missing-mapping failure')
    request = verified_worker_request(repo,task,row,db=db)
    if request is None:
        raise FrameworkError('maintenance_ineligible','Module feedback requires the original normal worker request and response')
    response = messages_from_dict([repo.blobs.get(ScopedBlob.model_validate_json(row['response_ref']))])[0]
    if (not isinstance(response,AIMessage) or response.invalid_tool_calls or len(response.tool_calls) != 1
            or response.tool_calls[0]['name'] != 'ScienceDraft'):
        raise FrameworkError('maintenance_ineligible','Module feedback requires a complete saved ScienceDraft')
    if repo.workspace.identity['mode'] == 'live':
        from ..domain.live import PreparedModelCall, RawModelResponse
        from ..providers.live import parse_response
        captured = db.execute('SELECT reference FROM operation_raw_responses WHERE operation_id=?',
                              (row['operation_id'],)).fetchone()
        raw = RawModelResponse.model_validate(repo.blobs.get(ScopedBlob.model_validate_json(captured[0])))
        parsed = parse_response(raw, prepared=PreparedModelCall.model_validate(request['prepared_call']),
                                tools=request['tools'], operation_id=row['operation_id'])
        if message_to_dict(parsed) != message_to_dict(response):
            raise FrameworkError('identity_conflict','Saved module feedback draft differs from the original HTTP response')
    package = repo._package(db,task)
    draft = validate_draft(response.tool_calls[0]['args'],task,
        material_coverage=bool(package.material_coverage),scientific_coverage=bool(package.scientific_coverage_contract),
        eligible_evidence_ids=package.eligible_evidence_ids)
    problem, _ = _source_read_problem(task,repo,draft)
    defects = extraction_mapping_diagnostics(repo,db,task,package,draft,repo._science_reads(db,task_id))
    extraction_module_structure(repo,db,task,package,draft,repo._science_reads(db,task_id))
    if (problem or _catalog_screening_ids(task,package,draft,repo._documents(db,task)) or not defects
            or any(item['code'] != 'missing_module_mapping' for item in defects)):
        raise FrameworkError('maintenance_ineligible','Saved draft has another unresolved feedback defect')
    return {'task_id':task_id,'failure_state':failure,'operation_id':row['operation_id'],
            'request_ref':row['request_ref'],'response_ref':row['response_ref'],
            'send_count':row['send_count'],'cost_microusd':row['cost'],
            'package_sha256':sha(package.model_dump(mode='json')),'diagnostics':defects}


def _local_read_batch_guard(repo, db, target):
    """Bind a settled local batch to its latest failed native tool checkpoint."""
    import ormsgpack
    from langchain_core.messages import AIMessage, messages_from_dict
    from ..domain.workspace import ScopedBlob
    from .readonly_tools import LOCAL_READ_INPUTS, admit_batch
    from .worker_delivery import verified_worker_request

    if (not isinstance(target, dict) or set(target) != {"operation_id", "checkpoint_id", "error_task_id"}
            or any(not isinstance(value, str) or not value for value in target.values())):
        raise FrameworkError("maintenance_ineligible", "A local read guard requires exact operation and checkpoint error identities")
    row = repo._operation(db, target["operation_id"])
    task = repo._task(db, row["task_id"])
    latest = db.execute("SELECT operation_id FROM operations WHERE run_id=? AND task_id=? AND kind='model' ORDER BY rowid DESC LIMIT 1",
                        (repo.run_id, task.task_id)).fetchone()
    if (not latest or latest[0] != row["operation_id"] or row["phase"] != "received" or row["cost"] is None
            or row["hold"] or not row["response_ref"] or repo.is_cancelled(task.task_id)
            or db.execute("SELECT 1 FROM commits WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
            or db.execute("SELECT 1 FROM failures WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()):
        raise FrameworkError("maintenance_ineligible", "Local read recovery needs the pending task's last settled worker response")
    if verified_worker_request(repo, task, row, db=db) is None:
        raise FrameworkError("maintenance_ineligible", "Local read recovery needs an original normal worker wire")
    response = messages_from_dict([repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))])[0]
    if (not isinstance(response, AIMessage) or response.invalid_tool_calls or len(response.tool_calls) < 2
            or any(call["name"] not in LOCAL_READ_INPUTS for call in response.tool_calls)):
        raise FrameworkError("maintenance_ineligible", "Only an admitted local read batch can use this guard")
    admit_batch(repo, task, response.tool_calls, inspect_only=True)
    for call in response.tool_calls:
        admitted = db.execute("SELECT task_id,name,args FROM tools WHERE run_id=? AND operation_id=?",
                              (repo.run_id, task.task_id + "/" + call["id"])).fetchone()
        if admitted is None or tuple(admitted) != (task.task_id, call["name"], dump(call["args"])):
            raise FrameworkError("maintenance_ineligible", "The complete original read batch must already be admitted")
    checkpoint = repo.root / "checkpoints.sqlite"
    if not checkpoint.is_file():
        raise FrameworkError("maintenance_ineligible", "A saved native worker checkpoint is required")
    thread = f"{repo.run_id}/worker/{task.task_id}"
    with sqlite3.connect(checkpoint.as_uri() + "?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        saved = connection.execute("SELECT checkpoint_id,type,checkpoint FROM checkpoints WHERE thread_id=? AND checkpoint_ns='' ORDER BY checkpoint_id DESC LIMIT 1",
                                   (thread,)).fetchone()
        error = connection.execute("SELECT task_path,type,value FROM writes WHERE thread_id=? AND checkpoint_ns='' AND checkpoint_id=? AND task_id=? AND idx=-1 AND channel='__error__'",
                                   (thread, target["checkpoint_id"], target["error_task_id"])).fetchone()
    if not saved or saved["checkpoint_id"] != target["checkpoint_id"] or not error:
        raise FrameworkError("maintenance_ineligible", "Local read error must belong to the latest exact worker checkpoint")
    marker = object()

    def saved_ai_message(code, data):
        # Read only the known Pydantic AIMessage envelope as primitive data.
        # Do not run JsonPlus constructors, revive Send objects or load pickle.
        if code != 5:
            return None
        fields = ormsgpack.unpackb(data, ext_hook=lambda *_: None, option=ormsgpack.OPT_NON_STR_KEYS)
        if (isinstance(fields, (list, tuple)) and len(fields) == 4
                and fields[:2] == ["langchain_core.messages.ai", "AIMessage"]
                and isinstance(fields[2], dict)):
            return marker, fields[2]
        return None

    try:
        checkpoint_data = (ormsgpack.unpackb(saved["checkpoint"], ext_hook=saved_ai_message,
                           option=ormsgpack.OPT_NON_STR_KEYS) if saved["type"] == "msgpack" else {})
        channels = checkpoint_data.get("channel_values", {})
        messages = channels.get("messages", [])
        originals = [item[1] for item in messages if isinstance(item, tuple) and len(item) == 2 and item[0] is marker]
        same_batch = (channels.get("prepared_context_operation_id") == row["operation_id"] and bool(originals)
                      and not originals[-1].get("invalid_tool_calls")
                      and originals[-1].get("tool_calls") == response.tool_calls)
    except (ValueError, TypeError, AttributeError, RecursionError):
        same_batch = False
    if not same_batch:
        raise FrameworkError("maintenance_ineligible", "Checkpoint's exact original AI tool batch differs from the settled response")
    match = re.fullmatch(r"~__pregel_push, [0-9]{10}, ([0-9]{10})", error["task_path"] or "")
    try:
        # Native LangGraph stores exceptions here as strings. Never revive a
        # checkpoint object, extension constructor or pickle to diagnose it.
        message = ormsgpack.unpackb(error["value"]) if error["type"] == "msgpack" else None
    except (ValueError, TypeError):
        message = None
    if (not match or int(match[1]) >= len(response.tool_calls)
            or type(message) is not str or message != "OperationalError('database is locked')"):
        raise FrameworkError("maintenance_ineligible", "Checkpoint does not prove the exact local read lock failure")
    return {**target, "task_id": task.task_id, "thread_id": thread,
            "tool_call_id": response.tool_calls[int(match[1])]["id"], "batch_size": len(response.tool_calls),
            "request_ref": row["request_ref"], "response_ref": row["response_ref"],
            "send_count": row["send_count"], "cost_microusd": row["cost"],
            "tool_batch_sha256": sha(response.tool_calls),
            "checkpoint_sha256": hashlib.sha256(saved["checkpoint"]).hexdigest(),
            "error_sha256": hashlib.sha256(error["value"]).hexdigest()}


def _engineering_stop_guard(repo, db, target, recoveries):
    """Reopen only a sealed stop caused by the exact recoverable transfer failure."""
    from ..domain.workspace import Observation
    info = repo._info(db)
    last = db.execute("SELECT * FROM decisions WHERE run_id=? ORDER BY round_index DESC LIMIT 1",
                      (repo.run_id,)).fetchone()
    if (not info['stopped'] or not recoveries or not isinstance(target, dict)
            or set(target) != {'decision_id', 'decision_sha256'} or last is None):
        raise FrameworkError('maintenance_ineligible','Engineering stop recovery requires its exact final decision')
    decision = json.loads(last['data'])
    observation = Observation.model_validate(decision['observation'])
    if (target['decision_id'] != last['decision_id'] or target['decision_sha256'] != sha(decision)
            or decision.get('admission_status', 'admitted') != 'admitted'
            or decision['draft']['action'] != 'stop' or decision.get('task_ids')
            or decision['draft']['reason'] != info['stop_reason']
            or observation.run_id != repo.run_id or observation.paused or observation.stopped
            or observation.pending_task_ids or repo.legal_actions(observation) != [{'action':'stop'}]):
        raise FrameworkError('maintenance_ineligible','Final stop is not the bound exhausted engineering menu')
    tasks = {r['task_id'] for r in recoveries}
    if (not tasks <= set(observation.blocked_task_ids)
            or {e.task_id for e in observation.events} != tasks
            or any(e.kind != 'failed' or e.reference != e.task_id + ':outcome_unknown'
                   for e in observation.events)):
        raise FrameworkError('maintenance_ineligible','Stop was not caused by these exact unknown failures')
    for proof in recoveries:
        failure = db.execute('SELECT * FROM failures WHERE run_id=? AND task_id=?',
                             (repo.run_id,proof['task_id'])).fetchone()
        if not failure or failure['code'] != 'outcome_unknown' or failure['message'] != proof['diagnostic']:
            raise FrameworkError('maintenance_ineligible','Stopped task has a different failure')
    current = repo._observe(db)
    # Stop consumes events and pause changes control flags, but neither may
    # change the science/task snapshot on which this diagnosis depends.
    exclude = {'events','paused','stopped'}
    before = observation.model_dump(mode='json', exclude=exclude)
    after = current.model_dump(mode='json', exclude=exclude)
    policy_rows = [dict(row) for row in db.execute(
        "SELECT o.operation_id,o.task_id,o.phase,o.cost,o.hold FROM operations o "
        "JOIN consumption c USING(operation_id) WHERE c.run_id=? AND c.owner_id=?",
        (repo.run_id,last['decision_id']))]
    if (not policy_rows or any(row['task_id'] != repo.root_task().task_id or row['phase'] != 'received'
            or row['cost'] is None or row['hold'] for row in policy_rows)):
        raise FrameworkError('maintenance_ineligible','Original stop requires fully settled Policy calls')
    stop_cost = sum(row['cost'] for row in policy_rows)
    for old_view, new_view in zip(before['research'], after['research']):
        old_resources = old_view.get('proposal', {}).get('resources')
        new_resources = new_view.get('proposal', {}).get('resources')
        if old_resources and new_resources:
            if old_resources['available_microusd'] - new_resources['available_microusd'] != stop_cost:
                raise FrameworkError('snapshot_changed','Budget differs beyond the original stop Policy settlement')
            new_resources['available_microusd'] = old_resources['available_microusd']
    if after != before:
        raise FrameworkError('snapshot_changed','Stopped research snapshot changed')
    for view in observation.research:
        if view.get('proposal', {}).get('manifest') is not None:
            raise FrameworkError('maintenance_ineligible','A scientific terminal manifest cannot be reopened')
    checkpoint = repo.root / 'checkpoints.sqlite'
    if not checkpoint.exists():
        raise FrameworkError('maintenance_ineligible','Original task checkpoint is required')
    with sqlite3.connect(checkpoint.as_uri()+'?mode=ro', uri=True) as saved:
        saved.execute('PRAGMA query_only=ON')
        for task_id in tasks:
            thread = repo.run_id + '/task/' + task_id
            if not saved.execute('SELECT 1 FROM checkpoints WHERE thread_id=? LIMIT 1',(thread,)).fetchone():
                raise FrameworkError('maintenance_ineligible','Original task checkpoint is missing')
    return {'decision_id':last['decision_id'],'decision_sha256':sha(decision),
            'original_stop_reason':info['stop_reason'],'original_decision':decision,
            'operation_ids':sorted(r['operation_id'] for r in recoveries),
            'settled_stop_policy_operations':policy_rows}


def _preview(repo, db, specification):
    from .resources import _confirmed_recovery
    from .readonly_tools import remote_batch_feedback
    from langchain_core.messages import messages_from_dict
    require_current_execution(repo, db)
    info = repo._info(db)
    if not info["paused"] or (info["stopped"] and not specification.get('engineering_stop')):
        raise FrameworkError("maintenance_ineligible", "Maintenance requires a pause and an explicit eligible engineering stop if terminal")
    if db.execute("SELECT 1 FROM operations WHERE run_id=? AND (phase IN ('dispatching','received_unsettled') OR slot_active<>0)", (repo.run_id,)).fetchone():
        raise FrameworkError("maintenance_ineligible", "An operation is active or unsettled")
    if not specification.get("reason", "").strip() or not specification.get("repair_evidence", "").strip():
        raise FrameworkError("maintenance_ineligible", "An explicit diagnosis and repair evidence are required")
    if specification.get("from_source") != info["source_version"]:
        raise FrameworkError("source_version_mismatch", "Maintenance source does not match the current execution binding")
    original, source_proof = _source_proof(specification)
    current = inventory(Path(__file__).parents[2])
    changed = sorted(k for k in original.keys() | current.keys() if original.get(k) != current.get(k))
    reasons = specification.get("compatible_changes", {})
    if set(reasons) != set(changed) or not set(changed) <= EXECUTION_FILES or any(not str(v).strip() for v in reasons.values()):
        raise FrameworkError("maintenance_ineligible", "Every changed execution file needs an audited compatibility reason; scientific changes are excluded")
    grants = []
    for operation_id in specification.get("unsent_operations", []):
        row = repo._operation(db, operation_id)
        fact = _confirmed_recovery(repo, db, row)
        previous = _get(db, PREFIX + "unsent:" + operation_id)
        if previous:
            prior = _get(db, previous["receipt"])
            if prior["plan"]["specification"]["repair_evidence"] == specification["repair_evidence"]:
                raise FrameworkError("maintenance_ineligible", "The same repair evidence cannot renew an exhausted grant")
        task = repo._task(db, row["task_id"])
        if (fact is None or not fact["exhausted"] or task.work_kind == "external_evaluation"
                or db.execute("SELECT 1 FROM commits WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
                or repo.is_cancelled(task.task_id)):
            raise FrameworkError("maintenance_ineligible", "Only an exhausted proven pre-HTTP unsent operation is eligible")
        grants.append({"operation_id": operation_id, "request_ref": row["request_ref"], "send_count": row["send_count"],
                       "max_send_count": row["send_count"] + 1, "diagnostic": row["diagnostic"]})
    replay = []
    for task_id in [*specification.get("remote_batch_tasks", []), *specification.get("readonly_batch_tasks", [])]:
        task = repo._task(db, task_id)
        failure = db.execute("SELECT * FROM failures WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
        prior_failure = recovery_failure(db, task_id)
        effective_failure = prior_failure or failure
        row = db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' ORDER BY rowid DESC LIMIT 1", (repo.run_id, task_id)).fetchone()
        if (not effective_failure or effective_failure["code"] != "invalid_model_output" or not row or row["phase"] != "received"
                or row["cost"] is None or row["hold"] or not row["response_ref"]):
            raise FrameworkError("maintenance_ineligible", "Remote feedback recovery requires its settled original response")
        from ..domain.workspace import ScopedBlob
        response = messages_from_dict([repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))])[0]
        previous = _get(db, PREFIX + "task:" + task_id)
        eligible = remote_batch_feedback(response, task, repo) is not None
        if task_id in specification.get("readonly_batch_tasks", []):
            from .readonly_tools import LOCAL_READ_INPUTS, admit_batch
            eligible = (not response.invalid_tool_calls and len(response.tool_calls) > 1
                and response.response_metadata.get("response_protocol") != "single_action_json/v1"
                and all(c['name'] in LOCAL_READ_INPUTS for c in response.tool_calls)
                and effective_failure['message'] == 'Only local reads may be batched; every other tool requires exactly one call')
            if eligible:
                admit_batch(repo, task, response.tool_calls, inspect_only=True)
        if not eligible or previous and (not prior_failure or previous['operation_id'] == row['operation_id']):
            raise FrameworkError("maintenance_ineligible", "The exact task is not an unrecovered authorized remote-batch failure")
        replay.append({"task_id": task_id, "failure": dict(failure), "prior_failure": prior_failure,
                       "operation_id": row["operation_id"], "response_ref": row["response_ref"]})
    if len(grants) != len({r['operation_id'] for r in grants}) or len(replay) != len({r['task_id'] for r in replay}):
        raise FrameworkError("maintenance_ineligible", "Duplicate maintenance targets")
    extraction_guards = []
    for task_id in specification.get('extraction_scope_guards', []):
        from .extraction_scope import conflicts
        task = repo._task(db, task_id)
        package = repo._package(db, task)
        facts = conflicts(repo, db, task, package)
        if not facts or db.execute('SELECT 1 FROM commits WHERE run_id=? AND task_id=?', (repo.run_id, task_id)).fetchone():
            raise FrameworkError('maintenance_ineligible', 'An extraction fence needs an exact uncommitted overlapping task and unresolved original operation')
        extraction_guards.append({'task_id':task_id, 'package_sha256':sha(package.model_dump(mode='json')), 'unresolved':facts})
    catalog_guards = [_catalog_screening_guard(repo, db, task_id)
                      for task_id in specification.get("catalog_screening_guards", [])]
    if len(catalog_guards) != len({item["task_id"] for item in catalog_guards}):
        raise FrameworkError("maintenance_ineligible", "Duplicate catalogue feedback targets")
    local_read_guards = [_local_read_batch_guard(repo, db, target)
                        for target in specification.get("local_read_batch_guards", [])]
    if len(local_read_guards) != len({item["task_id"] for item in local_read_guards}):
        raise FrameworkError("maintenance_ineligible", "Duplicate local read checkpoint targets")
    module_guards = [_module_mapping_guard(repo, db, task_id)
                     for task_id in specification.get('module_mapping_guards', [])]
    if len(module_guards) != len({item['task_id'] for item in module_guards}):
        raise FrameworkError('maintenance_ineligible','Duplicate module feedback targets')
    unknown_recovery = []
    legacy_deadlines = specification.get('legacy_deadline_operations', [])
    if (not isinstance(legacy_deadlines, list) or any(not isinstance(op, str) for op in legacy_deadlines)
            or len(legacy_deadlines) != len(set(legacy_deadlines))
            or not set(legacy_deadlines) <= set(specification.get('unknown_operations', []))):
        raise FrameworkError('maintenance_ineligible','Legacy deadline diagnosis must name exact unknown targets')
    for operation_id in specification.get('unknown_operations', []):
        from . import model_recovery_adapter as adapter
        from .capacity import budget_snapshot
        from ..domain.workspace import Quote
        row=repo._operation(db,operation_id)
        if adapter.binding(db,operation_id):
            raise FrameworkError('model_recovery_exhausted','An existing replacement chain cannot be reset by maintenance')
        proof=adapter.prove_unknown(repo,db,row,explicit=True,legacy_deadline=operation_id in legacy_deadlines)
        task=repo._task(db,row['task_id'])
        budget=budget_snapshot(repo,db,task,operation_id,purpose='recovery-preview')
        quote=Quote.model_validate_json(row['quote'])
        if budget['available_microusd'] < quote.cost_bound_microusd or budget['task_calls_remaining']==0:
            raise FrameworkError('resource_limit','Original uncertain hold plus a new full reservation exceeds the existing budget')
        unknown_recovery.append({**proof,'budget':budget})
    if len(unknown_recovery)!=len({r['operation_id'] for r in unknown_recovery}):
        raise FrameworkError('maintenance_ineligible','Duplicate unknown recovery target')
    if len(unknown_recovery)!=len({r['task_id'] for r in unknown_recovery}):
        raise FrameworkError('maintenance_ineligible','One pending logical request per task is required')
    prospective={}
    for proof in unknown_recovery:
        from ..domain.workspace import Quote
        row=repo._operation(db,proof['operation_id']);amount=Quote.model_validate_json(row['quote']).cost_bound_microusd
        budget=proof['budget'];campaign=budget['campaign']
        bounds=[('campaign:'+budget['campaign_id'],campaign['limit_microusd']-campaign['spent_microusd']-campaign['held_microusd'])]
        bounds.extend(('scope:'+s['scope_id'],s['limit_microusd']-s['spent_microusd']-s['held_microusd']) for s in budget['scopes'])
        if budget['task_budget_remaining_microusd'] is not None:
            bounds.append(('task:'+proof['task_id'],budget['task_budget_remaining_microusd']))
        for identity,remaining in bounds:
            prospective[identity]=prospective.get(identity,0)+amount
            if prospective[identity]>remaining:
                raise FrameworkError('resource_limit','Combined recovery reservations exceed an existing budget scope')
    if not grants and not replay and not extraction_guards and not catalog_guards and not local_read_guards and not module_guards and not unknown_recovery:
        raise FrameworkError("maintenance_ineligible", "Maintenance needs an exact blocked operation or saved feedback target")
    engineering_stop = None
    if specification.get('engineering_stop'):
        if grants or replay or extraction_guards or catalog_guards or local_read_guards or module_guards:
            raise FrameworkError('maintenance_ineligible','Engineering stop recovery cannot include unrelated maintenance targets')
        engineering_stop = _engineering_stop_guard(repo, db, specification['engineering_stop'], unknown_recovery)
    body = {"version": VERSION, "run_id": repo.run_id, "from_source": info["source_version"], "to_source": source_version(),
            "snapshot": _snapshot(repo, db), "specification": specification, "source_proof": source_proof,
            "grants": grants, "replay": replay,
            **({'extraction_guards':extraction_guards} if extraction_guards else {}),
            **({'catalog_screening_guards':catalog_guards} if catalog_guards else {}),
            **({'local_read_batch_guards':local_read_guards} if local_read_guards else {}),
            **({'module_mapping_guards':module_guards} if module_guards else {})}
    if unknown_recovery:
        from .model_recovery_adapter import AUTOMATIC_POLICY
        body.update(unknown_recovery=unknown_recovery,model_recovery_policy=dict(AUTOMATIC_POLICY),
                    enable_model_recovery=specification.get('enable_model_recovery') is True)
    if engineering_stop:
        body['engineering_stop'] = engineering_stop
    return {**body, "preview_id": sha(body)}


def preview(repo, specification):
    with _existing_owner_lock(repo.workspace, repo.run_id), repo.workspace.connection() as db:
        db.execute("BEGIN")
        return _preview(repo, db, specification)


def apply(repo, plan):
    key = PREFIX + "receipt:" + plan.get("preview_id", "")
    with _existing_owner_lock(repo.workspace, repo.run_id), repo.workspace.transaction() as db:
        old = _get(db, key)
        if old is not None:
            if old["plan"] != plan or plan["to_source"] != source_version():
                raise FrameworkError("identity_conflict", "Maintenance receipt differs")
            if _source_proof(plan["specification"])[1] != plan.get("source_proof"):
                raise FrameworkError("snapshot_changed", "Original source proof changed")
            return old
        if _preview(repo, db, plan["specification"]) != plan:
            raise FrameworkError("snapshot_changed", "Maintenance preview changed; prepare again without sending")
        now = float(repo.workspace.clock())
        receipt = {"plan": plan, "applied_at": now}
        db.execute("INSERT INTO metadata VALUES (?,?)", (key, dump(receipt)))
        for grant in plan["grants"]:
            grant_key = PREFIX + "unsent:" + grant["operation_id"]
            # Retain all earlier grants as immutable receipts. The lookup is an
            # active pointer, never an attempt counter or a new operation.
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (grant_key, dump({**grant, "receipt": key, "retry_at": now + 5})))
        for replay in plan["replay"]:
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)", (PREFIX + "task:" + replay["task_id"], dump({**replay, "receipt": key})))
        for proof in plan.get('unknown_recovery', []):
            from . import model_recovery_adapter as adapter
            row=repo._operation(db,proof['operation_id'])
            adapter.authorize(repo,db,row,key)
            task_key=PREFIX+'task:'+row['task_id']
            previous=_get(db,task_key)
            if previous is not None:
                raise FrameworkError('maintenance_ineligible','Unknown recovery cannot overwrite a prior task recovery binding')
            db.execute('INSERT INTO metadata VALUES (?,?)',(task_key,dump({'task_id':row['task_id'],'operation_id':row['operation_id'],
                'receipt':key,'kind':'model_recovery','failure':dict(db.execute('SELECT * FROM failures WHERE run_id=? AND task_id=?',(repo.run_id,row['task_id'])).fetchone() or {})})))
        if plan.get('enable_model_recovery'):
            from . import model_recovery_adapter as adapter
            adapter.put(db,adapter.PREFIX+'enabled:'+repo.run_id,{'receipt':key,'policy':plan['model_recovery_policy']})
        # runs.source_version is the active execution binding. Its original
        # value and every transition are retained in immutable maintenance facts;
        # old frozen packages fail their existing source-version guard.
        db.execute("UPDATE runs SET source_version=? WHERE run_id=?", (plan["to_source"], repo.run_id))
        if plan.get('engineering_stop'):
            # The admitted stop remains immutable in decisions and this receipt.
            # Only the current execution flag is reopened, still paused.
            db.execute('UPDATE runs SET stopped=0,stop_reason=NULL WHERE run_id=?',(repo.run_id,))
        return receipt


def unsent_grant(repo, db, row, fact):
    grant = _get(db, PREFIX + "unsent:" + row["operation_id"])
    if grant is None:
        return fact
    receipt = _get(db, grant["receipt"])
    if (not receipt or receipt["plan"]["to_source"] != source_version()
            or grant["request_ref"] != row["request_ref"] or row["send_count"] < grant["send_count"]):
        raise FrameworkError("identity_conflict", "Unsent grant no longer matches its execution/request")
    return {**fact, "exhausted": row["send_count"] >= grant["max_send_count"], "retry_at": grant["retry_at"], "maintenance_receipt": grant["receipt"]}


def recovered_task(db, task_id):
    return _get(db, PREFIX + "task:" + task_id) is not None and recovery_failure(db, task_id) is None


def failure_state(db, run_id, task_id):
    """Current execution diagnosis with immutable original failure provenance."""
    row = db.execute('SELECT code,message FROM failures WHERE run_id=? AND task_id=?',
                     (run_id, task_id)).fetchone()
    if row is None:
        return None
    original = {'code':row['code'], 'message':row['message']}
    binding = _get(db, PREFIX + 'task:' + task_id)
    current = recovery_failure(db, task_id) if binding is not None else original
    return {'task_id':task_id, 'original_failure':original,
            'current_failure':({'code':current['code'], 'message':current['message']} if current else None),
            'maintenance_receipt':binding['receipt'] if binding else None}


def recovery_failure(db, task_id):
    binding = _get(db, PREFIX + "task:" + task_id)
    if binding is None:
        return None
    current = _get(db, PREFIX + "failed:" + binding['receipt'] + ":" + task_id)
    legacy = _get(db, PREFIX + "failed-again:" + task_id)
    return current or (legacy if legacy != binding.get('prior_failure') else None)


def record_recovery_failure(db, task_id, code, message):
    binding = _get(db, PREFIX + "task:" + task_id)
    if binding is not None:
        db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (PREFIX + "failed:" + binding['receipt'] + ":" + task_id, dump({"code": code, "message": message})))
