"""Cross-family semantic entailment verification for admitted P1a evidence (Stage 2b)."""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from datetime import datetime, timezone
from typing import Any, Literal, Sequence

from pydantic import Field

from ..domain.contracts import FrameworkError
from .models import Contract

ENTAILMENT_STATES = ("entailed", "hedged_overclaim", "contradicts_quote", "unsupported")

VERDICT_TO_REVIEW_STATUS = {
    "entailed": "accepted",
    "hedged_overclaim": "accepted_with_limits",
    "contradicts_quote": "rejected",
    "unsupported": "rejected",
}

ENTAILMENT_SYSTEM = """You are an independent scientific claim-to-quote entailment verifier.
For each evidence item, evaluate whether the supplied verbatim quote and paper context semantically entail the stated claim.
Return one JSON object {"checks": [...]} with exactly one check per supplied evidence_id.
Each check must contain:
- evidence_id: exact supplied evidence_id
- verdict: one of "entailed", "hedged_overclaim", "contradicts_quote", "unsupported"
  * "entailed": quote and paper context directly and accurately support the full claim.
  * "hedged_overclaim": quote supports a narrower/conditional core, but the claim overstates scope or certainty; you MUST provide a narrower hedged_claim.
  * "contradicts_quote": quote opposes or refutes the claim.
  * "unsupported": quote does not justify the claim.
- rationale: concise, quote-grounded explanation
- hedged_claim: required narrower restatement when verdict == "hedged_overclaim", otherwise null.
Do not invent evidence or alter evidence_id values."""


class EntailmentCheck(Contract):
    evidence_id: str = Field(min_length=1)
    verdict: Literal["entailed", "hedged_overclaim", "contradicts_quote", "unsupported"]
    rationale: str = Field(min_length=1)
    hedged_claim: str | None = None


class EntailmentBatchOutput(Contract):
    checks: tuple[EntailmentCheck, ...] = ()


def entailment_output_contract(evidence_ids: Sequence[str]):
    from ..execution.output_contract import OutputContract

    schema = EntailmentBatchOutput.model_json_schema()
    ids = list(evidence_ids)
    if ids:
        schema["$defs"]["EntailmentCheck"]["properties"]["evidence_id"] = {
            "type": "string",
            "enum": ids,
        }
        schema["properties"]["checks"]["minItems"] = len(ids)
        schema["properties"]["checks"]["maxItems"] = len(ids)
    return OutputContract(
        role="entailment_verify",
        schema=schema,
        semantic_validator="p1a-entailment/v1",
        max_format_repairs=1,
    )


def _unwrap_conn(conn_or_db: Any) -> sqlite3.Connection | None:
    if conn_or_db is None:
        return None
    return conn_or_db.conn if hasattr(conn_or_db, "conn") else conn_or_db


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        is not None
    )


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _has_table(conn, table):
        return set()
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _is_live_mode(conn: sqlite3.Connection | None, verifier_client: Any) -> bool:
    explicit_mode = getattr(verifier_client, "mode", None)
    if explicit_mode == "live":
        return True
    if explicit_mode == "fake":
        return False
    from .client import FakeModelClient, LiveModelClient

    if isinstance(verifier_client, LiveModelClient):
        return True
    if isinstance(verifier_client, FakeModelClient):
        return False
    if conn is not None and _has_table(conn, "meta"):
        row = conn.execute("SELECT value FROM meta WHERE key='run_mode'").fetchone()
        if row and row[0] == "live":
            return True
    return False


def _enforce_cross_family(
    conn: sqlite3.Connection | None,
    verifier_client: Any,
    extractor_family: str | None,
) -> tuple[str, str]:
    profile = getattr(verifier_client, "profile", None)
    verifier_family = str(
        getattr(profile, "model_family", None)
        or getattr(verifier_client, "model_family", None)
        or ""
    ).strip()
    ext_family = str(extractor_family or "").strip()
    live = _is_live_mode(conn, verifier_client)

    if live and (not verifier_family or not ext_family):
        raise FrameworkError(
            "review_independence",
            "Live entailment verification requires non-empty verifier and extractor model families.",
        )
    if ext_family and verifier_family and verifier_family.casefold() == ext_family.casefold():
        raise FrameworkError(
            "review_independence",
            f"Entailment verifier family ({verifier_family}) must differ from extractor family ({ext_family}).",
        )
    for fb in getattr(verifier_client, "fallback_profiles", ()) or ():
        fb_family = str(
            (fb.get("model_family") if hasattr(fb, "get") else getattr(fb, "model_family", None))
            or ""
        ).strip()
        if live and not fb_family:
            raise FrameworkError(
                "review_independence",
                "Live entailment verification requires non-empty model_family on all verifier fallback_profiles.",
            )
        if ext_family and fb_family and fb_family.casefold() == ext_family.casefold():
            raise FrameworkError(
                "review_independence",
                f"Entailment verifier fallback family ({fb_family}) must differ from extractor family ({ext_family}).",
            )
    return verifier_family, ext_family


def _resolve_invoked_verifier_family(
    conn: sqlite3.Connection | None,
    verifier_client: Any,
    default_family: str,
) -> str:
    call_id = getattr(verifier_client, "last_call_id", None)
    if conn is not None and call_id and _has_table(conn, "execution_operations"):
        row = conn.execute(
            "SELECT profile_json FROM execution_operations WHERE operation_id=?",
            (call_id,),
        ).fetchone()
        if row and row[0]:
            try:
                prof_data = json.loads(row[0])
            except (TypeError, ValueError):
                prof_data = {}
            if isinstance(prof_data, dict):
                actual = str(prof_data.get("model_family") or "").strip()
                if actual:
                    return actual
    return default_family


def _normalize_items(
    conn: sqlite3.Connection | None,
    items: Sequence[dict[str, Any] | str],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    has_evidence = conn is not None and _has_table(conn, "evidence")
    has_papers = conn is not None and _has_table(conn, "papers")
    has_sections = conn is not None and _has_table(conn, "sections")

    for raw_item in items:
        item = {"evidence_id": raw_item} if isinstance(raw_item, str) else dict(raw_item)
        ev_id = str(item.get("evidence_id") or "").strip()
        if not ev_id:
            raise FrameworkError("entailment_input_invalid", "Each entailment item requires a non-empty evidence_id.")
        if has_evidence and (not item.get("claim") or not item.get("quote")):
            row = conn.execute(
                "SELECT evidence_id, paper_id, section_id, kind, claim, payload, quote FROM evidence WHERE evidence_id=?",
                (ev_id,),
            ).fetchone()
            if row:
                row_dict = dict(zip(["evidence_id", "paper_id", "section_id", "kind", "claim", "payload", "quote"], row))
                item.setdefault("paper_id", row_dict["paper_id"])
                item.setdefault("section_id", row_dict["section_id"])
                item.setdefault("kind", row_dict["kind"])
                item.setdefault("claim", row_dict["claim"])
                item.setdefault("quote", row_dict["quote"])
                item.setdefault("payload", row_dict["payload"])

        paper_id = item.get("paper_id")
        if has_papers and paper_id and not item.get("paper_title"):
            prow = conn.execute("SELECT title FROM papers WHERE paper_id=?", (paper_id,)).fetchone()
            if prow:
                item["paper_title"] = prow[0]

        section_id = item.get("section_id")
        if has_sections and section_id and (not item.get("section_title") or not item.get("section_text")):
            srow = conn.execute("SELECT title, text FROM sections WHERE section_id=?", (section_id,)).fetchone()
            if srow:
                item.setdefault("section_title", srow[0])
                item.setdefault("section_text", srow[1])

        normalized.append(
            {
                "evidence_id": ev_id,
                "kind": str(item.get("kind") or "atom"),
                "claim": str(item.get("claim") or ""),
                "quote": str(item.get("quote") or ""),
                "paper_id": str(item.get("paper_id") or ""),
                "paper_title": str(item.get("paper_title") or ""),
                "section_id": str(item.get("section_id") or ""),
                "section_title": str(item.get("section_title") or ""),
                "paper_context": str(
                    item.get("paper_context")
                    or item.get("context")
                    or item.get("section_text")
                    or ""
                )[:2000],
            }
        )
    return normalized


def _validate_batch_output(raw: Any, expected_ids: list[str]) -> EntailmentBatchOutput:
    output = EntailmentBatchOutput.model_validate(raw)
    seen_ids = [check.evidence_id for check in output.checks]
    if len(seen_ids) != len(set(seen_ids)):
        raise FrameworkError("entailment_output_invalid", "Duplicate evidence_id in entailment output.")
    if set(seen_ids) != set(expected_ids):
        raise FrameworkError(
            "entailment_output_invalid",
            "Entailment output must cover the exact supplied evidence_id set.",
        )
    return output


def _hedged_disclaimer(check: EntailmentCheck) -> str:
    narrowed = (check.hedged_claim or "").strip()
    if narrowed:
        return f"Hedged overclaim; narrowed claim: {narrowed} ({check.rationale})"
    return f"Hedged overclaim: {check.rationale}"


def _persist_checks(
    conn: sqlite3.Connection | None,
    checks: Sequence[EntailmentCheck],
    items_by_id: dict[str, dict[str, Any]],
    *,
    verifier_family: str,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    ev_cols = _table_columns(conn, "evidence") if conn is not None else set()
    has_reviews = conn is not None and _has_table(conn, "reviews")
    has_events = conn is not None and _has_table(conn, "events")
    reviewer_id = f"entailment-verifier:{verifier_family or 'fake'}"
    timestamp = datetime.now(timezone.utc).isoformat()
    started_tx = conn is not None and not conn.in_transaction

    for check in checks:
        review_status = VERDICT_TO_REVIEW_STATUS[check.verdict]
        disclaimer = _hedged_disclaimer(check) if check.verdict == "hedged_overclaim" else None
        item = items_by_id.get(check.evidence_id, {})
        paper_id = item.get("paper_id") or "entailment"

        if conn is not None and ev_cols:
            if check.verdict in ("contradicts_quote", "unsupported") and "status" in ev_cols:
                conn.execute(
                    "UPDATE evidence SET review_status=?, status='rejected' WHERE evidence_id=?",
                    (review_status, check.evidence_id),
                )
            elif "review_status" in ev_cols:
                conn.execute(
                    "UPDATE evidence SET review_status=? WHERE evidence_id=?",
                    (review_status, check.evidence_id),
                )

            if has_reviews:
                finding: dict[str, Any] = {
                    "code": f"entailment_{check.verdict}",
                    "message": disclaimer or check.rationale,
                    "rationale": check.rationale,
                }
                if check.hedged_claim:
                    finding["hedged_claim"] = check.hedged_claim
                if disclaimer:
                    finding["hedged_disclaimer"] = disclaimer
                target_sha = hashlib.sha256(
                    json.dumps(
                        {
                            "evidence_id": check.evidence_id,
                            "verdict": check.verdict,
                            "rationale": check.rationale,
                            "hedged_claim": check.hedged_claim,
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()
                review_id = "rev-ent-" + hashlib.sha256(
                    f"{check.evidence_id}:{reviewer_id}:{target_sha}".encode("utf-8")
                ).hexdigest()[:20]
                conn.execute(
                    "INSERT OR REPLACE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
                    "verdict,findings,reviewer,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        review_id,
                        paper_id,
                        "evidence",
                        check.evidence_id,
                        target_sha,
                        review_status,
                        json.dumps([finding], ensure_ascii=False),
                        reviewer_id,
                        timestamp,
                    ),
                )

            if has_events:
                payload = {
                    "evidence_id": check.evidence_id,
                    "verdict": check.verdict,
                    "review_status": review_status,
                    "rationale": check.rationale,
                    "hedged_claim": check.hedged_claim,
                    "hedged_disclaimer": disclaimer,
                    "verifier_family": verifier_family,
                }
                conn.execute(
                    "INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                    (
                        paper_id,
                        "entailment_verified",
                        check.evidence_id,
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        timestamp,
                    ),
                )

        results.append(
            {
                "evidence_id": check.evidence_id,
                "verdict": check.verdict,
                "review_status": review_status,
                "rationale": check.rationale,
                "hedged_claim": check.hedged_claim,
                "hedged_disclaimer": disclaimer,
            }
        )

    if started_tx and conn is not None:
        conn.commit()
    return results


def _invoke_verifier_sync(
    verifier_client: Any,
    prompt: str,
    expected_ids: list[str],
    effective_job_id: str,
) -> EntailmentBatchOutput:
    from ..execution.correction import _clean_json_payload, complete_validated

    complete_fn = getattr(verifier_client, "complete_json", None)
    if complete_fn is None:
        raise FrameworkError("verifier_client_invalid", "Entailment verifier_client must provide complete_json().")
    sig = inspect.signature(complete_fn)
    params = sig.parameters
    accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    has_profile = getattr(verifier_client, "profile", None) is not None
    contract = entailment_output_contract(expected_ids) if (has_profile and (accepts_kw or "output_contract" in params)) else None

    if accepts_kw or ("job_id" in params and "kind" in params):
        return complete_validated(
            verifier_client,
            ENTAILMENT_SYSTEM,
            prompt,
            job_id=effective_job_id,
            kind="entailment_verify",
            validator=lambda raw: _validate_batch_output(raw, expected_ids),
            output_contract=contract,
        )
    raw = complete_fn(ENTAILMENT_SYSTEM, prompt)
    return _validate_batch_output(_clean_json_payload(raw), expected_ids)


async def _invoke_verifier_async(
    verifier_client: Any,
    prompt: str,
    expected_ids: list[str],
    effective_job_id: str,
) -> EntailmentBatchOutput:
    from ..execution.correction import _clean_json_payload, acomplete_validated

    target = verifier_client
    for _ in range(8):
        inner = getattr(target, "_inner", None)
        if inner is None or inner is target:
            break
        target = inner

    has_async = hasattr(verifier_client, "acomplete_json") and "complete_json" not in getattr(verifier_client, "__dict__", {})
    if has_async:
        fn = getattr(target, "acomplete_json", None) or getattr(verifier_client, "acomplete_json")
        call_fn = verifier_client.acomplete_json
    elif hasattr(verifier_client, "complete_json"):
        fn = getattr(target, "complete_json", None) or getattr(verifier_client, "complete_json")
        call_fn = verifier_client.complete_json
    else:
        raise FrameworkError(
            "verifier_client_invalid",
            "Entailment verifier_client must provide complete_json() or acomplete_json().",
        )

    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    has_profile = getattr(verifier_client, "profile", None) is not None
    contract = entailment_output_contract(expected_ids) if (has_profile and (accepts_kw or "output_contract" in params)) else None

    if accepts_kw or ("job_id" in params and "kind" in params):
        return await acomplete_validated(
            verifier_client,
            ENTAILMENT_SYSTEM,
            prompt,
            job_id=effective_job_id,
            kind="entailment_verify",
            validator=lambda raw: _validate_batch_output(raw, expected_ids),
            output_contract=contract,
        )
    raw = call_fn(ENTAILMENT_SYSTEM, prompt)
    if inspect.isawaitable(raw):
        raw = await raw
    return _validate_batch_output(_clean_json_payload(raw), expected_ids)


def _ensure_sub_entailment_job(sql_conn: sqlite3.Connection | None, parent_job_id: str, sub_job_id: str) -> bool:
    """Register and bind a halved entailment child job in the jobs table when present."""
    if sql_conn is None or not _has_table(sql_conn, "jobs"):
        return False
    from ..execution.context import current_context
    from ..execution.service import RuntimeService
    from ..execution.store import canonical, digest, now, transaction

    try:
        if sql_conn.execute("SELECT 1 FROM jobs WHERE job_id=?", (sub_job_id,)).fetchone() is not None:
            return True
        if sql_conn.execute("SELECT 1 FROM jobs WHERE job_id=?", (parent_job_id,)).fetchone() is None:
            return False
        payload = {"entailment_split_of": parent_job_id, "sub_job_id": sub_job_id}
        with transaction(sql_conn):
            sql_conn.execute(
                "INSERT OR IGNORE INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    sub_job_id,
                    "execution",
                    "entailment_verify",
                    "p1a",
                    "running",
                    canonical(payload),
                    digest(payload),
                    1,
                    now(),
                ),
            )
            ctx = current_context(sql_conn)
            if ctx is not None:
                RuntimeService(sql_conn).bind_job(sub_job_id, ctx["execution_id"], parent_job_id=parent_job_id)
        return True
    except (sqlite3.Error, FrameworkError):
        return False


def _finish_sub_entailment_job(sql_conn: sqlite3.Connection | None, sub_job_id: str, *, failed: bool = False) -> None:
    if sql_conn is None or not _has_table(sql_conn, "jobs"):
        return
    from ..execution.store import now, transaction

    status = "failed" if failed else "done"
    try:
        with transaction(sql_conn):
            sql_conn.execute(
                "UPDATE jobs SET status=?, finished_at=COALESCE(finished_at, ?) "
                "WHERE job_id=? AND status='running'",
                (status, now(), sub_job_id),
            )
    except sqlite3.Error:
        return


class EntailmentVerifier:
    """Batch cross-family claim-to-quote entailment verifier (Stage 2b)."""

    protocol = "p1a-entailment/v1"

    def verify_batch(
        self,
        conn: Any,
        items: Sequence[dict[str, Any] | str],
        *,
        verifier_client: Any,
        extractor_family: str = "",
        job_id: str | None = None,
    ) -> dict[str, Any]:
        sql_conn = _unwrap_conn(conn)
        verifier_family, ext_family = _enforce_cross_family(sql_conn, verifier_client, extractor_family)
        normalized = _normalize_items(sql_conn, items)
        if not normalized:
            return {
                "protocol": self.protocol,
                "checks": [],
                "accepted": 0,
                "accepted_with_limits": 0,
                "rejected": 0,
                "verifier_family": verifier_family,
                "extractor_family": ext_family,
            }

        expected_ids = [item["evidence_id"] for item in normalized]
        effective_job_id = job_id or (
            "entailment-" + hashlib.sha256(",".join(expected_ids).encode("utf-8")).hexdigest()[:16]
        )
        prompt = json.dumps(
            {"protocol": self.protocol, "items": normalized},
            ensure_ascii=False,
            sort_keys=True,
        )
        try:
            output = _invoke_verifier_sync(verifier_client, prompt, expected_ids, effective_job_id)
        except FrameworkError as exc:
            if len(normalized) > 1 and exc.code in {
                "output_contract_blocked",
                "entailment_output_invalid",
                "model_output_truncated",
            }:
                mid = len(normalized) // 2
                left_job = f"{effective_job_id}:L"
                right_job = f"{effective_job_id}:R"
                job_conn = sql_conn or getattr(getattr(verifier_client, "db", None), "conn", None)
                bound_left = _ensure_sub_entailment_job(job_conn, effective_job_id, left_job)
                try:
                    left = self.verify_batch(
                        conn, normalized[:mid], verifier_client=verifier_client,
                        extractor_family=extractor_family, job_id=left_job,
                    )
                except BaseException:
                    if bound_left:
                        _finish_sub_entailment_job(job_conn, left_job, failed=True)
                    raise
                if bound_left:
                    _finish_sub_entailment_job(job_conn, left_job, failed=False)
                bound_right = _ensure_sub_entailment_job(job_conn, effective_job_id, right_job)
                try:
                    right = self.verify_batch(
                        conn, normalized[mid:], verifier_client=verifier_client,
                        extractor_family=extractor_family, job_id=right_job,
                    )
                except BaseException:
                    if bound_right:
                        _finish_sub_entailment_job(job_conn, right_job, failed=True)
                    raise
                if bound_right:
                    _finish_sub_entailment_job(job_conn, right_job, failed=False)
                merged_checks = [*left["checks"], *right["checks"]]
                return {
                    "protocol": self.protocol,
                    "checks": merged_checks,
                    "accepted": left["accepted"] + right["accepted"],
                    "accepted_with_limits": left["accepted_with_limits"] + right["accepted_with_limits"],
                    "rejected": left["rejected"] + right["rejected"],
                    "verifier_family": right["verifier_family"] or left["verifier_family"],
                    "extractor_family": ext_family,
                }
            raise
        actual_family = _resolve_invoked_verifier_family(sql_conn, verifier_client, verifier_family)
        items_by_id = {item["evidence_id"]: item for item in normalized}
        persisted = _persist_checks(sql_conn, output.checks, items_by_id, verifier_family=actual_family)
        return {
            "protocol": self.protocol,
            "checks": persisted,
            "accepted": sum(1 for item in persisted if item["review_status"] == "accepted"),
            "accepted_with_limits": sum(1 for item in persisted if item["review_status"] == "accepted_with_limits"),
            "rejected": sum(1 for item in persisted if item["review_status"] == "rejected"),
            "verifier_family": actual_family,
            "extractor_family": ext_family,
        }

    async def averify_batch(
        self,
        conn: Any,
        items: Sequence[dict[str, Any] | str],
        *,
        verifier_client: Any,
        extractor_family: str = "",
        job_id: str | None = None,
    ) -> dict[str, Any]:
        sql_conn = _unwrap_conn(conn)
        verifier_family, ext_family = _enforce_cross_family(sql_conn, verifier_client, extractor_family)
        normalized = _normalize_items(sql_conn, items)
        if not normalized:
            return {
                "protocol": self.protocol,
                "checks": [],
                "accepted": 0,
                "accepted_with_limits": 0,
                "rejected": 0,
                "verifier_family": verifier_family,
                "extractor_family": ext_family,
            }

        expected_ids = [item["evidence_id"] for item in normalized]
        effective_job_id = job_id or (
            "entailment-" + hashlib.sha256(",".join(expected_ids).encode("utf-8")).hexdigest()[:16]
        )
        prompt = json.dumps(
            {"protocol": self.protocol, "items": normalized},
            ensure_ascii=False,
            sort_keys=True,
        )
        try:
            output = await _invoke_verifier_async(verifier_client, prompt, expected_ids, effective_job_id)
        except FrameworkError as exc:
            if len(normalized) > 1 and exc.code in {
                "output_contract_blocked",
                "entailment_output_invalid",
                "model_output_truncated",
            }:
                mid = len(normalized) // 2
                left_job = f"{effective_job_id}:L"
                right_job = f"{effective_job_id}:R"
                job_conn = sql_conn or getattr(getattr(verifier_client, "db", None), "conn", None)
                bound_left = _ensure_sub_entailment_job(job_conn, effective_job_id, left_job)
                try:
                    left = await self.averify_batch(
                        conn, normalized[:mid], verifier_client=verifier_client,
                        extractor_family=extractor_family, job_id=left_job,
                    )
                except BaseException:
                    if bound_left:
                        _finish_sub_entailment_job(job_conn, left_job, failed=True)
                    raise
                if bound_left:
                    _finish_sub_entailment_job(job_conn, left_job, failed=False)
                bound_right = _ensure_sub_entailment_job(job_conn, effective_job_id, right_job)
                try:
                    right = await self.averify_batch(
                        conn, normalized[mid:], verifier_client=verifier_client,
                        extractor_family=extractor_family, job_id=right_job,
                    )
                except BaseException:
                    if bound_right:
                        _finish_sub_entailment_job(job_conn, right_job, failed=True)
                    raise
                if bound_right:
                    _finish_sub_entailment_job(job_conn, right_job, failed=False)
                merged_checks = [*left["checks"], *right["checks"]]
                return {
                    "protocol": self.protocol,
                    "checks": merged_checks,
                    "accepted": left["accepted"] + right["accepted"],
                    "accepted_with_limits": left["accepted_with_limits"] + right["accepted_with_limits"],
                    "rejected": left["rejected"] + right["rejected"],
                    "verifier_family": right["verifier_family"] or left["verifier_family"],
                    "extractor_family": ext_family,
                }
            raise
        actual_family = _resolve_invoked_verifier_family(sql_conn, verifier_client, verifier_family)
        items_by_id = {item["evidence_id"]: item for item in normalized}
        persisted = _persist_checks(sql_conn, output.checks, items_by_id, verifier_family=actual_family)
        return {
            "protocol": self.protocol,
            "checks": persisted,
            "accepted": sum(1 for item in persisted if item["review_status"] == "accepted"),
            "accepted_with_limits": sum(1 for item in persisted if item["review_status"] == "accepted_with_limits"),
            "rejected": sum(1 for item in persisted if item["review_status"] == "rejected"),
            "verifier_family": actual_family,
            "extractor_family": ext_family,
        }
