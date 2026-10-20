"""Async model boundary using the same durable resource transactions as jobs."""
from __future__ import annotations
import asyncio
import inspect
from langchain_core.messages import AIMessage, messages_to_dict, message_to_dict, messages_from_dict
from ..domain.contracts import FrameworkError
from ..domain.workspace import AdmissionWait, Quote
from .resources import ResourceLedger


class AsyncCalls:
    def __init__(self,repository,fault=None):
        self.repository=repository
        self.ledger=ResourceLedger(repository)
        self.fault=fault

    async def _fault(self,boundary,operation_id):
        if self.fault:
            result=self.fault(boundary,operation_id)
            if inspect.isawaitable(result): await result

    async def invoke(self,operation_id,task,messages,tools,send,quote=None,*,model_identity="edara-deterministic-fake/v2", output_limit=None, parameters=None):
        if self.repository.workspace.identity["mode"] == "live":
            from .live_calls import invoke_live
            return await invoke_live(self, operation_id, task, messages, tools,
                model_identity=model_identity, output_limit=output_limit, parameters=parameters)
        request={"model_identity":model_identity,"provider_mode":"fake",
                 "task":task.model_dump(mode="json"),"messages":messages_to_dict(messages),"tools":tools,
                 "parameters":{"automatic_retries":0},"pricing_version":"synthetic-flat-v1"}
        await asyncio.to_thread(self.ledger.prepare,operation_id,task,request,quote or Quote())
        claim=await asyncio.to_thread(self.ledger.claim,operation_id)
        if claim.status=="waiting": raise AdmissionWait(claim.reason or "Waiting for resources.",claim.retry_at)
        if claim.status=="unknown":
            await asyncio.to_thread(self.ledger.unknown,operation_id,"Reopened dispatch without a captured response.")
            raise FrameworkError("outcome_unknown","Original request may have been sent; no automatic resend.")
        if claim.status=="received":
            row=await asyncio.to_thread(self.ledger.row,operation_id)
            response=messages_from_dict([row["response"]])[0]
        else:
            try:
                response=await send()
                await self._fault("after_dispatch",operation_id)
                if not isinstance(response,AIMessage): raise FrameworkError("invalid_response","Expected a raw AIMessage.")
                await asyncio.to_thread(self.ledger.capture,operation_id,message_to_dict(response))
            except BaseException as error:
                if isinstance(error,FrameworkError) and error.code=="not_sent":
                    await asyncio.to_thread(self.ledger.not_sent,operation_id,str(error))
                else:
                    await asyncio.to_thread(self.ledger.unknown,operation_id,str(error))
                raise
            await self._fault("after_response_saved",operation_id)
        # The fixture's known flat simulated charge is separate from real paid cost.
        cost=response.response_metadata.get("simulation_cost_microusd")
        await asyncio.to_thread(self.ledger.receive,operation_id,message_to_dict(response),cost)
        await self._fault("after_settlement",operation_id)
        return response

    def ids(self,task_id):
        self.repository.task(task_id)
        return tuple(r["operation_id"] for r in self.ledger.rows() if r["task_id"]==task_id and r["kind"] in {"model","summary","decisions"})

    async def repair_format(self, operation_id, task, messages, tools, response, error, **options):
        from .format_repair import repair
        return await repair(self, operation_id, task, messages, tools, response, error, **options)

    async def raw(self, operation_id, task, request, send, *, kind="decisions", quote=None):
        """Protocol-native JSON services share claim, replay and accounting with chat."""
        if kind not in {"search", "fetch", "decisions", "summary"}:
            raise FrameworkError("invalid_operation", "Unsupported protocol service")
        live = self.repository.workspace.identity["mode"] == "live"
        if live:
            if kind not in {"search", "fetch"}:
                raise FrameworkError("unauthorized", "Live protocol service was not authorized")
            quote = Quote(pricing_version="public-literature-zero-v1", cost_bound_microusd=0, token_bound=0, mode="live")
        prepared = {"provider_mode": "live" if live else "fake", "protocol": kind,
                    "task": task.model_dump(mode="json"), "request": request,
                    "parameters": {"automatic_retries": 0}}
        await asyncio.to_thread(self.ledger.prepare, operation_id, task, prepared, quote or Quote(), kind)
        claim = await asyncio.to_thread(self.ledger.claim, operation_id)
        if claim.status == "waiting":
            raise AdmissionWait(claim.reason or "Waiting for resources", claim.retry_at)
        if claim.status == "unknown":
            await asyncio.to_thread(self.ledger.unknown, operation_id, "Reopened protocol dispatch without a response")
            raise FrameworkError("outcome_unknown", "Original service request may have been sent; no automatic resend")
        if claim.status == "received":
            response = (await asyncio.to_thread(self.ledger.row, operation_id))["response"]
        else:
            try:
                response = await send()
                await self._fault("after_dispatch", operation_id)
                if not isinstance(response, dict):
                    # Capture nonconforming JSON before returning its format failure.
                    response = {"invalid_raw_response": response, "simulation_cost_microusd": None}
                await asyncio.to_thread(self.ledger.capture, operation_id, response)
            except BaseException as error:
                if isinstance(error, FrameworkError) and error.code == "not_sent":
                    await asyncio.to_thread(self.ledger.not_sent, operation_id, str(error))
                else:
                    from ..providers.live_literature import ClosedPublicGet
                    proof = error.proof if live and isinstance(error, ClosedPublicGet) else None
                    await asyncio.to_thread(self.ledger.unknown, operation_id, str(error), proof)
                    if proof is not None:
                        await self._fault("after_public_get_closed", operation_id)
                raise
            await self._fault("after_response_saved", operation_id)
        if live and kind == "fetch":
            # Raw bytes are already durable. Unclassified received fetches keep
            # a conservative fulltext slot until this derived fact is saved.
            from .fulltexts import record
            await asyncio.to_thread(record, self.repository, operation_id, response)
        cost = response.get("cost_microusd") if live else response.get("simulation_cost_microusd")
        if live and cost != 0:
            raise FrameworkError("invalid_accounting", "Public literature response lacks explicit zero-cost metering")
        await asyncio.to_thread(self.ledger.receive, operation_id, response, cost)
        await self._fault("after_settlement", operation_id)
        if "payload" not in response:
            raise FrameworkError("invalid_response", "Protocol response lacks its raw payload")
        return response

    def rows(self): return self.ledger.rows()
