"""Read-only structural feedback; never admit or rewrite a review."""
from collections import Counter

from pydantic import ValidationError

from ..domain.proposal import ProposalDraft
from .rules import _path


def data_paths(value, prefix=""):
    """JSON pointers to real fields, including containers and empty arrays."""
    result = []
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, (list, tuple)) else ()
    for key, child in items:
        path = prefix + "/" + str(key).replace("~", "~0").replace("/", "~1")
        result.append(path)
        result.extend(data_paths(child, path))
    return result


def location_exists(record, location):
    parts = _path(location, root_kind=record["kind"])
    value = record["data"]
    if not parts:
        return False
    for part in parts:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, (list, tuple)) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            return False
    return True


def structural_diagnostics(payload, inputs):
    """Inspect independently readable portions even when another field is invalid.

    These diagnostics are informational. Original admission diagnostics alone
    continue to identify the existing correction opportunity.
    """
    errors = []
    try:
        ProposalDraft.model_validate(payload)
    except ValidationError as error:
        errors.extend({"path": list(e["loc"]), "code": e["type"], "message": e["msg"]}
            for e in error.errors(include_input=False, include_context=False, include_url=False))
    if not isinstance(payload, dict):
        return errors
    records = {r["artifact_id"]: r for r in inputs}
    candidates = [r for r in inputs if r["kind"] == "candidate"]

    def report(code, path, message, **detail):
        errors.append(dict(code=code, path=path, message=message, **detail))

    assessment = payload.get("assessment")
    if isinstance(assessment, dict):
        coverage = assessment.get("material_coverage")
        if isinstance(coverage, dict):
            from ..domain.screening_output import screening_errors
            errors.extend(screening_errors(coverage.get("sources"),
                "assessment.material_coverage.sources", reviewer=True))
    if isinstance(assessment, dict) and len(candidates) == 1:
        record = candidates[0]
        if isinstance(assessment.get("candidate_id"), str) and assessment["candidate_id"] != record["artifact_id"]:
            report("version_mismatch", ["assessment", "candidate_id"], "Use the exact assigned candidate version.", expected=record["artifact_id"])
        keys = [u["key"] for u in record["bound_materials"]]
        for field, names, expected, code in (
            ("conditions", ("material_key",), [(k,) for k in keys], "condition_coverage"),
            ("interactions", ("from_key", "to_key"), [(a, b) for a in keys for b in keys if a != b], "interaction_coverage"),
        ):
            values = assessment.get(field)
            if not isinstance(values, list):
                continue
            readable = [(i, tuple(v[n] for n in names)) for i, v in enumerate(values)
                if isinstance(v, dict) and all(isinstance(v.get(n), str) for n in names)]
            actual = [v for _, v in readable]
            extra = [i for i, v in readable if v not in expected]
            duplicates = [list(v) for v, count in Counter(actual).items() if count > 1]
            # Missing keys are only knowable when every item has its identifiers.
            missing = [list(v) for v in expected if v not in actual] if len(readable) == len(values) else None
            if extra or duplicates or missing:
                report(code, ["assessment", field], "Cover the exact assigned keys once; self interactions are not directed pairs.",
                    expected=[list(v) for v in expected], extra_indices=extra, duplicates=duplicates, missing=missing)
        receivers = {u["key"]: u["original_conditions"] for u in record["bound_materials"]}
        interactions = assessment.get("interactions")
        for i, item in enumerate(interactions if isinstance(interactions, list) else ()):
            if not isinstance(item, dict) or not isinstance(item.get("to_key"), str):
                continue
            conditions = item.get("affected_conditions")
            if item["to_key"] in receivers and isinstance(conditions, list) and all(isinstance(v, str) for v in conditions):
                invalid = [v for v in conditions if v not in receivers[item["to_key"]]]
                if invalid:
                    report("unbound_condition", ["assessment", "interactions", i, "affected_conditions"],
                        "Reference only the receiving material's exact original conditions; other concerns belong in findings or obligations.",
                        invalid=invalid, receiver_original_conditions=receivers[item["to_key"]])
            if item.get("judgment") == "no_interaction" and (conditions or item.get("obligation_keys")):
                report("interaction_conflict", ["assessment", "interactions", i],
                    "No-interaction cannot also declare affected conditions or unresolved obligations.")
    for field in ("assessment", "comparison", "review"):
        body = payload.get(field)
        findings = body.get("findings") if isinstance(body, dict) else None
        if not isinstance(findings, list):
            continue
        for i, finding in enumerate(findings):
            if not isinstance(finding, dict) or not isinstance(finding.get("artifact_id"), str):
                continue
            record = records.get(finding["artifact_id"])
            if record is None:
                report("unactionable_review", [field, "findings", i, "artifact_id"], "Finding must identify an assigned delivered object.")
                continue
            locations = finding.get("locations")
            if not isinstance(locations, list):
                continue
            for j, location in enumerate(locations):
                if isinstance(location, str) and not location_exists(record, location):
                    report("unactionable_review", [field, "findings", i, "locations", j],
                        "Location must resolve inside artifact.data; bound_materials is outside that root.",
                        location=location, artifact_id=record["artifact_id"], valid_paths=data_paths(record["data"]))
    return errors
