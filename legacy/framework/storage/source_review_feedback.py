"""Policy-selected corrections bound to distinct saved submission defects.

Original failures remain immutable. Each defect can authorize one successor;
changed defects may continue within the original remaining resource lineage.
"""
from __future__ import annotations

from decimal import Decimal
import json
from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.science import ScienceDraft, TaskPackage, DocumentRevision, SourceReviewSubmissionFeedback, SourceReviewArtifactBinding, SourceReviewDiagnostic
from ..domain.workspace import ScopedBlob
from .science_sources import digest


MESSAGE = ("The original independent source-review submission was rejected before any verdict committed. "
    "Inspect every exact diagnostic, including missing objects, duplicate_indices, missing source declarations and uncertain-source acceptance. "
    "Submit exactly one independent judgment for every assigned review_artifact_id; no duplicate judgment is selected by the program. "
    "Independently reassess the same objects and original sources; do not copy the rejected judgments. "
    "The source-quality gate remains unchanged: accepted requires reliable original citations. "
    "Only your own justified rejected/insufficient review can create a scientific evidence gap.")

SOURCE_CODES = {"uncertain_source", "review_source_declaration", "review_coverage", "review_scope"}
SHAPE_CODES = {"invalid_model_output", "scientific_change_in_format_repair", "format_repair_ineligible", "format_repair_exhausted"}


def outstanding(repo, db, task_id, package):
    """Assigned review objects that still carry no committed verdict for this task."""
    committed = {row[0] for row in db.execute(
        "SELECT artifact_id FROM science_reviews WHERE run_id=? AND task_id=?", (repo.run_id, task_id))}
    return tuple(identity for identity in package.review_artifact_ids if identity not in committed)


def _reply(repo, row):
    if row["phase"] != "received" or not row["response_ref"]:
        return None
    response = repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
    data = response.get("data", response)
    finish = data.get("response_metadata", {}).get("finish_reason")
    if (finish not in {"stop", "tool_calls"} and not (finish is None and repo.workspace.identity["mode"] == "simulation")) or data.get("invalid_tool_calls"):
        return None
    calls = data.get("tool_calls", ())
    if calls:
        return calls[0].get("args") if len(calls) == 1 and calls[0].get("name") == "ScienceDraft" and isinstance(calls[0].get("args"), dict) else None
    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    text = content.strip()
    if text.startswith("```json\n") and text.endswith("\n```"):
        text = text[8:-4]
    elif text.startswith("```\n") and text.endswith("\n```"):
        text = text[4:-4]
    from ..providers.live import _json
    try:
        value = _json(text)
    except ValueError:
        value = content  # Opaque prose/expressions are quoted, never interpreted.
    return value if finish == "stop" or isinstance(value, dict) and value.get("kind") == "review" else None


def _shape(repo, db, task, package, payload):
    """Diagnose structure without filling, interpreting or closing judgments."""
    from ..domain.science_output import validate_draft
    reads = {r.span_id for r in repo._science_reads(db, task.task_id)}
    if isinstance(payload, dict):
        # Even partial structured declarations must stay inside the old grant.
        reviews = payload.get("reviews", ())
        items = (reviews,) if isinstance(reviews, dict) else reviews if isinstance(reviews, list) else ()
        for item in items:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("artifact_id"), str) and item["artifact_id"] not in package.artifact_ids:
                return None
            spans = item.get("span_ids")
            declared = (spans,) if isinstance(spans, str) else spans if isinstance(spans, list) else ()
            if any(isinstance(key, str) and key not in reads for key in declared):
                return None
    try:
        validate_draft(payload, task, material_coverage=bool(package.material_coverage))
    except FrameworkError as error:
        if error.code != "invalid_model_output":
            return None  # Role/scope violations are not structural rework.
        errors = (error.__cause__.errors(include_input=False, include_context=False, include_url=False)
            if isinstance(error.__cause__, ValidationError) else [])
    else:
        errors = []
    if isinstance(payload, dict) and "reviews" not in payload:
        errors.append({"loc": ("reviews",), "type": "missing"})
    result = []
    for item in errors:
        location = item["loc"]
        identity = "[submission]"
        if len(location) > 1 and location[0] == "reviews" and isinstance(location[1], int) and isinstance(payload, dict):
            review = payload["reviews"][location[1]]
            if isinstance(review, dict) and review.get("artifact_id") in package.review_artifact_ids:
                identity = review["artifact_id"]
        result.append(SourceReviewDiagnostic(artifact_id=identity, code="review_shape",
            path=".".join(map(str, location)) or "response", error_type=item["type"]))
    return tuple(result)


def _original(repo, db, task_id):
    task = repo._task(db, task_id)
    package_row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    if task.role != "reviewer" or task.work_kind != "review" or package_row is None:
        return None
    receipt = repo._receipt(db, task_id)
    if receipt is not None and receipt.status != "partial":
        return None  # A valid scientific review cannot gain another draw.
    package = TaskPackage.model_validate_json(package_row[0])
    failure = db.execute("SELECT code FROM failures WHERE run_id=? AND task_id=?", (repo.run_id,task_id)).fetchone()
    if failure is None:
        return None
    raw = failure[0] in SHAPE_CODES
    from .review_corrections import enabled
    if failure[0] not in SOURCE_CODES and not (raw and enabled(repo, db, task.target_id)):
        return None
    repair = db.execute("SELECT * FROM format_repairs WHERE run_id=? AND task_id=?", (repo.run_id,task_id)).fetchone()
    repair_data = json.loads(repair["data"]) if repair else {}
    from .format_repair import effective_attempt_operation
    fixed_operation = effective_attempt_operation(repair_data) or (repair["operation_id"] if repair else None)
    fixed = (db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND operation_id=?",
        (repo.run_id,task_id,fixed_operation)).fetchone() if fixed_operation else None)
    repair_attempt_ids = {item.get("operation_id") for item in repair_data.get("attempts", ())}
    candidates = []
    for row in db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind='model' AND response_ref IS NOT NULL ORDER BY rowid",
                          (repo.run_id, task_id)):
        if repair and row["operation_id"] != repair["original_operation_id"]:
            continue
        if row["operation_id"] in repair_attempt_ids:
            continue
        if db.execute("SELECT 1 FROM format_repairs WHERE run_id=? AND operation_id=?", (repo.run_id,row["operation_id"])).fetchone():
            continue
        value = _reply(repo, row)
        if value is None:
            continue
        if not raw:
            try:
                draft = ScienceDraft.model_validate(value)
            except ValueError:
                if repair is None:
                    continue
            else:
                if draft.kind != "review":
                    continue
        candidates.append((row, value))
    if len(candidates) != 1:
        return None  # Ambiguous original responses never authorize another call.
    row, value = candidates[0]
    from .review_diagnostics import diagnose, require_request_sources, require_request_package
    try:
        if raw or failure[0] == "review_scope":
            require_request_package(repo, db, task, package, row)
        if raw or repo.workspace.identity["mode"] == "live":
            require_request_sources(repo, package, row)
        diagnostics = _shape(repo, db, task, package, value) if raw else ()
        if diagnostics is None:
            return None
        draft = None
        if not diagnostics:
            try:
                draft = ScienceDraft.model_validate(value)
            except ValueError:
                # Keep the old legitimate pure-format -> source-defect path.
                # The root remains the original; only a proven equivalent
                # saved format result supplies its typed representation.
                from .format_repair import semantic_form
                formatted = _reply(repo, fixed) if fixed else None
                if formatted is None or semantic_form(formatted) != semantic_form(value):
                    return None
                draft = ScienceDraft.model_validate(formatted)
            if draft.kind != "review":
                return None
            diagnostics = diagnose(repo, db, task, package, draft)
            if any(item.error_type == "not_assigned" for item in diagnostics):
                require_request_package(repo, db, task, package, row)
                require_request_sources(repo, package, row)
    except (FrameworkError, ValueError):
        return None  # Missing delivery or unauthorized references are not declaration correction.
    if not diagnostics:
        return None
    documents = [DocumentRevision.model_validate_json(r[0]) for r in db.execute(
        "SELECT data FROM documents WHERE run_id=?", (repo.run_id,))]
    spans = {s.span_id: s for d in documents if d.document_id in package.document_ids for s in d.spans}
    # A partially admitted review keeps only its outstanding objects here: the
    # committed ones already carry a formal verdict and never gain another draw.
    committed = outstanding(repo, db, task_id, package)
    bindings, uncertain = [], {}
    for identity in sorted(committed):
        items = [item for item in draft.reviews if item.artifact_id == identity] if draft else []
        artifact = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?",
                              (repo.run_id, identity)).fetchone()
        if artifact is None:
            return None
        cited = repo._artifact_spans(db, identity)
        if not cited <= spans.keys():
            return None
        affected = sorted(key for key in cited if spans[key].uncertain) if draft is None or any(item.verdict == "accepted" for item in items) else []
        uncertain.update((key, spans[key]) for key in affected)
        bindings.append(SourceReviewArtifactBinding(artifact_id=identity,
            content_sha256=digest(json.loads(artifact[0])), uncertain_span_ids=tuple(affected)))
    parent = package.submission_feedback
    ancestors = (*parent.ancestor_task_ids, parent.original_task_id) if parent else ()
    extra = {}
    if raw or any(item.error_type == "not_assigned" for item in diagnostics):
        extra["schema_version"] = "edara.source-review-submission-feedback/v2"
    if fixed and fixed["phase"] == "received" and fixed["response_ref"]:
        extra.update(schema_version="edara.source-review-submission-feedback/v2", failed_format_operation_id=fixed["operation_id"],
            failed_format_response=ScopedBlob.model_validate_json(fixed["response_ref"]))
    return SourceReviewSubmissionFeedback(code=diagnostics[0].code, **extra,
        original_task_id=task_id, original_operation_id=row["operation_id"],
        original_response=ScopedBlob.model_validate_json(row["response_ref"]),
        original_package_sha256=digest(json.loads(package_row[0])), artifact_bindings=tuple(bindings),
        uncertain_spans=tuple(uncertain[key] for key in sorted(uncertain)), message=MESSAGE + (
            " not_assigned means readable context, not a review target: submit judgments ONLY for the unchanged "
            "package.review_artifact_ids. The program neither removes an extra judgment nor approves its object."
            if any(item.error_type == "not_assigned" for item in diagnostics) else "") + (
            " This is a full resubmission, NOT pure format repair. Complete kind/reviews and all required judgments yourself; "
            "quoted prose and failed format judgments are not scientific evidence or committed verdicts." if raw else ""),
        diagnostics=diagnostics, ancestor_task_ids=ancestors)


def _successors(repo, db, original_task_id):
    return [(row["task_id"], TaskPackage.model_validate_json(row["data"])) for row in db.execute(
        "SELECT task_id,data FROM packages WHERE run_id=? AND json_extract(data,'$.submission_feedback.original_task_id')=?",
        (repo.run_id, original_task_id))]


def _handled(repo, db, feedback, successors, seen=()):
    if feedback.original_task_id in seen:
        return False
    if len(successors) != 1 or successors[0][1].submission_feedback != feedback:
        return False
    task_id, _ = successors[0]
    row = db.execute("SELECT data FROM commits WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    reviewed = {r[0] for r in db.execute("SELECT artifact_id FROM science_reviews WHERE run_id=? AND task_id=?", (repo.run_id, task_id))}
    if row and json.loads(row[0])["status"] == "recorded" and reviewed == {b.artifact_id for b in feedback.artifact_bindings}:
        return True
    child = _original(repo, db, task_id)
    return bool(child and _handled(repo, db, child, _successors(repo, db, task_id),
                                  (*seen, feedback.original_task_id)))


def _defect_keys(feedback):
    # Reasons, output order and task IDs do not grant another identical remedy.
    return {digest((item.artifact_id, item.code, key)) for item in feedback.diagnostics
            for key in (item.uncertain_span_ids if item.code == "uncertain_source" else
                        item.missing_span_ids if item.code == "review_source_declaration" else
                        ((".".join("*" if part.isdigit() else part for part in item.path.split(".")), item.error_type),)
                        if item.code == "review_shape" else (item.artifact_id,))}


def _new_defect(repo, db, feedback):
    task = repo._task(db, feedback.original_task_id)
    if json.loads(repo._question(db, task.target_id)["data"]).get("review_loop_contract") and feedback.ancestor_task_ids:
        previous = [_original(repo, db, identity) for identity in feedback.ancestor_task_ids]
        if any(item is None for item in previous): return False
        current = _defect_keys(feedback)
        if current < _defect_keys(previous[-1]): return True
        return not any(current & _defect_keys(item) for item in previous)
    for identity in feedback.ancestor_task_ids:
        prior = _original(repo, db, identity)
        if prior is None or _defect_keys(prior) & _defect_keys(feedback):
            return False
    return True


def _remaining(repo, db, task):
    if db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (repo.run_id, task.task_id)).fetchone()[0]:
        return None
    rows = db.execute("SELECT phase,kind,send_count,cost,hold FROM operations WHERE run_id=? AND task_id=?",
                      (repo.run_id, task.task_id)).fetchall()
    if any(r["phase"] in {"dispatching", "outcome_unknown", "received_unsettled"} or
           (r["send_count"] and r["cost"] is None and not (r["phase"] == "not_sent" and r["hold"] == 0)) for r in rows):
        return None
    calls = None if task.resources.max_model_calls is None else task.resources.max_model_calls - sum(r["send_count"] for r in rows if r["kind"] in {"model", "summary", "decisions"})
    tools = None if task.resources.max_tool_calls is None else task.resources.max_tool_calls - db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?",
                                                       (repo.run_id, task.task_id)).fetchone()[0]
    scope = db.execute("SELECT * FROM scopes WHERE scope_id=?", (task.budget_scope_id,)).fetchone()
    if scope is None or scope["campaign_id"] != repo._info(db)["campaign_id"]:
        return None
    used = db.execute("SELECT COALESCE(SUM(o.hold),0)+COALESCE(SUM(o.cost),0),COALESCE(SUM(o.send_count),0) "
        "FROM operations o JOIN operation_scopes s USING(operation_id) WHERE s.scope_id=?", (task.budget_scope_id,)).fetchone()
    money = scope["limit_microusd"] - used[0]
    if task.resources.budget_usd > 0:
        money = min(money, int(Decimal(str(task.resources.budget_usd)) * 1_000_000)
            - sum((r["cost"] or 0) + r["hold"] for r in rows))
    if calls is not None and scope["call_limit"] > 0:
        calls = min(calls, scope["call_limit"] - used[1])
    if money <= 0 or any(value is not None and value <= 0 for value in (calls, tools)):
        return None
    return {"model_calls": calls, "tool_calls": tools, "microusd": money}


def _current(repo, db, feedback):
    original = repo._task(db, feedback.original_task_id)
    package = repo._package(db, original)
    if (db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (repo.run_id, original.task_id)).fetchone()[0]
            or repo._question(db, original.target_id)["revision"] != package.question_revision):
        return False
    for binding in feedback.artifact_bindings:
        row = db.execute("SELECT data FROM science_artifacts WHERE run_id=? AND artifact_id=?",
                         (repo.run_id, binding.artifact_id)).fetchone()
        if row is None or digest(json.loads(row[0])) != binding.content_sha256:
            return False
        if not repo._artifact_current(db, repo._artifact(db, binding.artifact_id)):
            return False
    return True


def states(repo, db, target_id):
    result = []
    for row in db.execute("SELECT f.task_id,f.code FROM failures f JOIN tasks t USING(run_id,task_id) "
        "WHERE f.run_id=? AND json_extract(t.data,'$.target_id')=? ORDER BY f.rowid", (repo.run_id, target_id)):
        if row["code"] not in SOURCE_CODES | SHAPE_CODES:
            continue
        feedback = _original(repo, db, row["task_id"])
        if feedback is None:
            continue
        successors = _successors(repo, db, feedback.original_task_id)
        remaining = _remaining(repo, db, repo._task(db, feedback.original_task_id))
        handled = _handled(repo, db, feedback, successors)
        status = "handled" if handled else "used" if successors else "available" if (
            remaining and _current(repo, db, feedback) and _new_defect(repo, db, feedback)) else "unavailable"
        result.append({"original_task_id": feedback.original_task_id, "status": status,
            "successor_task_ids": [t for t, _ in successors], "remaining": remaining,
            "feedback": feedback.model_dump(mode="json")})
    return result


def available(view, blocked):
    records = view.get("source_review_feedback", ())
    handled = {r["original_task_id"] for name in ("source_review_feedback", "author_feedback", "synthesis_feedback")
               for r in view.get(name, ()) if r["status"] == "handled"}
    active = set(blocked) - handled
    if view.get("evidence_work_contract"):
        # Independent new source scopes retain their own correction lineage;
        # an exhausted historical batch cannot absorb this opportunity.
        scoped = [r for r in records if r["status"] == "available" and r["original_task_id"] in active
            and not any(child in active for child in r["successor_task_ids"])]
        return scoped[0] if scoped else None
    eligible = [r for r in records if r["status"] == "available" and
                active == {r["original_task_id"], *r["feedback"].get("ancestor_task_ids", ())}]
    return eligible[0] if len(eligible) == 1 else None


def admit(repo, db, task, offered):
    original = repo._task(db, offered["original_task_id"])
    feedback = _original(repo, db, original.task_id)
    remaining = _remaining(repo, db, original)
    if (feedback is None or feedback.model_dump(mode="json") != offered["feedback"] or not remaining
            or _successors(repo, db, original.task_id) or not _current(repo, db, feedback)
            or not _new_defect(repo, db, feedback)):
        raise FrameworkError("stale_dependency", "Source-review rework no longer matches its bound original rejection")
    scope_id = task.task_id + ":source-review-rework"
    db.execute("INSERT INTO scopes VALUES (?,?,?,?,?)", (scope_id, repo._info(db)["campaign_id"],
        original.budget_scope_id, remaining["microusd"], remaining["model_calls"] if remaining["model_calls"] is not None else 0))
    display = original.resources.budget_usd
    if display > 0:
        display = min(display, remaining["microusd"] / 1_000_000)
    task = task.model_copy(update={"account_id": original.account_id, "rate_group": original.rate_group,
        "allowed_capabilities": original.allowed_capabilities, "budget_scope_id": scope_id,
        "resources": original.resources.model_copy(update={"max_model_calls": remaining["model_calls"],
            "max_tool_calls": remaining["tool_calls"], "budget_usd": display})})
    package = repo._package(db, original).model_copy(update={"task_id": task.task_id, "package_id": task.package_id,
                                                           "review_artifact_ids": outstanding(repo, db, original.task_id, repo._package(db, original)),
                                                           "submission_feedback": feedback})
    return task, package


def require_current(repo, db, task, package):
    feedback = package.submission_feedback
    if feedback is not None and (feedback != _original(repo, db, feedback.original_task_id)
            or [t for t, _ in _successors(repo, db, feedback.original_task_id)] != [task.task_id]
            or not _current(repo, db, feedback)):
        raise FrameworkError("stale_dependency", "Source-review rework input no longer matches its original rejection")
