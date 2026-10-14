"""Offline installed-wheel inspection and zero-send replay in one acceptance pass."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys

import edara
from edara.framework.cli import main
from edara.framework.domain.workspace import ScopedBlob
from edara.framework.profiles.proposal import PROPOSAL_PROFILES
from edara.framework.storage.workspace import Workspace
from edara.framework.version import source_version


def cli(arguments):
    output, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        code = main(arguments)
    if code:
        raise AssertionError((arguments, code, output.getvalue(), errors.getvalue()))
    return json.loads(output.getvalue())


def verify(repo_root, workspace_root, output_path, expected_source):
    module = Path(edara.__file__).resolve()
    if not module.is_relative_to(Path(sys.prefix).resolve()):
        raise AssertionError("Acceptance must import the cleanly installed wheel")
    actual_source = source_version()
    if actual_source != expected_source:
        raise AssertionError("Installed source/dependency fingerprint differs")
    spec = importlib.util.spec_from_file_location("offline_guard", repo_root / "tests/framework/offline_guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    guard.install_network_guard()
    base = ["--workspace", str(workspace_root)]
    cli(["workspace-init", *base, "--campaign", "proposal-wheel", "--limit-microusd", "100000"])
    workspace = Workspace(workspace_root)
    summaries = []
    for profile in PROPOSAL_PROFILES:
        result = cli(["demo", *base, "--campaign", "proposal-wheel", "--profile", profile])
        assert not result["failures"], (profile, result["failures"])
        run_args = [*base, "--run-id", result["run_id"]]
        saved = cli(["status", *run_args])
        repository = workspace.run(result["run_id"])
        for kind in ("candidate", "comparison", "selection", "proposal", "revision", "dependency", "invalidation", "context"):
            cli(["inspect", *run_args, "--kind", kind])
        proposal = saved["observation"]["research"][0]["proposal"]
        manifest = proposal["manifest"]
        if profile in {"proposal_insufficient", "proposal_no_progress"}:
            assert manifest is None and saved["observation"]["stopped"]
        elif profile == "proposal_budget":
            assert manifest["status"] == "review_incomplete"
            assert any(c["phase"] == "prepared" and c["send_count"] == 0 for c in saved["calls"])
        else:
            assert manifest["status"] == "accepted" and saved["observation"]["stopped"], profile
        if manifest:
            assert manifest["experiment_status"] == "not_run"
            objects = {a["artifact_id"]: a for a in saved["proposals"]}
            selected = objects[manifest["candidate_id"]]
            if profile == "proposal_second_candidate":
                assert selected["subject_id"] == proposal["subjects"][1]["subject_id"]
            if profile == "proposal_unknown":
                assert manifest["validation_obligations"]
                assessment = next(a for a in reversed(saved["proposals"]) if a["kind"] == "assessment" and a["data"]["candidate_id"] == selected["artifact_id"])
                assert any(c["judgment"] == "unknown" for c in assessment["data"]["conditions"])
            if profile == "proposal_candidate_revision":
                assert proposal["candidate_revision_used"] and not proposal["proposal_revision_used"]
            if profile == "proposal_linked_repair":
                assert proposal["proposal_revision_used"] and not proposal["candidate_revision_used"]
                assert "open_issues" in {a["data"]["status"] for a in saved["proposals"] if a["kind"] == "manifest"}
            if profile == "proposal_backtracking":
                selections = [a for a in saved["proposals"] if a["kind"] == "selection"]
                assert len(selections) == 2 and selections[0]["data"]["candidate_id"] != selections[1]["data"]["candidate_id"]
                assert saved["invalidations"] and saved["open_issues"]
        # Reading every immutable proposal and each recorded request/response
        # verifies content hashes while comparing the same frozen facts below.
        for artifact in saved["proposals"]:
            assert repository.blobs.get(ScopedBlob.model_validate(artifact["content"])) == artifact["data"]
        for call in saved["calls"]:
            assert call["send_count"] in (0, 1)
            assert call["cost_microusd"] is not None or call["phase"] == "prepared"
        assert saved["resources"]["actual_paid_cost_microusd"] == 0
        assert saved["resources"]["held_microusd"] == 0
        with workspace.connection() as db:
            assert not db.execute("SELECT 1 FROM jobs WHERE run_id=?", (repository.run_id,)).fetchone()
            assert not db.execute("SELECT 1 FROM proposal_dependencies d LEFT JOIN proposal_artifacts a ON a.run_id=d.run_id AND a.artifact_id=d.artifact_id WHERE d.run_id=? AND a.artifact_id IS NULL", (repository.run_id,)).fetchone()
        replay = cli(["resume", *run_args])
        for key in ("calls", "decisions", "receipts", "proposals", "dependencies", "invalidations"):
            assert replay[key] == saved[key], (profile, key)
        summaries.append({"profile": profile, "run_id": repository.run_id,
            "status": manifest["status"] if manifest else "stopped_without_proposal",
            "calls": len(saved["calls"]), "sends": sum(c["send_count"] for c in saved["calls"]),
            "simulated_cost_microusd": sum(c["cost_microusd"] or 0 for c in saved["calls"]),
            "receipts": len(saved["receipts"]), "versions": len(saved["proposals"]),
            "invalidations": len(saved["invalidations"]), "zero_send_replay": True,
            "candidate_revision_used": proposal["candidate_revision_used"],
            "proposal_revision_used": proposal["proposal_revision_used"]})
        print(json.dumps(summaries[-1], ensure_ascii=False), flush=True)
        output_path.write_bytes((json.dumps({"status": "running", "profiles": summaries}, indent=2) + "\n").encode())
    with sqlite3.connect(workspace_root / "application.sqlite") as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    report = {"schema_version": "edara.framework-stage4-wheel/v1", "status": "passed",
        "source_environment_fingerprint": actual_source, "installed_module": str(module),
        "profiles": summaries, "sqlite_integrity": True, "foreign_keys": True,
        "actual_paid_cost_microusd": 0, "experiment_status": "not_run",
        "total_sends": sum(r["sends"] for r in summaries),
        "simulated_spent_microusd": sum(r["simulated_cost_microusd"] for r in summaries)}
    output_path.write_bytes((json.dumps(report, indent=2) + "\n").encode())
    print(json.dumps({"status": "passed", "profiles": len(summaries),
                      "report_sha256": hashlib.sha256(output_path.read_bytes()).hexdigest()}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-source", required=True)
    args = parser.parse_args()
    verify(args.repo.resolve(), args.workspace.resolve(), args.output.resolve(), args.expected_source)
