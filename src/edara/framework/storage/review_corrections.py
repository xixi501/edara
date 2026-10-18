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


def opportunity_root(repo, db, task):
    seen = set()
    while task.correction_of:
        if task.task_id in seen:
            raise FrameworkError("corrupt_state", "Review correction ancestry is cyclic")
        seen.add(task.task_id)
        parent = repo._task(db, task.correction_of)
        if (parent.role, parent.work_kind, parent.subject_id, parent.input_artifact_ids, parent.challenge_of) != (
                task.role, task.work_kind, task.subject_id, task.input_artifact_ids, task.challenge_of):
            raise FrameworkError("review_scope", "Correction changed its original independent review opportunity")
        task = parent
    return task


def _package(repo, db, task):
    from ..domain.proposal import ProposalTaskPackage
    row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()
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


def original(repo, db, task_id):
    task = repo._task(db, task_id)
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
           if repair else db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' "
               "AND response_ref IS NOT NULL ORDER BY rowid DESC LIMIT 1", (repo.run_id, task_id)).fetchone())
    if row is None or row["phase"] != "received" or row["task_id"] != task_id:
        return None
    payload = _reply(repo, row)
    if payload is None:
        return None
    diagnostics = [{"code": failure["code"], "message": failure["message"]}]
    try:
        value = payload
        if isinstance(value, str):
            from ..providers.live import _json
            value = _json(value)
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
        "original_operation_id": row["operation_id"], "original_response": json.loads(row["response_ref"]),
        "original_payload": payload, "diagnostics": diagnostics, "original_package_sha256": digest(package.model_dump(mode="json")),
        "original_source_reads": [read.model_dump(mode="json") for read in repo._science_reads(db, task_id)],
        "input_bindings": bindings, "rubrics_sha256": digest(package.rubrics),
        "instruction": "This prior review never committed. Independently submit a complete review of the SAME frozen objects and rules. You may correct or complete the invalid judgment; this is NOT a content-preserving format repair. Do not rewrite the candidate, copy an invalid verdict, execute quoted expressions or request more permissions."}
    from ..design.review_structure import structural_diagnostics
    # Keep diagnostics (and therefore _grant_key) unchanged. Supplemental facts
    # cannot purchase another correction or change the original failure.
    feedback["structural_diagnostics"] = structural_diagnostics(value,
        [repo._any_artifact(db, key) for key in task.input_artifact_ids])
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
    return [repo._task(db, row[0]) for row in db.execute("SELECT task_id FROM tasks WHERE run_id=? "
        "AND json_extract(data,'$.correction_of')=?", (repo.run_id, task_id))]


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
    receipt = repo._receipt(db, child.task_id)
    return bool(receipt and receipt.status == "recorded" or handled(repo, db, child.task_id, (*seen, task_id)))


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
    records = {key:repo._any_artifact(db,key) for key in package.artifact_ids}
    live_reads = repo._live_source_reads(db, package, records, reads)
    return repo._reads_current(db, [read.model_dump(mode="json") for read in live_reads])


def states(repo, db, target_id):
    if not enabled(repo, db, target_id):
        return []
    from .source_review_feedback import _remaining
    result = []
    for row in db.execute("SELECT task_id FROM failures WHERE run_id=?", (repo.run_id,)):
        task = repo._task(db, row[0])
        if task.target_id != target_id:
            continue
        feedback = original(repo, db, task.task_id)
        if feedback is None:
            continue
        children = _children(repo, db, task.task_id)
        remaining = _remaining(repo, db, task)
        used = db.execute("SELECT 1 FROM metadata WHERE key=?", (_grant_key(repo, db, task, feedback),)).fetchone()
        status = ("handled" if handled(repo, db, task.task_id) else "superseded" if not current(repo, db, task, feedback) else "in_correction" if children else
                  "available" if remaining and not used and current(repo, db, task, feedback) else "unavailable")
        result.append({"original_task_id": task.task_id, "root_task_id": feedback["root_task_id"], "status": status,
            "work_kind": task.work_kind, "subject_id": task.subject_id, "input_ids": list(task.input_artifact_ids),
            "challenge_of": task.challenge_of, "remaining": remaining, "diagnostics": feedback["diagnostics"],
            "feedback_sha256": digest(feedback), "successor_task_ids": [t.task_id for t in children]})
    return result


def corrected_package(repo, db, parent, task, feedback):
    package = _package(repo, db, parent)
    reads = feedback["original_source_reads"]
    if any(read["document_id"] not in package.document_ids for read in reads):
        raise FrameworkError("review_scope", "Original review read outside its frozen document authority")
    return package.model_copy(update={"task_id":task.task_id, "package_id":task.package_id,
        "required_span_ids":tuple(sorted(set(package.required_span_ids) | {r["span_id"] for r in reads})),
        "review_submission_feedback":feedback})


def admit(repo, db, task, offer):
    from .source_review_feedback import _remaining
    parent = repo._task(db, task.correction_of)
    feedback = original(repo, db, parent.task_id)
    remaining = _remaining(repo, db, parent)
    if (feedback is None or digest(feedback) != offer["feedback_sha256"] or not remaining
            or _children(repo, db, parent.task_id) or not current(repo, db, parent, feedback)
            or (task.work_kind, task.subject_id, task.input_artifact_ids, task.challenge_of) !=
               (parent.work_kind, parent.subject_id, parent.input_artifact_ids, parent.challenge_of)):
        raise FrameworkError("stale_dependency", "Review resubmission no longer matches its original failure")
    key = _grant_key(repo, db, parent, feedback)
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
    parent = repo._task(db, task.correction_of)
    expected = corrected_package(repo, db, parent, task, feedback)
    if (package != expected or feedback != original(repo, db, parent.task_id)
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
