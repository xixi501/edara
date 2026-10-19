"""Read current control facts using a run's frozen installed framework.

Invoked with -I by framework_live_attempt; no repository import path injection,
model invocation, migration, private reference or saved-result replay occurs.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3

from edara.framework.storage.workspace import Workspace
from edara.framework.version import source_version


class ReadOnlyWorkspace(Workspace):
    def open_connection(self):
        path = self.root / "application.sqlite"
        # An empty WAL is only a momentary state of a live workspace. Immutable
        # connections bypass SQLite locking and can misread concurrent writes.
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db


def recorded_stop_menu(repo, db):
    """Return only the last admitted stop's actually delivered Policy menu."""
    from edara.framework.domain.workspace import ScopedBlob
    row = db.execute("SELECT data FROM decisions WHERE run_id=? ORDER BY round_index DESC LIMIT 1",
        (repo.run_id,)).fetchone()
    if not row:
        return None
    decision = json.loads(row[0])
    if decision["draft"]["action"] != "stop" or decision.get("admission_status", "admitted") != "admitted":
        return None
    round_index = decision["round_index"]
    root = repo.root_task().task_id
    for row in db.execute("SELECT request_ref FROM operations WHERE run_id=? AND task_id=? "
            "AND phase='received' ORDER BY rowid DESC", (repo.run_id, root)):
        request = repo.blobs.get(ScopedBlob.model_validate_json(row[0]))
        for message in reversed(request.get("messages", ())):
            content = message.get("data", {}).get("content")
            if not isinstance(content, str):
                continue
            try:
                payload = json.loads(content)
            except ValueError:
                continue
            if (isinstance(payload, dict) and payload.get("role") == "policy"
                    and payload.get("round_index") == round_index and isinstance(payload.get("legal_actions"), list)):
                return payload["legal_actions"]
    return None


def collect(repo, expected_source):
    def stamps():
        path = repo.workspace.root / "application.sqlite"
        return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None
            for p in (path, Path(str(path) + "-wal"))]

    with repo.workspace.connection() as watch:
        # Repository observations open their own read transactions. This watch
        # stays in autocommit so data_version can detect changes across them.
        version = watch.execute("PRAGMA data_version").fetchone()[0]
        before = stamps()
        info = dict(repo._info(watch))
        if source_version() != expected_source or info["source_version"] != expected_source:
            return {"verified": False, "reason": "source_version_mismatch"}
        observation = repo.observe()
        history = [dict(r) for r in watch.execute(
            "SELECT task_id,code,message FROM failures WHERE run_id=? ORDER BY rowid", (repo.run_id,))]
        ignored = {}
        scientific = []
        tasks = {t.task_id: t for t in observation.tasks}
        for view in observation.research:
            corrections = list(view.get("proposal", {}).get("review_submission_feedback", ()))
            for key in ("source_review_feedback", "author_feedback", "synthesis_feedback"):
                corrections.extend(view.get(key, ()))
            for item in corrections:
                if item["status"] in {"handled", "superseded"}:
                    ignored[item["original_task_id"]] = item["status"]
                elif (item["status"] in {"in_correction", "used"} and item.get("successor_task_ids")
                        and set(item["successor_task_ids"]) <= set(observation.pending_task_ids) | set(observation.blocked_task_ids)):
                    # Leaf failures remain active; an ancestor is not a second blocker.
                    # A cancelled/missing successor is not evidence of resolution.
                    ignored[item["original_task_id"]] = "successor_controls"
            if (view.get("synthesis_current") and not view.get("unextracted_document_ids")
                    and not view.get("pending_extract_span_ids")):
                for failure in history:
                    task = tasks.get(failure["task_id"])
                    if task and task.target_id == view["target_id"] and task.work_kind == "extract":
                        ignored[task.task_id] = "extraction_frontier_complete"
            scientific.extend(view.get("proposal", {}).get("work_status", {}).get("scientific_blockers", ()))
            for gap in view.get("gaps", ()):
                if gap.get("status") == "open":
                    for identity in gap.get("original_review_ids", ()):
                        row = watch.execute("SELECT data FROM science_reviews WHERE run_id=? AND review_id=?",
                            (repo.run_id, identity)).fetchone()
                        if row and json.loads(row[0]).get("verdict") == "rejected":
                            scientific.append(identity)
        active = [r for r in history if r["task_id"] in observation.blocked_task_ids and r["task_id"] not in ignored]
        for index, failure in enumerate(active):
            if watch.execute('SELECT 1 FROM metadata WHERE key=?',('execution-maintenance:task:'+failure['task_id'],)).fetchone():
                from edara.framework.storage.execution_maintenance import recovery_failure
                current = recovery_failure(watch,failure['task_id'])
                if current:
                    active[index] = {**failure, **current, 'original_failure':failure}
        waits = [dict(r) for r in watch.execute(
            "SELECT operation_id,task_id,phase AS code,diagnostic,hold,slot_active FROM operations "
            "WHERE run_id=? AND phase IN ('not_sent','outcome_unknown') ORDER BY rowid", (repo.run_id,))]
        # Completed/cancelled leaf work cannot keep an old unsent operation active.
        pending = set(observation.pending_task_ids)
        if not observation.stopped:
            pending.add(repo.root_task().task_id)
        waits = [r for r in waits if r["code"] == "outcome_unknown" or r["task_id"] in pending]
        # A compatible successor owns new execution, not the predecessor's
        # unresolved send. Keep its exact local scope visible to monitoring
        # without copying operations or classifying unrelated history as live.
        known = {row["operation_id"] for row in waits}
        for view in observation.research:
            for item in view.get("proposal", {}).get("unresolved_operations", ()):
                if item["operation_id"] in known:
                    continue
                row = watch.execute("SELECT run_id,operation_id,task_id,phase AS code,diagnostic,hold,slot_active "
                    "FROM operations WHERE operation_id=?", (item["operation_id"],)).fetchone()
                if (row is None or row["run_id"] != item["run_id"] or row["task_id"] != item["task_id"]
                        or row["code"] != "outcome_unknown" or row["hold"] != item["held_microusd"]):
                    return {"verified": False, "reason": "snapshot_changed"}
                waits.append({**dict(row), "inherited": row["run_id"] != repo.run_id,
                              "subject_id": item["subject_id"], "work_kind": item["work_kind"]})
                known.add(item["operation_id"])
        legal = repo.legal_actions(observation)
        menu_evidence = None
        if observation.stopped:
            saved_menu = recorded_stop_menu(repo, watch)
            if saved_menu and all(a.get("action") == "stop" for a in saved_menu):
                # A read-only admission check, never a resumed execution.
                admissible = repo.legal_actions(observation.model_copy(update={"stopped": False, "paused": False}))
                if any(a.get("action") in {"dispatch", "select", "close_gaps"} for a in admissible):
                    menu_evidence = {"recorded_menu": saved_menu, "currently_admissible": admissible}
        eligibility = {"complete": False, "checks": []}
        manifests = [v.get("proposal", {}).get("manifest") for v in observation.research]
        if observation.stopped and any(not v.get("proposal", {}).get("manifest") and
                any(r["kind"] == "manifest" and r["data"].get("status") == "accepted"
                    for r in v.get("proposal", {}).get("artifacts", ())) for v in observation.research):
            eligibility["error"] = "accepted_manifest_not_current"
        if observation.stopped and manifests and all(m and m.get("status") == "accepted" for m in manifests):
            from edara.framework.evaluation.proposal import project_proposal
            from edara.framework.domain.contracts import FrameworkError
            config = repo.live_config()
            public = config.public_case if config else None
            if public is None:
                eligibility["error"] = "public_case_unavailable"
            else:
                try:
                    for view in observation.research:
                        manifest = view["proposal"]["manifest"]
                        records = [r for r in view["proposal"]["artifacts"] if r["kind"] == "manifest"
                            and r["current"] and r["data"] == manifest]
                        if len(records) != 1:
                            raise ValueError("Exact current manifest is ambiguous or absent")
                        projection = project_proposal(repo, records[0]["artifact_id"], public)
                        eligibility["checks"].append({"manifest_id": records[0]["artifact_id"],
                            "manifest_sha256": projection["manifest_sha256"], "eligibility": projection["eligibility"]})
                    eligibility["complete"] = all(c["eligibility"]["status"] == "accepted" for c in eligibility["checks"])
                except (FrameworkError, ValueError) as error:
                    eligibility["error"] = str(error)
        if watch.execute("PRAGMA data_version").fetchone()[0] != version or stamps() != before:
            return {"verified": False, "reason": "snapshot_changed"}
        from edara.framework.storage import review_corrections
        return {"verified": True, "run_id": repo.run_id, "source_version": expected_source,
            "review_submission_codes": sorted(review_corrections.CODES),
            "review_input_integrity_codes": sorted(getattr(review_corrections, "INPUT_INTEGRITY", ())),
            "run": {k: info[k] for k in ("run_id", "campaign_id", "paused", "stopped", "stop_reason")},
            "historical_failures": history, "inactive_failures": ignored, "active_failures": active,
            "resource_waits": waits, "pending_task_ids": list(observation.pending_task_ids),
            "legal_actions": legal, "scientific_blockers": sorted(set(scientific)), "eligibility": eligibility,
            "menu_collapse": menu_evidence is not None, "menu_evidence": menu_evidence}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--source-version", required=True)
    args = parser.parse_args()
    try:
        repo = ReadOnlyWorkspace(args.workspace.resolve()).run(args.run_id)
        result = collect(repo, args.source_version)
    except Exception as error:
        result = {"verified": False, "reason": type(error).__name__ + ": " + str(error)}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
