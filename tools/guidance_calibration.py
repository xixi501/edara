"""One-shot calibration adapter over native R2; no research actions or retries.

The manifest, profiles, credentials path and output directory are explicit inputs.
This tool never changes production guidance or repairs a model's response.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from copy import deepcopy
import datetime
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from edara.framework.bench.ideabench import publish
from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.model_recovery import DEFAULT_MODEL
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.shape_recovery import eligible
from edara.framework.execution.store import digest
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database
from edara.framework.policy.authoring import validate_author_payload
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.runtime import load_profile
from edara.framework.research.reviews import _validate_output


def one_shot_policy():
    return {"model_transport": {**deepcopy(DEFAULT_MODEL), "enabled": False,
        "max_attempts": 1, "backoff_seconds": [], "jitter_fraction": 0,
        "http_statuses": [], "retry_closed_unknown": False},
        "core_review_completion": {"enabled": False, "max_rounds": 1}}


def deadline_sender(sender, seconds):
    """Cancel once at the total deadline; retain native closure/partial evidence.

    wait_for waits for the native sender's transport cleanup. Closure is NOT
    evidence of zero remote work: an expired request remains outcome_unknown.
    """
    if not 0 < seconds <= 3600:
        raise ValueError("A finite calibration deadline is required")

    async def send(prepared, profile):
        try:
            return await asyncio.wait_for(sender(prepared, profile), timeout=seconds)
        except TimeoutError as timeout:
            failure = FrameworkError("outcome_unknown", "Calibration total transport deadline expired")
            cancelled = timeout.__cause__
            for name in ("transfer_evidence", "complete_raw_response"):
                if hasattr(cancelled, name):
                    setattr(failure, name, getattr(cancelled, name))
            raise failure from timeout
    return send


class OneShotTransport:
    """A per-request dispatch guard, including unexpected child-call paths."""
    def __init__(self, sender, seconds):
        self.bounded = deadline_sender(sender, seconds)
        self.transmissions = 0
        self.active = False

    def begin_request(self):
        assert not self.active
        self.transmissions = 0

    async def send(self, prepared, profile):
        if self.transmissions:
            raise FrameworkError("calibration_transport_limit", "A second calibration transport is forbidden")
        self.transmissions += 1
        self.active = True
        try:
            return await self.bounded(prepared, profile)
        finally:
            self.active = False


def reject_capacity_recovery(*args, **kwargs):
    # The original captured rejection and its fees remain in R2. Do not create
    # a correction child merely because it has a different operation identity.
    raise FrameworkError("model_context_exceeded", "One-shot calibration retains the capacity rejection without a child request")


def closed_unknown_transports(conn):
    """Allow only other, unissued identities after verified local closure.

    This never resolves billing, resends the unknown identity, or grants budget.
    """
    from edara.framework.execution.operations import OperationService
    ids = conn.execute("SELECT DISTINCT operation_id FROM execution_attempts WHERE transport_status='outcome_unknown'").fetchall()
    for row in ids:
        op = OperationService(conn).get(row[0])
        for attempt in op['attempts']:
            if attempt['transport_status'] != 'outcome_unknown':
                continue
            saved = conn.execute("SELECT evidence_json FROM execution_transport_receipts WHERE operation_id=? AND attempt_number=? AND status='outcome_unknown'",
                (op['operation_id'], attempt['number'])).fetchone()
            transfer = json.loads(saved[0]).get('transfer', {}) if saved else {}
            if (transfer.get('transport_closed') is not True or transfer.get('response_complete') is not False
                    or transfer.get('request_fingerprint') != op['prepared']['request_fingerprint']):
                return False
    return True


def one_shot_contract(kind, user):
    from edara.framework.execution.output_catalog import contract_for_call
    native = contract_for_call(kind, user).model_dump(mode="json", by_alias=True)
    native.update(role="calibration_once_" + kind, correction_policy=None)
    contract = OutputContract.model_validate(native)
    assert not eligible(contract)
    return contract.model_dump(mode="json", by_alias=True)


def captured_response_fields(response_json):
    """Inspect an already saved envelope without confusing HTTP errors with replies.

    R2 keeps the authoritative bytes and billing state. A non-JSON gateway body
    is diagnostic evidence, not model content and not a reason to retry.
    """
    envelope = json.loads(response_json)
    body_bytes = base64.b64decode(envelope["body_base64"])
    fields = {"response_status_code": envelope["status_code"],
              "response_body_sha256": hashlib.sha256(body_bytes).hexdigest(),
              "response_body_bytes": len(body_bytes)}
    try:
        body = json.loads(body_bytes)
    except (ValueError, UnicodeError) as error:
        fields["response_capture_error"] = type(error).__name__
        return fields
    if not isinstance(body, dict):
        fields["response_capture_error"] = "Provider body is not a JSON object"
        return fields
    fields.update(response_model=body.get("model"), usage=body.get("usage"))
    choices = body.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    if isinstance(message, dict) and isinstance(message.get("content"), str):
        fields["raw"] = message["content"]
    return fields


def run(root, model, credentials, repo):
    manifest = json.loads((root / "manifest.json").read_text())
    if manifest.get("driver_sha256"):
        assert hashlib.sha256(Path(__file__).read_bytes()).hexdigest() == manifest["driver_sha256"]
    for item in manifest["source_inputs"]:
        assert hashlib.sha256((repo / item["path"]).read_bytes()).hexdigest() == item["sha256"], item["path"]
    assert manifest["prior_consumed_microusd"] + manifest["budget_microusd"] <= manifest["total_cap_microusd"]
    assert manifest["calls"] == len(manifest["states"]) * len(manifest["models"]) * 2
    profile = load_profile(manifest["models"][model])
    assert profile.capacity_policy is None
    assert profile.parameters["max_tokens"] == manifest["output_limit"]
    secret = json.loads(credentials.read_text())
    os.environ[profile.credential_env] = secret[profile.credential_env]
    del secret
    base = root / model
    base.mkdir(exist_ok=True)
    db = Database(base / "research.db")
    runtime = RuntimeService(db.conn)
    runtime.initialize()
    cap = manifest["per_model_cap_microusd"]

    def log(event, **values):
        print(json.dumps({"at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                          "model": model, "event": event, **values}), flush=True)

    from edara.framework.providers.live import send_raw
    transport = OneShotTransport(send_raw, manifest["total_deadline_seconds"])
    try:
        with patch("edara.framework.providers.live.send_raw", transport.send), patch(
                "edara.framework.execution.capacity_recovery.correct", reject_capacity_recovery):
            for index, state in enumerate(manifest["states"]):
                for label in (["old", "new"] if (index + (model == "glm")) % 2 == 0 else ["new", "old"]):
                    identity = state["state_id"] + "-" + label
                    out = base / "results" / (identity + ".json")
                    prompt = state["variants"][label]
                    request = {"manifest_sha256": digest(manifest), "state_id": state["state_id"],
                               "variant": label, "model": model, "prompt": prompt}
                    publish(base / "requests" / (identity + ".json"), request)
                    if out.exists():
                        assert json.loads(out.read_text())["request_sha256"] == digest(request)
                        continue
                    key = "fixed-calibration:" + identity
                    prior = db.fetchone("SELECT execution_id FROM execution_commands WHERE idempotency_key=?", (key,))
                    if prior:
                        saved = runtime.get_execution(prior["execution_id"])
                        if saved["status"] == "completed" and saved["result"]:
                            publish(out, saved["result"])
                            continue
                        raise RuntimeError("Unfinished original identity: inspect receipts; never resend")
                    money = runtime.budget()
                    if money["unknown_hold_microusd"] and not (manifest.get("continue_unissued_after_closed_unknown") is True
                            and closed_unknown_transports(db.conn)):
                        log("stopped_unknown", budget=money)
                        return
                    assert money["settled_cost_microusd"] + money["outstanding_hold_microusd"] <= cap
                    assert db.fetchone("SELECT COUNT(*) n FROM calls")["n"] < len(manifest["states"]) * 2
                    contract = OutputContract.model_validate(prompt["output_contract"])
                    assert not eligible(contract)
                    transport.begin_request()
                    result = {"state_id": state["state_id"], "variant": label, "model": model,
                              "request_sha256": digest(request), "status": "invalid", "native_valid": False,
                              "scientific_acceptance": False}
                    log("start", identity=identity, budget=money)
                    with execution_scope(db, kind="guidance_calibration", source="cli", actor="fixed-calibration",
                            config={"mode": "live", "request_sha256": digest(request),
                                    "model": manifest["models"][model], "recovery_policy": one_shot_policy(),
                                    "total_deadline_seconds": manifest["total_deadline_seconds"]},
                            budget_microusd=cap, idempotency_key=key) as execution:
                        job = start_job(db, kind="fixed_calibration", phase="calibration",
                                        payload={"request_sha256": digest(request)}, reuse_terminal=True)
                        client = LiveModelClient(db, profile, budget_microusd=cap, phase="calibration")
                        try:
                            with job_scope(db, job):
                                parsed = client.complete_json(prompt["system"], prompt["user"], job_id=job,
                                    kind="calibration_once", output_contract=contract)
                                result.update(parsed=parsed, status="captured")
                                user = json.loads(prompt["user"])
                                if state["kind"] == "research_reviewer":
                                    _validate_output(parsed, user["packet"]["required_criteria"], user["packet"], arbiter=False)
                                elif state["kind"].startswith("policy_author_"):
                                    validate_author_payload(state["kind"][len("policy_author_"):], parsed, user)
                                result["native_valid"] = True
                                finish_job(db, job, result={"status": "captured"})
                        except Exception as error:
                            result.update(status="invalid", reason=getattr(error, "code", type(error).__name__), error=str(error))
                            finish_job(db, job, status="blocked", error=str(error), result={"status": "invalid"})
                        call = db.fetchone("SELECT call_id,response_json FROM calls WHERE job_id=? ORDER BY rowid DESC LIMIT 1", (job,))
                        result["call_id"] = call["call_id"] if call else None
                        if call and call["response_json"]:
                            result.update(captured_response_fields(call["response_json"]))
                        attempts = db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE operation_id=?", (result["call_id"],))["n"]
                        assert attempts <= 1, "Calibration must never recover by retransmitting"
                        result.update(execution_id=execution["execution_id"], budget=runtime.budget(), attempts=attempts, transmissions=transport.transmissions)
                        # Unknown transport remains durably unknown in the operation/fee ledger.
                        runtime.finish(execution["execution_id"], result=result)
                        publish(out, result)
                    log("finish", identity=identity, status=result["status"], native_valid=result["native_valid"],
                        reason=result.get("reason"), budget=result["budget"])
                    if result.get("reason") == "budget_exceeded":
                        return
            publish(base / "completion.json", {"manifest_sha256": digest(manifest), "budget": runtime.budget()})
            log("complete", budget=runtime.budget())
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("model")
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args()
    run(args.root, args.model, args.credentials, args.repo)
