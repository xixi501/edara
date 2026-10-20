"""Model clients for the P1a slice.

Fake clients are deterministic test fixtures. The live client reuses the
existing prepared-wire/raw-capture/metering boundary, but keeps only the small
ledger needed by a single-paper slice. It does not retry unknown outcomes and
does not execute LangGraph or a hidden agent loop.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from langchain_core.messages import HumanMessage, SystemMessage

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from .db import Database


def _sha(value: str | bytes) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_json_content(content: str) -> dict:
    """Accept one JSON object, including a single Markdown JSON fence.

    The raw response remains in the call ledger. This is bounded format repair
    only; it does not invent missing fields or retry a scientific failure.
    """
    value = content.strip()
    if value.startswith("```"):
        value = value[3:]
        if value[:4].casefold() == "json":
            value = value[4:]
        if value.rstrip().endswith("```"):
            value = value.rstrip()[:-3]
        value = value.strip()
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        start = min([index for index in (value.find("{"), value.find("[")) if index >= 0], default=-1)
        end = max(value.rfind("}"), value.rfind("]"))
        if start < 0 or end <= start:
            raise
        parsed = json.loads(value[start:end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Model response must be a JSON object")
    return parsed


class BudgetExceeded(FrameworkError):
    def __init__(self, message: str):
        super().__init__("budget_exceeded", message)


class ModelOutputError(FrameworkError):
    def __init__(self, message: str):
        super().__init__("invalid_model_output", message)


@dataclass
class ModelReply:
    content: str
    cost_microusd: int = 0
    call_id: str | None = None


class FakeModelClient:
    """Scripted atomizer/linker outputs, recorded as zero-cost fake calls."""

    def __init__(self, db: Database, *, atomizer: Callable[[str], dict] | None = None,
                 linker: Callable[[str], dict] | None = None):
        self.db = db
        self.atomizer = atomizer or (lambda _prompt: {"atoms": [], "statements": []})
        self.linker = linker or (lambda _prompt: {"relations": []})
        self.last_call_id: str | None = None

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
        if kind == "atomize":
            value = self.atomizer(user)
        elif kind == "link":
            value = self.linker(user)
        else:
            raise FrameworkError("unsupported_model_task", "Fake client only supports atomize/link")
        call_id = "call-" + _sha(f"{job_id}:{kind}:{user}")[:20]
        response = json.dumps(value, ensure_ascii=False, sort_keys=True)
        self.db.execute(
            "INSERT OR IGNORE INTO calls(call_id,job_id,kind,provider,model,request_sha256,response_sha256,"
            "phase,attempt,cost_microusd,held_microusd,request_json,response_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (call_id, job_id, kind, "fake", "fixture", _sha(system + "\n" + user), _sha(response),
             "fake", 1, 0, 0, json.dumps({"system": system, "user": user}, ensure_ascii=False),
             response, _now(), _now()))
        self.db.conn.commit()
        self.last_call_id = call_id
        return value


def heuristic_fake_atomizer(prompt: str) -> dict:
    """A deterministic non-scientific fixture for the CLI demo/test.

    It selects an exact sentence from the section and emits one atom and one
    statement. It is not a claim about the paper's science.
    """
    data = json.loads(prompt)
    text = data["section_text"]
    title = data["section_title"]
    import re
    sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", text) if item.strip()]
    quote = next((item for item in sentences if 40 <= len(item) <= 500), sentences[0] if sentences else text[:300])
    return {
        "atoms": [{"claim": quote, "mechanism": f"Mechanism described in {title}",
                   "conditions": [], "effect": quote, "limitations": [], "quote": quote}],
        "statements": [{"claim": quote, "dataset": "", "metric": "", "baseline": "",
                        "result": quote, "conditions": [], "limitations": [], "quote": quote}],
    }


def heuristic_fake_linker(prompt: str) -> dict:
    data = json.loads(prompt)
    atoms = data.get("atoms", [])
    statements = data.get("statements", [])
    if not atoms or not statements:
        return {"relations": []}
    return {"relations": [{"atom_id": atoms[0]["evidence_id"], "statement_id": statements[0]["evidence_id"],
                           "relation": "supports", "reason": "Fixture relation between the first atom and statement.",
                           "conditions": []}]}


class LiveModelClient:
    """One fixed-profile live call at a time; exact raw response and cost."""

    def __init__(self, db: Database, profile: ModelProfile, *, budget_microusd: int, phase: str = "p1a"):
        self.db = db
        self.profile = ModelProfile.model_validate(profile)
        self.budget_microusd = int(budget_microusd)
        self.phase = phase
        self.last_call_id: str | None = None
        if self.profile.capacity_policy is not None:
            raise FrameworkError("p1a_fixed_profile_required",
                                 "P1a live client requires a fixed-capacity ModelProfile; max_available is P1b+")
        if not self.profile.credential_env:
            raise FrameworkError("credential_reference_required", "Model profile requires credential_env")

    def reserved(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase=?", (self.phase,))
        return int(row["total"] or 0) if row else 0

    def _reserve(self, call_id: str, job_id: str, kind: str, prepared, request: str):
        """Atomically reserve the full quote before touching the network."""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
                "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
                "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase=?", (self.phase,)).fetchone()
            if int(row["total"] or 0) + prepared.quote.cost_bound_microusd > self.budget_microusd:
                raise BudgetExceeded(
                    f"Budget would exceed {self.budget_microusd} microUSD; "
                    f"reserved={row['total']} quote={prepared.quote.cost_bound_microusd}")
            conn.execute(
                "INSERT INTO calls(call_id,job_id,kind,provider,model,request_sha256,response_sha256,phase,attempt,"
                "cost_microusd,held_microusd,request_json,response_json,error,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (call_id, job_id, kind, "live", self.profile.model, prepared.request_fingerprint, None,
                 "prepared", 1, 0, prepared.quote.cost_bound_microusd, request, None, None, _now(), _now()))

    def complete_json(self, system: str, user: str, *, job_id: str, kind: str) -> dict:
        from ..providers.live import _ready, prepare_call, send_raw, parse_response, meter_response
        _ready(self.profile)
        if not os.environ.get(self.profile.credential_env):
            raise FrameworkError("credential_missing",
                                 "The explicitly referenced model credential is unavailable")
        messages = [SystemMessage(content=system), HumanMessage(content=user)]
        output_limit = int(self.profile.parameters.get("max_tokens", 4096))
        if output_limit > (self.profile.max_output_tokens or output_limit):
            output_limit = int(self.profile.max_output_tokens or output_limit)
        prepared = prepare_call(self.profile, messages, [], output_limit=output_limit)
        call_id = "call-" + _sha(f"{job_id}:{kind}:{prepared.request_fingerprint}")[:24]
        request = json.dumps({"system": system, "user": user, "prepared": prepared.model_dump(mode="json")},
                             ensure_ascii=False)
        self._reserve(call_id, job_id, kind, prepared, request)
        self.last_call_id = call_id
        raw = None
        for attempt in range(3):
            self.db.execute("UPDATE calls SET phase='dispatching', attempt=?, updated_at=? WHERE call_id=?",
                            (attempt + 1, _now(), call_id))
            self.db.conn.commit()
            try:
                raw = asyncio.run(send_raw(prepared, self.profile))
                break
            except FrameworkError as error:
                text = str(error)
                retryable = error.code == "not_sent" and "credential" not in text and "differs" not in text
                if retryable and attempt < 2:
                    self.db.execute("UPDATE calls SET phase='not_sent', held_microusd=0, error=?, updated_at=? WHERE call_id=?",
                                    (text, _now(), call_id))
                    self.db.conn.commit()
                    time.sleep(5)
                    with self.db.transaction() as conn:
                        conn.execute("UPDATE calls SET phase='prepared', held_microusd=?, error=NULL, updated_at=? "
                                     "WHERE call_id=?", (prepared.quote.cost_bound_microusd, _now(), call_id))
                    continue
                if error.code == "not_sent":
                    self.db.execute("UPDATE calls SET phase='not_sent', held_microusd=0, error=?, updated_at=? "
                                    "WHERE call_id=?", (text, _now(), call_id))
                    self.db.conn.commit()
                    raise
                self.db.execute("UPDATE calls SET phase='unknown', held_microusd=?, error=?, updated_at=? WHERE call_id=?",
                                (prepared.quote.cost_bound_microusd, text, _now(), call_id))
                self.db.conn.commit()
                raise
        if raw is None:
            raise FrameworkError("model_call_failed", "No response after bounded not_sent retries")
        response_sha = _sha(raw.body_base64)
        response_json = json.dumps(raw.model_dump(mode="json"), ensure_ascii=False)
        # Preserve the complete raw bytes before metering/parsing; a crash here
        # must leave an unknown hold, not a lost response.
        self.db.execute("UPDATE calls SET phase='received_raw', response_sha256=?, response_json=?, updated_at=? "
                        "WHERE call_id=?", (response_sha, response_json, _now(), call_id))
        self.db.conn.commit()
        metering = meter_response(raw, self.profile)
        if metering.status != "metered":
            self.db.execute("UPDATE calls SET phase='unknown', held_microusd=?, error=?, updated_at=? WHERE call_id=?",
                            (prepared.quote.cost_bound_microusd, "metering_" + str(metering.diagnostic),
                             _now(), call_id))
            self.db.conn.commit()
            raise FrameworkError("outcome_unknown", "Provider response has no usable metering; hold retained")
        self.db.execute("UPDATE calls SET phase='received', cost_microusd=?, held_microusd=0, updated_at=? WHERE call_id=?",
                        (metering.cost_microusd, _now(), call_id))
        self.db.conn.commit()
        response = parse_response(raw, prepared=prepared, tools=[], operation_id=call_id)
        content = response.content
        if not isinstance(content, str) or not content.strip():
            # Some reasoning models put the only text in reasoning_content.
            # The raw response is already preserved in the call ledger.
            reasoning = response.additional_kwargs.get("reasoning_content")
            content = reasoning if isinstance(reasoning, str) else content
        if not isinstance(content, str) or not content.strip():
            raise ModelOutputError("Model returned no JSON text")
        try:
            value = _parse_json_content(content)
        except (TypeError, ValueError) as error:
            raise ModelOutputError("Model response is not valid JSON") from error
        return value
