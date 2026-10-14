"""Explicit loopback-only Subject transport, without retries or ambient proxies.

The transport does not own call identities, billing or recovery. Its caller saves
the complete prepared request before send and raw response before interpretation.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from pydantic import Field, model_validator

from ..domain.contracts import Contract


class SubjectHistory(Contract):
    item_id: str
    condition: str
    repetition: int = Field(ge=0, strict=True)
    subject: str
    round: int = Field(ge=0, strict=True)
    response: str


class SubjectRequest(Contract):
    item_id: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    condition: str = Field(min_length=1)
    repetition: int = Field(ge=0, strict=True)
    subject: str = Field(min_length=1)
    round: int = Field(ge=0, strict=True)
    context: tuple[str, ...]
    history: tuple[SubjectHistory, ...]

    @model_validator(mode="after")
    def history_scope(self):
        rounds = []
        for item in self.history:
            if (item.item_id, item.condition, item.repetition, item.subject) != (
                    self.item_id, self.condition, self.repetition, self.subject):
                raise ValueError("Subject history crosses an item, condition, replicate or Subject boundary")
            if item.round >= self.round:
                raise ValueError("Subject history must precede the current round")
            rounds.append(item.round)
        if rounds != sorted(set(rounds)):
            raise ValueError("Subject history rounds must be unique and ordered")
        return self


class SubjectTransportError(RuntimeError):
    """No durable response is available; sending may already have occurred."""


@dataclass(frozen=True)
class RawSubjectResponse:
    request_bytes: bytes
    response_bytes: bytes
    status_code: int
    response_headers: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class SubjectResponse(RawSubjectResponse):
    parsed: dict | None
    metering: dict[str, int] | None
    diagnostic: str | None


def decode_response(response: RawSubjectResponse) -> SubjectResponse:
    """Pure interpretation; callers can persist the entire raw envelope first."""
    parsed = None
    metering = None
    diagnostic = None
    try:
        value = json.loads(response.response_bytes)
        if not isinstance(value, dict):
            raise ValueError("response is not an object")
        parsed = value
        usage = value.get("metering")
        if isinstance(usage, dict) and set(usage) == {"cost_microusd", "input_tokens", "output_tokens"} and all(
                type(number) is int and number >= 0 for number in usage.values()):
            metering = usage
        else:
            diagnostic = "incomplete_metering"
        probability = value.get("probability")
        if type(probability) not in (int, float) or not 0 <= probability <= 1:
            diagnostic = "invalid_probability"
    except (ValueError, UnicodeDecodeError):
        diagnostic = "invalid_response_format"
    if not 200 <= response.status_code < 300:
        diagnostic = f"http_status_{response.status_code}"
    return SubjectResponse(request_bytes=response.request_bytes, response_bytes=response.response_bytes,
                           status_code=response.status_code, response_headers=response.response_headers,
                           parsed=parsed, metering=metering, diagnostic=diagnostic)


class SubjectTransport:
    def __init__(self, endpoint: str, *, timeout_seconds: float = 10,
                 max_response_bytes: int = 1048576):
        address = urlsplit(endpoint)
        if (address.scheme != "http" or address.hostname not in {"127.0.0.1", "::1"}
                or address.port is None or not 1 <= address.port <= 65535
                or address.username is not None or address.password is not None
                or address.path != "/subject" or address.query or address.fragment):
            raise ValueError("Subject endpoint must be an exact explicit loopback HTTP /subject address")
        if not 0 < timeout_seconds <= 120 or not 0 < max_response_bytes <= 16777216:
            raise ValueError("Invalid bounded Subject transport limits")
        self.endpoint = endpoint
        self.timeout_seconds = timeout_seconds
        self.max_response_bytes = max_response_bytes

    def prepare(self, request: SubjectRequest) -> bytes:
        if not isinstance(request, SubjectRequest):
            raise TypeError("Only a validated SubjectRequest can cross the Subject boundary")
        body = json.dumps(request.model_dump(mode="json"), ensure_ascii=False,
                          sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(body) > 65536:
            raise ValueError("Subject request exceeds explicit input bound")
        return body

    async def send(self, request: SubjectRequest) -> SubjectResponse:
        return decode_response(await self.send_raw(request))

    async def send_raw(self, request: SubjectRequest) -> RawSubjectResponse:
        """Perform exactly one HTTP send, returning bytes before any JSON parsing."""
        body = self.prepare(request)
        transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
        try:
            async with httpx.AsyncClient(transport=transport, trust_env=False,
                                         follow_redirects=False, timeout=self.timeout_seconds) as client:
                async with client.stream("POST", self.endpoint, content=body,
                                         headers={"Content-Type": "application/json", "Accept": "application/json"}) as response:
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_raw():
                        size += len(chunk)
                        if size > self.max_response_bytes:
                            raise SubjectTransportError("Subject response exceeded raw collection bound; outcome unknown")
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    status = response.status_code
                    headers = tuple(response.headers.multi_items())
        except httpx.HTTPError as error:
            raise SubjectTransportError(f"Subject response unavailable: {type(error).__name__}; outcome unknown") from error
        return RawSubjectResponse(request_bytes=body, response_bytes=raw, status_code=status,
                                  response_headers=headers)
