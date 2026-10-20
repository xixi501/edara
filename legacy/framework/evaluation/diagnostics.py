"""Read-only development diagnostics; no model, private packet or state mutation."""
from __future__ import annotations

from collections import Counter
import json

from ..domain.contracts import FrameworkError
from ..storage.science_sources import digest
from .proposal import METRICS, validate_score


def _evaluation_summary(repo, db):
    tasks = {row[0]: json.loads(row[1]) for row in db.execute(
        "SELECT t.task_id,t.data FROM tasks t JOIN evaluation_tasks e USING(run_id,task_id) WHERE t.run_id=?",
        (repo.run_id,))}
    results = {(row["judge_id"], row["dimension"]): json.loads(row["data"]) for row in db.execute(
        "SELECT judge_id,dimension,data FROM external_evaluations WHERE run_id=?", (repo.run_id,))}
    calls = [dict(row) for row in db.execute(
        "SELECT o.task_id,o.phase,o.cost,o.hold FROM operations o JOIN evaluation_tasks e USING(run_id,task_id) WHERE o.run_id=?",
        (repo.run_id,))]
    failures = {row[0]: row[1] for row in db.execute(
        "SELECT f.task_id,f.code FROM failures f JOIN evaluation_tasks e USING(run_id,task_id) WHERE f.run_id=?", (repo.run_id,))}
    items = []
    for judge in ("judge_a", "judge_b"):
        for metric in METRICS:
            identity = f"{repo.run_id}:evaluation:{judge}:{metric}"
            saved = results.get((judge, metric))
            row = {"judge": judge, "metric": metric, "status": "missing", "scores": None,
                   "model_family": saved.get("model_family") if saved else None,
                   "reason": "not_prepared" if identity not in tasks else "not_completed"}
            if saved is not None:
                try:
                    score = validate_score(saved.get("score"), metric)
                except FrameworkError:
                    row["reason"] = "invalid_saved_score"
                else:
                    number = "alignment" if metric == "topic_alignment" else "rating"
                    row.update(status="valid", scores={key: value[number] for key, value in score.items()}, reason=None)
            elif identity in failures:
                row["reason"] = failures[identity]
            elif any(call["task_id"] == identity and call["phase"] == "outcome_unknown" for call in calls):
                row["reason"] = "outcome_unknown"
            items.append(row)
    disagreement = []
    for metric in METRICS:
        pair = [row for row in items if row["metric"] == metric]
        differences = ({key: abs(pair[0]["scores"][key] - pair[1]["scores"][key]) for key in pair[0]["scores"]}
                       if all(row["status"] == "valid" for row in pair) else None)
        disagreement.append({"metric": metric, "absolute_difference": differences})
    valid = sum(row["status"] == "valid" for row in items)
    return {"expected_requests": 6, "prepared_requests": len(tasks), "valid_requests": valid,
            "missing_requests": 6 - valid, "items": items, "disagreement": disagreement,
            "metered_microusd": sum(row["cost"] or 0 for row in calls),
            "reserved_microusd": sum(row["hold"] for row in calls),
            "unmetered_calls": sum(row["cost"] is None for row in calls),
            "boundary": "Missing judgments have no score. Numeric similarity is not novelty or scientific validity. Private packets and judge quotations are excluded."}


def evaluation_summary(repo):
    with repo.workspace.connection() as db:
        db.execute("BEGIN")
        return _evaluation_summary(repo, db)


def _proposal_summary(record):
    value = record["data"]
    result = {key: record[key] for key in ("artifact_id", "kind", "version", "task_id", "target_id", "subject_id", "content_hash", "current")}
    bindings = ("candidate_id", "candidate_ids", "assessment_ids", "comparison_id", "method_id", "plan_id", "review_id")
    result["bindings"] = {key: value[key] for key in bindings if key in value}
    if record["kind"] == "candidate":
        result["title"] = value["title"]
        result["material_bindings"] = [{key: use[key] for key in ("key", "atom_id", "evidence_ids")}
                                       for use in value["material_uses"]]
    for key in ("status", "open_findings", "recommendation", "preferred_candidate_id", "findings",
                "resolved_finding_keys", "resolution_evidence", "original_ids", "finding_keys",
                "changed_locations", "new_evidence_ids", "expected_resolution"):
        if key in value:
            result[key] = value[key]
    return result


def diagnose(repo):
    """Inspect a single run, retaining exact versions without reading model bodies."""
    if not getattr(repo, "scientific", False):
        raise FrameworkError("invalid_inspection", "Diagnostics require a literature or Proposal run")
    from ..version import source_version
    with repo.workspace.connection() as db:
        db.execute("BEGIN")
        info = repo._info(db)
        from ..storage.live_binding import config_for
        config = config_for(repo, db)
        sources = [json.loads(row[0]) for row in db.execute("SELECT data FROM sources WHERE run_id=? ORDER BY source_id", (repo.run_id,))]
        documents = [json.loads(row[0]) for row in db.execute("SELECT data FROM documents WHERE run_id=? ORDER BY document_id", (repo.run_id,))]
        reads = [json.loads(row[0]) for row in db.execute("SELECT data FROM science_reads WHERE run_id=? ORDER BY task_id,span_id", (repo.run_id,))]
        reviews = [json.loads(row[0]) for row in db.execute("SELECT data FROM science_reviews WHERE run_id=? ORDER BY review_id", (repo.run_id,))]
        scientific = [repo._artifact(db, row[0]) for row in db.execute("SELECT artifact_id FROM science_artifacts WHERE run_id=? ORDER BY artifact_id", (repo.run_id,))]
        proposals = ([_proposal_summary(repo._any_artifact(db, row[0])) for row in db.execute(
            "SELECT artifact_id FROM proposal_artifacts WHERE run_id=? ORDER BY rowid", (repo.run_id,))]
            if getattr(repo, "proposal", False) else [])
        by_kind = Counter(row["kind"] for row in proposals)
        current_by_kind = Counter(row["kind"] for row in proposals if row["current"])
        read_ids = {row["span_id"] for row in reads}
        read_documents = {row["document_id"] for row in reads}
        operations = [dict(row) for row in db.execute(
            "SELECT operation_id,task_id,kind,phase,send_count,cost,hold FROM operations WHERE run_id=? ORDER BY operation_id", (repo.run_id,))]
        campaign = db.execute("SELECT COALESCE(SUM(cost),0),COALESCE(SUM(hold),0),SUM(cost IS NULL) FROM operations WHERE campaign_id=?",
                              (info["campaign_id"],)).fetchone()
        failures = [dict(row) for row in db.execute("SELECT task_id,code FROM failures WHERE run_id=? ORDER BY task_id", (repo.run_id,))]
        protocol = config.material_protocol.model_dump(mode="json") if config else {
            "initial_materials": "synthetic", "supplemental_search": False, "required_reference_ids": []}
        result = {"schema_version": "edara.proposal-diagnostic/v1", "run_id": repo.run_id,
            "campaign_id": info["campaign_id"], "source_version": info["source_version"],
            "diagnostic_implementation_version": source_version(),
            "profile": info["profile"], "case_id": config.case_id if config else None,
            "setting": config.setting if config else "engineering-fixture", "material_protocol": protocol,
            "comparison_group": {"case_id": config.case_id if config else None,
                "public_case_sha256": config.public_case_sha256 if config else None,
                "source_version": info["source_version"], "configuration_sha256": digest(config.model_dump(mode="json")) if config else None,
                "material_protocol": protocol},
            "execution": {"paused": bool(info["paused"]), "stopped": bool(info["stopped"]), "stop_reason": info["stop_reason"]},
            "counts": {"sources": len(sources), "document_versions": len(documents),
                "distinct_pdf_contents": len({row["raw"]["sha256"] for row in documents}),
                "documents_actually_read": len(read_documents), "unique_spans_read": len(read_ids), "read_records": len(reads),
                "source_review_entries": len(reviews), "source_reviewer_tasks": len({row["task_id"] for row in reviews}),
                "scientific_objects_by_kind": dict(Counter(row["kind"] for row in scientific)),
                "proposal_versions_by_kind": dict(by_kind), "current_proposals_by_kind": dict(current_by_kind)},
            "sources": [{"source_id": row["source_id"], "revision": row["revision"],
                "records": [{key: candidate.get(key) for key in ("provider", "record_id", "title", "doi", "arxiv_id", "version")}
                            for candidate in row["candidates"]]} for row in sources],
            "documents": [{"document_id": row["document_id"], "source_id": row["source_id"],
                "raw_sha256": row["raw"]["sha256"], "parser": row["parser"], "span_count": len(row["spans"]),
                "read_span_count": sum(span["span_id"] in read_ids for span in row["spans"])} for row in documents],
            "source_reviews": [{key: row.get(key) for key in ("review_id", "task_id", "artifact_id", "verdict", "reason", "span_ids", "rules_version")}
                               for row in reviews],
            "scientific_objects": [{"artifact_id": row["artifact_id"], "kind": row["kind"],
                "task_id": row["task_id"], "review_status": row["review_status"], "review_ids": row["review_ids"],
                "current": repo._artifact_current(db, row),
                "bindings": {key: row["data"][key] for key in ("span_ids", "atom_id", "statement_id") if key in row["data"]},
                "actual_dependencies": row.get("dependencies", [])} for row in scientific],
            "proposals": proposals,
            "open_gaps": [json.loads(row[0]) for row in db.execute(
                "SELECT data FROM science_gaps WHERE run_id=? AND json_extract(data,'$.status')='open' ORDER BY gap_id", (repo.run_id,))],
            "failures": failures,
            "calls": {"operations": len(operations), "send_claims": sum(row["send_count"] for row in operations),
                "by_phase": dict(Counter(row["phase"] for row in operations)),
                "by_kind": dict(Counter(row["kind"] for row in operations))},
            "fees": {"run_metered_microusd": sum(row["cost"] or 0 for row in operations),
                "run_reserved_microusd": sum(row["hold"] for row in operations),
                "run_unmetered_calls": sum(row["cost"] is None for row in operations),
                "campaign_metered_microusd": campaign[0], "campaign_reserved_microusd": campaign[1],
                "campaign_unmetered_calls": campaign[2] or 0,
                "accounting_mode": repo.workspace.identity["mode"]},
            "evaluation": _evaluation_summary(repo, db),
            "experiment_status": "not_run" if getattr(repo, "proposal", False) and not getattr(repo, "study", False) else "not_assessed",
            "boundary": "Saved facts only; raw calls, reasoning and private evaluation packets are not read. Source entries, review items and independent Reviewer tasks are different counts. Developer attempts with different configurations are not repeated benchmark trials."}
        if config is not None and config.material_protocol.initial_materials == "user_provided":
            from ..storage.user_materials import public_material_state
            result["user_materials"] = public_material_state(repo, db)
            has_imports = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_material_batches'").fetchone()
            saved = db.execute("SELECT fingerprint FROM user_material_batches WHERE run_id=?", (repo.run_id,)).fetchone() if has_imports else None
            result["comparison_group"]["initial_materials_fingerprint"] = saved[0] if saved else None
        result["comparison_group"]["actual_document_inputs_sha256"] = digest(sorted(
            (row["raw"]["sha256"], digest(row["parser"])) for row in documents))
        result["diagnostic_sha256"] = digest(result)
        return result
