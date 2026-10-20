"""Policy-selected resubmission of an uncommitted independent review."""
from __future__ import annotations

import json
from pydantic import ValidationError
from ..domain.contracts import FrameworkError
from ..domain.workspace import ScopedBlob
from ..domain.proposal_output import REVIEW_KINDS, validate_draft
from ..domain.review_failures import CORRECTABLE as CODES, INPUT_INTEGRITY
from .science_sources import digest
from .run_repository import dump

VERSION = "edara.proposal-review-loop/v1"
FEEDBACK = "edara.proposal-review-submission-feedback/v1"


def enabled(repo, db, target_id):
    return json.loads(repo._question(db, target_id)["data"]).get("review_loop_contract") == VERSION


def _origin_repo(repo, run_id):
    if run_id == repo.run_id:
        return repo
    from .proposal_repository import ProposalRepository
    return ProposalRepository(repo.workspace, run_id, verify=False)


def _inherited_tasks(repo, db, target_id=None):
    """Only tasks sealed in this branch's continuation ancestry are visible."""
    from .scientific_continuation import _manifest, _row
    current, seen, tasks = repo, set(), {}
    while True:
        if current.run_id in seen:
            raise FrameworkError("identity_conflict", "Inherited review ancestry contains a cycle")
        seen.add(current.run_id)
        manifest = _manifest(current, db)
        if manifest is None:
            break
        if (manifest.get("activation") or {}).get("mode") == "materials_only_validation":
            # Earlier scientific tasks remain audit history, not correction
            # opportunities. Traversing past this boundary revived old reviews
            # whose candidate artifacts were deliberately not activated.
            break
        source = _origin_repo(repo, manifest["source_run_id"])
        if source._info(db)["campaign_id"] != repo._info(db)["campaign_id"]:
            raise FrameworkError("identity_conflict", "Inherited review crosses campaign authority")
        for entry in manifest.get("unsubmitted_tasks", ()):
            if entry.get("work_kind") not in REVIEW_KINDS:
                continue
            for proof in entry.get("proof_refs", ()):
                _row(db, proof)
            owner = _origin_repo(repo, entry.get("origin_run_id") or entry.get("run_id") or source.run_id)
            identity = entry.get("original_task_id") or entry["task_id"]
            if not any(proof["table"] == "tasks" and proof["key"] == {"run_id":owner.run_id, "task_id":identity}
                       for proof in entry.get("proof_refs", ())):
                raise FrameworkError("identity_conflict", "Inherited review lacks its exact original task proof")
            task = owner._task(db, identity)
            if (entry.get("work_kind") != task.work_kind
                    or entry.get("subject_id", task.subject_id) != task.subject_id):
                raise FrameworkError("identity_conflict", "Inherited review changed its original scientific scope")
            if task.role != "reviewer" or target_id is not None and task.target_id != target_id:
                continue
            if owner._goal(db, task.target_id)["lineage_id"] != repo._goal(db, task.target_id)["lineage_id"]:
                continue
            tasks[task.task_id] = (owner, task)
        current = source
    return list(tasks.values())


def _review_owner(repo, db, task_id):
    if db.execute("SELECT 1 FROM tasks WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone():
        return repo, repo._task(db, task_id)
    for owner, task in _inherited_tasks(repo, db):
        if task.task_id == task_id:
            return owner, task
    raise FrameworkError("unauthorized", "Review predecessor is outside the exact continuation ancestry")


def inherited_review_feedback(repo, db, target_id):
    """Read original uncommitted opportunities; never grant old tasks execution."""
    result = []
    for owner, task in _inherited_tasks(repo, db, target_id):
        feedback = original(owner, db, task.task_id)
        if feedback is not None:
            result.append({**feedback, "origin_run_id": owner.run_id,
                "target_id":task.target_id, "subject_id":task.subject_id, "work_kind":task.work_kind,
                "challenge_of":task.challenge_of, "input_ids":list(task.input_artifact_ids)})
    return result


def opportunity_root(repo, db, task):
    seen = set()
    while task.correction_of:
        if task.task_id in seen:
            raise FrameworkError("corrupt_state", "Review correction ancestry is cyclic")
        seen.add(task.task_id)
        repo, parent = _review_owner(repo, db, task.correction_of)
        if (parent.role, parent.work_kind, parent.subject_id, parent.input_artifact_ids, parent.challenge_of) != (
                task.role, task.work_kind, task.subject_id, task.input_artifact_ids, task.challenge_of):
            raise FrameworkError("review_scope", "Correction changed its original independent review opportunity")
        task = parent
    return task


def _package(repo, db, task):
    from ..domain.proposal import ProposalTaskPackage
    row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (task.run_id, task.task_id)).fetchone()
    return ProposalTaskPackage.model_validate_json(row[0]) if row else None


def _reply(repo, row):
    reply = repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
    data = reply.get("data", reply)
    calls = data.get("tool_calls", ())
    if calls:
        if len(calls) != 1 or calls[0]["name"] != "ProposalDraft":
            return None
        return calls[0]["args"]
    return data.get("content", "")  # Quote opaque text; never execute or repair expressions.


def _completed_truncation(repo, db, task, row):
    """Describe a billed raw truncation without fabricating a scientific reply."""
    from langchain_core.messages import messages_from_dict
    from ..domain.live import Metering, PreparedModelCall, RawModelResponse
    from ..providers.live import _body, meter_response, parse_response, verify_prepared_call
    from .live_binding import config_for, select_profile

    if (repo.workspace.identity["mode"] != "live" or row["kind"] != "model"
            or row["phase"] != "received" or row["cost"] is None or row["hold"] or row["slot_active"]
            or row["send_count"] < 1 or row["response_ref"]):
        return None
    raw_row = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?",
                         (row["operation_id"],)).fetchone()
    meter_row = db.execute("SELECT data FROM operation_metering WHERE operation_id=?",
                           (row["operation_id"],)).fetchone()
    if raw_row is None or meter_row is None:
        return None
    try:
        request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
        saved_task = json.loads(db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?",
            (repo.run_id, task.task_id)).fetchone()[0])
        purpose, profile = select_profile(config_for(repo, db), task, request.get("model_identity"))
        prepared = PreparedModelCall.model_validate(request["prepared_call"])
        raw = RawModelResponse.model_validate(repo.blobs.get(ScopedBlob.model_validate_json(raw_row[0])))
        metering = Metering.model_validate_json(meter_row[0])
        if (purpose != "reviewer" or request.get("purpose") != purpose or request.get("task") != saved_task
                or request.get("provider_mode") != "live" or prepared.account_id != row["account_id"]
                or prepared.rate_group != row["rate_group"] or prepared.quote.model_dump(mode="json") != json.loads(row["quote"])
                or raw.request_fingerprint != prepared.request_fingerprint
                or metering.status != "metered" or metering.cost_microusd != row["cost"]
                or metering.input_tokens > prepared.input_bound or metering.output_tokens > prepared.output_limit
                or profile.capacity_policy == "max_available/v1" and not isinstance(request.get("capacity_parameters"), dict)
                or meter_response(raw, profile) != metering):
            return None
        verify_prepared_call(profile, prepared, messages=messages_from_dict(request["messages"]),
            tools=request["tools"], parameters=request.get("capacity_parameters"))
        try:
            parse_response(raw, prepared=prepared, tools=request["tools"], operation_id=row["operation_id"])
        except FrameworkError as error:
            if error.code != "model_output_truncated":
                return None
        else:
            return None
        body = _body(raw)
        message = body["choices"][0]["message"]
        if message.get("role") != "assistant" or not isinstance(message.get("content") or "", str):
            return None
    except (KeyError, TypeError, ValueError, AttributeError, FrameworkError):
        return None
    usage = body["usage"]
    return {"raw_response": json.loads(raw_row[0]), "request_fingerprint": prepared.request_fingerprint,
        "metering": metering.model_dump(mode="json"), "output_limit": prepared.output_limit,
        "completion_tokens": usage["completion_tokens"],
        "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0),
        "payload": {"status": "no_complete_formal_submission", "content": message.get("content") or "",
                    "tool_calls": message.get("tool_calls") or []}}


def original(repo, db, task_id):
    owner, task = _review_owner(repo, db, task_id)
    if owner.run_id != repo.run_id:
        feedback = original(owner, db, task_id)
        return {**feedback, "origin_run_id": owner.run_id} if feedback is not None else None
    if task.role != "reviewer" or task.work_kind not in REVIEW_KINDS or not enabled(repo, db, task.target_id):
        return None
    if repo._receipt(db, task_id) is not None:
        return None  # Valid negative reviews cannot acquire another draw.
    failure = db.execute("SELECT code,message FROM failures WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    package = _package(repo, db, task)
    if failure is None or failure["code"] not in CODES or package is None:
        return None
    # unbound_condition also names broken stored provenance. A Reviewer cannot
    # repair those inputs; only its own declarations may acquire feedback.
    from ..design.rules import _bound_materials, validate_assessment
    inputs = [repo._any_artifact(db, key) for key in task.input_artifact_ids]
    # Currency is evaluated by current() so old failures can become superseded.
    # Here validate the immutable version's structure, even after invalidation.
    candidates = {r["artifact_id"]: {**r, "current": True} for r in inputs if r["kind"] == "candidate"}
    try:
        for record in candidates.values():
            _bound_materials(record)
        for record in inputs:
            if record["kind"] == "assessment":
                validate_assessment(candidates[record["data"]["candidate_id"]], record["data"])
    except (FrameworkError, ValueError, KeyError):
        return None
    repair = db.execute("SELECT * FROM format_repairs WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    row = (db.execute("SELECT * FROM operations WHERE operation_id=?", (repair["original_operation_id"],)).fetchone()
           if repair and failure["code"] != "model_output_truncated" else db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' "
               + ("" if failure["code"] == "model_output_truncated" else "AND response_ref IS NOT NULL ")
               + "ORDER BY rowid DESC LIMIT 1", (repo.run_id, task_id)).fetchone())
    if row is None or row["phase"] != "received" or row["task_id"] != task_id:
        return None
    truncated = _completed_truncation(repo, db, task, row) if failure["code"] == "model_output_truncated" else None
    if failure["code"] == "model_output_truncated" and truncated is None:
        return None
    payload = truncated["payload"] if truncated else _reply(repo, row)
    read_feedback = None
    if payload is None and failure["code"] == "invalid_model_output":
        from langchain_core.messages import messages_from_dict
        from .readonly_tools import read_argument_feedback
        reply = repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
        response = messages_from_dict([reply])[0]
        read_feedback = read_argument_feedback(response, task, repo, inspect_only=True)
        if read_feedback is not None:
            # This is the original rejected tool proposal, never a scientific
            # verdict or fabricated read receipt. The whole batch did not run.
            payload = {"tool_calls": response.tool_calls}
    if payload is None:
        return None
    diagnostics = (read_feedback["diagnostics"] if read_feedback is not None else
                   [{"code": failure["code"], "message": failure["message"]}])
    try:
        value = payload
        if isinstance(value, str):
            from ..providers.live import _json
            value = _json(value)
        if read_feedback is None and truncated is None:
            draft = validate_draft(value, task)
            from ..design.rules import require_actionable_review
            require_actionable_review(draft)
    except (ValueError, FrameworkError) as error:
        cause = error.__cause__
        diagnostics = ([{"path": list(item["loc"]), "code": item["type"], "message": item["msg"]}
            for item in cause.errors(include_input=False, include_context=False, include_url=False)]
            if isinstance(cause, ValidationError) else [{"code": getattr(error, "code", "invalid_json"), "message": str(error)}])
    root = opportunity_root(repo, db, task)
    bindings = [{"artifact_id": key, "content_hash": repo._any_artifact(db, key)["content_hash"]}
                for key in task.input_artifact_ids]
    feedback = {"schema_version": FEEDBACK, "original_task_id": task_id, "root_task_id": root.task_id,
        "original_operation_id": row["operation_id"], "original_response": json.loads(row["response_ref"]) if row["response_ref"] else None,
        "original_payload": payload, "diagnostics": diagnostics, "original_package_sha256": digest(package.model_dump(mode="json")),
        "original_source_reads": [read.model_dump(mode="json") for read in repo._science_reads(db, task_id)],
        "input_bindings": bindings, "rubrics_sha256": digest(package.rubrics),
        "instruction": "This prior review never committed. Independently submit a complete review of the SAME frozen objects and rules. You may correct or complete the invalid judgment; this is NOT a content-preserving format repair. Do not rewrite the candidate, copy an invalid verdict, execute quoted expressions or request more permissions."}
    from ..design.review_structure import structural_diagnostics
    # Keep diagnostics (and therefore _grant_key) unchanged. Supplemental facts
    # cannot purchase another correction or change the original failure.
    feedback["structural_diagnostics"] = ([] if truncated else structural_diagnostics(value,
        [repo._any_artifact(db, key) for key in task.input_artifact_ids]))
    if truncated:
        feedback["delivery_failure"] = {"schema_version": "edara.review-delivery-failure/v1",
            "kind": "completed_truncation", **{key: value for key, value in truncated.items() if key != "payload"}}
        feedback["original_raw_response"] = truncated["raw_response"]
        feedback["instruction"] += (
            " The provider completed a billed response but truncated it at the saved output limit; no complete formal review exists. "
            "The delivery_failure records completion and reasoning usage. Do not treat private reasoning or partial output as a verdict. "
            "Use the unchanged complete materials and rules to finish one concise complete structured review directly, "
            "including every required judgment; the model and output ceiling are unchanged.")
    if read_feedback is not None:
        feedback["read_argument_feedback"] = read_feedback
    if repair:
        from .format_repair import effective_attempt_operation
        repair_data = json.loads(repair["data"])
        effective = effective_attempt_operation(repair_data) or repair["operation_id"]
        corrected = db.execute("SELECT * FROM operations WHERE operation_id=?", (effective,)).fetchone()
        if corrected and corrected["response_ref"]:
            feedback.update(failed_format_operation_id=corrected["operation_id"],
                failed_format_response=json.loads(corrected["response_ref"]), failed_format_payload=_reply(repo, corrected),
                failed_format_attempts=list(repair_data.get("attempts", ())))
    return feedback


def _grant_key(repo, db, task, feedback):
    from .research_progress import _materials, lineage_for
    records, materials, obligations = _materials(db, repo.run_id)
    sources = {doc.source_id:doc.raw.sha256 for doc in repo._target_documents(db,task.target_id)}
    def normalize(value):
        if isinstance(value,str):
            if value in materials: return materials[value]
            if value in sources: return sources[value]
            if value in records:
                record = records[value]
                if record["kind"].removesuffix("_challenge") in {"assessment", "comparison", "proposal_review", "selection"}:
                    # A renamed review, preference explanation or finding key
                    # is not a new scientific correction opportunity.
                    refs = {key:normalize(item) for key,item in record["data"].items() if key in {
                        "candidate_id", "candidate_ids", "assessment_ids", "method_id", "plan_id", "comparison_id"}}
                    refs = {key:sorted(set(item)) if isinstance(item,list) else item for key,item in refs.items()}
                    issues = sorted({digest(item):item for item in obligations[value]}.values(),key=digest)
                    return digest({"kind":record["kind"], "objects":refs, "obligations":issues})
                return digest(normalize(record["data"]))
            return value
        if isinstance(value,(list,tuple)): return [normalize(item) for item in value]
        if isinstance(value,dict): return {key:normalize(item) for key,item in value.items()}
        return value
    # Canonical scientific content, not run/response IDs or reviewer wording.
    science = [normalize(key) for key in task.input_artifact_ids]
    package = _package(repo, db, task)
    evidence = sorted({normalize(key) for key in (*package.evidence_view.artifact_ids, *package.evidence_view.counterevidence_ids)})
    errors = sorted((str(item.get("path", "")), item["code"]) for item in feedback["diagnostics"])
    return "review-correction:" + lineage_for(repo, db, task.target_id) + ":" + digest(
        [task.work_kind, bool(task.challenge_of), sorted(set(science)), evidence, feedback["rubrics_sha256"], errors])


def _children(repo, db, task_id):
    return [_origin_repo(repo, row[0])._task(db, row[1]) for row in db.execute(
        "SELECT t.run_id,t.task_id FROM tasks t JOIN runs r USING(run_id) WHERE r.campaign_id=? "
        "AND json_extract(t.data,'$.correction_of')=?", (repo._info(db)["campaign_id"], task_id))]


def handled(repo, db, task_id, seen=()):
    if task_id in seen:
        raise FrameworkError("corrupt_state", "Review correction ancestry is cyclic")
    children = _children(repo, db, task_id)
    if len(children) != 1:
        return False
    child = children[0]
    package = _package(repo, db, child)
    if package is None or not package.review_submission_feedback or package.review_submission_feedback["original_task_id"] != task_id:
        return False
    owner = _origin_repo(repo, child.run_id)
    receipt = owner._receipt(db, child.task_id)
    return bool(receipt and receipt.status == "recorded" or handled(owner, db, child.task_id, (*seen, task_id)))


def current(repo, db, task, feedback):
    if any(not repo._any_artifact(db, item["artifact_id"])["current"] or
           repo._any_artifact(db, item["artifact_id"])["content_hash"] != item["content_hash"] for item in feedback["input_bindings"]):
        return False
    package = _package(repo, db, task)
    if package is None or package.problem.model_dump(mode="json") != repo._goal(db, task.target_id)["problem"]:
        return False
    if task.challenge_of:
        from .review_pairs import binding
        primary = repo._any_artifact(db, task.challenge_of)
        if not primary["current"] or package.challenge_binding != binding(repo, db, primary):
            return False
    history = set(package.historical_artifact_ids)
    if any(not repo._any_artifact(db, key)["current"] for key in package.artifact_ids if key not in history):
        return False
    inputs = [repo._any_artifact(db, key) for key in task.input_artifact_ids]
    atoms = {use["atom_id"] for record in inputs if record["kind"] == "candidate" for use in record["data"]["material_uses"]}
    if repo._evidence_view(db, task.target_id, atoms).fingerprint != package.evidence_view.fingerprint:
        return False
    from ..domain.science import ReadRecord
    reads = tuple(ReadRecord.model_validate(value) for value in feedback["original_source_reads"])
    if feedback.get("origin_run_id") and feedback["origin_run_id"] != repo.run_id:
        actual = {span.span_id: (document.document_id, span.text_sha256)
                  for document in repo._target_documents(db, task.target_id) for span in document.spans}
        if any(actual.get(read.span_id) != (read.document_id, read.text_sha256) for read in reads):
            return False
    records = {key:repo._any_artifact(db,key) for key in package.artifact_ids}
    live_reads = repo._live_source_reads(db, package, records, reads)
    return repo._reads_current(db, [read.model_dump(mode="json") for read in live_reads])


def states(repo, db, target_id):
    if not enabled(repo, db, target_id):
        return []
    from .source_review_feedback import _remaining
    result = []
    tasks = [(repo, repo._task(db, row[0])) for row in db.execute("SELECT task_id FROM failures WHERE run_id=?", (repo.run_id,))]
    tasks.extend(_inherited_tasks(repo, db, target_id))
    for owner, task in tasks:
        if task.target_id != target_id:
            continue
        feedback = original(repo, db, task.task_id)
        if feedback is None:
            continue
        children = _children(repo, db, task.task_id)
        remaining = _remaining(owner, db, task)
        used = db.execute("SELECT 1 FROM metadata WHERE key=?", (_grant_key(owner, db, task, feedback),)).fetchone()
        status = ("handled" if handled(repo, db, task.task_id) else "superseded" if not current(repo, db, task, feedback) else "in_correction" if children else
                  "available" if remaining and not used and current(repo, db, task, feedback) else "unavailable")
        result.append({"original_task_id": task.task_id, "root_task_id": feedback["root_task_id"], "status": status,
            "work_kind": task.work_kind, "subject_id": task.subject_id, "input_ids": list(task.input_artifact_ids),
            "challenge_of": task.challenge_of, "remaining": remaining, "diagnostics": feedback["diagnostics"],
            "feedback_sha256": digest(feedback), "successor_task_ids": [t.task_id for t in children],
            **({"origin_run_id":owner.run_id} if owner.run_id != repo.run_id else {})})
    return result


def corrected_package(repo, db, parent, task, feedback):
    package = _package(repo, db, parent)
    inherited = parent.run_id != repo.run_id
    if inherited:
        package = repo._make_proposal_package(db, task)
    reads = feedback["original_source_reads"]
    if any(read["document_id"] not in package.document_ids for read in reads):
        raise FrameworkError("review_scope", "Original review read outside its frozen document authority")
    package = package.model_copy(update={"task_id":task.task_id, "package_id":task.package_id,
        "required_span_ids":tuple(sorted(set(package.required_span_ids) | {r["span_id"] for r in reads})),
        "review_submission_feedback":None})
    if inherited:
        feedback = {**feedback, "continuation_package_sha256": digest(package.model_dump(mode="json"))}
    return package.model_copy(update={"review_submission_feedback":feedback})


def admit(repo, db, task, offer):
    from .source_review_feedback import _remaining
    owner, parent = _review_owner(repo, db, task.correction_of)
    feedback = original(repo, db, parent.task_id)
    remaining = _remaining(owner, db, parent)
    if (feedback is None or digest(feedback) != offer["feedback_sha256"] or not remaining
            or _children(repo, db, parent.task_id) or not current(repo, db, parent, feedback)
            or (task.work_kind, task.subject_id, task.input_artifact_ids, task.challenge_of) !=
               (parent.work_kind, parent.subject_id, parent.input_artifact_ids, parent.challenge_of)):
        raise FrameworkError("stale_dependency", "Review resubmission no longer matches its original failure")
    key = _grant_key(owner, db, parent, feedback)
    if db.execute("SELECT 1 FROM metadata WHERE key=?", (key,)).fetchone():
        raise FrameworkError("review_no_progress", "The same scientific inputs and submission defect already used this correction")
    scope = task.task_id + ":review-correction"
    db.execute("INSERT INTO scopes VALUES (?,?,?,?,?)", (scope, repo._info(db)["campaign_id"],
        parent.budget_scope_id, remaining["microusd"], remaining["model_calls"] if remaining["model_calls"] is not None else 0))
    task = task.model_copy(update={"account_id":parent.account_id, "rate_group":parent.rate_group,
        "allowed_capabilities":parent.allowed_capabilities, "budget_scope_id":scope,
        "resources":parent.resources.model_copy(update={"max_model_calls":remaining["model_calls"],
            "max_tool_calls":remaining["tool_calls"], "budget_usd":remaining["microusd"] / 1_000_000})})
    package = corrected_package(repo, db, parent, task, feedback)
    db.execute("INSERT INTO metadata VALUES (?,?)", (key,dump({"run_id":repo.run_id,"task_id":task.task_id,
        "original_task_id":parent.task_id,"feedback_sha256":digest(feedback)})))
    return task, package


def require_binding(repo, db, task, package):
    feedback = package.review_submission_feedback
    if not task.correction_of or feedback is None:
        raise FrameworkError("review_scope", "Review correction lacks its bound original submission")
    _, parent = _review_owner(repo, db, task.correction_of)
    if parent.run_id == repo.run_id:
        expected = corrected_package(repo, db, parent, task, feedback)
        matches = package == expected and feedback == original(repo, db, parent.task_id)
    else:
        base = package.model_copy(update={"review_submission_feedback":None})
        origin = {key:value for key,value in feedback.items() if key != "continuation_package_sha256"}
        matches = (feedback.get("continuation_package_sha256") == digest(base.model_dump(mode="json"))
            and origin == original(repo, db, parent.task_id)
            and (task.role,task.work_kind,task.subject_id,task.input_artifact_ids,task.challenge_of) ==
                (parent.role,parent.work_kind,parent.subject_id,parent.input_artifact_ids,parent.challenge_of)
            and {read["span_id"] for read in origin["original_source_reads"]} <= set(package.required_span_ids))
    if (not matches
            or [child.task_id for child in _children(repo, db, parent.task_id)] != [task.task_id]):
        raise FrameworkError("review_scope", "Review correction has conflicting original bindings")


def deliver_source_original(repo, package):
    feedback = package.submission_feedback
    if feedback is None:
        return None
    reply = repo.blobs.get(feedback.original_response)
    value = {"schema_version":"edara.source-review-original-delivery/v1", "original_task_id":feedback.original_task_id,
        "original_operation_id":feedback.original_operation_id, "original_response":feedback.original_response.model_dump(mode="json"),
        "reply":reply, "reply_sha256":digest(reply), "status":"uncommitted_prior_review_not_scientific_evidence"}
    if feedback.schema_version:
        from ..domain.science_output import draft_schema
        value["expected_output_contract"] = draft_schema("review", material_coverage=bool(package.material_coverage),
            review_artifact_ids=package.review_artifact_ids)
    if feedback.failed_format_response is not None:
        fixed = repo.blobs.get(feedback.failed_format_response)
        value["failed_format"] = {"operation_id":feedback.failed_format_operation_id,
            "response":feedback.failed_format_response.model_dump(mode="json"), "reply":fixed,
            "reply_sha256":digest(fixed), "status":"uncommitted_prior_review_not_scientific_evidence"}
    return value
