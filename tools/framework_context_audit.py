"""Measure saved request bytes without replaying a run or building its context."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sqlite3


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def decoded(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def request_measurements(request):
    """Return sizes and counts only: no prompts, research text or credentials."""
    body = request.get("prepared_call", {}).get("body")
    rows = body.get("messages", []) if isinstance(body, dict) else [
        {"role": row.get("type"), "content": row.get("data", {}).get("content", "")}
        for row in request.get("messages", [])]
    payloads = [decoded(row.get("content", "")) for row in rows]
    packets = [p for p in payloads if isinstance(p, dict) and p.get("kind") == "task_package"]
    policies = [p for p in payloads if isinstance(p, dict) and p.get("role") == "policy"]
    components = Counter()
    historical = set()
    for packet in packets:
        package = packet.get("package", {})
        historical.update(package.get("historical_artifact_ids", []))
        for key in ("package", "artifacts", "related_artifacts", "mandatory_spans", "catalog",
                    "source_author_reports", "original_source_review_submission", "dependency_sets"):
            if key in packet:
                components[key] += len(encoded(packet[key]))
        for key in ("acquisition_outcomes", "review_submission_feedback", "submission_feedback",
                    "review_findings", "review_obligations"):
            if package.get(key):
                components["package." + key] += len(encoded(package[key]))
        components["historical_artifact_bodies"] += sum(len(encoded(a)) for a in packet.get("artifacts", [])
                                                        if a.get("artifact_id") in historical)
    for policy in policies:
        observation = policy.get("observation", {})
        components["policy.observation"] += len(encoded(observation))
        components["policy.legal_actions"] += len(encoded(policy.get("legal_actions", [])))
        for key in ("tasks", "blocked_task_ids", "events", "research"):
            if key in observation:
                components["policy." + key] += len(encoded(observation[key]))
    leaves = Counter()

    def strings(value):
        if isinstance(value, str):
            parsed = decoded(value)
            if isinstance(parsed, (dict, list)):
                strings(parsed)
            elif len(value.encode()) >= 256:
                leaves[value] += 1
        elif isinstance(value, dict):
            for item in value.values():
                strings(item)
        elif isinstance(value, list):
            for item in value:
                strings(item)

    strings(payloads)
    return {"messages_bytes": len(encoded(rows)), "wire_body_bytes": len(encoded(body)) if body else None,
            "message_count": len(rows), "task_package_count": len(packets),
            "historical_artifact_count": len(historical), "components_bytes": dict(components),
            "repeated_leaf_bytes": sum((count - 1) * len(s.encode()) for s, count in leaves.items()),
            "repeated_leaf_groups": sum(count > 1 for count in leaves.values())}


def _lane(task):
    kind = task.get("work_kind")
    if task.get("role") == "policy":
        return "policy"
    if kind == "candidate":
        return "candidate_author"
    if kind in {"revise_candidate", "revise_proposal"}:
        return "revision"
    if task.get("role") == "reviewer":
        return "correction_reviewer" if task.get("correction_of") else "initial_reviewer"
    return None


def audit_saved_requests(workspace, run_ids):
    workspace = Path(workspace).resolve()
    database = workspace / "application.sqlite"
    wal = Path(str(database) + "-wal")

    def stamp():
        return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None for p in (database, wal)]

    before = stamp()
    suffix = "?mode=ro" if wal.exists() and wal.stat().st_size else "?mode=ro&immutable=1"
    db = sqlite3.connect(database.as_uri() + suffix, uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        version = db.execute("PRAGMA data_version").fetchone()[0]
        requests, representatives = [], {}
        for run_id in run_ids:
            run = db.execute("SELECT source_version FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if run is None:
                raise ValueError("Requested run is absent")
            for row in db.execute("SELECT o.operation_id,o.request_ref,t.data FROM operations o JOIN tasks t "
                    "ON o.run_id=t.run_id AND o.task_id=t.task_id WHERE o.run_id=? AND o.kind='model' "
                    "ORDER BY o.rowid", (run_id,)):
                task = json.loads(row["data"])
                if task.get("work_kind") == "external_evaluation":
                    continue
                lane = _lane(task)
                if lane is None:
                    continue
                reference = json.loads(row["request_ref"])
                digest = reference["sha256"]
                if reference["run_id"] != run_id or not re.fullmatch("[0-9a-f]{64}", digest):
                    raise ValueError("Request blob identity differs")
                raw = (workspace / "runs" / run_id / "blobs" / (digest + ".json")).read_bytes()
                if hashlib.sha256(raw).hexdigest() != digest or len(raw) != reference["size_bytes"]:
                    raise ValueError("Request blob content differs")
                measured = request_measurements(json.loads(raw))
                if lane == "initial_reviewer" and any(measured["components_bytes"].get(key) for key in (
                        "package.review_submission_feedback", "package.submission_feedback",
                        "original_source_review_submission")):
                    # Full source-review resubmissions need not set correction_of.
                    lane = "correction_reviewer"
                result = {"run_id": run_id, "source_version": run["source_version"], "lane": lane,
                          "operation_id": row["operation_id"], "request_sha256": digest,
                          **measured}
                requests.append(result)
                if lane not in representatives or result["messages_bytes"] > representatives[lane]["messages_bytes"]:
                    representatives[lane] = result
        if stamp() != before or db.execute("PRAGMA data_version").fetchone()[0] != version:
            raise ValueError("snapshot_changed")
    finally:
        db.close()
    return {"schema_version": "edara.saved-context-audit/v1", "run_ids": list(run_ids),
            "collector_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "requests_measured": len(requests), "representatives": representatives,
            "requests": requests, "snapshot_stable": True,
            "measurement": "Canonical UTF-8 message/body bytes; nested component sizes overlap and are not additive. "
                           "Repeated leaf bytes count exact repeated strings of at least 256 UTF-8 bytes within one request; "
                           "not a tokenizer estimate or a relevance judgment.",
            "real_run_writes": 0, "model_calls": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--run-id", required=True, action="append")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit_saved_requests(args.workspace, args.run_id)
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "requests"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
