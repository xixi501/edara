"""Bound author resubmissions for observed submission defects, using one lifecycle.

The module and defect table retain their original names for frozen history.
New packages write author_feedback; synthesis_feedback is read-only legacy data.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.science import ScienceDraft, AuthorSubmissionFeedback, TaskPackage
from ..domain.workspace import ScopedBlob
from .science_sources import digest
from .source_review_feedback import _remaining
from .workspace import dump


def feedback_for(package):
    if package.author_feedback is not None:
        return package.author_feedback
    if package.synthesis_feedback is None:
        return None
    data = package.synthesis_feedback.model_dump(mode="json")
    data["original_payload"] = data.pop("original_draft")
    return AuthorSubmissionFeedback(category="ineligible_evidence", work_kind="synthesize", **data)


def _lineage(repo, db, target_id):
    author = db.execute("SELECT value FROM metadata WHERE key='extension:author-correction'").fetchone()
    if author is not None and author[0] != "edara.author-correction/v1":
        raise FrameworkError("unsupported_progress", "Author correction extension differs")
    row = db.execute("SELECT value FROM metadata WHERE key='extension:synthesis-correction'").fetchone()
    if row is None:
        return None
    if row[0] != "edara.synthesis-correction/v1":
        raise FrameworkError("unsupported_progress", "Synthesis correction extension differs")
    from .research_progress import lineage_for
    return lineage_for(repo, db, target_id)


def _state(repo, db, task, package):
    question = repo._question(db, task.target_id)
    if (question["revision"] != package.question_revision or question["evidence_revision"] != package.evidence_revision
            or set(package.document_ids) != {doc.document_id for doc in repo._target_documents(db, task.target_id)}):
        return None
    bindings, reviews = [], []
    for identity in package.artifact_ids:
        artifact = repo._artifact(db, identity)
        current = repo._artifact_current(db, artifact)
        saved = [json.loads(row[0]) for row in db.execute(
            "SELECT data FROM science_reviews WHERE run_id=? AND artifact_id=? ORDER BY rowid", (repo.run_id, identity))]
        bindings.append({"artifact_id": identity, "content_sha256": digest(artifact["data"]),
            "current": current, "usable": repo._artifact_usable(db, artifact), "review_status": artifact["review_status"],
            "review_hashes": [digest(value) for value in saved]})
        for value in saved:
            reviews.append({**{key: value[key] for key in ("review_id", "artifact_id", "verdict", "reason", "span_ids") if key in value},
                            "record_sha256": digest(value)})
    eligible = tuple(sorted(item["artifact_id"] for item in bindings if item["usable"]))
    if package.eligible_evidence_ids is not None and eligible != tuple(sorted(package.eligible_evidence_ids)):
        return None
    return bindings, reviews, eligible


def _synthesis_original(repo, db, task_id):
    task = repo._task(db, task_id)
    if task.work_kind != "synthesize" or task.role != "evidence":
        return None
    package = repo._package(db, task)
    state = _state(repo, db, task, package)
    if state is None:
        return None
    candidates = []
    for row in db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' "
                          "AND phase='received' AND response_ref IS NOT NULL ORDER BY rowid", (repo.run_id, task_id)):
        response = repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
        data = response.get("data", response)
        values = [call["args"] for call in data.get("tool_calls", ()) if call["name"] == "ScienceDraft"]
        if not data.get("tool_calls"):
            try:
                values.append(json.loads(data.get("content", "")))
            except (TypeError, ValueError):
                pass
        for value in values:
            try:
                draft = ScienceDraft.model_validate(value)
            except ValueError:
                continue
            if draft.kind == "synthesize":
                candidates.append((row, draft))
    if len(candidates) != 1:
        return None
    row, draft = candidates[0]
    saved_package = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    if not set(draft.artifact_ids) <= set(package.artifact_ids):
        return None  # Unauthorized references are not an adoption correction.
    bindings, reviews, eligible = state
    ineligible = tuple(sorted(set(draft.artifact_ids) - set(eligible)))
    if not ineligible or not eligible:
        return None
    if repo.workspace.identity["mode"] == "live":
        from .review_diagnostics import require_request_sources
        try:
            require_request_sources(repo, package, row)
        except FrameworkError:
            return None
    from .research_progress import _materials
    _, material_bindings, _ = _materials(db, repo.run_id)
    if not set((*ineligible, *eligible)) <= material_bindings.keys():
        return None
    by_id = {item["artifact_id"]: item for item in bindings}
    # Stable source/material content and effective eligibility survive renamed
    # tasks, artifacts, review reasons and separate runs of the same problem.
    evidence = sorted({material_bindings[key] for key in eligible})
    defects = tuple(sorted({digest(["synthesis-adoption", material_bindings[key],
        by_id[key]["review_status"], evidence]) for key in ineligible}))
    parent = feedback_for(package)
    ancestors = (*parent.ancestor_task_ids, parent.original_task_id) if parent else ()
    return AuthorSubmissionFeedback(category="ineligible_evidence", work_kind="synthesize", code="unreviewed_evidence",
        original_task_id=task_id, original_operation_id=row["operation_id"],
        original_response=ScopedBlob.model_validate_json(row["response_ref"]), original_package_sha256=digest(json.loads(saved_package[0])),
        original_payload=draft.model_dump(mode="json"), ineligible_artifact_ids=ineligible, eligible_evidence_ids=eligible,
        artifact_bindings=tuple(bindings), original_reviews=tuple(reviews), state_fingerprint=digest(bindings),
        defect_keys=defects, ancestor_task_ids=ancestors)


def _raw_draft(repo, row):
    """Only one complete original object; never salvage broken/mixed calls."""
    if row["phase"] != "received" or not row["response_ref"]:
        return None
    response = repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
    data = response.get("data", response)
    finish = data.get("response_metadata", {}).get("finish_reason")
    if finish not in {"stop", "tool_calls"} and not (finish is None and repo.workspace.identity["mode"] == "simulation"):
        return None
    if data.get("invalid_tool_calls"):
        return None
    calls = data.get("tool_calls", ())
    if calls:
        if len(calls) != 1 or calls[0].get("name") != "ScienceDraft":
            return None
        value = calls[0].get("args")
    else:
        from ..providers.live import _json
        try:
            value = _json(data.get("content", ""))
        except (TypeError, ValueError):
            return None
    return value if isinstance(value, dict) and value.get("kind") == "extract" else None


def _structural_contract(value):
    if isinstance(value, dict):
        return {key: _structural_contract(child) for key, child in value.items() if key not in {"title", "description"}}
    if isinstance(value, list):
        return [_structural_contract(child) for child in value]
    return value


def _extract_original(repo, db, task_id):
    task = repo._task(db, task_id)
    if task.work_kind != "extract" or task.role != "evidence":
        return None
    failure = db.execute("SELECT code FROM failures WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    repair = db.execute("SELECT * FROM format_repairs WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    if failure is None or failure[0] != "scientific_change_in_format_repair" or repair is None:
        return None
    package = repo._package(db, task)
    state = _state(repo, db, task, package)
    if state is None:
        return None
    rows = list(db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' ORDER BY rowid",
                           (repo.run_id, task_id)))
    candidates = [(row, payload) for row in rows if row["operation_id"] != repair["operation_id"]
                  and (payload := _raw_draft(repo, row)) is not None]
    fixed_rows = [row for row in rows if row["operation_id"] == repair["operation_id"]]
    if len(candidates) != 1 or len(fixed_rows) != 1:
        return None
    row, payload = candidates[0]
    fixed_row = fixed_rows[0]
    fixed = _raw_draft(repo, fixed_row)
    if row["operation_id"] != repair["original_operation_id"] or fixed is None:
        return None
    try:
        ScienceDraft.model_validate(payload)
    except ValidationError as error:
        errors = error.errors(include_input=False, include_context=False, include_url=False)
    else:
        return None
    extra, field_errors = (), ()
    if errors and all(item["type"] == "extra_forbidden" and len(item["loc"]) == 1 for item in errors):
        category = "extra_shape"
        extra = tuple(sorted(item["loc"][0] for item in errors))
        if any(payload[key] in (None, "", [], {}) for key in extra):
            return None
        known = {key: value for key, value in payload.items() if key not in extra}
    elif errors and all(item["type"] == "literal_error" for item in errors):
        category = "invalid_choice"
        # Only identify an author-owned correction. Never guess an enum value,
        # treat the failed format response as submitted science, or alter it.
        known = deepcopy(payload)
        for item in errors:
            left, right = known, fixed
            try:
                for key in item["loc"][:-1]:
                    left, right = left[key], right[key]
                key = item["loc"][-1]
                if not isinstance(left[key], str) or not left[key].strip():
                    return None
                left[key] = right[key]
            except (KeyError, IndexError, TypeError):
                return None
        field_errors = tuple({**item, "loc": list(item["loc"])} for item in errors)
    else:
        return None
    # Strict JSON equality also rejects bool/number and integer/float changes.
    if digest(fixed) != digest(known):
        return None
    from ..domain.science_output import validate_draft
    try:
        known_draft = validate_draft(fixed, task, material_coverage=bool(package.material_coverage))
    except FrameworkError:
        return None
    from .format_repair import semantic_form
    repair_data = json.loads(repair["data"])
    if (repair_data.get("content_fingerprint") != digest(semantic_form(payload))
            or semantic_form(payload) == semantic_form(fixed)):
        return None
    reads = repo._science_reads(db, task_id)
    if not reads or any(read.run_id != repo.run_id or read.task_id != task_id for read in reads):
        return None
    declared = set(known_draft.span_ids)
    for item in (*known_draft.atoms, *known_draft.statements, *known_draft.source_screenings):
        declared.update(item.span_ids)
    atoms = {item.key for item in known_draft.atoms}
    statements = {item.key for item in known_draft.statements}
    missing_endpoints = tuple({"type": "draft_reference", "loc": ["relations", index, field],
        "msg": "Relation endpoint is not defined in this author's draft; reconsider the source and submit a complete bound draft.",
        "declared_keys": sorted(keys)}
        for index, item in enumerate(known_draft.relations)
        for field, keys in (("atom_key", atoms), ("statement_key", statements)) if getattr(item, field) not in keys)
    if (not declared <= {read.span_id for read in reads} or not set(known_draft.artifact_ids) <= set(package.artifact_ids)
            or len(atoms) != len(known_draft.atoms) or len(statements) != len(known_draft.statements)
            or len({item.key for item in known_draft.relations}) != len(known_draft.relations)
            or category == "extra_shape" and missing_endpoints
            or any(item.source_id not in package.source_ids for item in known_draft.source_screenings)):
        return None
    # A missing key inside this author's complete draft is returned as a defect,
    # never rebound to another statement by the program. External artifact and
    # source permissions above remain strict. Submission still validates keys.
    field_errors = (*field_errors, *missing_endpoints)
    from .review_diagnostics import require_request_sources
    try:
        # The original extract grant often has no mandatory spans. The actual
        # parent reads, including their bodies on the wire, are the authority.
        require_request_sources(repo, package.model_copy(update={"required_span_ids": tuple(read.span_id for read in reads)}), row)
    except FrameworkError:
        return None
    documents = repo._target_documents(db, task.target_id)
    by_document = {document.document_id: document for document in documents}
    spans = {span.span_id: span for document in documents for span in document.spans}
    if any(read.span_id not in spans or spans[read.span_id].text_sha256 != read.text_sha256 for read in reads):
        return None
    if any(any(by_document[spans[identity].document_id].source_id != item.source_id for identity in item.span_ids)
           for item in known_draft.source_screenings):
        return None
    request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
    schemas = [tool["function"]["parameters"] for tool in request.get("tools", ())
        if tool.get("type") == "function" and tool.get("function", {}).get("name") == "ScienceDraft"]
    if len(schemas) != 1:
        return None
    documents_bound = tuple({"document_id": document.document_id, "raw_sha256": document.raw.sha256,
        "text_sha256": document.text.sha256, "parser": document.parser.model_dump(mode="json")} for document in documents)
    # A different note name, wording, local reread set or execution/source label
    # cannot reopen the same extra-shape defect on the same authorized corpus.
    stable_documents = sorted({(item["raw_sha256"], item["text_sha256"]) for item in documents_bound})
    defect = digest(["extract-extra-shape" if category == "extra_shape" else "extract-invalid-choice",
                     stable_documents, _structural_contract(schemas[0])])
    parent = feedback_for(package)
    ancestors = (*parent.ancestor_task_ids, parent.original_task_id) if parent else ()
    saved_package = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    return AuthorSubmissionFeedback(category=category, work_kind="extract", code="scientific_change_in_format_repair",
        original_task_id=task_id, original_operation_id=row["operation_id"], original_response=ScopedBlob.model_validate_json(row["response_ref"]),
        original_package_sha256=digest(json.loads(saved_package[0])), original_payload=payload,
        original_read_set=reads, document_bindings=documents_bound, artifact_bindings=tuple(state[0]), original_reviews=tuple(state[1]), extra_fields=extra,
        field_errors=field_errors,
        failed_format_operation_id=fixed_row["operation_id"], failed_format_response=ScopedBlob.model_validate_json(fixed_row["response_ref"]),
        failed_format_payload=fixed, state_fingerprint=digest([documents_bound, state[0], [read.model_dump(mode="json") for read in reads]]),
        defect_keys=(defect,), ancestor_task_ids=ancestors)


def _original(repo, db, task_id):
    kind = repo._task(db, task_id).work_kind
    if kind == "synthesize":
        return _synthesis_original(repo, db, task_id)
    if kind == "extract":
        return _extract_original(repo, db, task_id)
    return None


def _successors(repo, db, original_task_id):
    return [(row["task_id"], TaskPackage.model_validate_json(row["data"])) for row in db.execute(
        "SELECT task_id,data FROM packages WHERE run_id=? AND (json_extract(data,'$.author_feedback.original_task_id')=? "
        "OR json_extract(data,'$.synthesis_feedback.original_task_id')=?)", (repo.run_id, original_task_id, original_task_id))]


def _handled(repo, db, successors, seen=()):
    if len(successors) != 1 or successors[0][0] in seen:
        return False
    task_id, package = successors[0]
    receipt = db.execute("SELECT data FROM commits WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    kinds = ("anchor",) if feedback_for(package).work_kind == "synthesize" else ("atom", "statement", "relation", "source_screening")
    if receipt and json.loads(receipt[0])["status"] == "recorded" and db.execute(
            "SELECT 1 FROM artifact_tasks t JOIN science_artifacts a USING(run_id,artifact_id) "
            "WHERE t.run_id=? AND t.task_id=? AND a.kind IN (" + ",".join("?" for _ in kinds) + ")",
            (repo.run_id, task_id, *kinds)).fetchone():
        return True
    return _handled(repo, db, _successors(repo, db, task_id), (*seen, task_id))


def _unused(db, lineage, feedback):
    return bool(lineage) and not any(db.execute(
        "SELECT 1 FROM research_synthesis_corrections WHERE lineage_id=? AND defect_key=?", (lineage, key)).fetchone()
        for key in feedback.defect_keys)


def states(repo, db, target_id):
    result = []
    lineage = _lineage(repo, db, target_id)
    for row in db.execute("SELECT f.task_id FROM failures f JOIN tasks t USING(run_id,task_id) WHERE f.run_id=? "
        "AND json_extract(t.data,'$.target_id')=? AND ((f.code='unreviewed_evidence' "
        "AND json_extract(t.data,'$.work_kind')='synthesize') OR (f.code='scientific_change_in_format_repair' "
        "AND json_extract(t.data,'$.work_kind')='extract')) ORDER BY f.rowid", (repo.run_id, target_id)):
        successors = _successors(repo, db, row["task_id"])
        # A committed remedy remains a historical fact after later evidence
        # updates. It does not turn the rejected draft into an accepted artifact.
        feedback = feedback_for(successors[0][1]) if successors else _original(repo, db, row["task_id"])
        if feedback is None:
            continue
        remaining = _remaining(repo, db, repo._task(db, row["task_id"]))
        status = "handled" if _handled(repo, db, successors) else "used" if successors else "available" if (
            remaining and _unused(db, lineage, feedback)) else "unavailable"
        result.append({"original_task_id": row["task_id"], "status": status, "remaining": remaining,
            "successor_task_ids": [identity for identity, _ in successors], "feedback": feedback.model_dump(mode="json")})
    return result


def available(view, failures):
    handled = {row["original_task_id"] for name in ("source_review_feedback", "author_feedback", "synthesis_feedback")
               for row in view.get(name, ()) if row["status"] == "handled"}
    active = set(failures) - handled
    eligible = [row for row in view.get("author_feedback", ()) if row["status"] == "available"
                and active == {row["original_task_id"], *row["feedback"]["ancestor_task_ids"]}]
    return eligible[0] if len(eligible) == 1 else None


def admit(repo, db, task, offered):
    original = repo._task(db, offered["original_task_id"])
    feedback = _original(repo, db, original.task_id)
    remaining = _remaining(repo, db, original)
    lineage = _lineage(repo, db, task.target_id)
    if (feedback is None or feedback.model_dump(mode="json") != offered["feedback"] or not remaining
            or _successors(repo, db, original.task_id) or not _unused(db, lineage, feedback)):
        raise FrameworkError("stale_dependency", "Author correction no longer matches its original payload, evidence or allowance")
    if task.work_kind != feedback.work_kind or task.role != original.role:
        raise FrameworkError("illegal_action", "Author resubmission cannot change its original role or work kind")
    scope_id = task.task_id + ":author-correction"
    db.execute("INSERT INTO scopes VALUES (?,?,?,?,?)", (scope_id, repo._info(db)["campaign_id"],
        original.budget_scope_id, remaining["microusd"], remaining["model_calls"] if remaining["model_calls"] is not None else 0))
    task = task.model_copy(update={"account_id": original.account_id, "rate_group": original.rate_group,
        "allowed_capabilities": original.allowed_capabilities, "budget_scope_id": scope_id,
        "resources": original.resources.model_copy(update={"max_model_calls": remaining["model_calls"],
            "max_tool_calls": remaining["tool_calls"], "budget_usd": min(original.resources.budget_usd,
                remaining["microusd"] / 1_000_000) if original.resources.budget_usd else 0})})
    original_package = repo._package(db, original)
    required = set(original_package.required_span_ids) | {read.span_id for read in feedback.original_read_set}
    package = original_package.model_copy(update={"task_id": task.task_id, "package_id": task.package_id,
        "required_span_ids": tuple(sorted(required)), "synthesis_feedback": None, "author_feedback": feedback})
    return task, package


def record_admission(repo, db, task, package):
    feedback = feedback_for(package)
    if feedback is None:
        return
    lineage = _lineage(repo, db, task.target_id)
    if not _unused(db, lineage, feedback):
        raise FrameworkError("synthesis_no_progress", "This substantive author-submission defect already received its correction")
    for key in feedback.defect_keys:
        db.execute("INSERT INTO research_synthesis_corrections VALUES (?,?,?,?,?)",
            (lineage, key, repo.run_id, task.task_id, feedback.original_task_id))


def require_current(repo, db, task, package):
    feedback = feedback_for(package)
    if feedback is not None and (feedback != _original(repo, db, feedback.original_task_id)
            or [identity for identity, _ in _successors(repo, db, feedback.original_task_id)] != [task.task_id]):
        raise FrameworkError("stale_dependency", "Author correction no longer matches its frozen source and review state")
