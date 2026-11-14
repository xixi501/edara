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
    oversight_protocol: Literal["research-design/v1", "research-design/v2", "research-design/v3"] | None = Field(default=None, exclude_if=lambda v: v is None)
    supervision_protocol: Literal["bounded-design/v1", "bounded-design/v2"] | None = Field(default=None, exclude_if=lambda v: v is None)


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
    if not is_exploratory(packet.get('oversight_protocol')):
        return SYSTEM
    return SYSTEM + f"""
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

SCHEMA = """
CREATE TABLE IF NOT EXISTS research_candidate_comparisons (
 comparison_id TEXT PRIMARY KEY,
 binding_sha256 TEXT NOT NULL UNIQUE,
 binding_json TEXT NOT NULL,
 packet_json TEXT NOT NULL,
 result_json TEXT NOT NULL,
 receipt_json TEXT NOT NULL,
 job_id TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL
);
"""


def config_from_mandate(mandate: dict | None) -> CandidateComparisonConfig | None:
    value = (mandate or {}).get("idea_portfolio")
    if isinstance(value, dict) and value.get("protocol") == PROTOCOL:
        return CandidateComparisonConfig.model_validate(value)
    return None


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for operation in ("UPDATE", "DELETE"):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS immutable_candidate_comparison_{operation.lower()} "
            f"BEFORE {operation} ON research_candidate_comparisons BEGIN "
            "SELECT RAISE(ABORT,'immutable candidate comparison'); END"
        )
    conn.commit()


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


def _latest_current(conn, research, rows):
    if not rows or not has_table(conn, "research_candidate_comparisons"):
        return None
    current_ids = [item["version_id"] for item in rows]
    current_hashes = {item["version_id"]: item["content_hash"] for item in rows}
    for row in conn.execute("SELECT * FROM research_candidate_comparisons ORDER BY rowid DESC"):
        receipt = json.loads(row["receipt_json"])
        if (receipt.get("candidate_version_ids") != current_ids
                or receipt.get("candidate_hashes") != current_hashes):
            continue
        if receipt.get("topic_contract_version") != (research.current_contract() or {}).get("version_id"):
            continue
        return _unpack(row)
    return None


def latest_for_candidates(conn, candidate_ids):
    if not candidate_ids or not has_table(conn, "research_candidate_comparisons"):
        return None
    requested = list(candidate_ids)
    row = conn.execute("SELECT * FROM research_candidate_comparisons ORDER BY rowid DESC").fetchall()
    for item in row:
        receipt = json.loads(item["receipt_json"])
        if receipt.get("candidate_version_ids") == requested:
            return _unpack(item)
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
    if not rows or not has_table(conn, "research_candidate_comparisons"):
        return None
    current = {item["version_id"]: item["content_hash"] for item in rows}
    topic = (research.current_contract() or {}).get("version_id")
    for row in conn.execute("SELECT * FROM research_candidate_comparisons ORDER BY rowid DESC"):
        receipt = json.loads(row["receipt_json"])
        ids = receipt.get("candidate_version_ids", [])
        if len(ids) != 2 or not set(ids) <= set(current) or receipt.get("topic_contract_version") != topic:
            continue
        if receipt.get("candidate_hashes") != {identity: current[identity] for identity in ids}:
            continue
        saved = _unpack(row)
        priorities = saved["result"].get("priority", [])
        if len(priorities) == 2 and all(item.get("novelty_status") == "duplicate" for item in priorities):
            return saved
    return None


def _unpack(row):
    return {"comparison_id": row["comparison_id"], "binding": json.loads(row["binding_json"]),
            "packet": json.loads(row["packet_json"]), "result": json.loads(row["result_json"]),
            "receipt": json.loads(row["receipt_json"])}


def get(conn, comparison_id):
    if not has_table(conn, "research_candidate_comparisons"):
        return None
    row = conn.execute("SELECT * FROM research_candidate_comparisons WHERE comparison_id=?", (comparison_id,)).fetchone()
    return _unpack(row) if row else None


def recorded_calls(conn, job_id):
    """Include the original comparison and its auditable correction children."""
    return [dict(row) for row in conn.execute(
        'WITH RECURSIVE owned(job_id) AS (SELECT ? UNION '
        'SELECT j.job_id FROM jobs j JOIN owned o ON j.parent_job_id=o.job_id) '
        'SELECT c.* FROM calls c JOIN owned o ON c.job_id=o.job_id ORDER BY c.rowid', (job_id,))]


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
    from .design_oversight import is_exploratory
    exploratory = is_exploratory(config.oversight_protocol)
    eligible = [identity for identity in priority
                if next(row for row in rows if row["version_id"] == identity)["qualification"] == "eligible"
                and identity not in duplicate_ids
                and (not config.oversight_protocol or result and any(
                    aliases[p["candidate_ref"]] == identity and (
                        p["novelty_status"] == "contrast_supported" or (
                            exploratory and p["novelty_status"] == "unconfirmed"
                            and p.get("contrast_basis") and p["contribution_refs"]))
                    for p in result["priority"]))]
    if config.oversight_protocol:
        for row in rows:
            row['novelty_status'] = next((p['novelty_status'] for p in (result or {}).get('priority', [])
                                         if aliases[p['candidate_ref']] == row['version_id']), 'unconfirmed')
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
        if not row["review_completed"] or row["repairs_used"] < row["repair_limit"]:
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


def build_packet(research, candidates):
    if len(candidates) not in (2, 3):
        raise FrameworkError("candidate_comparison_incomplete", "Comparison requires two or three current Idea versions")
    from ..domain.review_packet import _filter_artifact
    contract = research.current_contract()
    allowed = set(contract["payload"]["scope_rq_ids"])
    aliases, cards = {}, []
    for index, version in enumerate(candidates):
        alias = chr(ord("A") + index)
        aliases[alias] = version["version_id"]
        evidence = []
        for item in version.get("evidence", []):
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
        if not set(item.evidence_refs) <= set(evidence_by_alias[item.candidate_ref]):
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
                or any(not evidence_by_alias[item.candidate_ref][ref] for ref in item.evidence_refs)):
            raise FrameworkError("candidate_comparison_duplicate_unsupported", "A novelty judgment needs cited related work and substantive candidate fields")
    for item in output.pairings:
        if not set(item.left_work_refs) <= set(evidence_by_alias[item.left_ref]):
            raise FrameworkError("candidate_comparison_reference_invalid", "Left related-work citations are not bound to that candidate")
        if not set(item.right_work_refs) <= set(evidence_by_alias[item.right_ref]):
            raise FrameworkError("candidate_comparison_reference_invalid", "Right related-work citations are not bound to that candidate")
        if item.relation == "duplicate":
            left_papers = {evidence_by_alias[item.left_ref][ref] for ref in item.left_work_refs}
            right_papers = {evidence_by_alias[item.right_ref][ref] for ref in item.right_work_refs}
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
    if not is_oversight(packet.get('oversight_protocol')):
        schema['$defs']['Priority']['properties'].pop('contrast_basis', None)
        schema['$defs'].pop('ContrastBasis', None)
    priority = schema["$defs"]["Priority"]
    priority["properties"]["candidate_ref"] = {"enum": aliases}
    priority["allOf"] = []
    if is_oversight(packet.get('oversight_protocol')):
        priority['allOf'].append({
            'if':{'properties':{'novelty_status':{'const':'contrast_supported'}},'required':['novelty_status']},
            'then':{'required':['contrast_basis'], 'properties':{'contrast_basis':{'$ref':'#/$defs/ContrastBasis'}}}})
    evidence = {}
    for card in cards:
        alias = card["candidate_ref"]
        refs = sorted({e["evidence_id"] for e in card.get("evidence", []) if e.get("evidence_id")})
        work = sorted({e["evidence_id"] for e in card.get("evidence", []) if e.get("evidence_id") and e.get("paper_id")})
        evidence[alias] = work
        fields = [f"candidate:{alias}/payload/{field}" for field in ("mechanism", "prediction", "falsifier")
                  if card.get("payload", {}).get(field)]
        priority["allOf"].append({
            "if": {"properties": {"candidate_ref": {"const": alias}}, "required": ["candidate_ref"]},
            "then": {"properties": {
                "evidence_refs": {"items": {"enum": refs} if refs else False},
                "contribution_refs": {"items": {"enum": fields} if fields else False},
            }},
        })
        priority["allOf"].append({
            "if": {"properties": {"candidate_ref": {"const": alias},
                                  "novelty_status": {"enum": ["duplicate", "contrast_supported"]}},
                   "required": ["candidate_ref", "novelty_status"]},
            "then": {"properties": {"evidence_refs": {"minItems": 1, "items": {"enum": work} if work else False},
                                      "contribution_refs": {"minItems": 1}}},
        })
    priority_array = schema["properties"]["priority"]
    priority_array.update(minItems=len(aliases), maxItems=len(aliases), allOf=[
        {"contains": {"additionalProperties": True, "properties": {"candidate_ref": {"const": alias}}, "required": ["candidate_ref"]}}
        for alias in aliases
    ])
    pairs = list(itertools.combinations(sorted(aliases), 2))
    pair = schema["$defs"]["PairComparison"]
    pair["allOf"] = []
    for side in ("left", "right"):
        pair["properties"][side + "_ref"] = {"enum": aliases}
        for alias in aliases:
            pair["allOf"].append({
                "if": {"properties": {side + "_ref": {"const": alias}}, "required": [side + "_ref"]},
                "then": {"properties": {side + "_work_refs": {
                    "items": {"enum": evidence[alias]} if evidence[alias] else False}}},
            })
    pair["allOf"].append({
        "if": {"properties": {"relation": {"const": "duplicate"}}, "required": ["relation"]},
        "then": {"properties": {"left_work_refs": {"minItems": 1}, "right_work_refs": {"minItems": 1}}},
    })
    schema["properties"]["pairings"].update(minItems=len(pairs), maxItems=len(pairs), allOf=[
        {"contains": {"additionalProperties": True, "properties": {"left_ref": {"const": left}, "right_ref": {"const": right}},
                      "required": ["left_ref", "right_ref"]}} for left, right in pairs
    ])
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
                         {e['evidence_id'] for e in cards[alias].get('evidence', []) if e.get('evidence_id')})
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
    with transaction(conn):
        conn.execute("INSERT INTO research_candidate_comparisons VALUES(?,?,?,?,?,?,?,?)",
                     (identity, binding_hash, canonical(binding), canonical(packet),
                      canonical(output.model_dump(mode="json")), canonical(receipt), job_id, receipt["created_at"]))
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
