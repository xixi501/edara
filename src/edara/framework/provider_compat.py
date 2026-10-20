"""Provider-boundary compatibility normalisation.

These functions normalise *shape* differences from JSON-capable providers
before Pydantic contract validation. They do not change evidence semantics,
admit unsupported claims, or invent IDs. Keeping them in one place prevents
stage-specific patches from drifting apart.
"""
from __future__ import annotations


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
