"""Stage 0 Milestone M2 (D0.3 core) offline unit tests.

Covers:
1. execution/output_wire.py GCD schema sanitization (preserving property names like
   ResourceNeed's 'minimum', const/default/examples, and authoritative local validation).
2. experiments/models.py ExperimentPlan.coherent() multi-error aggregation + correctable=False.
3. execution/correction.py _json_safe, _clean_json_payload, _validation_diff diagnostics,
   acomplete_validated, bounded 1-shot truncation retry + 2-hop consumed_output_receipt,
   _Proxy / CountingAuthorClient compatibility, and outcome_unknown 0-retry protection.
4. providers/live.py upscale_output_limit & providers/resilience.py compact_truncation_prompt /
   run_truncation_retry / arun_truncation_retry.
5. policy/authoring.py aauthor_payload async authoring + repair + sync parity.
6. research/ideation.py output_contract forwarding + asyncio.gather(return_exceptions=True).
7. p1a/entailment.py async acomplete_validated + entailment_output_contract + minimal 2-arg mocks.
"""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, Field, ValidationError

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.live import ModelProfile, PriceProfile, RawModelResponse
from edara.framework.domain.validation import validation_diagnostics
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.correction import (
    _clean_json_payload,
    _json_safe,
    _validation_diff,
    acomplete_validated,
    complete_validated,
    consumed_output_receipt,
    correction_preview,
)
from edara.framework.execution.operations import OperationService, list_processing_for_operation
from edara.framework.execution.output import pending_outputs
from edara.framework.execution.output_catalog import preparation_output_schema
from edara.framework.execution.output_contract import OutputContract, OutputIssue, decode_output
from edara.framework.execution.output_wire import (
    WIRE_UNSUPPORTED_SCHEMA_KEYWORDS,
    channel_for,
    sanitize_wire_schema,
    verify_output_wire,
    wire_parameters,
    wire_schema,
)
from edara.framework.execution.store import canonical
from edara.framework.experiments.models import ExperimentPlan
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import Database, now
from edara.framework.p1a.entailment import EntailmentVerifier
from edara.framework.policy.authoring import aauthor_payload, author_payload
from edara.framework.policy.plan_revision import configure_plan_packet
from edara.framework.policy.tree_engine import _wrap_ideation_client
from edara.framework.providers import live as providers_live
from edara.framework.providers.live import parse_response, prepare_call, upscale_output_limit
from edara.framework.providers.resilience import (
    TRUNCATION_RETRY_NOTICE,
    arun_truncation_retry,
    classify_transport_outcome,
    compact_truncation_prompt,
    run_truncation_retry,
)
from edara.framework.research import ideation
from edara.framework.research.fake import FixtureJsonClient
from edara.framework.research.models import P2IdeaDraft
from tests.framework.test_plan_design_binding import draft as sample_plan_draft
from tests.framework.test_tree_pipeline_engine import CountingAuthorClient


def _price() -> PriceProfile:
    return PriceProfile(
        version="fixture",
        input_microusd_per_million=300000,
        output_microusd_per_million=1200000,
        source_url="https://example.invalid/pricing",
        checked_on="2026-11-26",
        verified=True,
    )


def _profile(
    profile_id: str = "d03",
    *,
    base_url: str = "https://api.example.invalid/v1",
    capacity_policy: str | None = None,
    max_output_tokens: int = 8192,
    context_window: int = 32768,
    context_margin: int = 2048,
    structured_output: dict | None = None,
    parameters: dict | None = None,
    model_family: str = "family-a",
) -> ModelProfile:
    return ModelProfile(
        profile_id=profile_id,
        account_id="acct-" + profile_id,
        rate_group="default",
        base_url=base_url,
        model="model-" + profile_id,
        credential_env="TEST_D03_KEY",
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        context_margin=context_margin,
        capability_source="fixture",
        capability_verified=True,
        capability_basis="endpoint",
        pricing=_price(),
        model_family=model_family,
        capacity_policy=capacity_policy,
        structured_output=structured_output,
        parameters=parameters if parameters is not None else {},
    )


def _raw_response(status_code: int, payload: dict, fingerprint: str = "fp-1") -> RawModelResponse:
    return RawModelResponse(
        status_code=status_code,
        headers={},
        body_base64=base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii"),
        request_fingerprint=fingerprint,
    )


class _StrictSample(BaseModel):
    title: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9 _-]+$")
    score: int = Field(ge=0, le=10)


# ---------------------------------------------------------------------------
# 1. Cross-Provider GCD Schema Sanitization (execution/output_wire.py)
# ---------------------------------------------------------------------------

def test_gcd_wire_schema_strips_12_keywords_preserves_property_names_and_local_authority():
    raw_schema = {
        "type": "object",
        "properties": {
            "minimum": {"type": "number", "minimum": 0, "maximum": 100, "multipleOf": 0.5},
            "format": {"type": "string", "format": "ipv4", "minLength": 5, "maxLength": 120, "pattern": "^192\\."},
            "pattern": {
                "type": "array",
                "minItems": 1,
                "maxItems": 4,
                "uniqueItems": True,
                "items": {"type": "integer", "exclusiveMinimum": 0, "exclusiveMaximum": 10},
            },
            "tuple_field": {
                "type": "array",
                "prefixItems": [{"type": "string", "minLength": 2}, {"type": "number", "minimum": 1}],
            },
            "nested_ref": {"$ref": "#/$defs/SubItem"},
            "meta": {
                "type": "object",
                "const": {"minimum": 1, "pattern": "^keep$"},
                "default": {"format": "iso", "maxLength": 9},
                "examples": [{"minimum": 2}],
                "additionalProperties": {"type": "number", "minimum": 0},
            },
        },
        "required": ["minimum", "format"],
        "$defs": {
            "SubItem": {
                "type": "object",
                "anyOf": [
                    {"type": "object", "properties": {"x": {"type": "string", "minLength": 2}}},
                    {"type": "null"},
                ],
                "additionalProperties": False,
            }
        },
    }
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=raw_schema,
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    ).model_dump(mode="json", by_alias=True)

    wire = wire_schema(contract)
    # Property keys named like keywords survive intact
    assert set(["minimum", "format", "pattern", "tuple_field", "nested_ref", "meta"]) <= set(wire["properties"])
    assert wire["required"] == ["minimum", "format"]
    # Const/default/examples literal dicts survive intact
    assert wire["properties"]["meta"]["const"] == {"minimum": 1, "pattern": "^keep$"}
    assert wire["properties"]["meta"]["default"] == {"format": "iso", "maxLength": 9}
    assert wire["properties"]["meta"]["examples"] == [{"minimum": 2}]
    # All 12 unsupported keywords at schema positions are stripped recursively
    for kw in WIRE_UNSUPPORTED_SCHEMA_KEYWORDS:
        assert kw not in wire["properties"]["minimum"]
        assert kw not in wire["properties"]["format"]
        assert kw not in wire["properties"]["pattern"]
        assert kw not in wire["properties"]["pattern"]["items"]
        assert kw not in wire["properties"]["tuple_field"]["prefixItems"][0]
        assert kw not in wire["properties"]["tuple_field"]["prefixItems"][1]
        assert kw not in wire["properties"]["meta"]["additionalProperties"]
        assert kw not in wire["$defs"]["SubItem"]["anyOf"][0]["properties"]["x"]

    # Real ResourceNeed schema preserves 'minimum' property while stripping nested minimum: 0
    prep_schema = preparation_output_schema({
        "protocol": "experiment-preparation/v1",
        "plan_version_id": "plan-1",
        "plan": sample_plan_draft(),
        "tool_schemas": {},
        "system_owned": False,
    })
    prep_wire = sanitize_wire_schema(prep_schema)
    need_def = prep_wire["properties"]["requirements"]["items"]
    assert "minimum" in need_def["properties"]
    assert "minimum" not in need_def["properties"]["minimum"]["additionalProperties"]

    # wire_parameters + verify_output_wire agree with sanitized wire_schema
    prof = _profile(
        structured_output={
            "mode": "json_schema",
            "endpoint": "https://api.example.invalid/v1/chat/completions",
            "evidence": "https://example.invalid/docs",
            "verified": True,
        }
    )
    req = {
        "system": "sys",
        "user": "usr",
        "output_contract": contract,
        "output_channel": channel_for(prof),
        "processing_version": "structured-output-processing/v1",
    }
    params = wire_parameters(req)
    assert params["response_format"]["json_schema"]["schema"] == wire
    prepared = SimpleNamespace(body={"response_format": params["response_format"]})
    verify_output_wire(prof, prepared, req)

    # Also verify format="date-time" / "uri" are stripped directly by sanitize_wire_schema
    assert sanitize_wire_schema({"type": "string", "format": "date-time", "minLength": 1}) == {"type": "string"}
    # Local OutputContract remains authoritative for stripped constraints
    local_contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_StrictSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    strict_wire = wire_schema(local_contract.model_dump(mode="json", by_alias=True))
    assert "minLength" not in strict_wire["properties"]["title"]
    assert "minimum" not in strict_wire["properties"]["score"]
    with pytest.raises(OutputIssue):
        decode_output({"title": "x", "score": 99}, local_contract)


# ---------------------------------------------------------------------------
# 2. ExperimentPlan.coherent() Multi-Error Aggregation (experiments/models.py)
# ---------------------------------------------------------------------------

def test_experiment_plan_coherent_aggregates_duplicates_refs_and_confirmatory_rules():
    bad = sample_plan_draft()
    bad["rq_ids"] = ["rq-1", "rq-1"]
    bad["units"] = ["u-1", "u-1"]
    bad["protocol"][0]["dependencies"] = ["missing-node"]
    bad["analysis"]["independent_unit"] = "wrong-unit"
    bad["purpose"] = "confirmatory"
    bad["result_informed"] = True
    bad["exposed_result_ids"] = ["res-1"]
    bad["validation_independence"] = "x"

    with pytest.raises(ValidationError) as exc:
        ExperimentPlan.model_validate(bad)

    diag = validation_diagnostics(exc.value)
    assert diag["correctable"] is False
    failures = diag["failures"]
    rule_ids = {f.get("rule_id") for f in failures if f.get("rule_id")}
    assert {"plan_unique_identities", "plan_analysis_unit", "plan_protocol_dependencies"} <= rule_ids
    dup_paths = {tuple(f["field_path"]) for f in failures if f.get("rule_id") == "plan_unique_identities"}
    assert ("rq_ids",) in dup_paths
    assert ("units",) in dup_paths
    non_correctable = [f for f in failures if not f["correctable"]]
    assert len(non_correctable) == 2
    assert any("precommitted confirmation" in f["message"] for f in non_correctable)
    assert any("independent validation basis" in f["message"] for f in non_correctable)

    # _validation_diff handles non-JSON-serializable ValueError ctx without TypeError
    with pytest.raises(ValidationError) as exc_val:
        from edara.framework.experiments.models import RequirementClassification
        RequirementClassification.model_validate({
            "requirement_id": "r1",
            "reason": "valid reason",
            "verification_stage": "design",
            "parts": [{"verification_stage": "design", "quote": "q"}],
        })
    diff = _validation_diff(exc_val.value)
    assert isinstance(canonical(diff), str)


# ---------------------------------------------------------------------------
# 3. _validation_diff Diagnostics, _clean_json_payload & acomplete_validated
# ---------------------------------------------------------------------------

def test_validation_diff_forwards_diagnostics_and_strips_input():
    err = FrameworkError("preflight_blocked", "Missing baseline")
    err.diagnostics = {
        "protocol": "preflight-audit/v2",
        "classification": "preflight_gate",
        "input": "SECRET_INPUT_MUST_NOT_LEAK",
        "failures": [{"kind": "missing_arm", "field_path": ["protocol"], "reason": "Add comparator", "error": ValueError("bad")}],
    }
    diff = _validation_diff(err)
    assert "diagnostics" in diff
    assert diff["diagnostics"]["classification"] == "preflight_gate"
    assert "SECRET_INPUT_MUST_NOT_LEAK" not in json.dumps(diff)
    assert diff["diagnostics"]["failures"][0]["error"] == "bad"
    assert _json_safe({"err": ValueError("boom"), "s": {"b", "a"}}) == {"err": "boom", "s": ["a", "b"]}
    assert _clean_json_payload('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ValueError):
        _clean_json_payload('{"a": NaN}')


class _WirePermissiveSample(BaseModel):
    title: str = Field(min_length=3)
    score: int = Field(ge=0, le=100)


def test_acomplete_validated_one_shot_repair_forwards_diagnostics_and_replays(tmp_path, monkeypatch):
    db = Database(tmp_path / "research.db")
    profile = _profile("async-repair", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-d03-key")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_WirePermissiveSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_users = []

    async def fake_send(prepared, prof):
        sent_users.append(json.loads(prepared.body["messages"][-1]["content"]))
        content = (
            json.dumps({"title": "ValidAsync", "score": 8})
            if len(sent_users) == 2
            else json.dumps({"title": "ValidAsync", "score": 99})
        )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)

    def _validate_with_diag(payload):
        if payload.get("score", 0) > 10:
            err = FrameworkError("invalid_scientific_payload", "Score exceeds 10")
            err.diagnostics = {
                "classification": "draft_validation",
                "correctable": True,
                "failures": [{"field_path": ["score"], "expected": {"maximum": 10}, "actual": payload.get("score")}],
            }
            raise err
        return _StrictSample.model_validate(payload).model_dump()

    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-async-1", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db.conn.commit()
            user_str = json.dumps({"topic": "kv"})
            out = asyncio.run(
                acomplete_validated(
                    client,
                    "sys",
                    user_str,
                    job_id="job-async-1",
                    kind="policy_author_idea",
                    validator=_validate_with_diag,
                    output_contract=contract,
                )
            )
            assert out == {"title": "ValidAsync", "score": 8}
            assert len(sent_users) == 2
            assert sent_users[1]["diagnostics"]["failures"][0]["field_path"] == ["score"]
            receipt = consumed_output_receipt(db.conn, client.last_call_id)
            assert receipt["result"] == {"title": "ValidAsync", "score": 8}

            # Re-entry idempotency: 0 additional HTTP sends
            out_again = asyncio.run(
                acomplete_validated(
                    client,
                    "sys",
                    user_str,
                    job_id="job-async-1",
                    kind="policy_author_idea",
                    validator=_validate_with_diag,
                    output_contract=contract,
                )
            )
            assert out_again == out
            assert len(sent_users) == 2
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Truncation Primitives & Bounded 1-Shot Truncation Retry
# ---------------------------------------------------------------------------

def test_upscale_output_limit_and_compact_truncation_prompt():
    fixed = _profile(capacity_policy=None, max_output_tokens=8192, context_window=12288, context_margin=1024, parameters={"max_tokens": 2048})
    assert upscale_output_limit(fixed, 2048) == 4096
    assert upscale_output_limit(fixed, 4096) == 8192
    assert upscale_output_limit(fixed, 8192) is None

    tight = _profile(capacity_policy=None, max_output_tokens=16384, context_window=8192, context_margin=1024, parameters={"max_tokens": 4096})
    # ceiling = min(16384, 8192 - 1024 - 1024) = 6144
    assert upscale_output_limit(tight, 4096) == 6144

    max_prof = _profile(capacity_policy="max_available/v1", max_output_tokens=8192, context_window=32768)
    assert upscale_output_limit(max_prof, 2048) is None

    payload = {
        "protocol": "p1a-entailment/v1",
        "output_schema": {"type": "object", "required": ["checks"]},
        "required_criteria": ["c1", "c2"],
        "items": [
            {"evidence_id": "ev-1", "quote": "Q " * 1500, "paper_context": "C " * 1500},
            {"evidence_id": "ev-2", "quote": "Short quote"},
        ],
    }
    raw_user = json.dumps(payload)
    new_sys, new_user, stats = compact_truncation_prompt("sys", raw_user, max_user_chars=1500)
    assert TRUNCATION_RETRY_NOTICE.strip() in new_sys
    assert stats["shrunk"] is True
    reparsed = json.loads(new_user)
    assert reparsed["protocol"] == "p1a-entailment/v1"
    assert reparsed["output_schema"] == payload["output_schema"]
    assert reparsed["required_criteria"] == ["c1", "c2"]
    assert [it["evidence_id"] for it in reparsed["items"]] == ["ev-1", "ev-2"]

    # Prose compaction
    _, prose_user, prose_stats = compact_truncation_prompt("sys", "Word " * 1000, max_user_chars=800)
    assert prose_stats["shrunk"] is True
    assert len(prose_user) <= 800
    assert "truncated for output budget" in prose_user


def test_run_and_arun_truncation_retry_bounds():
    calls = []

    def sync_fn(sys, usr, output_limit=None):
        calls.append((sys, usr, output_limit))
        if len(calls) == 1:
            raise FrameworkError("model_output_truncated", "length")
        return {"ok": True, "limit": output_limit}

    prof = _profile(capacity_policy=None, max_output_tokens=8192, parameters={"max_tokens": 2048})
    res = run_truncation_retry(sync_fn, "sys", "x " * 1200, profile=prof, current_limit=2048, max_user_chars=600)
    assert res["ok"] is True and res["limit"] == 4096
    assert len(calls) == 2

    # 2nd truncation raises immediately
    def always_trunc(sys, usr):
        raise FrameworkError("model_output_truncated", "length")

    with pytest.raises(FrameworkError) as exc_t:
        asyncio.run(arun_truncation_retry(always_trunc, "sys", "usr", max_retries=5))
    assert exc_t.value.code == "model_output_truncated"

    # outcome_unknown triggers 0 retries
    unknown_calls = []

    async def unknown_fn(sys, usr):
        unknown_calls.append(sys)
        raise FrameworkError("outcome_unknown", "ReadTimeout")

    with pytest.raises(FrameworkError) as exc_u:
        asyncio.run(arun_truncation_retry(unknown_fn, "sys", "usr"))
    assert exc_u.value.code == "outcome_unknown"
    assert len(unknown_calls) == 1

    # parse_response & classify_transport_outcome remain strict; prepare_call accepts upscaled limit
    from langchain_core.messages import HumanMessage
    upscaled = upscale_output_limit(prof, 2048)
    prep = prepare_call(prof, [HumanMessage(content="hello")], [], output_limit=upscaled)
    assert prep.output_limit == 4096
    raw_trunc = _raw_response(
        200,
        {"model": prof.model, "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "{}"}}]},
    )
    with pytest.raises(FrameworkError) as exc_parse:
        parse_response(raw_trunc)
    assert exc_parse.value.code == "model_output_truncated"
    assert classify_transport_outcome(exc_parse.value) == "outcome_unknown"


def test_acomplete_validated_truncation_retry_and_two_hop_receipt_and_proxy(tmp_path, monkeypatch):
    db = Database(tmp_path / "trunc.db")
    profile = _profile("trunc-live", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-trunc-key")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_StrictSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_systems = []

    async def send_trunc_then_invalid_then_valid(prepared, prof):
        sent_systems.append(prepared.body["messages"][0]["content"])
        if len(sent_systems) == 1:
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
                },
                fingerprint=prepared.request_fingerprint,
            )
        if len(sent_systems) == 2:
            # Untruncated after truncation retry, but schema-invalid score -> Phase 2 diff repair
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "Recovered", "score": 99})}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                },
                fingerprint=prepared.request_fingerprint,
            )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "Recovered", "score": 9})}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", send_trunc_then_invalid_then_valid)
    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-trunc-root", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db.conn.commit()
            out = asyncio.run(
                acomplete_validated(
                    client,
                    "sys",
                    json.dumps({"long": "a " * 3000}),
                    job_id="job-trunc-root",
                    kind="policy_author_idea",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            )
            assert out == {"title": "Recovered", "score": 9}
            assert len(sent_systems) == 3
            assert TRUNCATION_RETRY_NOTICE.strip() in sent_systems[1]
            # 1st hop was truncation retry (NOT _REPAIR_SYSTEM); 2nd hop was _REPAIR_SYSTEM
            assert "Fix ONLY the exact schema/validation errors" not in sent_systems[1]
            assert "Fix ONLY the exact schema/validation errors" in sent_systems[2]
            receipt = consumed_output_receipt(db.conn, client.last_call_id)
            assert receipt["result"] == {"title": "Recovered", "score": 9}

        # 2nd truncation fails immediately, and allow_truncation_retry=False disables retry
        class _TruncMock:
            def __init__(self):
                self.calls = 0

            async def acomplete_json(self, system, user, *, job_id, kind):
                self.calls += 1
                raise FrameworkError("model_output_truncated", "length")

        mock2 = _TruncMock()
        with pytest.raises(FrameworkError) as exc_double:
            asyncio.run(acomplete_validated(mock2, "sys", "usr", job_id="j1", kind="k1", validator=lambda v: v))
        assert exc_double.value.code == "model_output_truncated"
        assert mock2.calls == 2

        mock_no_retry = _TruncMock()
        with pytest.raises(FrameworkError) as exc_no:
            asyncio.run(
                acomplete_validated(
                    mock_no_retry, "sys", "usr", job_id="j1", kind="k1", validator=lambda v: v, allow_truncation_retry=False
                )
            )
        assert exc_no.value.code == "model_output_truncated"
        assert mock_no_retry.calls == 1

        # FixtureJsonClient schema errors still never trigger diff repair
        fc = FixtureJsonClient(draft=lambda u: {"title": "x", "score": 99})
        with pytest.raises(ValidationError):
            complete_validated(
                fc, "sys", "usr", job_id="j1", kind="draft", validator=lambda v: _StrictSample.model_validate(v).model_dump()
            )
    finally:
        db.close()


def test_acomplete_validated_preserves_kind_through_tree_proxy():
    author = CountingAuthorClient()
    proxied = _wrap_ideation_client(author)
    res = asyncio.run(
        acomplete_validated(
            proxied,
            "sys",
            json.dumps({"evidence_items": [{"evidence_id": "e1"}, {"evidence_id": "e2"}]}),
            job_id="j-proxy",
            kind="contracrow_extract",
            validator=lambda v: v,
            output_contract=OutputContract(role="contracrow_extract", schema={"type": "object"}, semantic_validator="v1"),
        )
    )
    assert "contradictions" in res
    assert author.calls[-1]["kind"] == "contracrow_extract"


# ---------------------------------------------------------------------------
# 5. policy/authoring.py aauthor_payload + sync parity
# ---------------------------------------------------------------------------

def test_aauthor_payload_repairs_and_validates_experiment_plan(tmp_path, monkeypatch):
    db = Database(tmp_path / "author.db")
    profile = _profile("author-live", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-author-key")
    packet = configure_plan_packet({
        "topic": {"scope_rq_ids": ["rq-1"]},
        "task": {},
        "target": None,
        "upstream": [{"kind": "proposal", "version_id": "proposal"}],
        "mandate_version": "mandate",
        "evidence": [],
        "materials": [],
        "problems": [],
        "experimental_materials": {"target_rq_ids": ["rq-1"], "resources": [], "resource_inventory": {"entries": []}},
    })
    good_plan = sample_plan_draft()
    good_plan["resource_requirements"] = {}
    bad_plan = deepcopy(good_plan)
    bad_plan["analysis"]["independent_unit"] = "wrong-unit"
    sent = []

    async def fake_send(prepared, prof):
        sent.append(json.loads(prepared.body["messages"][-1]["content"]))
        payload = bad_plan if len(sent) == 1 else good_plan
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-auth-async", "p1", "policy_author_experiment_plan", "test", "running", "{}", now()),
            )
            db.conn.commit()
            with job_scope(db, "job-auth-async"):
                async_out = asyncio.run(aauthor_payload(db, client, packet, job_id="job-auth-async", kind="experiment_plan"))
                sync_out = author_payload(db, client, packet, job_id="job-auth-async", kind="experiment_plan")
            assert async_out == sync_out
            assert async_out["independent_unit"] == good_plan["independent_unit"]
            assert len(sent) == 2
            assert sent[1]["diagnostics"]["failures"][0]["rule_id"] == "plan_analysis_unit"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 6. research/ideation.py output_contract & partial failure survival
# ---------------------------------------------------------------------------

def test_ideation_passes_output_contract_and_survives_partial_failures(tmp_path, monkeypatch):
    # 1. Explicit contract forwarding for clients declaring output_contract or DB+profile
    received_contracts = []

    class _ContractClient:
        async def acomplete_json(self, system, user, *, job_id, kind, output_contract=None):
            received_contracts.append((kind, output_contract))
            req = json.loads(user)
            idx = req["candidate_index"]
            if idx == 1:
                raise FrameworkError("provider_http_error", "Transient candidate #2 failure")
            return {
                "title": f"Orthogonal Idea {idx}",
                "mechanism": f"Mechanism {idx} details",
                "prediction": f"Prediction {idx} holds",
                "falsifier": f"Falsifier {idx} refutes",
                "evidence_ids": ["ev-1"],
                "steps": ["step 1"],
                "validation": ["eval 1"],
            }

    drafts = asyncio.run(
        ideation.agenerate_divergent_ideas(
            _ContractClient(),
            {"topic": "Test topic"},
            [],
            [{"evidence_id": "ev-1", "claim": "c", "quote": "q"}],
            num_candidates=3,
        )
    )
    assert len(drafts) == 2
    assert all(isinstance(d, P2IdeaDraft) for d in drafts)
    assert all(kind == "p2_divergent_ideation" and contract is not None for kind, contract in received_contracts)

    # 2. All fail -> raises first Exception
    class _AllFailClient:
        async def acomplete_json(self, system, user, *, job_id, kind, output_contract=None):
            raise FrameworkError("provider_http_error", "All failed")

    with pytest.raises(FrameworkError) as exc_all:
        asyncio.run(
            ideation.agenerate_divergent_ideas(
                _AllFailClient(), {"topic": "T"}, [], [{"evidence_id": "ev-1"}], num_candidates=2
            )
        )
    assert exc_all.value.code == "provider_http_error"

    # 3. CancelledError (BaseException, not Exception) propagates immediately
    class _CancelClient:
        async def acomplete_json(self, system, user, *, job_id, kind, output_contract=None):
            req = json.loads(user)
            if req["candidate_index"] == 0:
                raise asyncio.CancelledError()
            return {
                "title": "Surviving Idea",
                "mechanism": "Mechanism",
                "prediction": "Prediction",
                "falsifier": "Falsifier",
                "evidence_ids": ["ev-1"],
            }

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            ideation.agenerate_divergent_ideas(
                _CancelClient(), {"topic": "T"}, [], [{"evidence_id": "ev-1"}], num_candidates=2
            )
        )

    # 4. Pairwise Elo & Evolution partial failure survival
    class _PartialEloClient:
        async def acomplete_json(self, system, user, *, job_id, kind, output_contract=None):
            req = json.loads(user)
            if req["pair_index"] == 0:
                raise ValueError("malformed pair 0")
            return {"winner": "A", "rationale": "Stronger mechanism", "contrast_basis": "Mechanism"}

    elo_out = asyncio.run(ideation.apairwise_elo_tournament(_PartialEloClient(), drafts + [drafts[0]]))
    assert len(elo_out["matches"]) == 2

    class _PartialEvolveClient:
        async def acomplete_json(self, system, user, *, job_id, kind, output_contract=None):
            if job_id.endswith("-2"):
                raise FrameworkError("provider_http_error", "evolve #2 failed")
            cand = dict(json.loads(user)["candidate"])
            cand["mechanism"] = cand["mechanism"] + " [Evolved]"
            return cand

    evolved = asyncio.run(ideation.aevolve_top_candidates(_PartialEvolveClient(), drafts))
    assert len(evolved) == 1 and "[Evolved]" in evolved[0].mechanism

    # 5. LiveModelClient receives output_contract through ideation._invoke_client_async
    db = Database(tmp_path / "ideation.db")
    profile = _profile("idea-live", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-idea-key")
    seen_contracts = []

    async def fake_send(prepared, prof):
        seen_contracts.append(prepared.body["messages"][0]["content"])
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"contradictions": []})}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        live = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("contracrow-live-1", "p1", "contracrow_extract", "test", "running", "{}", now()),
            )
            db.conn.commit()
            with job_scope(db, "contracrow-live-1"):
                res = asyncio.run(
                    ideation.aextract_contradictions_contracrow(
                        live,
                        [{"evidence_id": "ev-1", "claim": "c1"}, {"evidence_id": "ev-2", "claim": "c2"}],
                        job_id="contracrow-live-1",
                    )
                )
            assert res == []
            assert len(seen_contracts) == 1
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 7. p1a/entailment.py async acomplete_validated & minimal 2-arg mocks
# ---------------------------------------------------------------------------

def test_entailment_async_routes_through_acomplete_validated_and_supports_two_arg_mocks(tmp_path, monkeypatch):
    # 1. Minimal 2-arg async mock with markdown-fenced response
    class _TwoArgAsyncVerifier:
        model_family = "anthropic"

        async def acomplete_json(self, system: str, user: str) -> str:
            return '```json\n{"checks": [{"evidence_id": "ev-1", "verdict": "entailed", "rationale": "Exact."}]}\n```'

    verifier = EntailmentVerifier()
    res_min = asyncio.run(
        verifier.averify_batch(
            None,
            [{"evidence_id": "ev-1", "claim": "C", "quote": "Q"}],
            verifier_client=_TwoArgAsyncVerifier(),
            extractor_family="openai",
        )
    )
    assert res_min["accepted"] == 1

    # 2. LiveModelClient async entailment passes entailment_output_contract via acomplete_validated
    db = Database(tmp_path / "entail.db")
    profile = _profile("entail-live", base_url="https://api.deepseek.com", model_family="anthropic")
    monkeypatch.setenv(profile.credential_env, "offline-entail-key")
    captured_reqs = []

    async def fake_send(prepared, prof):
        captured_reqs.append(prepared.body)
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({
                            "checks": [{"evidence_id": "ev-1", "verdict": "entailed", "rationale": "Verified."}]
                        }),
                    },
                }],
                "usage": {"prompt_tokens": 8, "completion_tokens": 8, "total_tokens": 16},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        live = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("entail-async-1", "p1", "entailment_verify", "test", "running", "{}", now()),
            )
            db.conn.commit()
            with job_scope(db, "entail-async-1"):
                res_live = asyncio.run(
                    verifier.averify_batch(
                        db.conn,
                        [{"evidence_id": "ev-1", "claim": "C", "quote": "Q"}],
                        verifier_client=live,
                        extractor_family="openai",
                        job_id="entail-async-1",
                    )
                )
            assert res_live["accepted"] == 1
            assert len(captured_reqs) == 1
            assert "entailment_verify" in captured_reqs[0]["messages"][0]["content"]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 8. _Proxy last_call_id Shadowing, asyncio.gather Concurrency & Probe 1B
# ---------------------------------------------------------------------------

def test_acomplete_validated_proxy_diff_repair_and_nested_wrapper_receipt(tmp_path, monkeypatch):
    db = Database(tmp_path / "proxy_repair.db")
    profile = _profile("proxy-repair", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-proxy-repair-key")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_WirePermissiveSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_users = []

    async def fake_send(prepared, prof):
        sent_users.append(json.loads(prepared.body["messages"][-1]["content"]))
        content = (
            json.dumps({"title": "ValidAsync", "score": 8})
            if len(sent_users) == 2
            else json.dumps({"title": "ValidAsync", "score": 99})
        )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)

    class _OuterWrapper:
        def __init__(self, inner):
            self._inner = inner
            self.last_call_id = "stale-shadow"

        def __getattr__(self, name):
            return getattr(self._inner, name)

    try:
        live = LiveModelClient(db, profile, budget_microusd=500_000)
        proxied = _wrap_ideation_client(live)
        outer = _OuterWrapper(proxied)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-proxy-repair-1", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db.conn.commit()
            out = asyncio.run(
                acomplete_validated(
                    outer,
                    "sys",
                    json.dumps({"topic": "kv"}),
                    job_id="job-proxy-repair-1",
                    kind="policy_author_idea",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            )
            assert out == {"title": "ValidAsync", "score": 8}
            assert len(sent_users) == 2
            assert "last_call_id" not in outer.__dict__
            assert "last_call_id" not in proxied.__dict__
            assert outer.last_call_id == proxied.last_call_id == live.last_call_id
            assert outer.last_call_id not in {None, "stale-shadow"}
            assert consumed_output_receipt(db.conn, proxied.last_call_id)["result"] == {"title": "ValidAsync", "score": 8}
            hops = list_processing_for_operation(db.conn, proxied.last_call_id)
            corr_hops = [h for h in hops if h.get("processor_version") == "output-correction/v1:1"]
            assert len(corr_hops) == 1
            corr_fact = json.loads(corr_hops[0]["result_json"])
            assert corr_fact["correction_operation_id"] != proxied.last_call_id
    finally:
        db.close()


def test_acomplete_validated_proxy_sequential_truncation_retries(tmp_path, monkeypatch):
    db = Database(tmp_path / "proxy_seq_trunc.db")
    profile = _profile("proxy-seq-trunc", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-proxy-seq-key")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_StrictSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent = []

    async def fake_send(prepared, prof):
        sent.append(prepared.body["messages"][-1]["content"])
        n = len(sent)
        if n in {1, 3}:
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
                },
                fingerprint=prepared.request_fingerprint,
            )
        idea_num = 1 if n == 2 else 2
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": f"Idea {idea_num}", "score": 5})}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        live = LiveModelClient(db, profile, budget_microusd=500_000)
        proxied = _wrap_ideation_client(live)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            for jid in ("job-proxy-trunc-1", "job-proxy-trunc-2"):
                db.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    (jid, "p1", "divergent_ideation", "test", "running", "{}", now()),
                )
            db.conn.commit()

            u1 = json.dumps({"prompt": "idea 1", "padding": "x " * 100})
            u2 = json.dumps({"prompt": "idea 2", "padding": "y " * 100})

            out1 = asyncio.run(
                acomplete_validated(
                    proxied,
                    "sys",
                    u1,
                    job_id="job-proxy-trunc-1",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            )
            assert out1 == {"title": "Idea 1", "score": 5}
            assert "last_call_id" not in proxied.__dict__
            assert proxied.last_call_id == live.last_call_id
            op1_id = proxied.last_call_id
            assert OperationService(db.conn).get(op1_id)["job_id"] == "job-proxy-trunc-1"
            assert consumed_output_receipt(db.conn, op1_id)["result"] == {"title": "Idea 1", "score": 5}

            out2 = asyncio.run(
                acomplete_validated(
                    proxied,
                    "sys",
                    u2,
                    job_id="job-proxy-trunc-2",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            )
            assert out2 == {"title": "Idea 2", "score": 5}
            assert "last_call_id" not in proxied.__dict__
            assert proxied.last_call_id == live.last_call_id
            op2_id = proxied.last_call_id
            assert op2_id != op1_id
            assert OperationService(db.conn).get(op2_id)["job_id"] == "job-proxy-trunc-2"
            assert consumed_output_receipt(db.conn, op2_id)["result"] == {"title": "Idea 2", "score": 5}
            assert len(sent) == 4

            # Replay both calls with 0 additional sends
            assert asyncio.run(
                acomplete_validated(
                    proxied,
                    "sys",
                    u1,
                    job_id="job-proxy-trunc-1",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            ) == out1
            assert asyncio.run(
                acomplete_validated(
                    proxied,
                    "sys",
                    u2,
                    job_id="job-proxy-trunc-2",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            ) == out2
            assert len(sent) == 4
    finally:
        db.close()


def test_asyncio_gather_shared_live_client_truncation_and_repair_isolation(tmp_path, monkeypatch):
    # Subcase A: ideation.agenerate_divergent_ideas via _Proxy(LiveModelClient)
    db_a = Database(tmp_path / "gather_trunc.db")
    profile = _profile("gather-live", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-gather-key")

    async def _run_subcase_a():
        first_seen = 0
        both_first_in_flight = asyncio.Event()
        cand0_retry_in_flight = asyncio.Event()

        async def fake_send(prepared, prof):
            nonlocal first_seen
            user_text = prepared.body["messages"][-1]["content"]
            sys_text = prepared.body["messages"][0]["content"]
            payload = json.loads(user_text)
            idx = payload["candidate_index"]
            is_retry = TRUNCATION_RETRY_NOTICE.strip() in sys_text
            if not is_retry:
                first_seen += 1
                if first_seen >= 2:
                    both_first_in_flight.set()
                await both_first_in_flight.wait()
                if idx == 0:
                    return _raw_response(
                        200,
                        {
                            "model": prof.model,
                            "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 40, "total_tokens": 50},
                        },
                        fingerprint=prepared.request_fingerprint,
                    )
                await cand0_retry_in_flight.wait()
                return _raw_response(
                    200,
                    {
                        "model": prof.model,
                        "choices": [{
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": json.dumps({
                                    "title": "Idea 1",
                                    "mechanism": "Mechanism 1",
                                    "prediction": "Prediction 1",
                                    "falsifier": "Falsifier 1",
                                    "evidence_ids": ["ev-1"],
                                    "steps": ["s1"],
                                    "validation": ["v1"],
                                }),
                            },
                        }],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                    },
                    fingerprint=prepared.request_fingerprint,
                )
            cand0_retry_in_flight.set()
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({
                                "title": "Idea 0",
                                "mechanism": "Mechanism 0",
                                "prediction": "Prediction 0",
                                "falsifier": "Falsifier 0",
                                "evidence_ids": ["ev-1"],
                                "steps": ["s0"],
                                "validation": ["v0"],
                            }),
                        },
                    }],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                },
                fingerprint=prepared.request_fingerprint,
            )

        monkeypatch.setattr(providers_live, "send_raw", fake_send)
        live = LiveModelClient(db_a, profile, budget_microusd=500_000)
        proxied = _wrap_ideation_client(live)
        with execution_scope(db_a, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            for jid in ("job-gather-1", "job-gather-2"):
                db_a.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    (jid, "p1", "divergent_ideation", "test", "running", "{}", now()),
                )
            db_a.conn.commit()
            drafts = await ideation.agenerate_divergent_ideas(
                proxied,
                {"topic": "KV cache"},
                [],
                [{"evidence_id": "ev-1", "claim": "c", "quote": "q"}],
                num_candidates=2,
                job_prefix="job-gather",
            )
            assert len(drafts) == 2
            assert {d.title for d in drafts} == {"Idea 0", "Idea 1"}
            assert "last_call_id" not in proxied.__dict__

    try:
        asyncio.run(_run_subcase_a())
    finally:
        db_a.close()

    # Subcase B: Concurrent acomplete_validated diff repair on shared _Proxy(LiveModelClient)
    db_b = Database(tmp_path / "gather_repair.db")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_WirePermissiveSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )

    async def _run_subcase_b():
        call1_seen = 0
        both_call1 = asyncio.Event()

        async def fake_send(prepared, prof):
            nonlocal call1_seen
            user_data = json.loads(prepared.body["messages"][-1]["content"])
            if user_data.get("protocol") == "output-correction/v1":
                content = json.dumps({"title": "TaskOne", "score": 6})
            else:
                call1_seen += 1
                if call1_seen >= 2:
                    both_call1.set()
                await both_call1.wait()
                if user_data["task"] == 1:
                    content = json.dumps({"title": "TaskOne", "score": 99})
                else:
                    content = json.dumps({"title": "TaskTwo", "score": 4})
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                },
                fingerprint=prepared.request_fingerprint,
            )

        monkeypatch.setattr(providers_live, "send_raw", fake_send)
        live = LiveModelClient(db_b, profile, budget_microusd=500_000)
        proxied = _wrap_ideation_client(live)
        with execution_scope(db_b, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            for jid in ("job-conc-repair-1", "job-conc-repair-2"):
                db_b.execute(
                    "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                    (jid, "p1", "divergent_ideation", "test", "running", "{}", now()),
                )
            db_b.conn.commit()
            res1, res2 = await asyncio.gather(
                acomplete_validated(
                    proxied,
                    "sys",
                    json.dumps({"task": 1}),
                    job_id="job-conc-repair-1",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                ),
                acomplete_validated(
                    proxied,
                    "sys",
                    json.dumps({"task": 2}),
                    job_id="job-conc-repair-2",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                ),
            )
            assert res1 == {"title": "TaskOne", "score": 6}
            assert res2 == {"title": "TaskTwo", "score": 4}
            assert "last_call_id" not in proxied.__dict__
            op1_row = db_b.fetchone(
                "SELECT operation_id FROM execution_operations WHERE job_id=?",
                ("job-conc-repair-1",),
            )
            assert op1_row is not None
            assert consumed_output_receipt(db_b.conn, op1_row["operation_id"])["result"] == {
                "title": "TaskOne",
                "score": 6,
            }

    try:
        asyncio.run(_run_subcase_b())
    finally:
        db_b.close()


@pytest.mark.parametrize("is_async", [False, True])
def test_probe_1b_truncation_then_output_issue_diff_repair_replay_and_pending_outputs(tmp_path, monkeypatch, is_async):
    db = Database(tmp_path / f"probe1b_{is_async}.db")
    profile = _profile(
        "probe-1b",
        base_url="https://api.deepseek.com",
        structured_output={
            "mode": "json_schema",
            "endpoint": "https://api.deepseek.com/chat/completions",
            "evidence": "https://example.invalid/docs",
            "verified": True,
        },
    )
    monkeypatch.setenv(profile.credential_env, "offline-probe1b-key")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_StrictSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_users = []

    async def fake_send(prepared, prof):
        sent_users.append(json.loads(prepared.body["messages"][-1]["content"]))
        n = len(sent_users)
        if n == 1:
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
                },
                fingerprint=prepared.request_fingerprint,
            )
        if n == 2:
            # Passes wire schema (maximum stripped), fails local OutputContract (score > 10) -> OutputIssue
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "Recovered", "score": 99})}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                },
                fingerprint=prepared.request_fingerprint,
            )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "Recovered", "score": 7})}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-probe-1b", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db.conn.commit()
            user_payload = json.dumps({"long": "a " * 3000})

            def _run_once():
                if is_async:
                    return asyncio.run(
                        acomplete_validated(
                            client,
                            "sys",
                            user_payload,
                            job_id="job-probe-1b",
                            kind="policy_author_idea",
                            validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                            output_contract=contract,
                        )
                    )
                return complete_validated(
                    client,
                    "sys",
                    user_payload,
                    job_id="job-probe-1b",
                    kind="policy_author_idea",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )

            out = _run_once()
            assert out == {"title": "Recovered", "score": 7}
            assert len(sent_users) == 3
            origin_id = client.last_call_id
            assert origin_id is not None

            op1_hops = [
                h for h in list_processing_for_operation(db.conn, origin_id)
                if h.get("status") == "valid" and h.get("processor_version") in {"truncation-retry/v1:1", "output-correction/v1:1"}
            ]
            assert [h["processor_version"] for h in op1_hops] == ["truncation-retry/v1:1"]
            op2_id = json.loads(op1_hops[0]["result_json"])["correction_operation_id"]

            assert sent_users[2]["origin_operation_id"] == op2_id
            assert sent_users[2]["errors"][0]["code"] == "output_contract_blocked"

            op2_hops = [
                h for h in list_processing_for_operation(db.conn, op2_id)
                if h.get("status") == "valid" and h.get("processor_version") == "output-correction/v1:1"
            ]
            assert len(op2_hops) == 1
            op3_id = json.loads(op2_hops[0]["result_json"])["correction_operation_id"]

            receipt = consumed_output_receipt(db.conn, origin_id)
            assert receipt["origin_operation_id"] == origin_id
            assert receipt["correction_operation_id"] == op3_id
            assert receipt["result"] == {"title": "Recovered", "score": 7}
            assert correction_preview(db.conn, op2_id)["consumer_valid"] is True
            assert not any(p["status"] == "blocked" for p in pending_outputs(db.conn))

            # 0-send replay idempotency
            out_replay = _run_once()
            assert out_replay == out
            assert len(sent_users) == 3
            assert client.last_call_id == origin_id
    finally:
        db.close()


def test_probe_1b_truncation_then_malformed_json_output_issue_repairs_and_clears_pending(tmp_path, monkeypatch):
    db = Database(tmp_path / "probe1b_json.db")
    profile = _profile("probe-1b-json", base_url="https://api.deepseek.com")
    monkeypatch.setenv(profile.credential_env, "offline-probe1b-json-key")
    contract = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_StrictSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_users = []

    async def fake_send(prepared, prof):
        sent_users.append(json.loads(prepared.body["messages"][-1]["content"]))
        n = len(sent_users)
        if n == 1:
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
                },
                fingerprint=prepared.request_fingerprint,
            )
        if n == 2:
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "not valid json"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                },
                fingerprint=prepared.request_fingerprint,
            )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "Recovered", "score": 6})}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        live = LiveModelClient(db, profile, budget_microusd=500_000)
        proxied = _wrap_ideation_client(live)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-probe-1b-json", "p1", "divergent_ideation", "test", "running", "{}", now()),
            )
            db.conn.commit()
            user_payload = json.dumps({"long": "b " * 3000})

            out = asyncio.run(
                acomplete_validated(
                    proxied,
                    "sys",
                    user_payload,
                    job_id="job-probe-1b-json",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            )
            assert out == {"title": "Recovered", "score": 6}
            assert len(sent_users) == 3
            assert "last_call_id" not in proxied.__dict__
            assert proxied.last_call_id == live.last_call_id
            origin_id = proxied.last_call_id

            op1_hops = [
                h for h in list_processing_for_operation(db.conn, origin_id)
                if h.get("status") == "valid" and h.get("processor_version") == "truncation-retry/v1:1"
            ]
            assert len(op1_hops) == 1
            op2_id = json.loads(op1_hops[0]["result_json"])["correction_operation_id"]
            assert sent_users[2]["origin_operation_id"] == op2_id

            op2_hops = [
                h for h in list_processing_for_operation(db.conn, op2_id)
                if h.get("status") == "valid" and h.get("processor_version") == "output-correction/v1:1"
            ]
            assert len(op2_hops) == 1
            op3_id = json.loads(op2_hops[0]["result_json"])["correction_operation_id"]

            receipt = consumed_output_receipt(db.conn, origin_id)
            assert receipt["correction_operation_id"] == op3_id
            assert receipt["result"] == {"title": "Recovered", "score": 6}
            assert not any(p["status"] == "blocked" for p in pending_outputs(db.conn))

            # 0-send replay
            assert asyncio.run(
                acomplete_validated(
                    proxied,
                    "sys",
                    user_payload,
                    job_id="job-probe-1b-json",
                    kind="p2_divergent_ideation",
                    validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                    output_contract=contract,
                )
            ) == out
            assert len(sent_users) == 3
    finally:
        db.close()


def test_probe_1b_non_repairable_and_no_correction_policy_boundaries(tmp_path, monkeypatch):
    profile = _profile(
        "probe-1b-neg",
        base_url="https://api.deepseek.com",
        structured_output={
            "mode": "json_schema",
            "endpoint": "https://api.deepseek.com/chat/completions",
            "evidence": "https://example.invalid/docs",
            "verified": True,
        },
    )
    monkeypatch.setenv(profile.credential_env, "offline-probe1b-neg-key")

    # Subcase A: correction_policy=None after truncation retry -> 2 sends, truncation hop recorded, pending blocked, 0-send replay
    db_a = Database(tmp_path / "neg_no_policy.db")
    contract_none = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_StrictSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy=None,
    )
    sent_a = []

    async def fake_send_a(prepared, prof):
        sent_a.append(prepared.body)
        if len(sent_a) == 1:
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
                },
                fingerprint=prepared.request_fingerprint,
            )
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps({"title": "Recovered", "score": 99})}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send_a)
    try:
        client_a = LiveModelClient(db_a, profile, budget_microusd=500_000)
        with execution_scope(db_a, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db_a.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-neg-a", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db_a.conn.commit()
            user_a = json.dumps({"long": "c " * 3000})
            with pytest.raises(OutputIssue):
                asyncio.run(
                    acomplete_validated(
                        client_a,
                        "sys",
                        user_a,
                        job_id="job-neg-a",
                        kind="policy_author_idea",
                        validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                        output_contract=contract_none,
                    )
                )
            assert len(sent_a) == 2
            origin_a = client_a.last_call_id
            hops_a = [
                h for h in list_processing_for_operation(db_a.conn, origin_a)
                if h.get("processor_version") == "truncation-retry/v1:1"
            ]
            assert len(hops_a) == 1
            op2_a = json.loads(hops_a[0]["result_json"])["correction_operation_id"]
            pend = pending_outputs(db_a.conn)
            assert any(p["operation_id"] == op2_a and p["status"] == "blocked" for p in pend)

            with pytest.raises(OutputIssue):
                asyncio.run(
                    acomplete_validated(
                        client_a,
                        "sys",
                        user_a,
                        job_id="job-neg-a",
                        kind="policy_author_idea",
                        validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                        output_contract=contract_none,
                    )
                )
            assert len(sent_a) == 2
    finally:
        db_a.close()

    # Subcase B: 2nd model_output_truncated -> 2 sends, raises model_output_truncated, no truncation-retry/v1:1, 0-send replay
    db_b = Database(tmp_path / "neg_double_trunc.db")
    contract_ok = OutputContract(
        role="policy_author_idea",
        version="structured-output/v2",
        schema=_StrictSample.model_json_schema(),
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_b = []

    async def fake_send_b(prepared, prof):
        sent_b.append(prepared.body)
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send_b)
    try:
        client_b = LiveModelClient(db_b, profile, budget_microusd=500_000)
        with execution_scope(db_b, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db_b.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-neg-b", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db_b.conn.commit()
            user_b = json.dumps({"long": "d " * 3000})
            with pytest.raises(FrameworkError) as exc_b:
                asyncio.run(
                    acomplete_validated(
                        client_b,
                        "sys",
                        user_b,
                        job_id="job-neg-b",
                        kind="policy_author_idea",
                        validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                        output_contract=contract_ok,
                    )
                )
            assert exc_b.value.code == "model_output_truncated"
            assert len(sent_b) == 2
            hops_b = [
                h for h in list_processing_for_operation(db_b.conn, client_b.last_call_id)
                if h.get("processor_version") == "truncation-retry/v1:1"
            ]
            assert hops_b == []

            with pytest.raises(FrameworkError) as exc_b_replay:
                asyncio.run(
                    acomplete_validated(
                        client_b,
                        "sys",
                        user_b,
                        job_id="job-neg-b",
                        kind="policy_author_idea",
                        validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                        output_contract=contract_ok,
                    )
                )
            assert exc_b_replay.value.code == "model_output_truncated"
            assert len(sent_b) == 2
    finally:
        db_b.close()

    # Subcase C: outcome_unknown on Call 2 -> 2 sends, raises outcome_unknown, no truncation-retry/v1:1
    db_c = Database(tmp_path / "neg_unknown.db")
    sent_c = []

    async def fake_send_c(prepared, prof):
        sent_c.append(prepared.body)
        if len(sent_c) == 1:
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": '{"title": "Cut'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 50, "total_tokens": 60},
                },
                fingerprint=prepared.request_fingerprint,
            )
        raise FrameworkError("outcome_unknown", "ReadTimeout")

    monkeypatch.setattr(providers_live, "send_raw", fake_send_c)
    try:
        client_c = LiveModelClient(db_c, profile, budget_microusd=500_000)
        with execution_scope(db_c, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db_c.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-neg-c", "p1", "policy_author_idea", "test", "running", "{}", now()),
            )
            db_c.conn.commit()
            user_c = json.dumps({"long": "e " * 3000})
            with pytest.raises(FrameworkError) as exc_c:
                asyncio.run(
                    acomplete_validated(
                        client_c,
                        "sys",
                        user_c,
                        job_id="job-neg-c",
                        kind="policy_author_idea",
                        validator=lambda v: _StrictSample.model_validate(v).model_dump(),
                        output_contract=contract_ok,
                    )
                )
            assert exc_c.value.code == "outcome_unknown"
            assert len(sent_c) == 2
            hops_c = [
                h for h in list_processing_for_operation(db_c.conn, client_c.last_call_id)
                if h.get("processor_version") == "truncation-retry/v1:1"
            ]
            assert hops_c == []
    finally:
        db_c.close()


def test_ideation_draft_roles_allow_bounded_diff_repair_with_original_output(tmp_path, monkeypatch):
    from edara.framework.execution.output_catalog import contract_for_call

    for role in ("evolution_refine", "divergent_ideation", "p2_divergent_ideation", "p2_evolve_candidate", "p2_idea_revision", "contracrow_extract"):
        c = contract_for_call(role, "{}")
        assert c.correction_policy is not None and c.correction_policy.mode == "author_draft"
    for role in ("pairwise_elo", "p2_pairwise_elo"):
        c = contract_for_call(role, "{}")
        assert c.correction_policy is not None and c.correction_policy.mode == "candidate_comparison"
    # Independent audit/review/verification gates MUST keep correction_policy=None
    for role, pkt in (
        ("entailment_verify", {"items": [{"evidence_id": "ev-1"}]}),
        ("novelty_rejection_sampling", {}),
        ("startup_audit", {}),
        ("implementation_verifier", {}),
    ):
        assert contract_for_call(role, json.dumps(pkt)).correction_policy is None

    db = Database(tmp_path / "dup_key_repair.db")
    profile = _profile(
        "dup-key-repair",
        base_url="https://api.deepseek.com",
        structured_output={
            "mode": "json_object",
            "endpoint": "https://api.deepseek.com/chat/completions",
            "evidence": "https://example.invalid/docs",
            "verified": True,
        },
    )
    monkeypatch.setenv(profile.credential_env, "offline-dup-key-token")
    sent_users = []

    async def fake_send(prepared, prof):
        sent_users.append(json.loads(prepared.body["messages"][-1]["content"]))
        if len(sent_users) == 1:
            # Exact live failure: duplicate JSON key in evolution_refine
            dup_json = '{"title":"Idea X","mechanism":"Adaptive gating mechanism","prediction":"Improves recall by 3%","prediction":"Improves recall by 5%","falsifier":"Refuted if gain <= 0","rq_ids":["rq-1"],"evidence_ids":["ev-1"]}'
            return _raw_response(
                200,
                {
                    "model": prof.model,
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": dup_json}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
                },
                fingerprint=prepared.request_fingerprint,
            )
        repaired_json = json.dumps({
            "title": "Idea X",
            "mechanism": "Adaptive gating mechanism",
            "prediction": "Improves recall by 5%",
            "falsifier": "Refuted if gain <= 0",
            "rq_ids": ["rq-1"],
            "evidence_ids": ["ev-1"],
        })
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": repaired_json}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 20, "total_tokens": 35},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        contract = contract_for_call("evolution_refine", "{}")
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-dup-1", "p1", "evolution_refine", "test", "running", "{}", now()),
            )
            db.conn.commit()
            out = asyncio.run(
                acomplete_validated(
                    client,
                    "sys",
                    json.dumps({"candidate": {"title": "Idea X"}}),
                    job_id="job-dup-1",
                    kind="evolution_refine",
                    validator=lambda v: v,
                    output_contract=contract,
                )
            )
            assert out["title"] == "Idea X" and out["prediction"] == "Improves recall by 5%"
            assert len(sent_users) == 2
            repair_req = sent_users[1]
            assert "original_output" in repair_req
            assert '"prediction":"Improves recall by 3%","prediction":"Improves recall by 5%"' in repair_req["original_output"]
            assert any("unambiguous JSON object" in e.get("message", "") for e in repair_req["errors"])
            assert "validation_fix_checklist" in repair_req
    finally:
        db.close()


def test_diff_repair_detects_required_keys_nested_inside_open_dict(tmp_path, monkeypatch):
    db = Database(tmp_path / "nested_key_repair.db")
    profile = _profile(
        "nested-key-repair",
        base_url="https://api.deepseek.com",
        structured_output={
            "mode": "json_object",
            "endpoint": "https://api.deepseek.com/chat/completions",
            "evidence": "https://example.invalid/docs",
            "verified": True,
        },
    )
    monkeypatch.setenv(profile.credential_env, "offline-nested-token")
    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1},
            "meta": {"type": "object", "additionalProperties": True},
            "stop_conditions": {"type": "array", "items": {"type": "string"}},
            "decision_rules": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["title", "meta", "stop_conditions", "decision_rules"],
        "additionalProperties": False,
    }
    contract = OutputContract(
        role="policy_author_experiment_plan",
        version="structured-output/v2",
        schema=schema,
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent_users = []

    async def fake_send(prepared, prof):
        sent_users.append(json.loads(prepared.body["messages"][-1]["content"]))
        if len(sent_users) == 1:
            bad = {
                "title": "Plan A",
                "meta": {
                    "gpu": "A100",
                    "stop_conditions": ["Stop on OOM"],
                    "decision_rules": ["Accept if gain >= 2%"],
                },
            }
            content = json.dumps(bad)
        else:
            content = json.dumps({
                "title": "Plan A",
                "meta": {"gpu": "A100"},
                "stop_conditions": ["Stop on OOM"],
                "decision_rules": ["Accept if gain >= 2%"],
            })
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send)
    try:
        client = LiveModelClient(db, profile, budget_microusd=500_000)
        with execution_scope(db, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-nested-1", "p1", "policy_author_experiment_plan", "test", "running", "{}", now()),
            )
            db.conn.commit()
            out = asyncio.run(
                acomplete_validated(
                    client,
                    "sys",
                    json.dumps({"stage": "experiment_plan"}),
                    job_id="job-nested-1",
                    kind="policy_author_experiment_plan",
                    validator=lambda v: v,
                    output_contract=contract,
                )
            )
            assert out["stop_conditions"] == ["Stop on OOM"]
            assert out["decision_rules"] == ["Accept if gain >= 2%"]
            # Deterministic unclosed-open-dict hoisting resolves this locally in 1 call (0 repair calls!).
            assert len(sent_users) == 1
    finally:
        db.close()

    # When hoisting is ambiguous (2 open dicts hold required keys) or non-draft contract (correction_policy=None),
    # _candidate does NOT hoist; diff repair runs and emits NESTING ERROR checklist instead.
    db2 = Database(tmp_path / "nested_key_repair_fallback.db")
    schema2 = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1},
            "meta": {"type": "object", "additionalProperties": True},
            "stop_conditions": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "decision_rules": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        },
        "required": ["title", "meta", "stop_conditions", "decision_rules"],
        "additionalProperties": False,
    }
    contract2 = OutputContract(
        role="policy_author_experiment_plan",
        version="structured-output/v2",
        schema=schema2,
        semantic_validator="fixture/v1",
        correction_policy={"mode": "author_draft"},
    )
    sent2 = []

    async def fake_send2(prepared, prof):
        sent2.append(json.loads(prepared.body["messages"][-1]["content"]))
        if len(sent2) == 1:
            # Also has empty decision_rules so local hoist still fails minItems -> triggers diff repair checklist!
            content = json.dumps({
                "title": "Plan B",
                "meta": {"gpu": "A100", "stop_conditions": ["Stop on OOM"], "decision_rules": []},
            })
        else:
            content = json.dumps({
                "title": "Plan B",
                "meta": {"gpu": "A100"},
                "stop_conditions": ["Stop on OOM"],
                "decision_rules": ["Accept if gain >= 2%"],
            })
        return _raw_response(
            200,
            {
                "model": prof.model,
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            },
            fingerprint=prepared.request_fingerprint,
        )

    monkeypatch.setattr(providers_live, "send_raw", fake_send2)
    try:
        client2 = LiveModelClient(db2, profile, budget_microusd=500_000)
        with execution_scope(db2, kind="fixture", budget_microusd=500_000, config={"profile": profile.model_dump(mode="json")}):
            db2.execute(
                "INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES(?,?,?,?,?,?,?)",
                ("job-nested-2", "p1", "policy_author_experiment_plan", "test", "running", "{}", now()),
            )
            db2.conn.commit()
            out2 = asyncio.run(
                acomplete_validated(
                    client2,
                    "sys",
                    json.dumps({"stage": "experiment_plan"}),
                    job_id="job-nested-2",
                    kind="policy_author_experiment_plan",
                    validator=lambda v: v,
                    output_contract=contract2,
                )
            )
            assert out2["decision_rules"] == ["Accept if gain >= 2%"]
            assert len(sent2) == 2
            assert any("NESTING ERROR" in item and "meta" in item for item in sent2[1]["validation_fix_checklist"])
    finally:
        db2.close()


