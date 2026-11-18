"""Deterministic, domain-agnostic preflight checks over scope-projected research packets.

These checks surface machine-verifiable structural signals (unverified external named
entities, cross-field threshold/falsifier contradictions, and confound-to-arm gaps)
without hardcoding topic vocabulary or replacing independent Review judgment.
"""
from __future__ import annotations

import re
from typing import Any

PROTOCOL = "preflight-audit/v1"

# Strictly hardware/format/generic statistical symbols — never domain datasets or models.
_GENERIC_COMPUTE_TOKENS = frozenset({
    "api", "apis", "ci", "cli", "cpu", "cpus", "flops", "gpu", "gpus",
    "id", "ids", "json", "ram", "rq", "rqs", "sdk", "sha", "sha-256",
    "sql", "tpu", "tpus", "usd", "vram", "yaml",
})

_CAMEL_ENTITY_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9]*(?:[A-Z][a-z0-9]+|[A-Z]{2,}|-[A-Z][A-Za-z0-9]+)[A-Za-z0-9-]*)\b"
)
_ACRONYM_CITE_RE = re.compile(
    r"\b(?:such as|including|like|vs\.?|versus|beyond|than|from|on|baseline[s]?|method[s]?|dataset[s]?)\s+"
    r"([A-Z][A-Z0-9-]{2,9})\b"
)
_OWN_INTRO_RE = re.compile(
    r"(?i)\b(?:we\s+(?:introduce|propose|present|name|call|design|develop)|"
    r"proposed\s+(?:method|framework|system|adapter|approach)\s+)([A-Z][A-Za-z0-9-]{2,})\b"
)
_PAREN_ACRONYM_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9\s-]{3,50}\(([A-Z][A-Za-z0-9-]{2,12})\)")
_HYPHEN_MODIFIER_RE = re.compile(
    r"^(.+?)-(?:style|based|aligned|centric|filtering|only|compatible|hours?|hr|minutes?|min|"
    r"seconds?|level|aware|guided|free|biased|memory|bound|masked|driven|backed)$",
    re.I,
)
_HEDGE_RE = re.compile(
    r"(?i)\b(?:unverified|not verified|cannot be verified|could not verify|absent from supplied|"
    r"not in supplied|not among (?:the )?supplied|external|outside (?:the )?supplied|"
    r"if publicly available|if confirmed|if available|conditional on|contingent on|to-verify|verified before)\b"
)

_PREREG_PROCESS_RE = re.compile(
    r"(?i)(?:\b(?:we\s+(?:use|have|ran|already\s+\w+)|uses?|already|was|were)\b[^.!?\n]{0,40}\bpre-?registered\b"
    r"|\bpre-?registered\b[^.!?\n]{0,40}\b(?:split|cohort|dataset|data|sample|subset|examples?|benchmarks?)\b)"
)
_ALREADY_EXECUTED_RE = re.compile(
    r"(?i)\b(?:we\s+have\s+already|already\s+(?:validated|calibrated|verified|benchmarked|observed|confirmed))\b"
)
_NEGATION_RE = re.compile(
    r"(?i)\b(?:not|no|fails?|fail\s+to|below|less\s+than|under|drop|drops|decrease|decreases|"
    r"worse|inferior|unchanged|null|refute|refutes|falsify|falsifies|negative|neither)\b"
)
_THRESHOLD_RE = re.compile(
    r"(?i)(?:at\s+least|>=|<=|>|<|drop\s+of|gain\s+of|loss\s+of|margin\s+of|improve\w*\s+by)\s*"
    r"([-+]?\d+(?:\.\d+)?)\s*(%|pp|percentage\s+points?|absolute\s+(?:[a-z-]+\s+){0,2}points?|points?|"
    r"units?|score|accuracy|error|rate)(?!\w)"
)
_DESIGN_STOPWORDS = frozenset({
    "alternative", "analysis", "baseline", "baselines", "between", "causal", "check", "compare",
    "comparison", "condition", "conditions", "confound", "confounds", "control", "controlled",
    "design", "difference", "different", "effect", "effects", "ensure", "evaluation",
    "experiment", "explanation", "explanations", "factor", "factors", "group", "groups",
    "hypothesis", "independent", "measure", "measurement", "metric", "metrics", "method",
    "model", "models", "observed", "outcome", "outcomes", "possible", "protocol", "rather",
    "results", "sample", "samples", "should", "study", "system", "testing", "tests",
    "through", "using", "whether", "without",
})


def _collect_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, dict):
        parts: list[str] = []
        for item in value.values():
            parts.extend(_collect_strings(item))
        return parts
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            parts.extend(_collect_strings(item))
        return parts
    return []


def _flatten_prose_fields(
    value: Any,
    prefix: str = "",
    *,
    skip_keys: frozenset[str] = frozenset(),
) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(value, str):
        if value.strip():
            out[prefix] = value.strip()
        return out
    if isinstance(value, dict):
        for key, item in value.items():
            if key in skip_keys:
                continue
            child = f"{prefix}.{key}" if prefix else key
            out.update(_flatten_prose_fields(item, child, skip_keys=skip_keys))
        return out
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            child = f"{prefix}[{index}]"
            out.update(_flatten_prose_fields(item, child, skip_keys=skip_keys))
    return out


_SKIP_PROSE_KEYS = frozenset({
    "title", "gap_id", "operator", "evidence_ids", "mechanism_ids", "rq_ids",
    "proposal_version_id", "mandate_version", "design_contract", "resource_requirements",
    "seeds", "data", "content_hash", "profile_version", "dependencies", "node_id", "kind",
    "max_calls", "exposed_result_ids", "result_informed", "requirement_id",
})


def _unit_family(unit: str) -> str:
    low = unit.lower()
    if "%" in low or "percent" in low or "pp" in low:
        return "percent_or_pp"
    if "point" in low:
        return "points"
    return low


def _threshold_values(text: str) -> dict[str, set[float]]:
    by_unit: dict[str, set[float]] = {}
    for num_s, unit in _THRESHOLD_RE.findall(text or ""):
        try:
            value = float(num_s)
        except ValueError:
            continue
        by_unit.setdefault(_unit_family(unit), set()).add(value)
    return by_unit


def _allowed_corpus(
    *,
    topic: dict | None = None,
    evidence: list | tuple = (),
    materials: list | tuple = (),
    upstream: list | tuple = (),
    requirements: list | tuple = (),
) -> tuple[str, str]:
    chunks: list[str] = []
    for source in (topic, evidence, materials, upstream, requirements):
        if source:
            chunks.extend(_collect_strings(source))
    blob = "\n".join(chunks).lower()
    return blob, blob.replace("-", " ")


def scan_unverified_entities(
    kind: str,
    payload: dict[str, Any],
    *,
    topic: dict | None = None,
    evidence: list | tuple = (),
    materials: list | tuple = (),
    upstream: list | tuple = (),
    requirements: list | tuple = (),
) -> list[dict[str, str]]:
    """List external named systems/datasets absent from the scope-projected admitted packet."""
    if not isinstance(payload, dict):
        return []
    fields = _flatten_prose_fields(payload, skip_keys=_SKIP_PROSE_KEYS)
    if not fields:
        return []

    verified_blob, verified_spaced = _allowed_corpus(
        topic=topic,
        evidence=evidence,
        materials=materials,
        upstream=upstream,
        requirements=requirements,
    )

    own_names: set[str] = set()
    title = payload.get("title")
    if isinstance(title, str) and ":" in title:
        prefix = title.split(":", 1)[0].strip()
        for tok in re.findall(r"[A-Za-z0-9-]+", prefix):
            own_names.add(tok.lower())
    for field, text in fields.items():
        if field.split(".", 1)[0].split("[", 1)[0] in {"mechanism", "idea", "steps", "method", "hypothesis", "objective"}:
            for match in _OWN_INTRO_RE.finditer(text):
                own_names.add(match.group(1).lower())
        for match in _PAREN_ACRONYM_RE.finditer(text):
            own_names.add(match.group(1).lower())

    found: dict[str, dict[str, str]] = {}
    for field, text in fields.items():
        for sent in re.split(r"(?<=[.!?;])\s+|\n+", text):
            clause = sent.strip()
            if not clause or _HEDGE_RE.search(clause):
                continue
            candidates = list(_CAMEL_ENTITY_RE.findall(clause)) + list(_ACRONYM_CITE_RE.findall(clause))
            for ent in candidates:
                mod = _HYPHEN_MODIFIER_RE.match(ent)
                if mod:
                    ent = mod.group(1)
                if "-" in ent:
                    prefix, suffix = ent.split("-", 1)
                    if suffix.islower() and (prefix.lower() in _GENERIC_COMPUTE_TOKENS or prefix.lower() in own_names):
                        ent = prefix
                low = ent.lower().strip("-")
                if len(low) < 3 or low in _GENERIC_COMPUTE_TOKENS or low in own_names:
                    continue
                if re.fullmatch(r"[A-Z]?\d+[A-Za-z0-9-]*", ent):
                    continue
                if low in verified_blob or low.replace("-", " ") in verified_spaced:
                    continue
                if low not in found:
                    found[low] = {"entity": ent, "field": field, "quote": clause[:200]}
    return list(found.values())[:10]


def audit_design_consistency(
    kind: str,
    payload: dict[str, Any],
    *,
    allowed_blob: str = "",
) -> list[dict[str, str]]:
    """Detect unambiguous cross-field contradictions or unattested execution claims."""
    if not isinstance(payload, dict):
        return []
    issues: list[dict[str, str]] = []

    # 1. Degenerate falsifier: positive claim/prediction identical in framing to falsifier without negation.
    if kind == "idea":
        pred = str(payload.get("prediction") or "").strip()
        fal = str(payload.get("falsifier") or "").strip()
        if pred and fal:
            p_toks = set(re.findall(r"[a-z0-9]{3,}", pred.lower()))
            f_toks = set(re.findall(r"[a-z0-9]{3,}", fal.lower()))
            if p_toks and f_toks:
                jaccard = len(p_toks & f_toks) / len(p_toks | f_toks)
                if jaccard >= 0.72 and bool(_NEGATION_RE.search(pred)) == bool(_NEGATION_RE.search(fal)):
                    issues.append({
                        "kind": "degenerate_falsifier",
                        "field": "falsifier",
                        "reason": "prediction and falsifier overlap heavily without opposite polarity.",
                    })

    # 2. Quantitative threshold conflict between primary claim and metric/decision criteria.
    claim_field = "hypothesis" if kind == "experiment_plan" else ("prediction" if kind == "idea" else "")
    claim_text = str(payload.get(claim_field) or "").strip() if claim_field else ""
    if claim_text:
        claim_vals = _threshold_values(claim_text)
        decision_parts: list[str] = []
        if kind == "experiment_plan":
            analysis = payload.get("analysis") or {}
            if isinstance(analysis, dict):
                decision_parts.extend(_collect_strings(analysis.get("interpretation_rules")))
            decision_parts.extend(_collect_strings(payload.get("decision_rules")))
        elif kind == "idea":
            decision_parts.extend(_collect_strings((payload.get("experiment") or {}).get("primary_outcome")))
        decision_blob = "\n".join(decision_parts).strip()
        if claim_vals and decision_blob:
            dec_vals = _threshold_values(decision_blob)
            for unit_fam, c_nums in claim_vals.items():
                d_nums = dec_vals.get(unit_fam)
                if d_nums and c_nums.isdisjoint(d_nums):
                    issues.append({
                        "kind": "threshold_mismatch",
                        "field": claim_field,
                        "reason": (
                            f"Quantitative threshold mismatch between {claim_field} ({sorted(c_nums)}) "
                            f"and decision/outcome rules ({sorted(d_nums)}) for {unit_fam}."
                        ),
                    })
                    break

    # 3. Unattested completed-process assertions (narrowed so prospective rules do not false-fire).
    fields = _flatten_prose_fields(payload, skip_keys=_SKIP_PROSE_KEYS)
    allowed_low = allowed_blob.lower()
    for defect_re in (_PREREG_PROCESS_RE, _ALREADY_EXECUTED_RE):
        if allowed_low and defect_re.search(allowed_low):
            continue
        for field, text in fields.items():
            match = defect_re.search(text)
            if match:
                start = max(0, text.rfind(".", 0, match.start()) + 1)
                end = text.find(".", match.end())
                clause = text[start : (end + 1 if end >= 0 else len(text))].strip()
                issues.append({
                    "kind": "unattested_process_claim",
                    "field": field,
                    "reason": f"Prospective design asserts already completed/attested status: {clause[:200]}",
                })
                break
    return issues


def audit_confound_coverage(kind: str, payload: dict[str, Any]) -> list[dict[str, str]]:
    """Verify declared alternative explanations map into unified operational design fields."""
    if not isinstance(payload, dict):
        return []
    gaps: list[dict[str, str]] = []
    if kind == "experiment_plan":
        alternatives = [str(item).strip() for item in (payload.get("alternative_explanations") or ()) if str(item).strip()]
        purpose = str(payload.get("purpose") or "").strip()
        conditions = payload.get("conditions") or ()
        if purpose in {"exploratory", "confirmatory"} and not alternatives:
            gaps.append({
                "kind": "missing_alternative_explanations",
                "field": "alternative_explanations",
                "reason": f"ExperimentPlan purpose={purpose!r} declares no alternative_explanations to discriminate.",
            })
            return gaps
        operational_parts: list[str] = []
        for key in ("conditions", "protocol", "analysis", "falsification", "decision_rules", "stop_conditions", "validation_independence"):
            operational_parts.extend(_collect_strings(payload.get(key)))
        operational_tokens = {
            tok for tok in re.findall(r"[a-z0-9]{4,}", "\n".join(operational_parts).lower())
            if tok not in _DESIGN_STOPWORDS
        }
        for idx, alt in enumerate(alternatives):
            alt_tokens = {
                tok for tok in re.findall(r"[a-z0-9]{4,}", alt.lower())
                if tok not in _DESIGN_STOPWORDS
            }
            if alt_tokens and operational_tokens.isdisjoint(alt_tokens):
                gaps.append({
                    "kind": "unaddressed_alternative_explanation",
                    "field": f"alternative_explanations[{idx}]",
                    "reason": (
                        "Declared alternative explanation has no matching discriminating condition, "
                        f"protocol step, metric, or falsification criterion: {alt[:160]}"
                    ),
                })
        if purpose in {"exploratory", "confirmatory"} and isinstance(conditions, (list, tuple)) and len(conditions) < 2:
            gaps.append({
                "kind": "insufficient_discriminating_conditions",
                "field": "conditions",
                "reason": "Exploratory/confirmatory plan lists fewer than 2 comparison conditions.",
            })
    return gaps


def audit_artifact_payload(
    kind: str,
    payload: dict[str, Any],
    *,
    topic: dict | None = None,
    evidence: list | tuple = (),
    materials: list | tuple = (),
    upstream: list | tuple = (),
    requirements: list | tuple = (),
) -> dict[str, Any]:
    """Run all deterministic, domain-agnostic preflight checks on a projected artifact."""
    allowed_blob, _ = _allowed_corpus(
        topic=topic,
        evidence=evidence,
        materials=materials,
        upstream=upstream,
        requirements=requirements,
    )
    unverified_entities = scan_unverified_entities(
        kind, payload, topic=topic, evidence=evidence, materials=materials,
        upstream=upstream, requirements=requirements,
    )
    consistency_issues = audit_design_consistency(kind, payload, allowed_blob=allowed_blob)
    confound_gaps = audit_confound_coverage(kind, payload)
    has_findings = bool(unverified_entities or consistency_issues or confound_gaps)
    return {
        "protocol": PROTOCOL,
        "status": "findings" if has_findings else "clear",
        "unverified_entities": unverified_entities,
        "consistency_issues": consistency_issues,
        "confound_gaps": confound_gaps,
    }


def audit_review_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Compute preflight_audit directly from a scope-projected ReviewPacket."""
    target = packet.get("target") or {}
    return audit_artifact_payload(
        str(target.get("kind") or ""),
        target.get("payload") or {},
        topic=packet.get("topic"),
        evidence=packet.get("evidence") or (),
        materials=packet.get("materials") or (),
        upstream=packet.get("upstream") or (),
        requirements=packet.get("requirements") or (),
    )
