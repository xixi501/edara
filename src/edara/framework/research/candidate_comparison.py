"""Evidence-bound candidate comparison for the opt-in candidate-comparison/v2 flow.

This protocol advises which current Idea to review first. It never grants
scientific eligibility, chooses a Plan lineage, or replaces an independent
Idea Review.
"""
from __future__ import annotations

import itertools
import json
import sqlite3
from typing import Literal

from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..p1a.db import now
from .store import canonical, digest, has_table, transaction

PROTOCOL = "candidate-comparison/v2"
OUTPUT_PROTOCOL = "candidate-comparison-result/v2"


class CandidateComparisonConfig(Contract):
    protocol: Literal["candidate-comparison/v2"]
    initial_candidates: Literal[2] = 2
    max_candidates: Literal[3] = 3
    repair_limit_per_lineage: Literal[1, 2] = 2
    oversight_protocol: Literal["research-design/v1", "research-design/v2", "research-design/v3", "research-design/v4"] | None = Field(default=None, exclude_if=lambda v: v is None)
    supervision_protocol: Literal["bounded-design/v1", "bounded-design/v2"] | None = Field(default=None, exclude_if=lambda v: v is None)
    max_supplementary_papers: int | None = Field(default=None, ge=2, strict=True, exclude_if=lambda v: v is None)


class PairComparison(Contract):
    left_ref: str = Field(pattern=r"^[A-Z]$")
    right_ref: str = Field(pattern=r"^[A-Z]$")
    relation: Literal["duplicate", "variant", "related", "distinct", "unknown"]
    left_work_refs: tuple[str, ...] = ()
    right_work_refs: tuple[str, ...] = ()
    reason: str = Field(min_length=3)

    @model_validator(mode="after")
    def ordered_pair(self):
        if self.left_ref >= self.right_ref:
            raise ValueError("candidate pair references must be distinct and sorted")
        if self.relation == "duplicate" and (not self.left_work_refs or not self.right_work_refs):
            raise ValueError("a duplicate judgment must cite work for both candidates")
        return self


class ContrastBasis(Contract):
    covered_by_prior_work: str = Field(min_length=3)
    new_prediction_or_test: str = Field(min_length=3)
    research_value: str = Field(min_length=3)
    boundary: str = Field(min_length=3)


class Priority(Contract):
    candidate_ref: str = Field(pattern=r"^[A-Z]$")
    rationale: str = Field(min_length=3)
    evidence_refs: tuple[str, ...] = ()
    novelty_status: Literal["unconfirmed", "duplicate", "contrast_supported"]
    contribution_refs: tuple[str, ...]
    contrast_basis: ContrastBasis | None = Field(default=None, exclude_if=lambda v: v is None)


class ComparisonOutput(Contract):
    protocol: Literal["candidate-comparison-result/v2"]
    confidence: Literal["supported", "uncertain"]
    priority: tuple[Priority, ...] = Field(min_length=2, max_length=3)
    pairings: tuple[PairComparison, ...] = Field(min_length=1, max_length=3)


SYSTEM = """You are an independent scientific Idea comparator. Compare only the frozen candidate cards,
problem contract, and cited related work supplied in this request. The order is a recommendation for which
candidate should receive independent Idea Review first; it is not a scientific qualification, winner, or Plan choice.
Compare substantive research questions, mechanisms, predictions, and decisive tests. Different operator labels do not
establish meaningful diversity. Mark a pair duplicate only when the supplied related-work evidence supports the same
core contribution for both candidates. Cite at least one supplied work reference for each side of every duplicate
judgment. If the evidence is thin, ambiguous, missing, or does not bind the comparison, use relation=unknown and
confidence=uncertain; do not guess global novelty. Rank candidates using the available evidence and explain limits.
Return exactly one JSON object:
{"protocol":"candidate-comparison-result/v2","confidence":"supported|uncertain",
 "priority":[{"candidate_ref":"A","rationale":"...","evidence_refs":[],
 "novelty_status":"unconfirmed|duplicate|contrast_supported","contribution_refs":[]}],
 "pairings":[{"left_ref":"A","right_ref":"B",
 "relation":"duplicate|variant|related|distinct|unknown","left_work_refs":[],"right_work_refs":[],
 "reason":"..."}]}
List every candidate exactly once in priority and every unordered pair exactly once in pairings. Never return a
scientific pass/fail, score, eligibility decision, selection winner, promotion, or rewritten Idea.
Assess each candidate against cited related work independently. novelty_status=duplicate means that candidate's core
contribution is already supported by supplied related work, not merely that two candidates resemble one another.
For duplicate or contrast_supported cite the candidate's supplied body evidence and substantive fields using
candidate:A/payload/mechanism, candidate:A/payload/prediction or candidate:A/payload/falsifier. Never use operator or
title as the substantive basis. contrast_supported only establishes a contrast within the supplied literature boundary.
When oversight_protocol=research-design/v1, each contrast_supported priority must also supply contrast_basis:
{covered_by_prior_work, new_prediction_or_test, research_value, boundary}, each a substantive explanation grounded
in its evidence_refs. Search returning no match, renamed modules, combinations or opposite predictions alone
are not sufficient. Use unconfirmed if this explanation cannot be supported; do not invent related work.
"""


def system(packet):
    from .design_oversight import is_exploratory
    base = SYSTEM
    if packet.get("corpus_evidence"):
        base += """
Additional admitted, reviewed evidence from the topic corpus is supplied in corpus_evidence (beyond what each
candidate cited directly). Audit every candidate against both its own card evidence and corpus_evidence (as well
as other candidates' evidence) for omitted counterevidence, limiting conditions, or uncited prior-work overlap,
and cite matching evidence_id values in priority[].evidence_refs and pairings[].left_work_refs/right_work_refs.
"""
    if not is_exploratory(packet.get('oversight_protocol')):
        return base
    return base + f"""
For {packet['oversight_protocol']}, contrast_basis is required for contrast_supported. For an unconfirmed
candidate, also give a contrast_basis and contribution_refs if you can identify a specific
difference worth investigating. State what the supplied work actually covers, the distinctive
prediction or test and why it matters. Put remaining uncertainty in boundary. An unconfirmed
difference is a hypothesis, never an established contribution. Omit the basis if no such
scientific hypothesis can be located in the card.
"""


def fixture_unknown_output(packet):
    """Offline plumbing fixture: preserve an explicit unknown novelty state."""
    aliases = [item["candidate_ref"] for item in packet["candidates"]]
    return {
        "protocol": OUTPUT_PROTOCOL,
        "confidence": "uncertain",
        "priority": [{"candidate_ref": alias,
                      "rationale": "Offline fixture has no scientific judgment; preserve review order.",
                      "evidence_refs": [], "novelty_status": "unconfirmed", "contribution_refs": []} for alias in aliases],
        "pairings": [{"left_ref": left, "right_ref": right, "relation": "unknown",
                       "left_work_refs": [], "right_work_refs": [],
                       "reason": "Offline fixture cannot establish a novelty relation."}
                      for left, right in itertools.combinations(sorted(aliases), 2)],
    }

def config_from_mandate(mandate: dict | None) -> CandidateComparisonConfig | None:
    value = (mandate or {}).get("idea_portfolio")
    if isinstance(value, dict) and value.get("protocol") == PROTOCOL:
        return CandidateComparisonConfig.model_validate(value)
    return None


def ensure_schema(conn: sqlite3.Connection) -> None:
    from .store import ensure_schema as ensure_r1_schema
    ensure_r1_schema(conn)


def _candidate_versions(research, artifacts):
    from .idea_portfolio import candidate_versions

    return list({v['version_id']: v for v in candidate_versions(research, artifacts)}.values())


def _candidate_snapshot(research, candidates, config):
    from .idea_portfolio import repair_history

    rows = []
    for version in candidates:
        qualification = research.eligibility(version["version_id"])
        repairs, source_revisions = repair_history(research, version)
        rows.append({
            "version_id": version["version_id"],
            "artifact_id": version["artifact_id"],
            "content_hash": version["content_hash"],
            "lineage_id": version["lineage_id"],
            "review_completed": bool(qualification.get("review_completed")),
            "qualification": qualification.get("qualification"),
            "review_bundle_id": qualification.get("review_bundle_id"),
            "binding_fingerprint": qualification.get("binding_fingerprint"),
            "repairs_used": repairs,
            "source_revisions": source_revisions,
            "repair_limit": config.repair_limit_per_lineage,
        })
    return rows


def _all_comparisons(conn):
    items = []
    seen = set()
    if has_table(conn, "research_commands"):
        for cmd in conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='candidate_comparison' ORDER BY rowid DESC"
        ):
            data = json.loads(cmd["result_json"])
            cid = data.get("comparison_id")
            if cid and cid not in seen:
                seen.add(cid)
                items.append({
                    "comparison_id": cid,
                    "binding": data["binding"],
                    "packet": data["packet"],
                    "result": data["result"],
                    "receipt": data["receipt"],
                })
    if has_table(conn, "research_candidate_comparisons"):
        for row in conn.execute("SELECT * FROM research_candidate_comparisons ORDER BY rowid DESC"):
            unpacked = _unpack(row)
            if unpacked["comparison_id"] not in seen:
                seen.add(unpacked["comparison_id"])
                items.append(unpacked)
    return items


def _latest_current(conn, research, rows):
    if not rows:
        return None
    current_ids = [item["version_id"] for item in rows]
    current_hashes = {item["version_id"]: item["content_hash"] for item in rows}
    topic_ver = (research.current_contract() or {}).get("version_id")
    for saved in _all_comparisons(conn):
        receipt = saved["receipt"]
        if (receipt.get("candidate_version_ids") != current_ids
                or receipt.get("candidate_hashes") != current_hashes):
            continue
        if receipt.get("topic_contract_version") != topic_ver:
            continue
        return saved
    return None


def latest_for_candidates(conn, candidate_ids):
    if not candidate_ids:
        return None
    requested = list(candidate_ids)
    for saved in _all_comparisons(conn):
        if saved["receipt"].get("candidate_version_ids") == requested:
            return saved
    return None


def _failed_comparison(conn, candidate_ids, topic_contract_version):
    if not candidate_ids or not has_table(conn, "jobs"):
        return None
    requested = set(candidate_ids)
    for item in conn.execute("SELECT job_id,status,error,payload,result FROM jobs WHERE kind='policy_compare_candidates' AND status IN ('failed','blocked','done') ORDER BY rowid DESC"):
        try:
            decision = (json.loads(item["payload"] or "{}").get("decision") or {})
            observed = set((decision.get("parameters") or {}).get("candidate_version_ids", []))
        except (TypeError, ValueError):
            continue
        result = json.loads(item["result"] or "{}")
        if (observed == requested and decision.get('contract_version') == topic_contract_version
                and (item["status"] != "done" or result.get("comparison_status") == "unconfirmed")):
            return {"job_id": item["job_id"], "status": item["status"], "error": item["error"] or result.get("comparison_error")}
    return None


def _initial_duplicate_receipt(conn, research, rows):
    if not rows:
        return None
    current = {item["version_id"]: item["content_hash"] for item in rows}
    topic = (research.current_contract() or {}).get("version_id")
    for saved in _all_comparisons(conn):
        receipt = saved["receipt"]
        ids = receipt.get("candidate_version_ids", [])
        if len(ids) != 2 or not set(ids) <= set(current) or receipt.get("topic_contract_version") != topic:
            continue
        if receipt.get("candidate_hashes") != {identity: current[identity] for identity in ids}:
            continue
        priorities = saved["result"].get("priority", [])
        if len(priorities) == 2 and all(item.get("novelty_status") == "duplicate" for item in priorities):
            return saved
    return None


def _unpack(row):
    return {"comparison_id": row["comparison_id"], "binding": json.loads(row["binding_json"]),
            "packet": json.loads(row["packet_json"]), "result": json.loads(row["result_json"]),
            "receipt": json.loads(row["receipt_json"])}


def get(conn, comparison_id):
    if has_table(conn, "research_commands"):
        for cmd in conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='candidate_comparison' "
            "AND json_extract(result_json,'$.comparison_id')=? ORDER BY rowid DESC LIMIT 1",
            (comparison_id,),
        ):
            data = json.loads(cmd["result_json"])
            return {
                "comparison_id": data["comparison_id"],
                "binding": data["binding"],
                "packet": data["packet"],
                "result": data["result"],
                "receipt": data["receipt"],
            }
    if has_table(conn, "research_candidate_comparisons"):
        row = conn.execute("SELECT * FROM research_candidate_comparisons WHERE comparison_id=?", (comparison_id,)).fetchone()
        return _unpack(row) if row else None
    return None


def recorded_calls(conn, job_id):
    """Include the original comparison and its auditable correction children."""
    if not has_table(conn, "jobs"):
        return []
    owned_ids = [
        r[0]
        for r in conn.execute(
            "WITH RECURSIVE owned(job_id) AS (SELECT ? UNION "
            "SELECT j.job_id FROM jobs j JOIN owned o ON j.parent_job_id=o.job_id) "
            "SELECT job_id FROM owned",
            (job_id,),
        )
    ]
    if not owned_ids:
        return []
    marks = ",".join("?" for _ in owned_ids)
    found = []
    seen = set()
    if has_table(conn, "execution_operations"):
        cols = {r[1] for r in conn.execute("PRAGMA table_info(execution_operations)")}
        for op in conn.execute(
            f"SELECT * FROM execution_operations WHERE job_id IN ({marks}) ORDER BY rowid",
            tuple(owned_ids),
        ):
            op_dict = dict(op)
            op_id = op_dict["operation_id"]
            if op_id in seen:
                continue
            seen.add(op_id)
            provider = op_dict.get("provider") or "live"
            kind = op_dict.get("kind") or ""
            model = op_dict.get("model") or ""
            if not model:
                try:
                    model = json.loads(op_dict["profile_json"]).get("model", "")
                except (ValueError, TypeError):
                    model = ""
            agg = (
                conn.execute(
                    "SELECT COALESCE(SUM(cost_microusd),0), COALESCE(SUM(held_microusd),0) "
                    "FROM execution_attempts WHERE operation_id=?",
                    (op_id,),
                ).fetchone()
                if has_table(conn, "execution_attempts")
                else (0, 0)
            )
            found.append({
                "call_id": op_id,
                "job_id": op_dict["job_id"],
                "kind": kind,
                "provider": provider,
                "model": model,
                "cost_microusd": int(agg[0] or 0),
                "held_microusd": int(agg[1] or 0),
                "request_json": op_dict["request_json"],
                "created_at": op_dict["created_at"],
            })
    if has_table(conn, "events"):
        owned_set = set(owned_ids)
        for ev in conn.execute("SELECT payload,created_at FROM events WHERE kind='fake_call' ORDER BY rowid"):
            try:
                p = json.loads(ev["payload"] or "{}")
            except (ValueError, TypeError):
                continue
            cid = p.get("call_id")
            if p.get("job_id") in owned_set and cid and cid not in seen:
                seen.add(cid)
                found.append({**p, "created_at": p.get("created_at") or ev["created_at"]})
    if has_table(conn, "calls"):
        for row in conn.execute(
            f"SELECT * FROM calls WHERE job_id IN ({marks}) ORDER BY rowid",
            tuple(owned_ids),
        ):
            d = dict(row)
            if d["call_id"] not in seen:
                seen.add(d["call_id"])
                found.append(d)
    return found


def project_status(conn, research, mandate: dict | None, artifacts: list[dict]) -> dict | None:
    from .design_oversight import novelty_search_count
    config = config_from_mandate(mandate)
    if config is None:
        return None
    candidates = _candidate_versions(research, artifacts)
    rows = _candidate_snapshot(research, candidates, config)
    current = _latest_current(conn, research, rows)
    if config.oversight_protocol and current and current['packet'].get('oversight_protocol') != config.oversight_protocol:
        current = None
    expansion = _initial_duplicate_receipt(conn, research, rows)
    result = current["result"] if current else None
    failure = None if current else _failed_comparison(conn, [item["version_id"] for item in rows],
                                                     (research.current_contract() or {}).get('version_id'))
    aliases = {chr(ord("A") + index): item["version_id"] for index, item in enumerate(rows)}
    priority = []
    if result:
        priority = [aliases[item["candidate_ref"]] for item in result["priority"]]
    else:
        priority = [item["version_id"] for item in rows]
    duplicate_ids = set()
    if result:
        duplicate_ids.update(aliases[item["candidate_ref"]] for item in result["priority"]
                             if item["novelty_status"] == "duplicate")
    elif expansion:
        # A failed comparison of three cards does not erase the already bound
        # related-work evidence that justified creating the third candidate.
        duplicate_ids.update(expansion['receipt']['candidate_version_ids'])
    can_expand = len(rows) == config.initial_candidates and expansion is not None
    from .design_oversight import GROUNDED, is_exploratory, novelty_grounding_status, supplementary_admitted_paper_ids
    exploratory = is_exploratory(config.oversight_protocol)
    grounded = config.oversight_protocol == GROUNDED
    grounding_map = (
        {
            v["version_id"]: novelty_grounding_status(
                conn, v, duplicate_found=(v["version_id"] in duplicate_ids)
            )
            for v in candidates
        }
        if grounded
        else {}
    )
    supp_count = (
        max((g.get("supplementary_papers", 0) for g in grounding_map.values()), default=0)
        if grounded
        else (len(supplementary_admitted_paper_ids(conn)) if config.max_supplementary_papers is not None else 0)
    )
    verified_novel_ids = {
        identity
        for identity, g in grounding_map.items()
        if g.get("status") == "VERIFIED_NOVEL" and g.get("novelty_verified") is True and supp_count >= 1
    }
    eligible = [identity for identity in priority
                if next(row for row in rows if row["version_id"] == identity)["qualification"] == "eligible"
                and identity not in duplicate_ids
                and (not config.oversight_protocol or result and any(
                    aliases[p["candidate_ref"]] == identity and (
                        (p["novelty_status"] == "contrast_supported" and (not grounded or identity in verified_novel_ids))
                        or (exploratory and p["novelty_status"] == "unconfirmed"
                            and p.get("contrast_basis") and p["contribution_refs"]
                            and (not grounded or identity in verified_novel_ids)))
                    for p in result["priority"]))]
    if config.oversight_protocol:
        for row in rows:
            raw_novelty = next((p['novelty_status'] for p in (result or {}).get('priority', [])
                                if aliases[p['candidate_ref']] == row['version_id']), 'unconfirmed')
            if grounded and row["version_id"] in grounding_map:
                g = grounding_map[row["version_id"]]
                row['novelty_grounding'] = g
                verified = row["version_id"] in verified_novel_ids
                row['novelty_verified'] = verified
                if g.get("status") == "UNVERIFIED_EXHAUSTION":
                    badges = list(row.get("badges") or [])
                    if "[UNVERIFIED_NOVELTY_EXHAUSTION]" not in badges:
                        badges.append("[UNVERIFIED_NOVELTY_EXHAUSTION]")
                    row["badges"] = badges
                    row["novelty_badge"] = "[UNVERIFIED_NOVELTY_EXHAUSTION]"
                    if raw_novelty == "contrast_supported":
                        raw_novelty = "unconfirmed"
                elif g.get("status") == "DUPLICATE_FOUND":
                    raw_novelty = "duplicate"
                elif not verified and raw_novelty == "contrast_supported":
                    raw_novelty = "unconfirmed"
            row['novelty_status'] = raw_novelty
    unresolved = None
    for identity in priority:
        row = next(item for item in rows if item["version_id"] == identity)
        if identity in duplicate_ids:
            continue
        if (config.oversight_protocol and not exploratory and row['novelty_status'] != 'contrast_supported'
                and row['repairs_used'] >= row['repair_limit']
                and novelty_search_count(conn, row['lineage_id']) >= 2):
            continue
        if row["qualification"] == "eligible" and (not exploratory or identity in eligible):
            unresolved = identity
            break
        g = row.get("novelty_grounding") or {}
        if (not row["review_completed"]
                or (row["qualification"] != "eligible" and row["repairs_used"] < row["repair_limit"])
                or (not grounded and row["repairs_used"] < row["repair_limit"])
                or (grounded and not row.get("novelty_verified") and not g.get("search_exhausted", False))):
            unresolved = identity
            break
    performed = bool(result or failure)
    exhausted = len(rows) >= 2 and performed and not can_expand and unresolved is None
    selected = (research.current_selection() or {}).get('version_id')
    selected_valid = bool(performed and selected in eligible)
    return {
        "protocol": PROTOCOL,
        "config": config.model_dump(mode="json"),
        **({'novelty_search_remaining': {item['lineage_id']: max(0, 2 -
              novelty_search_count(conn, item['lineage_id']))
              for item in rows}} if config.oversight_protocol else {}),
        **({'novelty_grounding': grounding_map} if grounded else {}),
        **({'supplementary_admitted_count': supp_count} if config.max_supplementary_papers is not None else {}),
        "candidates": rows,
        "candidate_version_ids": [item["version_id"] for item in rows],
        "comparison_id": current["comparison_id"] if current else None,
        "comparison": result,
        "comparison_ready": len(rows) >= config.initial_candidates and current is None and failure is None,
        "comparison_performed": performed,
        "comparison_confidence": result['confidence'] if result else 'uncertain',
        "novelty_status": "unconfirmed",
        "selected_candidate_valid": selected_valid,
        "priority_version_ids": priority,
        "duplicate_version_ids": sorted(duplicate_ids),
        "eligible_version_ids": eligible,
        "may_create_third_candidate": can_expand and len(rows) < config.max_candidates,
        "comparison_unknown": bool(failure),
        "comparison_failure": failure,
        "first_unresolved_version_id": unresolved,
        "selectable_version_id": unresolved if performed and unresolved in eligible else None,
        "expansion_comparison_id": expansion["comparison_id"] if expansion else None,
        "exhausted": exhausted,
        "exhaustion_reason": "all_candidates_supported_duplicates" if exhausted and len(duplicate_ids) == len(rows)
            else "novelty_unconfirmed_after_bounded_exploration" if exhausted and config.oversight_protocol and not eligible
            else "no_candidate_passed_independent_review" if exhausted else None,
    }


def _corpus_evidence(research, cited_ids, allowed):
    from ..domain.review_packet import _filter_artifact
    from ..policy import research_rounds

    conn = getattr(research, "conn", None)
    if conn is None or not has_table(conn, "evidence") or not has_table(conn, "papers"):
        return []
    excluded = set()
    if has_table(conn, "p2_excluded_papers"):
        excluded = {row["paper_id"] for row in conn.execute("SELECT paper_id FROM p2_excluded_papers")}
    rows = conn.execute(
        "SELECT e.evidence_id, e.paper_id, p.title AS paper_title, e.kind, e.claim, e.payload, e.quote "
        "FROM evidence e JOIN papers p ON p.paper_id = e.paper_id "
        "WHERE e.status='admitted' AND e.review_status IN ('accepted', 'accepted_with_limits') "
        "ORDER BY e.evidence_id"
    ).fetchall()
    items = []
    for row in rows:
        identity = row["evidence_id"]
        if identity in cited_ids or row["paper_id"] in excluded:
            continue
        if not research_rounds.allows_evidence(conn, identity):
            continue
        raw_payload = row["payload"]
        payload = json.loads(raw_payload) if isinstance(raw_payload, str) and raw_payload.lstrip().startswith("{") else {}
        quote = row["quote"] or ""
        if len(quote) > 320:
            quote = quote[:317] + "..."
        items.append(_filter_artifact({
            "evidence_id": identity,
            "paper_id": row["paper_id"],
            "paper_title": row["paper_title"],
            "kind": row["kind"],
            "claim": row["claim"],
            "quote": quote,
            "conditions": payload.get("conditions", []) if isinstance(payload, dict) else [],
            "limitations": payload.get("limitations", []) if isinstance(payload, dict) else [],
        }, allowed))
    return items


def _packet_evidence_map(packet):
    """Map evidence_id to paper_id across all supplied cards and corpus index."""
    mapping = {}
    for card in packet.get("candidates", []):
        for item in card.get("evidence", []):
            identity = item.get("evidence_id")
            if identity:
                mapping[identity] = item.get("paper_id")
    for item in packet.get("corpus_evidence", []):
        identity = item.get("evidence_id")
        if identity and identity not in mapping:
            mapping[identity] = item.get("paper_id")
    return mapping


def build_packet(research, candidates):
    if len(candidates) not in (2, 3):
        raise FrameworkError("candidate_comparison_incomplete", "Comparison requires two or three current Idea versions")
    from ..domain.review_packet import _filter_artifact
    contract = research.current_contract()
    allowed = set(contract["payload"]["scope_rq_ids"])
    aliases, cards, cited_ids = {}, [], set()
    for index, version in enumerate(candidates):
        alias = chr(ord("A") + index)
        aliases[alias] = version["version_id"]
        evidence = []
        for item in version.get("evidence", []):
            if item.get("evidence_id"):
                cited_ids.add(item["evidence_id"])
            evidence.append({
                "evidence_id": item.get("evidence_id"),
                "paper_id": item.get("paper_id"),
                "claim": item.get("claim"),
                "quote": item.get("quote"),
                "conditions": (item.get("payload") or {}).get("conditions", []),
                "limitations": (item.get("payload") or {}).get("limitations", []),
            })
        cards.append({"candidate_ref": alias, "payload": _filter_artifact(version["payload"], allowed), "evidence": _filter_artifact(evidence, allowed)})
    contract = research.current_contract()
    packet = {
        "protocol": PROTOCOL,
        "topic": {"version_id": contract["version_id"], "topic": contract["payload"]["topic"],
                  "problem_scope": contract["payload"].get("problem_scope"),
                  "scope_rq_ids": sorted(allowed),
                  "questions": [q for q in contract["payload"].get("questions", []) if q["rq_id"] in allowed]},
        "candidates": cards,
        "corpus_evidence": _corpus_evidence(research, cited_ids, allowed),
        "candidate_mapping": aliases,
    }
    from .design_oversight import protocol
    if oversight := protocol(research.conn):
        packet['oversight_protocol'] = oversight
    packet["packet_sha256"] = digest({key: value for key, value in packet.items() if key != "candidate_mapping"})
    return packet


def validate_output(packet: dict, raw: dict) -> ComparisonOutput:
    try:
        output = ComparisonOutput.model_validate(raw)
    except Exception as error:
        raise FrameworkError("candidate_comparison_output_invalid", str(error)) from error
    aliases = [item["candidate_ref"] for item in packet["candidates"]]
    if len(output.priority) != len(aliases) or {item.candidate_ref for item in output.priority} != set(aliases):
        raise FrameworkError("candidate_comparison_output_invalid", "Priority must list every supplied candidate exactly once")
    expected = {tuple(sorted(pair)) for pair in itertools.combinations(aliases, 2)}
    found = {(item.left_ref, item.right_ref) for item in output.pairings}
    if found != expected or len(output.pairings) != len(expected):
        raise FrameworkError("candidate_comparison_output_invalid", "Every candidate pair must have one bound comparison")
    has_corpus = "corpus_evidence" in packet
    packet_evidence = _packet_evidence_map(packet) if has_corpus else {}
    evidence_by_alias = {
        card["candidate_ref"]: {item["evidence_id"]: item.get("paper_id") for item in card.get("evidence", [])
                                 if item.get("evidence_id")}
        for card in packet["candidates"]
    }
    from .design_oversight import is_exploratory, is_oversight
    oversight = is_oversight(packet.get('oversight_protocol'))
    exploratory = is_exploratory(packet.get('oversight_protocol'))
    for item in output.priority:
        if (oversight and item.novelty_status == 'contrast_supported' and item.contrast_basis is None):
            raise FrameworkError('candidate_contrast_basis_required', 'A supported difference needs prior coverage, new prediction/test, research value and boundary')
        allowed_evidence = {**packet_evidence, **evidence_by_alias[item.candidate_ref]} if has_corpus else evidence_by_alias[item.candidate_ref]
        if not set(item.evidence_refs) <= set(allowed_evidence):
            raise FrameworkError("candidate_comparison_reference_invalid", "Priority cites evidence outside that candidate's frozen packet")
        card = next(card for card in packet["candidates"] if card["candidate_ref"] == item.candidate_ref)
        substantive = {f"candidate:{item.candidate_ref}/payload/{field}" for field in
                       ("mechanism", "prediction", "falsifier") if card.get("payload", {}).get(field)}
        if not set(item.contribution_refs) <= substantive:
            raise FrameworkError("candidate_comparison_reference_invalid", "Contribution references must bind substantive candidate fields")
        if (exploratory and item.contrast_basis and not item.contribution_refs):
            raise FrameworkError('candidate_contrast_basis_required', 'A proposed difference must locate the actual candidate fields')
        if item.novelty_status != "unconfirmed" and (
                not item.contribution_refs or not item.evidence_refs
                or any(not allowed_evidence[ref] for ref in item.evidence_refs)):
            raise FrameworkError("candidate_comparison_duplicate_unsupported", "A novelty judgment needs cited related work and substantive candidate fields")
    for item in output.pairings:
        left_allowed = {**packet_evidence, **evidence_by_alias[item.left_ref]} if has_corpus else evidence_by_alias[item.left_ref]
        right_allowed = {**packet_evidence, **evidence_by_alias[item.right_ref]} if has_corpus else evidence_by_alias[item.right_ref]
        if not set(item.left_work_refs) <= set(left_allowed):
            raise FrameworkError("candidate_comparison_reference_invalid", "Left related-work citations are not bound to that candidate")
        if not set(item.right_work_refs) <= set(right_allowed):
            raise FrameworkError("candidate_comparison_reference_invalid", "Right related-work citations are not bound to that candidate")
        if item.relation == "duplicate":
            left_papers = {left_allowed[ref] for ref in item.left_work_refs}
            right_papers = {right_allowed[ref] for ref in item.right_work_refs}
            if None in left_papers or not (left_papers & right_papers):
                raise FrameworkError(
                    "candidate_comparison_duplicate_unsupported",
                    "A duplicate judgment must bind both candidates to the same cited related work",
                )
    if output.confidence == "supported" and any(item.relation == "unknown" for item in output.pairings):
        raise FrameworkError("candidate_comparison_output_invalid", "Unknown pair evidence requires uncertain confidence")
    if output.confidence == "supported" and (
            any(not item.evidence_refs for item in output.priority)
            or any(not item.left_work_refs or not item.right_work_refs for item in output.pairings)):
        raise FrameworkError("candidate_comparison_output_invalid", "Supported comparison needs citations for every priority and pair")
    return output


def output_schema(packet):
    """Close representation over the exact current packet before pricing/sending."""
    cards = packet.get("candidates")
    if (packet.get("protocol") != PROTOCOL or not isinstance(cards, list) or len(cards) not in (2, 3)
            or any(not isinstance(card, dict) or card.get("candidate_ref") not in ("A", "B", "C") for card in cards)):
        raise FrameworkError("output_contract_input_invalid", "Comparison requires a frozen two- or three-Idea packet")
    aliases = [card["candidate_ref"] for card in cards]
    if len(set(aliases)) != len(aliases):
        raise FrameworkError("output_contract_input_invalid", "Comparison candidate aliases must be unique")
    schema = ComparisonOutput.model_json_schema()
    from .design_oversight import is_oversight
    priority = schema["$defs"]["Priority"]
    if not is_oversight(packet.get('oversight_protocol')):
        priority['properties'].pop('contrast_basis', None)
        schema['$defs'].pop('ContrastBasis', None)
    else:
        priority["properties"]["contrast_basis"] = {"$ref": "#/$defs/ContrastBasis"}
    priority["properties"]["candidate_ref"] = {"type": "string", "enum": aliases}
    has_corpus = "corpus_evidence" in packet
    packet_map = _packet_evidence_map(packet) if has_corpus else {}
    shared_refs = sorted(packet_map)
    shared_work = sorted(identity for identity, paper_id in packet_map.items() if paper_id)
    evidence = {}
    all_evidence_refs = set(shared_refs) if has_corpus else set()
    all_contribution_refs = set()
    for card in cards:
        alias = card["candidate_ref"]
        if not has_corpus:
            all_evidence_refs.update(e["evidence_id"] for e in card.get("evidence", []) if e.get("evidence_id"))
        evidence[alias] = (
            shared_work if has_corpus
            else sorted({e["evidence_id"] for e in card.get("evidence", []) if e.get("evidence_id") and e.get("paper_id")})
        )
        all_contribution_refs.update(
            f"candidate:{alias}/payload/{field}"
            for field in ("mechanism", "prediction", "falsifier")
            if card.get("payload", {}).get(field)
        )
    sorted_evidence_refs = sorted(all_evidence_refs)
    sorted_contribution_refs = sorted(all_contribution_refs)
    priority["properties"]["evidence_refs"]["items"] = (
        {"type": "string", "enum": sorted_evidence_refs} if sorted_evidence_refs else False
    )
    priority["properties"]["contribution_refs"]["items"] = (
        {"type": "string", "enum": sorted_contribution_refs} if sorted_contribution_refs else False
    )
    schema["properties"]["priority"].update(minItems=len(aliases), maxItems=len(aliases))
    pairs = list(itertools.combinations(sorted(aliases), 2))
    pair = schema["$defs"]["PairComparison"]
    for side in ("left", "right"):
        pair["properties"][side + "_ref"] = {"type": "string", "enum": aliases}
    left_work_refs = sorted({ref for left, _ in pairs for ref in evidence[left]})
    right_work_refs = sorted({ref for _, right in pairs for ref in evidence[right]})
    pair["properties"]["left_work_refs"]["items"] = (
        {"type": "string", "enum": left_work_refs} if left_work_refs else False
    )
    pair["properties"]["right_work_refs"]["items"] = (
        {"type": "string", "enum": right_work_refs} if right_work_refs else False
    )
    schema["properties"]["pairings"].update(minItems=len(pairs), maxItems=len(pairs))
    return schema


def validate_correction(packet, original, corrected):
    """A format repair cannot resample already expressible scientific opinions."""
    validate_output(packet, corrected)
    if not isinstance(original, dict):
        if (corrected['confidence'] != 'uncertain'
                or any(p['novelty_status'] != 'unconfirmed' for p in corrected['priority'])
                or any(p['relation'] != 'unknown' for p in corrected['pairings'])):
            raise FrameworkError('output_correction_scope', 'Uninterpretable comparison cannot acquire stronger novelty judgments')
        return
    confidence = original.get('confidence')
    expected_confidence = confidence if isinstance(confidence, str) and confidence in {'supported', 'uncertain'} else 'uncertain'
    if corrected['confidence'] != expected_confidence:
        raise FrameworkError('output_correction_scope', 'Format correction changed comparison confidence')
    cards = {c['candidate_ref']: c for c in packet['candidates']}
    has_corpus = 'corpus_evidence' in packet
    packet_ids = set(_packet_evidence_map(packet)) if has_corpus else set()
    for section, keys, judgment, allowed, fallback, prose in (
        ('priority', ('candidate_ref',), 'novelty_status', {'unconfirmed', 'duplicate', 'contrast_supported'}, 'unconfirmed', 'rationale'),
        ('pairings', ('left_ref', 'right_ref'), 'relation', {'duplicate', 'variant', 'related', 'distinct', 'unknown'}, 'unknown', 'reason'),
    ):
        prior = original.get(section)
        if not isinstance(prior, list):
            prior = []
        found = {}
        for item in prior:
            if isinstance(item, dict):
                identity = tuple(item.get(k) for k in keys)
                if all(isinstance(v, str) and v in cards for v in identity):
                    found.setdefault(identity, []).append(item)
        for item in corrected[section]:
            matches = found.get(tuple(item[k] for k in keys), [])
            # Ambiguous/missing scientific content stays explicitly unknown.
            previous = matches[0] if len(matches) == 1 else {}
            expected = previous.get(judgment)
            expected = expected if isinstance(expected, str) and expected in allowed else fallback
            if item[judgment] != expected:
                raise FrameworkError('output_correction_scope', 'Format correction changed a candidate comparison judgment')
            if isinstance(previous.get(prose), str) and len(previous[prose]) >= 3 and previous[prose] != item[prose]:
                raise FrameworkError('output_correction_scope', 'Format correction rewrote a scientific explanation')
            ref_fields = ('evidence_refs', 'contribution_refs') if section == 'priority' else ('left_work_refs', 'right_work_refs')
            for field in ref_fields:
                alias = item['candidate_ref'] if section == 'priority' else item['left_ref' if field.startswith('left') else 'right_ref']
                valid = ({f'candidate:{alias}/payload/{name}' for name in ('mechanism', 'prediction', 'falsifier')
                          if cards[alias].get('payload', {}).get(name)} if field == 'contribution_refs' else
                         (packet_ids if has_corpus else {e['evidence_id'] for e in cards[alias].get('evidence', []) if e.get('evidence_id')}))
                old = previous.get(field)
                if isinstance(old, list) and all(isinstance(ref, str) and ref in valid for ref in old) and old != item.get(field, []):
                    raise FrameworkError('output_correction_scope', 'Format correction changed valid scientific references')
    prior_order = [p.get('candidate_ref') for p in original.get('priority', []) if isinstance(p, dict)] if isinstance(original.get('priority'), list) else []
    if len(prior_order) == len(cards) and all(isinstance(ref, str) for ref in prior_order) and set(prior_order) == set(cards):
        if prior_order != [p['candidate_ref'] for p in corrected['priority']]:
            raise FrameworkError('output_correction_scope', 'Format correction changed comparison priority')


def create_or_reuse(conn, *, research, packet, output, reviewer, job_id, call_ids, cost_microusd):
    output = validate_output(packet, output.model_dump(mode="json"))
    rows = []
    for identity in packet["candidate_mapping"].values():
        version = research.get_version(identity)
        if not version:
            raise FrameworkError("candidate_comparison_stale", "A compared Idea version is no longer available")
        rows.append(version)
    if build_packet(research, rows) != packet or any(research.head(v["artifact_id"])["version_id"] != v["version_id"] for v in rows):
        raise FrameworkError("candidate_comparison_stale", "Comparison must bind the unchanged current topic, candidates and evidence")
    ensure_schema(conn)
    candidate_ids = [packet["candidate_mapping"][alias] for alias in sorted(packet["candidate_mapping"])]
    hashes = {item["version_id"]: item["content_hash"] for item in rows}
    binding = {"protocol": PROTOCOL, "topic_contract_version": packet["topic"]["version_id"],
               "candidate_version_ids": candidate_ids, "candidate_hashes": hashes,
               "packet_sha256": packet["packet_sha256"], "reviewer": reviewer}
    binding_hash = digest(binding)
    identity = "candidate-comparison-" + binding_hash[:24]
    saved = get(conn, identity)
    if saved:
        return saved
    receipt = {"protocol": PROTOCOL, "comparison_id": identity, "binding_sha256": binding_hash,
               "topic_contract_version": packet["topic"]["version_id"],
               "candidate_version_ids": candidate_ids, "candidate_hashes": hashes,
               "packet_sha256": packet["packet_sha256"], "result_sha256": digest(output.model_dump(mode="json")),
               "reviewer": reviewer, "job_id": job_id, "call_ids": list(call_ids),
               "cost_microusd": int(cost_microusd), "created_at": now()}
    record = {
        "comparison_id": identity,
        "binding_sha256": binding_hash,
        "binding": binding,
        "packet": packet,
        "result": output.model_dump(mode="json"),
        "receipt": receipt,
        "job_id": job_id,
        "created_at": receipt["created_at"],
    }
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (f"candidate_comparison:{binding_hash}", binding_hash, "candidate_comparison",
             job_id, canonical(record), receipt["created_at"]),
        )
    return get(conn, identity)


def recompute(conn, comparison_id):
    """Read-only verification of the immutable receipt, including historical inputs."""
    record = get(conn, comparison_id)
    if not record:
        raise FrameworkError('candidate_comparison_missing', 'No saved comparison receipt exists')
    packet, binding, result, receipt = (record[k] for k in ('packet', 'binding', 'result', 'receipt'))
    validate_output(packet, result)
    packet_hash = digest({k: v for k, v in packet.items() if k not in {'candidate_mapping', 'packet_sha256'}})
    expected = {
        'comparison_id': 'candidate-comparison-' + digest(binding)[:24],
        'binding_sha256': digest(binding), 'packet_sha256': packet_hash,
        'result_sha256': digest(result),
        'candidate_version_ids': [packet['candidate_mapping'][alias] for alias in sorted(packet['candidate_mapping'])],
        'candidate_hashes': binding['candidate_hashes'], 'reviewer': binding['reviewer'],
        'topic_contract_version': packet['topic']['version_id'],
    }
    checks = {key: receipt.get(key) == value for key, value in expected.items()}
    checks['packet_hash'] = packet.get('packet_sha256') == binding.get('packet_sha256') == packet_hash
    checks['binding_candidates'] = binding.get('candidate_version_ids') == expected['candidate_version_ids']
    checks['record_identity'] = record['comparison_id'] == expected['comparison_id']
    return {'comparison_id': comparison_id, 'valid': all(checks.values()), 'checks': checks,
            'boundary': 'Saved evidence-bound comparison only; no scientific qualification or global novelty claim.'}
