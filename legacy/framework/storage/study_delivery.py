"""Delivery views retain findings until an independent resolution binds their origin."""
from __future__ import annotations
import json


def open_findings(repo, db, target_id):
    records = {r[0]: repo._proposal_record(db, r[0]) for r in db.execute(
        "SELECT artifact_id FROM proposal_artifacts WHERE run_id=? AND json_extract(data,'$.target_id')=?",
        (repo.run_id, target_id))}
    findings = {(f["artifact_id"], f["key"]): f for record in records.values()
        if record["kind"] in {"result_review", "implementation_review"}
        for f in record["data"].get("findings", ()) if f["blocking"]}
    resolved = set()
    for record in records.values():
        if record["kind"] != "resolution" or not record["data"].get("resolution_evidence"): continue
        review = records.get(record["data"]["review_id"])
        if review is None or repo._task(db, review["task_id"]).role != "reviewer": continue
        row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, review["task_id"])).fetchone()
        if row is None: continue
        history = json.loads(row[0]).get("historical_artifact_ids", ())
        for key in history:
            original = records.get(key)
            if original:
                resolved.update((f["artifact_id"], f["key"]) for f in original["data"].get("findings", ())
                    if f["key"] in record["data"]["resolved_finding_keys"])
    accepted_code = [records.get(a["data"]["implementation_id"]) for a in records.values()
                     if a["kind"] == "implementation_review" and a["data"]["verdict"] == "accepted"
                     and repo._task(db, a["task_id"]).role == "reviewer"]
    for row in db.execute("SELECT record FROM study_repairs WHERE run_id=?", (repo.run_id,)):
        repair = json.loads(row[0])
        original = records.get(repair.get("original_implementation_id"))
        if original and any(code and code["family_id"] == original["family_id"] and code["version"] > original["version"] for code in accepted_code):
            resolved.update((original["artifact_id"], key) for key in repair.get("finding_ids", ()))
    return tuple(sorted({key for affected, key in findings if (affected, key) not in resolved}))
