"""Policy-selected author corrections of source-ineligible synthesis drafts."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..domain.science import ScienceDraft, SynthesisSubmissionFeedback, TaskPackage
from ..domain.workspace import ScopedBlob
from .science_sources import digest
from .source_review_feedback import _remaining
from .workspace import dump


def _lineage(repo, db, target_id):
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


def _original(repo, db, task_id):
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
    parent = package.synthesis_feedback
    ancestors = (*parent.ancestor_task_ids, parent.original_task_id) if parent else ()
    return SynthesisSubmissionFeedback(original_task_id=task_id, original_operation_id=row["operation_id"],
        original_response=ScopedBlob.model_validate_json(row["response_ref"]), original_package_sha256=digest(json.loads(saved_package[0])),
        original_draft=draft, ineligible_artifact_ids=ineligible, eligible_evidence_ids=eligible,
        artifact_bindings=tuple(bindings), original_reviews=tuple(reviews), state_fingerprint=digest(bindings),
        defect_keys=defects, ancestor_task_ids=ancestors)


def _successors(repo, db, original_task_id):
    return [(row["task_id"], TaskPackage.model_validate_json(row["data"])) for row in db.execute(
        "SELECT task_id,data FROM packages WHERE run_id=? AND json_extract(data,'$.synthesis_feedback.original_task_id')=?",
        (repo.run_id, original_task_id))]


def _handled(repo, db, successors, seen=()):
    if len(successors) != 1 or successors[0][0] in seen:
        return False
    task_id, _ = successors[0]
    receipt = db.execute("SELECT data FROM commits WHERE run_id=? AND task_id=?", (repo.run_id, task_id)).fetchone()
    if receipt and json.loads(receipt[0])["status"] == "recorded" and db.execute(
            "SELECT 1 FROM science_artifacts WHERE run_id=? AND task_id=? AND kind='anchor'", (repo.run_id, task_id)).fetchone():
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
        "AND f.code='unreviewed_evidence' AND json_extract(t.data,'$.target_id')=? "
        "AND json_extract(t.data,'$.work_kind')='synthesize' ORDER BY f.rowid", (repo.run_id, target_id)):
        successors = _successors(repo, db, row["task_id"])
        # A committed remedy remains a historical fact after later evidence
        # updates. It does not turn the rejected draft into an accepted artifact.
        feedback = successors[0][1].synthesis_feedback if successors else _original(repo, db, row["task_id"])
        if feedback is None:
            continue
        remaining = _remaining(repo, db, repo._task(db, row["task_id"]))
        status = "handled" if _handled(repo, db, successors) else "used" if successors else "available" if (
            remaining and _unused(db, lineage, feedback)) else "unavailable"
        result.append({"original_task_id": row["task_id"], "status": status, "remaining": remaining,
            "successor_task_ids": [identity for identity, _ in successors], "feedback": feedback.model_dump(mode="json")})
    return result


def available(view, failures):
    handled = {row["original_task_id"] for name in ("source_review_feedback", "synthesis_feedback")
               for row in view.get(name, ()) if row["status"] == "handled"}
    active = set(failures) - handled
    eligible = [row for row in view.get("synthesis_feedback", ()) if row["status"] == "available"
                and active == {row["original_task_id"], *row["feedback"]["ancestor_task_ids"]}]
    return eligible[0] if len(eligible) == 1 else None


def admit(repo, db, task, offered):
    original = repo._task(db, offered["original_task_id"])
    feedback = _original(repo, db, original.task_id)
    remaining = _remaining(repo, db, original)
    lineage = _lineage(repo, db, task.target_id)
    if (feedback is None or feedback.model_dump(mode="json") != offered["feedback"] or not remaining
            or _successors(repo, db, original.task_id) or not _unused(db, lineage, feedback)):
        raise FrameworkError("stale_dependency", "Synthesis correction no longer matches its original draft, evidence or allowance")
    scope_id = task.task_id + ":synthesis-correction"
    db.execute("INSERT INTO scopes VALUES (?,?,?,?,?)", (scope_id, repo._info(db)["campaign_id"],
        original.budget_scope_id, remaining["microusd"], remaining["model_calls"]))
    task = task.model_copy(update={"account_id": original.account_id, "rate_group": original.rate_group,
        "allowed_capabilities": original.allowed_capabilities, "budget_scope_id": scope_id,
        "resources": original.resources.model_copy(update={"max_model_calls": remaining["model_calls"],
            "max_tool_calls": remaining["tool_calls"], "budget_usd": min(original.resources.budget_usd,
                remaining["microusd"] / 1_000_000) if original.resources.budget_usd else 0})})
    package = repo._package(db, original).model_copy(update={"task_id": task.task_id, "package_id": task.package_id,
        "eligible_evidence_ids": feedback.eligible_evidence_ids, "synthesis_feedback": feedback})
    return task, package


def record_admission(repo, db, task, package):
    feedback = package.synthesis_feedback
    if feedback is None:
        return
    lineage = _lineage(repo, db, task.target_id)
    if not _unused(db, lineage, feedback):
        raise FrameworkError("synthesis_no_progress", "This substantive evidence-adoption defect already received its correction")
    for key in feedback.defect_keys:
        db.execute("INSERT INTO research_synthesis_corrections VALUES (?,?,?,?,?)",
            (lineage, key, repo.run_id, task.task_id, feedback.original_task_id))


def require_current(repo, db, task, package):
    feedback = package.synthesis_feedback
    if feedback is not None and (feedback != _original(repo, db, feedback.original_task_id)
            or [identity for identity, _ in _successors(repo, db, feedback.original_task_id)] != [task.task_id]):
        raise FrameworkError("stale_dependency", "Synthesis correction no longer matches its frozen source and review state")
