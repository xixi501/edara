"""Derive gap-bound extraction work from saved rereads, without a new queue."""
from __future__ import annotations

import json

from ..domain.science import TaskPackage
from .science_sources import digest


def evidence_fingerprint(repo, db, target_id):
    return digest(sorted(a["artifact_id"] for a in repo._target_artifacts(db, target_id)
                         if a["kind"] in {"atom", "statement", "relation"} and repo._artifact_usable(db, a)))


def pending_extractions(repo, db, target_id):
    question = repo._question(db, target_id)
    if not json.loads(question["data"]).get("material_coverage_required"):
        return []
    open_ids = {g.gap_id for g in repo._gaps(db, target_id) if g.status == "open"}
    current_spans = {s.span_id: s.text_sha256 for d in repo._target_documents(db, target_id) for s in d.spans}
    rows = list(db.execute(
        "SELECT t.task_id,json_extract(t.data,'$.work_kind') AS kind,p.data FROM tasks t "
        "JOIN packages p ON p.run_id=t.run_id AND p.task_id=t.task_id "
        "JOIN commits c ON c.run_id=t.run_id AND c.task_id=t.task_id "
        "WHERE t.run_id=? AND json_extract(t.data,'$.target_id')=? "
        "AND json_extract(t.data,'$.work_kind') IN ('acquire','extract') "
        "AND json_extract(c.data,'$.status')='recorded' ORDER BY t.rowid", (repo.run_id, target_id)))
    attempted = {item["fingerprint"] for row in rows if row["kind"] == "extract"
                 for item in (json.loads(row["data"]).get("material_coverage") or {}).get("reread_extractions", ())}
    result = {}
    for row in rows:
        if row["kind"] != "acquire":
            continue
        package = TaskPackage.model_validate_json(row["data"])
        if not package.material_coverage or package.question_revision != question["revision"]:
            continue
        from .evidence_work import VERSION
        if json.loads(question["data"]).get("evidence_work_contract") == VERSION:
            saved = db.execute("SELECT value FROM metadata WHERE key=?", ("evidence-outcome:" + row["task_id"],)).fetchone()
            if saved is None:
                continue
            outcome = json.loads(saved[0])
            for item in outcome["gap_results"]:
                spans = sorted(key for key in item["eligible_extract_span_ids"] if key in current_spans)
                if item["gap_id"] not in open_ids or not spans:
                    continue
                gap = next(g for g in package.gaps if g.gap_id == item["gap_id"])
                obligation = {"gap": gap.model_dump(mode="json"), "span_ids": spans,
                    "question_revision": package.question_revision,
                    "evidence_fingerprint": digest([(key, current_spans[key]) for key in spans])}
                fingerprint = digest(obligation)
                if fingerprint not in attempted:
                    result[fingerprint] = {**obligation, "fingerprint": fingerprint,
                        "context_artifact_ids": list(package.context_artifact_ids)}
            continue
        gaps = [g for g in package.gaps if g.gap_id in open_ids and (g.affected_ids or g.original_review_ids)]
        if not gaps:
            continue
        # ContextBuilder also records mandatory input in science_reads. Only
        # an explicit tool request that actually delivered this span establishes
        # targeted rereading; startup context and unsuccessful tool intents do not.
        requested = {json.loads(tool[0]).get("span_id") for tool in db.execute(
            "SELECT args FROM tools WHERE run_id=? AND task_id=? AND name='read_span'",
            (repo.run_id, row["task_id"]))}
        reads = repo._science_reads(db, row["task_id"])
        spans = sorted(r.span_id for r in reads if r.span_id in requested
                       and current_spans.get(r.span_id) == r.text_sha256)
        if not spans:
            continue
        # Freeze the qualified evidence seen by this acquisition. Later review
        # changes do not silently reopen its completed extraction attempt.
        evidence = package.material_coverage.get("reread_evidence_fingerprint", digest(package.artifact_ids))
        for gap in gaps:
            obligation = {"gap": gap.model_dump(mode="json"), "span_ids": spans,
                          "question_revision": package.question_revision, "evidence_fingerprint": evidence}
            fingerprint = digest(obligation)
            if fingerprint not in attempted:
                result[fingerprint] = {**obligation, "fingerprint": fingerprint,
                    "context_artifact_ids": list(package.context_artifact_ids)}
    return [result[key] for key in sorted(result)]


def excluded_initial_supplement_due(repo, db, target_id, coverage):
    """An author's exclusion of every supplied source is a gap, not a dead end."""
    sources = coverage["sources"]
    if (not sources or not all(s["origin"] == "user_import" and s["screening"]
            and s["screening"]["judgment"] == "excluded" for s in sources)
            or any(a["kind"] == "atom" and repo._artifact_usable(db, a)
                   for a in repo._target_artifacts(db, target_id))):
        return False
    for row in db.execute(
            "SELECT p.data FROM packages p JOIN tasks t ON p.run_id=t.run_id AND p.task_id=t.task_id "
            "JOIN commits c ON c.run_id=t.run_id AND c.task_id=t.task_id WHERE p.run_id=? "
            "AND json_extract(t.data,'$.target_id')=? AND json_extract(t.data,'$.work_kind')='acquire' "
            "AND json_extract(c.data,'$.status')='recorded'", (repo.run_id, target_id)):
        if (json.loads(row[0]).get("material_coverage") or {}).get("progress_fingerprint") == coverage["progress_fingerprint"]:
            return False
    return any(g.status == "open" for g in repo._gaps(db, target_id))
