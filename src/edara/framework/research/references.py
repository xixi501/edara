"""Packet-scoped readable references; scientific material remains unchanged."""
from __future__ import annotations

from copy import deepcopy

from ..domain.contracts import FrameworkError
from .store import digest

PLAN_ROUTING_REFERENCE_FIELDS = ("/repair_routing/blockers/*/conflict_refs/*",)

REVIEW_REFERENCE_FIELDS = (
    "/items/*/evidence_ids/*", "/items/*/artifact_refs/*", "/items/*/evidence_refs/*",
    "/carried_limits/*/evidence_refs/*",
    *PLAN_ROUTING_REFERENCE_FIELDS,
)

def finding_reference_domains(packet, criterion, *, evidence_ids, packet_refs):
    """One reference rule for schema generation and scientific consumption.

    Field citations locate what was judged; they never establish source support.
    None means no positive evidence obligation; an empty set cannot meet one.
    """
    from ..policy.candidate_evidence import check_for
    check = check_for(packet, criterion)
    if check:
        required = set(check['allowed_evidence_ids']) & set(evidence_ids)
        return set(evidence_ids), required
    from .rubrics import staged
    needs_source = criterion == 'grounding' or staged(packet) and criterion == 'rubric:dat-01'
    return set(packet_refs), set(evidence_ids) if needs_source else None


def review_catalog(packet):
    from .reviews import _evidence_ids, _material_path, _citable_value
    material = {key: value for key, value in packet.items() if key != "reference_catalog"}
    tag = digest(material)[:10]
    paths = []
    evidence_ids = _evidence_ids(material)

    def visit(value, path="", parts=None):
        parts = [] if parts is None else parts
        # We already hold the value at this exact path. Do not split/unescape
        # the pointer and traverse the entire packet again for every node.
        if path and ("packet:" + path in evidence_ids or _material_path(parts) and _citable_value(value)):
            paths.append("packet:" + path)
        if isinstance(value, dict):
            for key, child in sorted(value.items()):
                visit(child, path + "/" + key.replace("~", "~0").replace("/", "~1"), [*parts, key])
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, path + "/" + str(index), [*parts, str(index)])

    visit(material)
    result = {}
    for index, reference in enumerate(sorted(evidence_ids), 1):
        result[f"e{index}-{tag}"] = {"kind": "evidence", "reference": reference,
                                      "label": "Admitted evidence " + reference}
    for index, reference in enumerate(sorted(set(paths)), 1):
        result[f"f{index}-{tag}"] = {"kind": "field", "reference": reference,
                                      "label": reference.removeprefix("packet:/").replace("/", " > ")}
    return result


def with_review_catalog(packet):
    result = deepcopy(packet)
    result["reference_catalog"] = review_catalog(packet)
    return result


def reference_aliases(packet):
    catalog = packet.get("reference_catalog")
    if catalog is None:
        return {}
    if catalog != review_catalog(packet):
        raise FrameworkError("review_reference_catalog_invalid", "Reference directory differs from its frozen material")
    return {key: item["reference"] for key, item in catalog.items()}


def project_references(raw, aliases, fields):
    """Only declared reference positions are mapped; reasons and values are untouched."""
    result, changes = deepcopy(raw), []

    def visit(parent, parts, path):
        if not parts:
            return
        keys = list(parent) if isinstance(parent, dict) else list(range(len(parent))) if isinstance(parent, list) else []
        for key in keys:
            if parts[0] != "*" and str(key) != parts[0]:
                continue
            value = parent[key]
            if len(parts) > 1:
                visit(value, parts[1:], [*path, key])
            elif isinstance(value, str) and value in aliases:
                parent[key] = aliases[value]
                changes.append({"rule": "packet_reference", "path": [*path, key],
                                "before": value, "after": aliases[value]})

    for field in fields:
        visit(result, field.strip("/").split("/"), [])
    return result, changes


def normalize_review_output(raw, packet):
    aliases = reference_aliases(packet)
    return project_references(raw, aliases, REVIEW_REFERENCE_FIELDS)[0] if aliases else raw
