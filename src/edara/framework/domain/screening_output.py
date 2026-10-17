"""Explicit screening declarations for new model outputs, not stored records."""
from .contracts import FrameworkError


def screening_rules(*, reviewer=False):
    rule = ("Every source screening must explicitly include basis and span_ids. "
        "Use basis='read_spans' with nonempty exact spans actually read from that source. "
        "Use basis='catalog' with span_ids=[] for a metadata-only exclusion (judgment='excluded'). "
        "Do not infer the basis from reason text or treat catalogue metadata as source evidence.")
    if reviewer:
        rule += (" An independent Reviewer may also declare judgment='relevant', basis='catalog', span_ids=[] "
            "only when that source has no available document and material_coverage.dimensions retains an explicit "
            "gap with a concrete needed_fact; this is unresolved relevance, not read or adequate evidence.")
    return rule


def bind_screening_schema(schema, *, reviewer=False):
    screening = schema.get("$defs", {}).get("SourceScreening")
    if screening is None:
        return
    screening["description"] = screening_rules(reviewer=reviewer)
    for name in ("basis", "span_ids"):
        screening["properties"][name].pop("default", None)
        if name not in screening["required"]:
            screening["required"].append(name)
    screening["properties"]["basis"]["description"] = "Explicit evidence basis; never inferred from the screening reason."
    screening["properties"]["span_ids"]["description"] = "Exact actually read source spans for read_spans; an explicit empty array for catalog."
    catalogue = {"basis": {"const": "catalog"}, "span_ids": {"const": [], "maxItems": 0}}
    if not reviewer:
        catalogue["judgment"] = {"const": "excluded"}
    screening["oneOf"] = [
        {"properties": {"basis": {"const": "read_spans"}, "span_ids": {"minItems": 1}}},
        {"properties": catalogue},
    ]


def screening_errors(value, path, *, reviewer=False):
    """Yield independent declaration defects without inventing a basis or spans."""
    if not isinstance(value, (list, tuple)):
        return  # The original domain model handles unrelated container errors.
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            continue
        location = f"{path}.{index}"
        basis, spans = item.get("basis"), item.get("span_ids")
        if basis not in ("read_spans", "catalog"):
            detail = f"{location}.basis: explicitly declare read_spans or catalog"
        elif not isinstance(spans, (list, tuple)):
            detail = f"{location}.span_ids: explicitly declare an array of source spans"
        elif basis == "read_spans" and not spans:
            detail = f"{location}.span_ids: read_spans requires nonempty actual source spans"
        elif basis == "catalog" and spans:
            detail = f"{location}.span_ids: catalog requires an empty array"
        elif basis == "catalog" and not reviewer and item.get("judgment") != "excluded":
            detail = f"{location}.judgment: author catalogue screening only permits excluded"
        else:
            continue
        location = detail.split(":", 1)[0]
        yield {"code": "invalid_source_screening", "message": detail,
               "path": [int(p) if p.isdecimal() else p for p in location.split(".")]}


def validate_screenings(value, path, *, reviewer=False):
    for error in screening_errors(value, path, reviewer=reviewer):
        # Preserve the first admission error and correction identity. Additional
        # errors belong only in supplemental feedback, never format repair.
        raise FrameworkError(error["code"], error["message"])
