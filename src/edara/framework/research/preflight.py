"""Deterministic, domain-agnostic preflight checks (preflight-audit/v3).

Merges hard 0-LLM pre-review blocking gates (GPU-hour ceiling, quantitative
falsifiers/decision rules, degenerate Jaccard >= 0.68/0.72 falsifiers, numerical
and polarity threshold consistency, unattested process claims, confound arm
coverage, VRAM/scheduled_calls/independent_unit/dataset_split_id checks,
embedded pilot_probe budget/split/Go-Pivot-Kill gates, tiered budget ledger
checks, and inline admitted-evidence citation grounding) while keeping
unverified named entity scans as non-blocking advisory hints.
"""
from __future__ import annotations

import re
from typing import Any, Literal

LEGACY_PROTOCOL_V2 = "preflight-audit/v2"
PROTOCOL = "preflight-audit/v3"
SUPPORTED_PROTOCOLS = frozenset({LEGACY_PROTOCOL_V2, PROTOCOL})
_INLINE_EVIDENCE_ID_RE = re.compile(r"\b(?:ev|e\d+)-[0-9a-f]{6,64}\b")

# Strictly hardware/format/generic statistical symbols — never domain datasets or models.
_GENERIC_COMPUTE_TOKENS = frozenset({
    "api", "apis", "ci", "cli", "cpu", "cpus", "flops", "gpu", "gpus",
    "id", "ids", "json", "ram", "rq", "rqs", "sdk", "sha", "sha-256",
    "sql", "tpu", "tpus", "usd", "vram", "yaml",
})

_CONTENT_STOPWORDS = frozenset({
    "about", "above", "across", "after", "against", "also", "among", "analysis",
    "because", "before", "below", "between", "both", "cannot", "compare", "compared",
    "condition", "conditions", "control", "controls", "data", "dataset", "datasets",
    "decision", "design", "does", "during", "each", "effect", "evaluation", "experiment",
    "experimental", "from", "have", "into", "less", "metric", "metrics", "method",
    "model", "models", "more", "most", "must", "only", "other", "over", "plan",
    "proposed", "protocol", "result", "results", "rule", "rules", "same", "should",
    "show", "shows", "than", "that", "their", "them", "then", "there", "these",
    "they", "this", "those", "through", "under", "using", "when", "where", "which",
    "while", "with", "within", "without", "would",
})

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
    r"(?i)(?:\b(?:we\s+(?:use|have|ran|already\s+\w+)|uses?|already|was|were)\b[^.!?,;:\n]{0,30}\bpre-?registered\b"
    r"|\bpre-?registered\s+(?:(?!(?:and|or|with|for|of|in|on|at|to|from|that|which|where|when|while)\b)[a-z0-9_-]+\s+){0,3}"
    r"(?:split|cohort|dataset|data|sample|subset|examples?|benchmarks?)\b)"
)
_ALREADY_EXECUTED_RE = re.compile(
    r"(?i)\b(?:we\s+have\s+already|already\s+(?:validated|calibrated|verified|benchmarked|observed|confirmed))\b"
)
_NEGATION_RE = re.compile(
    r"(?i)\b(?:not|no|fails?|fail\s+to|below|less\s+than|under|drop|drops|decrease|decreases|"
    r"worse|inferior|unchanged|null|refute|refutes|falsify|falsifies|negative|neither)\b"
)

_GPU_CEILING_PATTERNS = (
    re.compile(
        r"(?i)(?:<=|≤|at\s+most|within|under|no\s+more\s+than|max(?:imum)?(?:\s+of)?|"
        r"budget(?:\s+of)?|cap(?:ped)?\s+at)\s*(\d+(?:\.\d+)?)\s*gpu[-\s]*hours?\b"
    ),
    re.compile(
        r"(?i)\b(\d+(?:\.\d+)?)\s*gpu[-\s]*hours?\s*(?:ceiling|limit|budget|cap|maximum|max)\b"
    ),
)

_VRAM_CEILING_PATTERNS = (
    re.compile(
        r"(?i)(?:<=|≤|at\s+most|within|under|no\s+more\s+than|max(?:imum)?(?:\s+of)?|cap(?:ped)?\s+at)\s*"
        r"(\d+(?:\.\d+)?)\s*(?:gb|gib)?\s*(?:vram|gpu\s+memory)\b"
    ),
    re.compile(
        r"(?i)\bvram(?:_gb)?\s*(?:<=|≤|<|at\s+most|max(?:imum)?|limit|cap)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:gb|gib)?\b"
    ),
)

_QUANT_RULE_RE = re.compile(
    r"(?i)(?:[<>]=?|≤|≥|±|\bp\s*[<≤=]\s*0?\.\d+"
    r"|\b\d+(?:\.\d+)?\s*(?:%|pp|x|fold|ms|s|sec|seconds?|min|hours?|gb|mb|mib|gib|"
    r"points?|bits?|tokens?|ppl|perplexity|std|sd|se|ci)\b"
    r"|\b(?:at\s+least|at\s+most|exceeds?|below|above|within|less\s+than|greater\s+than|"
    r"drop\s+of|gain\s+of|loss\s+of|margin\s+of|factor\s+of|ratio\s+of)\s+[-+]?\d+(?:\.\d+)?)"
)

_THRESHOLD_RE = re.compile(
    r"(?i)(at\s+least|at\s+most|more\s+than|greater\s+than|less\s+than|equal\w*\s+to|"
    r"exceed\w*|>=|<=|≥|≤|==|>|<|=|below|under|exactly|drop\s+of|gain\s+of|loss\s+of|"
    r"margin\s+of|improve\w*\s+by|increase\w*\s+by)\s*"
    r"([-+]?\d+(?:\.\d+)?)\s*(%|pp|percentage\s+points?|absolute\s+(?:[a-z-]+\s+){0,2}points?|points?|"
    r"units?|score|accuracy|error|rate)(?!\w)"
)

_REFUTE_CLAUSE_RE = re.compile(
    r"(?i)\b(?:refute[sd]?|falsif(?:y|ies|ied)|disconfirm[sd]?|reject\s+(?:the\s+)?hypothesis|reject\s+if)\b"
)
_REJECT_NULL_RE = re.compile(r"(?i)\breject\s+(?:the\s+)?null\b")

_SKIP_PROSE_KEYS = frozenset({
    "title", "gap_id", "operator", "evidence_ids", "mechanism_ids", "rq_ids",
    "proposal_version_id", "mandate_version", "design_contract", "resource_requirements",
    "seeds", "data", "content_hash", "profile_version", "dependencies", "node_id", "kind",
    "max_calls", "exposed_result_ids", "result_informed", "requirement_id", "dataset_split_id",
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


def _content_tokens(text: str) -> set[str]:
    return {
        tok for tok in re.findall(r"[a-z0-9]{4,}", (text or "").lower())
        if tok not in _CONTENT_STOPWORDS
    }


def _unit_family(unit: str) -> str:
    low = unit.lower()
    if "%" in low or "percent" in low or "pp" in low:
        return "percent_or_pp"
    if "point" in low:
        return "points"
    return low


def _operator_polarity(op: str) -> Literal["ge", "le", "eq"]:
    low = " ".join(op.lower().split())
    if low in {">=", "≥", ">", "at least", "more than", "greater than", "gain of"} or low.startswith(("exceed", "improve", "increase")):
        return "ge"
    if low in {"<=", "≤", "<", "at most", "less than", "below", "under", "drop of", "loss of"}:
        return "le"
    return "eq"


def _threshold_values(text: str) -> dict[str, set[tuple[float, Literal["ge", "le", "eq"]]]]:
    by_unit: dict[str, set[tuple[float, Literal["ge", "le", "eq"]]]] = {}
    for op, num_s, unit in _THRESHOLD_RE.findall(text or ""):
        try:
            value = float(num_s)
        except ValueError:
            continue
        by_unit.setdefault(_unit_family(unit), set()).add((value, _operator_polarity(op)))
    return by_unit


def _support_decision_blob(parts: list[str]) -> str:
    kept: list[str] = []
    for part in parts:
        for clause in re.split(r"[;\n]+|(?<=[.!?])\s+", part):
            c = clause.strip()
            if not c:
                continue
            if _REFUTE_CLAUSE_RE.search(c) and not _REJECT_NULL_RE.search(c):
                continue
            kept.append(c)
    return "\n".join(kept).strip()


def _topic_constraint_texts(topic: dict[str, Any] | None) -> list[str]:
    if not isinstance(topic, dict):
        return []
    texts: list[str] = []
    for key in ("user_constraints", "constraints"):
        val = topic.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                if isinstance(item, str):
                    texts.append(item)
                elif isinstance(item, dict) and isinstance(item.get("text"), str):
                    texts.append(item["text"])
        elif isinstance(val, str):
            texts.append(val)
    return texts


def extract_gpu_hour_ceiling(topic: dict[str, Any] | None) -> float | None:
    ceilings: list[float] = []
    for text in _topic_constraint_texts(topic):
        for pat in _GPU_CEILING_PATTERNS:
            for match in pat.finditer(text):
                try:
                    value = float(match.group(1))
                except ValueError:
                    continue
                if value > 0:
                    ceilings.append(value)
    return min(ceilings) if ceilings else None


def _extract_vram_ceiling_gb(topic: dict[str, Any] | None) -> float | None:
    ceilings: list[float] = []
    for text in _topic_constraint_texts(topic):
        for pat in _VRAM_CEILING_PATTERNS:
            for match in pat.finditer(text):
                try:
                    value = float(match.group(1))
                except ValueError:
                    continue
                if value > 0:
                    ceilings.append(value)
    return min(ceilings) if ceilings else None


def _declared_gpu_hours(resource_requirements: Any) -> tuple[float, list[float]]:
    if not isinstance(resource_requirements, dict):
        return 0.0, []
    compute = resource_requirements.get("compute")
    if not isinstance(compute, (list, tuple)):
        return 0.0, []
    entries: list[float] = []
    for item in compute:
        if not isinstance(item, dict):
            continue
        raw = None
        minimum = item.get("minimum")
        if isinstance(minimum, dict) and minimum.get("gpu_hours") is not None:
            raw = minimum.get("gpu_hours")
        elif item.get("gpu_hours") is not None:
            raw = item.get("gpu_hours")
        if raw is not None:
            try:
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if val >= 0:
                entries.append(val)
    return (sum(entries), entries)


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
    """Return non-blocking advisory hints for external named systems/datasets outside admitted corpus."""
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
    strict_quant: bool = True,
) -> list[dict[str, str]]:
    """Detect quantitative, degenerate falsifier, polarity/threshold, and unattested process contradictions."""
    if not isinstance(payload, dict):
        return []
    issues: list[dict[str, str]] = []

    # 1. Degenerate falsifier on Idea (Jaccard >= 0.72 without opposite polarity).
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

    # 2. ExperimentPlan quantitative falsifier & decision_rules + Jaccard >= 0.68 check.
    if kind == "experiment_plan":
        purpose = str(payload.get("purpose") or "").strip()
        falsification = str(payload.get("falsification") or "").strip()
        hypothesis = str(payload.get("hypothesis") or "").strip()
        decision_rules = " ".join(str(r).strip() for r in (payload.get("decision_rules") or ()) if str(r).strip())
        if strict_quant or purpose in {"exploratory", "confirmatory"}:
            if not _QUANT_RULE_RE.search(falsification):
                issues.append({
                    "kind": "quantitative_falsifier",
                    "field": "falsification",
                    "reason": (
                        "ExperimentPlan falsification must specify an explicit quantitative comparator, "
                        "statistical threshold, or measurable bound (e.g., '<= X%', 'p >= 0.05')."
                    ),
                })
            if not _QUANT_RULE_RE.search(decision_rules):
                issues.append({
                    "kind": "quantitative_decision_rules",
                    "field": "decision_rules",
                    "reason": "ExperimentPlan decision_rules must specify explicit quantitative comparators or statistical thresholds.",
                })
        h_toks = _content_tokens(hypothesis)
        f_toks = _content_tokens(falsification)
        if h_toks and f_toks:
            jaccard = len(h_toks & f_toks) / len(h_toks | f_toks)
            if jaccard >= 0.68:
                issues.append({
                    "kind": "degenerate_falsifier",
                    "field": "falsification",
                    "reason": (
                        f"ExperimentPlan falsification overlaps too heavily with hypothesis "
                        f"(content Jaccard={jaccard:.2f} >= 0.68); state distinct failure/null bounds."
                    ),
                })

    # 3. Quantitative threshold + polarity conflict between primary claim and support decision rules.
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
        decision_blob = _support_decision_blob(decision_parts)
        if claim_vals and decision_blob:
            dec_vals = _threshold_values(decision_blob)
            for unit_fam, c_pairs in claim_vals.items():
                d_pairs = dec_vals.get(unit_fam)
                if not d_pairs:
                    continue
                c_nums = {val for val, _ in c_pairs}
                d_nums = {val for val, _ in d_pairs}
                if c_nums.isdisjoint(d_nums):
                    issues.append({
                        "kind": "threshold_mismatch",
                        "field": claim_field,
                        "reason": (
                            f"Quantitative threshold mismatch between {claim_field} ({sorted(c_nums)}) "
                            f"and decision/outcome rules ({sorted(d_nums)}) for {unit_fam}."
                        ),
                    })
                    break
                shared_nums = c_nums & d_nums
                c_pols = {pol for val, pol in c_pairs if val in shared_nums}
                d_pols = {pol for val, pol in d_pairs if val in shared_nums}
                if (("ge" in c_pols and "le" in d_pols) or ("le" in c_pols and "ge" in d_pols)) and not (c_pols & d_pols):
                    issues.append({
                        "kind": "threshold_mismatch",
                        "field": claim_field,
                        "reason": (
                            f"Contradictory threshold polarity between {claim_field} ({sorted(c_pairs)}) "
                            f"and decision/outcome rules ({sorted(d_pairs)}) for {unit_fam}."
                        ),
                    })
                    break

    # 4. Unattested completed-process assertions.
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


def audit_gpu_hour_budget(
    kind: str,
    payload: dict[str, Any],
    *,
    topic: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    if kind != "experiment_plan" or not isinstance(payload, dict):
        return []
    ceiling = extract_gpu_hour_ceiling(topic)
    if ceiling is None:
        return []
    total_gpu_h, entries = _declared_gpu_hours(payload.get("resource_requirements"))
    if any(val > ceiling for val in entries) or total_gpu_h > ceiling:
        return [{
            "kind": "gpu_hour_ceiling",
            "field": "resource_requirements",
            "reason": (
                f"Declared resource_requirements compute GPU-hours (total={total_gpu_h}, entries={entries}) "
                f"exceed explicit user ceiling of {ceiling} GPU-hours."
            ),
        }]
    return []


def vram_and_sample_size_check(
    kind: str,
    payload: dict[str, Any],
    *,
    topic: dict[str, Any] | None = None,
    experimental_materials: dict[str, Any] | None = None,
    require_dataset_split_id: bool = True,
) -> list[dict[str, str]]:
    """Verify scheduled_calls vs max_calls, VRAM fit, independent_unit consistency, and dataset_split_id."""
    if kind != "experiment_plan" or not isinstance(payload, dict):
        return []
    issues: list[dict[str, str]] = []

    units = payload.get("units") or ()
    conditions = payload.get("conditions") or ()
    seeds = payload.get("seeds") or ()
    scheduled_calls = len(units) * len(conditions) * max(1, len(seeds))

    # 1. max_calls >= scheduled_calls on bound model nodes and model_api specs
    for idx, node in enumerate(payload.get("protocol") or ()):
        if isinstance(node, dict) and node.get("kind") == "model":
            max_calls = node.get("max_calls")
            if isinstance(max_calls, int) and max_calls > 0 and max_calls < scheduled_calls:
                issues.append({
                    "kind": "insufficient_model_max_calls",
                    "field": f"protocol[{idx}].max_calls",
                    "reason": (
                        f"Model node {node.get('node_id', idx)!r} max_calls ({max_calls}) is below "
                        f"scheduled_calls ({scheduled_calls})."
                    ),
                })

    res_req = payload.get("resource_requirements") or {}
    if isinstance(res_req, dict):
        for group_key in ("model_api", "models"):
            for idx, entry in enumerate(res_req.get(group_key) or ()):
                if not isinstance(entry, dict):
                    continue
                minimum = entry.get("minimum") if isinstance(entry.get("minimum"), dict) else {}
                mc = minimum.get("max_calls", entry.get("max_calls"))
                if isinstance(mc, (int, float)) and mc > 0 and mc < scheduled_calls:
                    issues.append({
                        "kind": "insufficient_model_max_calls",
                        "field": f"resource_requirements.{group_key}[{idx}].max_calls",
                        "reason": f"Declared model max_calls ({mc}) is below scheduled_calls ({scheduled_calls}).",
                    })

        # 2. VRAM fit checks against declared compute minimum specs / topic / inventory
        compute_entries = [c for c in (res_req.get("compute") or ()) if isinstance(c, dict)]
        compute_vram_totals: list[float] = []
        vram_ceiling = _extract_vram_ceiling_gb(topic)
        inv_entries = ((experimental_materials or {}).get("resource_inventory") or {}).get("entries") or ()
        inv_by_id = {e.get("id"): e for e in inv_entries if isinstance(e, dict) and e.get("id")}

        for idx, comp in enumerate(compute_entries):
            minimum = comp.get("minimum") if isinstance(comp.get("minimum"), dict) else {}
            raw_vram = minimum.get("vram_gb", comp.get("vram_gb"))
            if raw_vram is None:
                continue
            try:
                vram_gb = float(raw_vram)
            except (TypeError, ValueError):
                continue
            if vram_gb <= 0:
                issues.append({
                    "kind": "invalid_vram_spec",
                    "field": f"resource_requirements.compute[{idx}].minimum.vram_gb",
                    "reason": "Declared compute vram_gb must be positive.",
                })
                continue
            gpus = minimum.get("gpus", comp.get("count", 1))
            try:
                gpu_mult = max(1.0, float(gpus))
            except (TypeError, ValueError):
                gpu_mult = 1.0
            compute_vram_totals.append(vram_gb * gpu_mult)
            if vram_ceiling is not None and vram_gb > vram_ceiling:
                issues.append({
                    "kind": "vram_budget_exceeded",
                    "field": f"resource_requirements.compute[{idx}].minimum.vram_gb",
                    "reason": f"Declared compute vram_gb ({vram_gb}) exceeds topic ceiling ({vram_ceiling} GB).",
                })
            cands = [cid for cid in (comp.get("candidate_ids") or ()) if cid in inv_by_id]
            if cands:
                cand_vrams = [
                    float((inv_by_id[cid].get("capabilities") or {}).get("vram_gb", inv_by_id[cid].get("vram_gb")))
                    for cid in cands
                    if (inv_by_id[cid].get("capabilities") or {}).get("vram_gb", inv_by_id[cid].get("vram_gb")) is not None
                ]
                if cand_vrams and all(cv < vram_gb for cv in cand_vrams):
                    issues.append({
                        "kind": "vram_budget_exceeded",
                        "field": f"resource_requirements.compute[{idx}].minimum.vram_gb",
                        "reason": f"Requested compute vram_gb ({vram_gb}) exceeds all candidate inventory specs ({cand_vrams}).",
                    })

        if compute_vram_totals:
            max_available_vram = max(compute_vram_totals)
            for group_key in ("model_api", "models"):
                for idx, entry in enumerate(res_req.get(group_key) or ()):
                    if not isinstance(entry, dict):
                        continue
                    minimum = entry.get("minimum") if isinstance(entry.get("minimum"), dict) else {}
                    req_vram = minimum.get("vram_gb", entry.get("vram_gb"))
                    if req_vram is None:
                        continue
                    try:
                        req_val = float(req_vram)
                    except (TypeError, ValueError):
                        continue
                    if req_val > max_available_vram:
                        issues.append({
                            "kind": "vram_budget_exceeded",
                            "field": f"resource_requirements.{group_key}[{idx}].vram_gb",
                            "reason": (
                                f"Required model VRAM ({req_val} GB) exceeds declared compute minimum capacity "
                                f"({max_available_vram} GB)."
                            ),
                        })

    # 3. independent_unit consistency
    analysis = payload.get("analysis") or {}
    plan_unit = str(payload.get("independent_unit") or "").strip()
    analysis_unit = str(analysis.get("independent_unit") or "").strip() if isinstance(analysis, dict) else ""
    if plan_unit and analysis_unit and plan_unit != analysis_unit:
        issues.append({
            "kind": "independent_unit_mismatch",
            "field": "analysis.independent_unit",
            "reason": f"ExperimentPlan independent_unit ({plan_unit!r}) does not match analysis.independent_unit ({analysis_unit!r}).",
        })

    # 4. Explicit non-empty dataset_split_id
    if require_dataset_split_id or "dataset_split_id" in payload:
        split_id = payload.get("dataset_split_id")
        if not isinstance(split_id, str) or not split_id.strip():
            issues.append({
                "kind": "missing_dataset_split_id",
                "field": "dataset_split_id",
                "reason": "ExperimentPlan must declare an explicit non-empty dataset_split_id for anti-leakage tracking.",
            })

    return issues


def audit_pilot_probe(
    kind: str,
    payload: dict[str, Any],
    *,
    topic: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Enforce bounded upfront pilot_probe non-substitutability, split isolation, budget cap, and Go/Pivot/Kill gates."""
    if kind != "experiment_plan" or not isinstance(payload, dict):
        return []
    pilot = payload.get("pilot_probe")
    if not isinstance(pilot, dict):
        return []
    issues: list[dict[str, str]] = []

    if str(payload.get("purpose") or "").strip() != "confirmatory":
        issues.append({
            "kind": "pilot_substitutes_confirmatory",
            "field": "pilot_probe",
            "reason": "Embedded pilot_probe requires purpose='confirmatory'; a pilot cannot substitute for the main test.",
        })

    pilot_split = str(pilot.get("pilot_split_id") or "").strip()
    main_split = str(payload.get("dataset_split_id") or "").strip()
    if not pilot_split:
        issues.append({
            "kind": "pilot_split_leakage",
            "field": "pilot_probe.pilot_split_id",
            "reason": "pilot_probe must declare an explicit non-empty pilot_split_id.",
        })
    elif main_split and pilot_split.lower() == main_split.lower():
        issues.append({
            "kind": "pilot_split_leakage",
            "field": "pilot_probe.pilot_split_id",
            "reason": (
                f"pilot_probe.pilot_split_id ({pilot_split!r}) must be strictly disjoint from "
                f"confirmatory dataset_split_id ({main_split!r})."
            ),
        })

    total_gpu_h, _ = _declared_gpu_hours(payload.get("resource_requirements"))
    ceiling = extract_gpu_hour_ceiling(topic)
    try:
        pilot_gpu_h = float(pilot.get("pilot_gpu_hours", 0.0))
    except (TypeError, ValueError):
        pilot_gpu_h = -1.0
    try:
        share_pct = float(pilot.get("budget_share_pct", 0.0))
    except (TypeError, ValueError):
        share_pct = -1.0

    if pilot_gpu_h <= 0:
        issues.append({
            "kind": "pilot_budget_share_exceeded",
            "field": "pilot_probe.pilot_gpu_hours",
            "reason": "pilot_probe.pilot_gpu_hours must be positive.",
        })
    if share_pct <= 0 or share_pct > 20.0 + 1e-6:
        issues.append({
            "kind": "pilot_budget_share_exceeded",
            "field": "pilot_probe.budget_share_pct",
            "reason": f"pilot_probe.budget_share_pct ({share_pct}) must be within (0, 20.0].",
        })
    if total_gpu_h > 0 and pilot_gpu_h > 0.20 * total_gpu_h + 1e-6:
        issues.append({
            "kind": "pilot_budget_share_exceeded",
            "field": "pilot_probe.pilot_gpu_hours",
            "reason": (
                f"pilot_probe.pilot_gpu_hours ({pilot_gpu_h}) exceeds 20% of declared total compute "
                f"({total_gpu_h} GPU-hours)."
            ),
        })
    if ceiling is not None and pilot_gpu_h > 0.20 * ceiling + 1e-6:
        issues.append({
            "kind": "pilot_budget_share_exceeded",
            "field": "pilot_probe.pilot_gpu_hours",
            "reason": (
                f"pilot_probe.pilot_gpu_hours ({pilot_gpu_h}) exceeds 20% of user GPU-hour ceiling ({ceiling})."
            ),
        })

    for gate_field in ("go_criterion", "pivot_criterion", "kill_criterion"):
        gate_text = str(pilot.get(gate_field) or "").strip()
        if not gate_text or not _QUANT_RULE_RE.search(gate_text):
            issues.append({
                "kind": "pilot_non_quantitative_gate",
                "field": f"pilot_probe.{gate_field}",
                "reason": (
                    f"pilot_probe.{gate_field} must define an explicit quantitative comparator or measurable bound."
                ),
            })

    go_text = str(pilot.get("go_criterion") or "").strip()
    kill_text = str(pilot.get("kill_criterion") or "").strip()
    g_toks = _content_tokens(go_text)
    k_toks = _content_tokens(kill_text)
    if g_toks and k_toks:
        jaccard = len(g_toks & k_toks) / len(g_toks | k_toks)
        if jaccard >= 0.68 and bool(_NEGATION_RE.search(go_text)) == bool(_NEGATION_RE.search(kill_text)):
            issues.append({
                "kind": "pilot_non_quantitative_gate",
                "field": "pilot_probe.kill_criterion",
                "reason": (
                    f"pilot_probe.go_criterion and kill_criterion overlap degenerately "
                    f"(Jaccard={jaccard:.2f} >= 0.68 without opposite polarity)."
                ),
            })

    return issues


def audit_tiered_budget(
    kind: str,
    payload: dict[str, Any],
    *,
    topic: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Verify 3-tier GPU-hour budget ledger (pilot + core decisive test + optional extended ablations)."""
    if kind != "experiment_plan" or not isinstance(payload, dict):
        return []
    tiers = payload.get("execution_tiers")
    if not isinstance(tiers, dict):
        return []
    issues: list[dict[str, str]] = []

    core = tiers.get("core_decisive_test")
    ext = tiers.get("extended_ablations")
    pilot = payload.get("pilot_probe")

    if not isinstance(core, dict):
        return [{
            "kind": "core_tier_missing",
            "field": "execution_tiers.core_decisive_test",
            "reason": "execution_tiers must declare core_decisive_test.",
        }]

    core_conds = core.get("condition_ids") or ()
    if isinstance(core_conds, (list, tuple)):
        if len(core_conds) < 2:
            issues.append({
                "kind": "core_insufficient_conditions",
                "field": "execution_tiers.core_decisive_test.condition_ids",
                "reason": "core_decisive_test must include at least 2 discriminating conditions.",
            })
        elif len(core_conds) > 4:
            issues.append({
                "kind": "core_too_many_conditions",
                "field": "execution_tiers.core_decisive_test.condition_ids",
                "reason": (
                    f"core_decisive_test has {len(core_conds)} conditions (recommended 2-4 crisp decisive arms); "
                    "move secondary ablations, hyperparameter sweeps, or cross-dataset variants into "
                    "execution_tiers.extended_ablations."
                ),
            })

    try:
        core_gpu_h = float(core.get("gpu_hours", 0.0))
    except (TypeError, ValueError):
        core_gpu_h = -1.0
    try:
        ext_gpu_h = float(ext.get("gpu_hours", 0.0)) if isinstance(ext, dict) else 0.0
    except (TypeError, ValueError):
        ext_gpu_h = -1.0
    try:
        pilot_gpu_h = float(pilot.get("pilot_gpu_hours", 0.0)) if isinstance(pilot, dict) else 0.0
    except (TypeError, ValueError):
        pilot_gpu_h = 0.0

    if core_gpu_h < 0 or ext_gpu_h < 0:
        issues.append({
            "kind": "tiered_budget_invalid",
            "field": "execution_tiers",
            "reason": "Tier gpu_hours must be non-negative numbers.",
        })
        return issues

    tier_sum = pilot_gpu_h + core_gpu_h + ext_gpu_h
    total_gpu_h, _ = _declared_gpu_hours(payload.get("resource_requirements"))
    ceiling = extract_gpu_hour_ceiling(topic)

    if total_gpu_h > 0 and tier_sum > total_gpu_h + 1e-6:
        issues.append({
            "kind": "tiered_budget_exceeds_declared",
            "field": "execution_tiers",
            "reason": (
                f"Sum of tiered compute budgets (pilot={pilot_gpu_h} + core={core_gpu_h} + extended={ext_gpu_h} "
                f"= {tier_sum}) exceeds declared resource_requirements total ({total_gpu_h} GPU-hours)."
            ),
        })
    if ceiling is not None and tier_sum > ceiling + 1e-6:
        issues.append({
            "kind": "tiered_budget_exceeds_ceiling",
            "field": "execution_tiers",
            "reason": (
                f"Sum of tiered compute budgets ({tier_sum} GPU-hours) exceeds user ceiling ({ceiling} GPU-hours)."
            ),
        })
    if isinstance(ext, dict) and total_gpu_h > 0 and core_gpu_h > 0.65 * total_gpu_h + 1e-6:
        issues.append({
            "kind": "core_budget_share_exceeded",
            "field": "execution_tiers.core_decisive_test.gpu_hours",
            "reason": (
                f"core_decisive_test gpu_hours ({core_gpu_h}) exceeds 65% of declared total compute "
                f"({total_gpu_h} GPU-hours) while extended_ablations are present; keep core test focused."
            ),
        })
    return issues


def audit_inline_citations(
    kind: str,
    payload: dict[str, Any],
    *,
    evidence: list | tuple = (),
    enforce_min_citations: bool = False,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Verify zero hallucinated inline ev-... markers and minimum cross-paper attribution when enforced."""
    if not isinstance(payload, dict):
        return [], {"cited_evidence_ids": [], "cited_paper_ids": [], "admitted_paper_count": 0}

    admitted_ids: set[str] = set()
    ev_to_paper: dict[str, str] = {}
    admitted_papers: set[str] = set()
    for item in evidence or ():
        if isinstance(item, dict):
            eid = str(item.get("evidence_id") or "").strip()
            pid = str(item.get("paper_id") or "").strip()
            if eid:
                admitted_ids.add(eid)
                if pid:
                    ev_to_paper[eid] = pid
                    admitted_papers.add(pid)
        elif isinstance(item, str) and item.strip():
            admitted_ids.add(item.strip())

    fields = _flatten_prose_fields(payload, skip_keys=_SKIP_PROSE_KEYS)
    prose_blob = "\n".join(fields.values())
    found_ev_tokens = sorted(set(_INLINE_EVIDENCE_ID_RE.findall(prose_blob)))

    issues: list[dict[str, str]] = []
    unknown_ids: list[str] = []
    valid_cited: list[str] = []
    if admitted_ids:
        for tok in found_ev_tokens:
            if tok in admitted_ids:
                valid_cited.append(tok)
            else:
                unknown_ids.append(tok)
        if unknown_ids:
            issues.append({
                "kind": "unknown_inline_evidence_id",
                "field": kind,
                "reason": (
                    f"Prose cites unverified evidence IDs absent from admitted_evidence: {unknown_ids[:5]}"
                ),
            })
    else:
        valid_cited = list(found_ev_tokens)

    cited_papers = sorted({ev_to_paper[eid] for eid in valid_cited if eid in ev_to_paper})
    low_citation_advisory: list[dict[str, str]] = []
    if (
        kind in {"method", "proposal"}
        and len(admitted_papers) >= 2
        and len(cited_papers) < 2
    ):
        low_item = {
            "kind": "low_inline_citation_grounding",
            "field": kind,
            "reason": (
                f"{kind} prose cites inline admitted evidence from only {len(cited_papers)} distinct paper(s) "
                f"out of {len(admitted_papers)} admitted papers; name prior works in third person with "
                "inline (ev-...) markers from at least 2 distinct admitted papers."
            ),
        }
        if enforce_min_citations:
            issues.append(low_item)
        else:
            low_citation_advisory.append(low_item)

    summary = {
        "cited_evidence_ids": valid_cited,
        "unknown_evidence_ids": unknown_ids,
        "cited_paper_ids": cited_papers,
        "admitted_paper_count": len(admitted_papers),
        "advisory_issues": low_citation_advisory,
    }
    return issues, summary


def audit_artifact_payload(
    kind: str,
    payload: dict[str, Any],
    *,
    topic: dict | None = None,
    evidence: list | tuple = (),
    materials: list | tuple = (),
    upstream: list | tuple = (),
    requirements: list | tuple = (),
    experimental_materials: dict[str, Any] | None = None,
    strict_legacy_feasibility: bool = True,
    require_dataset_split_id: bool = False,
    enforce_inline_citations: bool = False,
) -> dict[str, Any]:
    """Run all deterministic 0-LLM preflight checks on a projected artifact."""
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
    consistency_issues = audit_design_consistency(
        kind, payload, allowed_blob=allowed_blob, strict_quant=strict_legacy_feasibility,
    )
    confound_gaps = audit_confound_coverage(kind, payload)
    gpu_issues = audit_gpu_hour_budget(kind, payload, topic=topic)
    resource_checks = vram_and_sample_size_check(
        kind,
        payload,
        topic=topic,
        experimental_materials=experimental_materials,
        require_dataset_split_id=require_dataset_split_id,
    )
    pilot_issues = audit_pilot_probe(kind, payload, topic=topic)
    tiered_budget_issues = audit_tiered_budget(kind, payload, topic=topic)
    inline_citation_issues, inline_citation_summary = audit_inline_citations(
        kind, payload, evidence=evidence, enforce_min_citations=enforce_inline_citations,
    )
    blocking_issues = [
        *gpu_issues,
        *consistency_issues,
        *confound_gaps,
        *resource_checks,
        *pilot_issues,
        *tiered_budget_issues,
        *inline_citation_issues,
    ]
    advisory_hints = [
        *unverified_entities,
        *(inline_citation_summary.get("advisory_issues") or ()),
    ]
    status = "blocked" if blocking_issues else ("advisory" if advisory_hints else "clear")
    return {
        "protocol": PROTOCOL,
        "status": status,
        "blocking_issues": blocking_issues,
        "advisory_hints": advisory_hints,
        "unverified_entities": unverified_entities,
        "consistency_issues": consistency_issues,
        "confound_gaps": confound_gaps,
        "resource_checks": resource_checks,
        "pilot_issues": pilot_issues,
        "tiered_budget_issues": tiered_budget_issues,
        "inline_citation_issues": inline_citation_issues,
        "inline_citation_summary": inline_citation_summary,
    }


run_preflight_audit = audit_artifact_payload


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
        experimental_materials=packet.get("experimental_materials"),
    )


def validate_preflight_v2(
    kind: str,
    payload: dict[str, Any],
    packet: dict[str, Any] | None = None,
    *,
    raise_on_block: bool = True,
    strict_legacy_feasibility: bool = True,
    require_dataset_split_id: bool = True,
    enforce_inline_citations: bool = False,
) -> dict[str, Any]:
    """Enforce preflight-audit/v3 deterministic blocking gates on an authored payload."""
    from ..domain.contracts import FrameworkError

    pkt = packet or {}
    report = audit_artifact_payload(
        kind,
        payload,
        topic=pkt.get("topic"),
        evidence=pkt.get("evidence") or (),
        materials=pkt.get("materials") or (),
        upstream=pkt.get("upstream") or (),
        requirements=pkt.get("plan_requirements") or pkt.get("requirements") or (),
        experimental_materials=pkt.get("experimental_materials"),
        strict_legacy_feasibility=strict_legacy_feasibility,
        require_dataset_split_id=require_dataset_split_id,
        enforce_inline_citations=enforce_inline_citations,
    )
    blocking = report["blocking_issues"]
    if raise_on_block and blocking:
        first = blocking[0]
        error = FrameworkError("preflight_blocked", first["reason"])
        error.diagnostics = {
            "protocol": PROTOCOL,
            "classification": "preflight_gate",
            "blocking_issues": blocking,
            "advisory_hints": report["advisory_hints"],
            "failures": [
                {
                    "kind": item["kind"],
                    "field_path": item.get("field") or kind,
                    "reason": item["reason"],
                }
                for item in blocking
            ],
        }
        raise error
    return report


validate_preflight_v3 = validate_preflight_v2
