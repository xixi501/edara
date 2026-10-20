"""Recorded live HTTP calls: raw capture and billing precede interpretation."""
from __future__ import annotations
import asyncio
from langchain_core.messages import message_to_dict, messages_to_dict
from ..domain.contracts import FrameworkError
from ..domain.live import RawModelResponse
from ..domain.workspace import AdmissionWait
from .live_binding import select_profile


async def _preserve_complete_response(calls, operation_id, raw, evidence):
    """Drain local persistence before a caller's cancellation can propagate."""
    async def persist():
        try:
            if evidence is not None:
                from .model_recovery_adapter import record_transfer
                await asyncio.to_thread(record_transfer, calls.repository, operation_id, evidence)
        finally:
            # An optional diagnostic failure must not discard completed HTTP bytes.
            await asyncio.to_thread(calls.ledger.capture_raw, operation_id, raw.model_dump(mode="json"))

    pending = asyncio.create_task(persist())
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            # Like local read receipts, cancelling to_thread cannot stop SQLite.
            # Repeated cancellation waits for this same local operation to drain.
            pass
        except BaseException:
            break
    return asyncio.CancelledError() if pending.cancelled() else pending.exception()


async def invoke_live(calls, operation_id, task, messages, tools, *, model_identity, output_limit=None, parameters=None):
    from ..providers.live import prepare_call, send_raw, parse_response, meter_response, request_timeout
    config = await asyncio.to_thread(calls.repository.live_config)
    if config is None:
        raise FrameworkError("live_not_ready", "Run has no frozen live configuration")
    purpose, profile = select_profile(config, task, model_identity)
    if getattr(profile, "capacity_policy", None) == "max_available/v1":
        if output_limit is not None:
            raise FrameworkError("capacity_override", "Maximum requests cannot inherit a fixed output allocation")
        prepared, claim = await asyncio.to_thread(calls.ledger.maximum_call, operation_id, task, messages, tools,
            model_identity=model_identity, parameters=parameters)
    else:
        prepared = prepare_call(profile, messages, tools, output_limit=output_limit, parameters=parameters)
        request = {"model_identity": model_identity, "provider_mode": "live", "purpose": purpose,
            "task": task.model_dump(mode="json"), "messages": messages_to_dict(messages), "tools": tools,
            "parameters": {"automatic_retries": 0, "output_limit": prepared.output_limit},
            "prepared_call": prepared.model_dump(mode="json"), "pricing_version": prepared.quote.pricing_version}
        kind = "summary" if purpose == "summary" else "model"
        await asyncio.to_thread(calls.ledger.prepare, operation_id, task, request, prepared.quote, kind)
        claim = await asyncio.to_thread(calls.ledger.claim, operation_id)
    if claim.status == "waiting":
        raise AdmissionWait(claim.reason or "Waiting for resources", claim.retry_at)
    if claim.status == "unknown":
        await asyncio.to_thread(calls.ledger.unknown, operation_id, "Reopened live call without a captured response")
        raise FrameworkError("outcome_unknown", "Original request may have been sent; no automatic resend")
    if claim.status == "received":
        row = await asyncio.to_thread(calls.ledger.row, operation_id)
        if not row.get("raw_response"):
            raise FrameworkError("corrupt_state", "A live response requires its original HTTP bytes")
        raw = RawModelResponse.model_validate(row["raw_response"])
    else:
        complete_raw, completion_evidence = None, None
        try:
            try:
                raw = await asyncio.wait_for(send_raw(prepared, profile), timeout=request_timeout(profile, prepared))
            except TimeoutError as error:
                # The request may already have reached the provider. Let the
                # existing unknown ledger path retain its hold, and give the
                # host its task-local failure type instead of a process exit.
                cancelled = error.__cause__
                complete = getattr(cancelled, "complete_raw_response", None)
                if isinstance(cancelled, asyncio.CancelledError) and complete is not None:
                    # EOF was reached before closing was interrupted. Preserve
                    # and settle that original response, never buy a replacement.
                    raw = RawModelResponse.model_validate(complete)
                    evidence = getattr(cancelled, "transfer_evidence", None)
                    if evidence is not None:
                        completion_evidence = {**evidence, "error_type": "TimeoutError"}
                else:
                    failure = FrameworkError("outcome_unknown", "Provider request deadline elapsed before a complete raw response was captured; no automatic resend")
                    evidence = getattr(cancelled, "transfer_evidence", None)
                    if (isinstance(cancelled, asyncio.CancelledError) and evidence is not None
                            and evidence.get("transport_closed") is True):
                        failure.transfer_evidence = {**evidence, "error_type": "TimeoutError"}
                    raise failure from error
            except Exception as error:
                complete = getattr(error, "complete_raw_response", None)
                if complete is None:
                    raise
                raw = RawModelResponse.model_validate(complete)
                completion_evidence = getattr(error, "transfer_evidence", None)
            raw = RawModelResponse.model_validate(raw)
            if raw.request_fingerprint != prepared.request_fingerprint:
                raise FrameworkError("identity_conflict", "Response is bound to another request")
            complete_raw = raw
            if completion_evidence is not None:
                from .model_recovery_adapter import record_transfer
                await asyncio.to_thread(record_transfer, calls.repository, operation_id, completion_evidence)
            await calls._fault("after_dispatch", operation_id)
            await asyncio.to_thread(calls.ledger.capture_raw, operation_id, raw.model_dump(mode="json"))
        except BaseException as error:
            complete = getattr(error, "complete_raw_response", None) or complete_raw
            if complete is not None:
                captured = RawModelResponse.model_validate(complete)
                if captured.request_fingerprint != prepared.request_fingerprint:
                    raise FrameworkError("identity_conflict", "Completed response is bound to another request") from error
                evidence = getattr(error, "transfer_evidence", None) or completion_evidence
                failure = await _preserve_complete_response(calls, operation_id, captured, evidence)
                if failure is not None:
                    raise error from failure
                raise  # Caller cancellation/close errors remain visible after capture.
            if isinstance(error, FrameworkError) and error.code == "not_sent":
                await asyncio.to_thread(calls.ledger.not_sent, operation_id, str(error))
            else:
                if getattr(error, 'transfer_evidence', None) is not None:
                    from .model_recovery_adapter import record_transfer
                    await asyncio.to_thread(record_transfer,calls.repository,operation_id,error.transfer_evidence)
                await asyncio.to_thread(calls.ledger.unknown, operation_id, str(error))
            raise
        await calls._fault("after_response_saved", operation_id)
    metering = meter_response(raw, profile)
    await asyncio.to_thread(calls.ledger.settle_raw, operation_id, metering)
    await calls._fault("after_settlement", operation_id)
    if metering.diagnostic == "response_model_does_not_match_frozen_identity":
        raise FrameworkError("response_model_mismatch", "Saved response names a different model; its fee reservation is retained")
    if getattr(prepared, "capacity_decision", None) is not None and metering.status == "metered":
        if metering.input_tokens > prepared.input_bound or metering.output_tokens > prepared.output_limit:
            raise FrameworkError("capacity_usage_exceeded", "Saved provider usage exceeds its immutable request capacity; original fee is retained")
    response = parse_response(raw, prepared=prepared, tools=tools, operation_id=operation_id)
    await asyncio.to_thread(calls.ledger.capture, operation_id, message_to_dict(response))
    return response
