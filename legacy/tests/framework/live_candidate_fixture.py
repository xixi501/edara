"""Live accounting and production graphs with an entirely local synthetic source."""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import json

import aiosqlite
import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from edara.framework.domain.live import RawModelResponse
from edara.framework.literature.parser import FixtureParser
from edara.framework.providers import live
from edara.framework.providers.proposal_fake import ProposalFakeModel
from edara.framework.providers.science_fake import ScienceFakeModel, visible, _outputs
from edara.framework.runtime.control import control_graph
from edara.framework.runtime.task_graph import task_graph
from edara.framework.storage.async_calls import AsyncCalls
from edara.framework.storage.workspace import Workspace
from test_live_execution import live_workspace


def wire_messages(rows):
    """Restore native tool names from the actual preceding assistant calls."""
    messages, names = [], {}
    for row in rows:
        role, content = row["role"], row.get("content") or ""
        if role == "system":
            messages.append(SystemMessage(content=content))
        elif role == "user":
            messages.append(HumanMessage(content=content))
        elif role == "tool":
            messages.append(ToolMessage(content=content, tool_call_id=row["tool_call_id"],
                                        name=names[row["tool_call_id"]]))
        else:
            calls = [{"id": call["id"], "name": call["function"]["name"],
                      "args": json.loads(call["function"]["arguments"])} for call in row.get("tool_calls", ())]
            names.update({call["id"]: call["name"] for call in calls})
            messages.append(AIMessage(content=content, tool_calls=calls))
    return messages


class LiveCandidateFixture:
    """No repository admission, task execution, projection or Gate is mocked."""
    def __init__(self, tmp_path, monkeypatch):
        self.repo, self.config, self.clock = live_workspace(
            tmp_path, monkeypatch, review_loop=True, format_repairs=2)
        self.calls = AsyncCalls(self.repo)
        self.sent, self.contexts, self.bad_replies = [], [], []
        self.policy_kind = None
        self.bad_task = None
        self.last_worker_reply = None
        self.last_policy_round = None
        pdf = b"%PDF-1.7\nExplicit candidate recovery source fixture.\n%%EOF"
        text = ("Method M uses adaptive selection. Applicability requires condition C.\n\n"
                "The setting satisfies condition C; method M improves the measured score.\n\n"
                "Limitations: generalization outside the measured setting is untested.")
        parser = FixtureParser({pdf: text})
        monkeypatch.setattr("edara.framework.literature.parser.DoclingParser", lambda **kwargs: parser)
        client = httpx.AsyncClient

        def source(request):
            self.clock.advance()
            if request.url.host == "export.arxiv.org":
                feed = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
                        '<id>http://arxiv.org/abs/2601.00001v1</id><title>Public inspiration 1</title>'
                        '<summary>Adaptive selection under condition C.</summary>'
                        '<link title="pdf" href="https://arxiv.org/pdf/2601.00001v1" '
                        'type="application/pdf"/></entry></feed>')
                return httpx.Response(200, stream=httpx.ByteStream(feed.encode()))
            assert request.url.host == "arxiv.org"
            return httpx.Response(200, stream=httpx.ByteStream(pdf), headers={"content-type": "application/pdf"})

        monkeypatch.setattr(live.httpx, "AsyncClient", lambda **kwargs: client(
            **{**kwargs, "transport": httpx.MockTransport(source)}))
        monkeypatch.setattr(live, "send_raw", self.send)

    async def send(self, prepared, profile):
        self.clock.advance()
        self.sent.append(prepared)
        messages = wire_messages(prepared.body["messages"])
        if not prepared.body.get("tools"):
            packet = next(json.loads(m.content) for m in messages if isinstance(m, HumanMessage)
                          and m.content.startswith('{"goal"'))
            kind = self.policy_kind
            offers = packet["legal_actions"]
            matching = [action for action in offers if action.get("work_kind") == kind or
                        any(a["work_kind"] == kind for a in action.get("assignments", ()))]
            assert matching, (kind, offers, packet["observation"].get("research"))
            offer = matching[0]
            value = deepcopy(offer)
            if value.get("assignments"):
                assignments = [a for a in value["assignments"] if a["work_kind"] == kind]
                value["assignments"] = [next((a for a in assignments if a.get("correction_of")), assignments[0])]
            grant = value.pop("acquisition_scope", None)
            if grant:
                value["acquisition"] = {"gap_ids": grant["gap_ids"], "method": "external_search",
                                        "target_ids": [], "expected_change": "Read a source for the assigned evidence gap."}
            value["reason"] = "Use the current exact authorized objects in this offline integration fixture."
            message, finish = {"role": "assistant", "content": json.dumps(value)}, "stop"
        else:
            prompt, context, tools = visible(messages)
            self.contexts.append(deepcopy(context))
            kind, package = prompt["work_kind"], context["package"]
            model = ProposalFakeModel if package.get("problem") else ScienceFakeModel
            name, value = model._science_worker(messages)
            if kind == "acquire" and name == "ScienceDraft":
                directories, reads = _outputs(tools, "locate"), _outputs(tools, "read_span")
                if not directories:
                    name, value = "locate", {"query": ""}
                elif not reads:
                    name, value = "read_span", {"span_id": directories[-1]["spans"][0]["span_id"]}
                else:
                    value["gap_results"] = [{"gap_id": key, "status": "evidence_found",
                        "span_ids": [r["ref"]["span_id"] for r in reads],
                        "explanation": "Acquired and read this source; independent review is still required."}
                        for key in package["acquisition_intent"]["request"]["gap_ids"]]
            if kind == "check_candidate" and name == "ProposalDraft" and package["task_id"] == self.bad_task:
                value = deepcopy(value)
                value["assessment"]["unsupported_field"] = f"uncommitted-format-attempt-{len(self.bad_replies)}"
                self.bad_replies.append(deepcopy(value))
            self.last_worker_reply = (package["task_id"], name)
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"fixture-call-{len(self.sent)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(value)}}]}
            finish = "tool_calls"
        body = {"model": profile.model, "choices": [{"finish_reason": finish, "message": message}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}}
        return RawModelResponse(status_code=200, headers={"content-type": "application/json"},
            body_base64=base64.b64encode(json.dumps(body).encode()).decode(),
            request_fingerprint=prepared.request_fingerprint)

    async def _graph(self, *, task=None, resume=False, hook=None):
        async def no_hook(*_):
            pass
        serde = JsonPlusSerializer(allowed_msgpack_modules=[
            ("edara.framework.domain.science", "ScienceDraft"),
            ("edara.framework.domain.proposal", "ProposalDraft")])
        async with aiosqlite.connect(self.repo.root / "checkpoints.sqlite") as db:
            saver = AsyncSqliteSaver(db, serde=serde)
            if task is None:
                app = control_graph(self.repo, self.calls, saver, hook or no_hook)
                ordinal = self.last_policy_round
                config = {"configurable": {"thread_id": f"{self.repo.run_id}/fixture-policy/{ordinal}"}}
                initial = None if resume else {"round_index": ordinal}
            else:
                app = task_graph(task, self.repo, self.calls, None, saver, hook or no_hook)
                config = {"configurable": {"thread_id": f"{self.repo.run_id}/fixture-task/{task.task_id}"}}
                snapshot = await app.aget_state(config)
                initial = None if snapshot.values or snapshot.next else {"task_id": task.task_id}
            return await app.ainvoke(initial, config, durability="sync")

    def dispatch(self, kind):
        self.policy_kind = kind
        with self.repo.workspace.connection() as db:
            self.last_policy_round = db.execute("SELECT COUNT(*) FROM decisions WHERE run_id=?", (self.repo.run_id,)).fetchone()[0]
        result = asyncio.run(self._graph())
        return self.repo.task(result["decision"]["task_ids"][0])

    def execute(self, task, *, hook=None):
        return asyncio.run(self._graph(task=task, hook=hook))

    def reopen(self):
        self.repo = Workspace(self.repo.workspace.root, clock=self.clock).run(self.repo.run_id)
        self.calls = AsyncCalls(self.repo)

    def replay_policy(self):
        return asyncio.run(self._graph(resume=True))

    def prepare_candidate(self):
        for kind in ("acquire", "extract", "review", "synthesize", "candidate"):
            task = self.dispatch(kind)
            self.execute(task)
        return self.dispatch("check_candidate")
