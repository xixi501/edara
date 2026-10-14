"""Installed-wheel Study acceptance: run once, inspect once, replay without sends."""
from __future__ import annotations
import argparse
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from urllib.parse import urlsplit

import edara
from edara.framework.cli import main
from edara.framework.experiments.study_service import StudyJobService
from edara.framework.profiles.study import STUDY_PROFILES
from edara.framework.storage.workspace import Workspace
from edara.framework.version import source_version
from framework_study_inspect import validate_saved


def cli(args):
    output, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        code = main(args)
    if code: raise AssertionError((args, code, output.getvalue(), errors.getvalue()))
    return json.loads(output.getvalue())


@contextlib.contextmanager
def fixture(database):
    process = subprocess.Popen([sys.executable, "-m", "edara.framework.providers.subject_fixture",
        "--database", str(database), "--mode", "normal"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    first = process.stdout.readline()
    if not first:
        raise AssertionError("Fixture did not start: " + process.stderr.read())
    endpoint = json.loads(first)["endpoint"]
    drain = threading.Thread(target=lambda: list(process.stdout), daemon=True)
    drain.start()
    try: yield endpoint
    finally:
        if process.poll() is None:
            process.stdin.write('{"action":"stop"}\n'); process.stdin.flush()
            process.wait(timeout=15)
        drain.join(timeout=5)
        if process.returncode: raise AssertionError(process.stderr.read())


def complete(workspace, base, snapshot):
    for _ in range(6):
        assert not snapshot["failures"], snapshot["failures"]
        if snapshot["observation"]["stopped"]: return snapshot
        repo = workspace.run(snapshot["run_id"])
        waiting = [row for row in repo.inspect("study_job") if json.loads(row["observation"])["status"] == "running"]
        if not waiting: return snapshot
        jobs = StudyJobService(repo)
        try:
            for row in waiting:
                task = repo.task(row["task_id"])
                backend = jobs._docker(task)
                backend.client.wait(json.loads(row["observation"])["job_id"], timeout=130)
        finally:
            if jobs.backend: jobs.backend.close()
        snapshot = cli(["resume", *base, "--run-id", repo.run_id])
    raise AssertionError("Exceeded bounded experiment completions")


def verify(repo_root, root, output, environment, expected_source):
    assert Path(edara.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), "Must use an installed wheel"
    assert source_version() == expected_source, "Installed source/runtime fingerprint differs"
    module = importlib.util.spec_from_file_location("acceptance_offline_guard", repo_root / "tests/framework/offline_guard.py")
    guard = importlib.util.module_from_spec(module); module.loader.exec_module(guard)
    guard.install_network_guard()
    base = ["--workspace", str(root)]
    cli(["workspace-init", *base, "--campaign", "study-wheel", "--limit-microusd", "100000"])
    frozen = json.loads(environment.read_bytes())
    prepared = cli(["resource-prepare", *base, "--endpoint", frozen["config"]["endpoint"],
        "--image", frozen["config"]["image_id"], "--environment", str(root.parent / (root.name + "-environment.json"))])
    assert prepared == frozen, "Installed resource preparation changed the frozen environment"
    cli(["resource-check", *base, "--environment", str(environment)])
    workspace = Workspace(root)
    summaries = []
    fixture_db = root / "backends" / "subject-receptions.sqlite"
    with fixture(fixture_db) as endpoint:
        address = urlsplit(endpoint)
        with guard.allow_fixture_endpoint(address.hostname, address.port):
            for profile in STUDY_PROFILES:
                args = ["demo", *base, "--campaign", "study-wheel", "--profile", profile]
                if profile == "study_api": args += ["--subject-endpoint", endpoint]
                result = complete(workspace, base, cli(args))
                assert result["observation"]["stopped"] and not result["failures"], profile
                repo = workspace.run(result["run_id"])
                for kind in ("resource", "commitment", "study_job", "spec", "analysis_spec", "implementation", "result", "analysis", "verification", "result_review", "repair", "study"):
                    cli(["inspect", *base, "--run-id", repo.run_id, "--kind", kind])
                reviews = repo.inspect("result_review")
                expected = {"study_supported": "positive", "study_shift": "negative", "study_boundary": "inconclusive", "study_corrupt": "not_assessable", "study_exploratory": "negative"}.get(profile)
                if expected: assert reviews[0]["data"]["scientific_observation"] == expected, profile
                if profile == "study_two_repairs":
                    assert len(repo.inspect("repair")) == 2 and not repo.inspect("result")
                    assert repo.inspect("study")[-1]["data"]["open_findings"]
                if profile in {"study_shift", "study_exploratory"}:
                    assert len(repo.inspect("result")) == 2 and len(repo.inspect("revision")) == 1
                summary = validate_saved(repo, check_database=False)
                summary["profile"] = profile
                summary["study_status"] = repo.inspect("study")[-1]["data"]["status"]
                before = [(r["operation_id"], r["send_count"], r["cost_microusd"], r["response"]) for r in result["calls"]]
                replayed = cli(["resume", *base, "--run-id", repo.run_id])
                after = [(r["operation_id"], r["send_count"], r["cost_microusd"], r["response"]) for r in replayed["calls"]]
                assert before == after, "Terminal replay sent or charged again"
                assert [a["artifact_id"] for a in result["proposals"]] == [a["artifact_id"] for a in replayed["proposals"]]
                summary["zero_send_replay"] = True
                summary["synthetic_cost_microusd"] = sum(r["cost_microusd"] or 0 for r in result["calls"])
                if profile == "study_api":
                    with sqlite3.connect(fixture_db) as db:
                        received = db.execute("SELECT body,response,response_created FROM receptions ORDER BY request_id").fetchall()
                    subjects = [r for r in result["calls"] if r["kind"] == "subject"]
                    assert len(subjects) == len(received) == sum(r[2] for r in received) == 16
                    assert sorted(base64.b64decode(r["request"]["wire_base64"]) for r in subjects) == sorted(r[0] for r in received)
                    summary["actual_http_receptions"] = len(received)
                summaries.append(summary)
                print(json.dumps({"profile": profile, "status": "passed", "run_id": repo.run_id}), flush=True)
    # Explicitly incomplete budget case: no new operation identity or send on replay.
    budget = cli(["demo", *base, "--campaign", "study-wheel", "--profile", "study_supported", "--scope-limit", "80"])
    assert budget["resource_waits"] and not budget["commitments"]
    replayed = cli(["resume", *base, "--run-id", budget["run_id"]])
    assert [(r["operation_id"], r["send_count"]) for r in budget["calls"]] == [(r["operation_id"], r["send_count"]) for r in replayed["calls"]]
    with workspace.connection() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    report = {"schema_version": "edara.framework-stage5-wheel/v1", "verdict": "passed",
        "source_environment_fingerprint": expected_source, "installed_module": str(Path(edara.__file__).resolve()),
        "workspace": str(root.resolve()), "environment_sha256": hashlib.sha256(environment.read_bytes()).hexdigest(),
        "profiles": summaries, "budget_run_id": budget["run_id"], "database_integrity": True,
        "zero_send_replay": True, "actual_paid_microusd": 0,
        "scientific_model": "deterministic-fake", "subject": "local-http-fixture"}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--environment", type=Path, required=True)
    parser.add_argument("--expected-source", required=True)
    args = parser.parse_args()
    verify(args.repo, args.workspace, args.output, args.environment, args.expected_source)
