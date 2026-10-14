"""One durable, budgeted ledger operation per actual Subject HTTP request."""
from __future__ import annotations
import base64
import inspect
from ..domain.contracts import FrameworkError
from ..domain.workspace import AdmissionWait, Quote
from ..providers.subject import SubjectRequest, SubjectTransportError
from ..storage.resources import ResourceLedger
from ..storage.science_sources import digest


class SubjectService:
    def __init__(self, repository, transport, fault=None):
        self.repo, self.transport, self.fault = repository, transport, fault
        self.ledger = ResourceLedger(repository)

    async def _hook(self, boundary, operation_id):
        if self.fault:
            value = self.fault(boundary, operation_id)
            if inspect.isawaitable(value): await value

    async def invoke(self, task, slot: dict, request: SubjectRequest):
        with self.repo.workspace.connection() as db:
            self.repo._check_task(db, task)
            commitment = self.repo._commitment_for_task(db, task)
        identity = {key: getattr(request, key) for key in ("item_id", "condition", "repetition", "subject", "round")}
        if slot != identity: raise FrameworkError("subject_scope", "Request slot differs from its Subject identity")
        operation_id = commitment.commitment_id + "/subject/" + digest(identity)
        wire = self.transport.prepare(request)
        prepared = {"commitment_id": commitment.commitment_id, "slot": identity,
                    "endpoint": self.transport.endpoint, "request": request.model_dump(mode="json"),
                    "wire_base64": base64.b64encode(wire).decode("ascii"), "automatic_retries": 0}
        self.ledger.prepare(operation_id, task, prepared, Quote(), kind="subject")
        claim = self.ledger.claim(operation_id)
        if claim.status == "waiting": raise AdmissionWait(claim.reason or "Subject resource wait", claim.retry_at)
        if claim.status == "unknown":
            self.ledger.unknown(operation_id, "Subject may have received this request; never automatically resend")
            raise FrameworkError("outcome_unknown", "Subject response was not durably saved")
        if claim.status == "received":
            raw = self.ledger.row(operation_id)["response"]
        else:
            await self._hook("after_subject_claim", operation_id)
            try:
                response = await self.transport.send_raw(request)
            except SubjectTransportError as error:
                self.ledger.unknown(operation_id, str(error))
                raise FrameworkError("outcome_unknown", str(error)) from error
            raw = {"request_base64": base64.b64encode(response.request_bytes).decode("ascii"),
                   "response_base64": base64.b64encode(response.response_bytes).decode("ascii"),
                   "status_code": response.status_code, "headers": list(response.response_headers)}
            self.ledger.capture(operation_id, raw)
            await self._hook("after_subject_response_saved", operation_id)
        from ..providers.subject import RawSubjectResponse, decode_response
        response = decode_response(RawSubjectResponse(request_bytes=base64.b64decode(raw["request_base64"]),
            response_bytes=base64.b64decode(raw["response_base64"]), status_code=raw["status_code"],
            response_headers=tuple(tuple(x) for x in raw["headers"])))
        if response.request_bytes != wire:
            raise FrameworkError("identity_conflict", "Saved Subject response belongs to different actual wire bytes")
        self.ledger.receive(operation_id, raw, response.metering["cost_microusd"] if response.metering else None)
        await self._hook("after_subject_settlement", operation_id)
        if response.diagnostic:
            raise FrameworkError("invalid_subject_response", response.diagnostic)
        return {"operation_id": operation_id, "response": response.parsed, "slot": identity}
