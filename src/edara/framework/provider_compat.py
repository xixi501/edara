"""Provider-boundary compatibility normalisation.

These functions normalise *shape* differences from JSON-capable providers
before Pydantic contract validation. They do not change evidence semantics,
admit unsupported claims, or invent IDs. Keeping them in one place prevents
stage-specific patches from drifting apart.
"""
from __future__ import annotations

import re


def text(value) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def normalise_atomizer(raw):
    """Make provider null scalars explicit empty strings before validation."""
    if not isinstance(raw, dict):
        return raw
    value = {**raw}
    for key in ("atoms", "statements"):
        items = value.get(key)
        if not isinstance(items, list):
            continue
        clean = []
        for item in items:
            if not isinstance(item, dict):
                continue
            item = {**item}
            for field in ("claim", "mechanism", "effect", "dataset", "metric", "baseline", "result", "quote"):
                if field in item:
                    item[field] = text(item[field])
            for field in ("conditions", "limitations"):
                if field in item:
                    item[field] = [str(x) for x in item[field]] if isinstance(item[field], (list, tuple)) else []
            clean.append(item)
        value[key] = clean
    return value


def _string_list(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return []


def normalise_canonical(raw):
    """Accept provider aliases (mechanism/name/condition) before validation."""
    if not isinstance(raw, dict):
        return raw
    value = {**raw}
    mechanisms = []
    for item in value.get("mechanisms", []) if isinstance(value.get("mechanisms"), list) else []:
        if not isinstance(item, dict):
            continue
        item = {**item}
        item["canonical"] = item.get("canonical") or item.get("mechanism") or item.get("name") or ""
        item["aliases"] = _string_list(item.get("aliases"))
        item["evidence_ids"] = _string_list(item.get("evidence_ids"))
        mechanisms.append(item)
    value["mechanisms"] = mechanisms
    conditions = []
    for item in value.get("conditions", []) if isinstance(value.get("conditions"), list) else []:
        if not isinstance(item, dict):
            continue
        item = {**item}
        item["key"] = item.get("key") or item.get("condition") or item.get("name") or ""
        item["normalized"] = item.get("normalized") or item.get("description") or item["key"]
        item["evidence_ids"] = _string_list(item.get("evidence_ids"))
        conditions.append(item)
    value["conditions"] = conditions
    return value


def normalise_cross(raw):
    """Wrap a provider's scalar conditions before CrossOutput validation."""
    if not isinstance(raw, dict):
        return raw
    value = {**raw}
    edges = []
    for item in value.get("edges", []) if isinstance(value.get("edges"), list) else []:
        if not isinstance(item, dict):
            continue
        item = {**item}
        conditions = item.get("conditions")
        item["conditions"] = [conditions] if isinstance(conditions, str) else _string_list(conditions)
        edges.append(item)
    value["edges"] = edges
    return value


_POLICY_DECISION_FIELDS = frozenset({
    "action", "role", "target", "new_version", "accept_coverage_gap", "budget_microusd",
    "reason", "expected_observation", "mandate_version", "observation_id", "target_version",
    "parent_versions", "family_id", "problem_ids", "evidence_refs", "proposed_change",
    "expected_information_or_resolution", "expected_head", "contract_version",
    "expected_selection_revision", "expected_active_path_revision", "artifact_kind",
    "strategy", "parameters", "transition", "command_protocol", "action_contract_version",
    "input_contract_version", "review_policy_version",
})
_AUDIT_DECISION_FIELDS = frozenset({
    "verdict", "risk", "reason", "required_changes", "prerequisites",
    "output_requirements", "carried_limits", "progress_assessments", "compilation",
})


def _allowed(fields_or_model, raw):
    fields = fields_or_model if isinstance(fields_or_model, (set, frozenset, dict)) else getattr(fields_or_model, "model_fields", {})
    dropped = sorted(set(raw) - set(fields)) if isinstance(raw, dict) else []
    return {key: item for key, item in raw.items() if key in fields}, dropped


def _as_list(value):
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def normalise_policy_decision(raw):
    """Normalise provider shape only; preserve all scientific identities and choices."""
    if not isinstance(raw, dict):
        raise ValueError("PolicyDecision must be a JSON object")
    value, dropped = _allowed(_POLICY_DECISION_FIELDS, raw)
    report = {"kind": "policy_decision", "dropped": dropped, "coerced": []}
    if not isinstance(value.get("parameters"), dict):
        value["parameters"] = {}
        report["coerced"].append("parameters")
    for key in ("parent_versions", "problem_ids", "evidence_refs"):
        if key in value and not isinstance(value[key], list):
            value[key] = _as_list(value[key])
            report["coerced"].append(key)
    if (value.get("action") in {"author_artifact", "review_version"}
            and not value.get("target_version") and value.get("expected_head")):
        value["target_version"] = value["expected_head"]
        report["coerced"].append("target_version")
    if value.get("action") == "author_artifact" and value.get("artifact_kind") == "idea":
        # Idea ancestry belongs in revision lineage, never in stage parents.
        if value.get("parent_versions"):
            value["parent_versions"] = []
            report["coerced"].append("parent_versions")
    if value.get("action") == "request_user_input":
        for key in ("target_version", "expected_head"):
            if value.get(key) is not None:
                value[key] = None
                report["coerced"].append(key)
    return value, report


def normalise_audit_decision(raw):
    """Normalise audit text/list shapes without inventing scientific facts."""
    if not isinstance(raw, dict):
        raise ValueError("AuditDecision must be a JSON object")
    value, dropped = _allowed(_AUDIT_DECISION_FIELDS, raw)
    verdicts = {"approve": "approve", "approved": "approve", "通过": "approve", "同意": "approve", "批准": "approve",
                "reject": "reject", "rejected": "reject", "拒绝": "reject", "驳回": "reject",
                "revise": "revise", "revision": "revise", "修改": "revise", "修订": "revise", "需修改": "revise"}
    risks = {"low": "low", "低": "low", "medium": "medium", "中": "medium", "中等": "medium",
             "high": "high", "高": "high", "高风": "high", "高风险": "high"}
    if isinstance(value.get("verdict"), str):
        value["verdict"] = verdicts.get(value["verdict"].strip().lower(), value["verdict"])
    if isinstance(value.get("risk"), str):
        value["risk"] = risks.get(value["risk"].strip().lower(), value.get("risk"))
    report = {"kind": "audit_decision", "dropped": dropped, "coerced": [], "advisory": []}
    for key in ("output_requirements", "carried_limits"):
        items = value.get(key)
        if isinstance(items, list):
            value[key] = [item if isinstance(item, dict) else {"text": text(item)} for item in items]
            if any(not isinstance(item, dict) for item in items):
                report["coerced"].append(key)
    changes = value.get("required_changes")
    if isinstance(changes, list):
        value["required_changes"] = [item if isinstance(item, str) else text(item.get("text") or item.get("message") or item)
                                     for item in changes]
        if any(not isinstance(item, str) for item in changes):
            report["coerced"].append("required_changes")
    prerequisites = value.get("prerequisites")
    if isinstance(prerequisites, list):
        prefixes = {"eligible": "rv-", "current_version": "rv-",
                    "admitted_evidence": "ev-", "resolved_requirement": "audit-"}
        kept, advisory = [], list(value.get("required_changes") or [])
        for item in prerequisites:
            condition = item.get("condition") if isinstance(item, dict) else None
            reference = item.get("reference") if isinstance(item, dict) else None
            if condition in prefixes and isinstance(reference, str):
                match = re.search(re.escape(prefixes[condition]) + r"[0-9a-f]{16,}", reference)
                if match:
                    kept.append({**item, "reference": match.group(0)})
                    if match.group(0) != reference:
                        report["coerced"].append("prerequisite_reference")
                else:
                    advisory.append(text(item.get("text") or item))
                    report["advisory"].append("prerequisite")
            else:
                advisory.append(text(item.get("text") or item) if isinstance(item, dict) else text(item))
                report["advisory"].append("prerequisite")
        value["prerequisites"] = kept
        value["required_changes"] = advisory
    reason = value.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        value["reason"] = "Audit returned no rationale; required_changes carry the actionable feedback."
        report["coerced"].append("reason")
        reason = value["reason"]
    if isinstance(reason, str) and len(reason) > 2000:
        value["reason"] = reason[:2000]
        report["coerced"].append("reason")
    return value, report
