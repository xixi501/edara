"""Mechanical report provenance checks; semantic acceptance belongs to Reviewer."""
from __future__ import annotations

import math
import re
import hashlib

from ..domain.contracts import FrameworkError
from ..domain.reporting import ReportContent, ReportFinding, ReportReview, ReportSnapshot, ResearchClaim, ClaimBinding
from ..storage.blobs import canonical


_QUANTITY = re.compile(r"\{\{quantity:([^{}]+)\}\}")
_NUMBER = re.compile(r"\d|∞")
_DESIGN = {"candidate", "hypothesis", "method", "plan", "proposal", "proposal_manifest"}
_OBSERVATION = {"experiment_result", "analysis_result", "result_review"}


def persisted_claims(snapshot, report_id, content):
    """Program identities bind author short keys to exact immutable evidence."""
    if content is None: return [], []
    bases = {basis.key: basis for basis in snapshot.basis}
    claims, bindings = [], []
    for draft in content.claims:
        identity = "claim-" + hashlib.sha256(canonical([snapshot.run_id, report_id, draft.key])).hexdigest()[:24]
        claims.append(ResearchClaim(**draft.model_dump(), claim_id=identity, run_id=snapshot.run_id,
            report_id=report_id).model_dump(mode="json"))
        for key in draft.basis_keys:
            basis = bases[key]
            bindings.append(ClaimBinding(claim_id=identity, basis_key=key, object_id=basis.object_id,
                content_hash=basis.content_hash, relation=draft.relation).model_dump(mode="json"))
    return claims, bindings


def _require(condition, message, code="report_binding"):
    if not condition:
        raise FrameworkError(code, message)


def _unique(values, label):
    result = set(values)
    _require(len(values) == len(result), f"Duplicate {label}")
    return result


def _catalog(snapshot, actual_read_keys):
    keys = _unique([basis.key for basis in snapshot.basis], "snapshot basis key")
    targets = _unique(snapshot.target_ids, "snapshot target")
    _unique([item.key for item in snapshot.disclosures], "snapshot disclosure")
    _require(all(basis.target_id in targets for basis in snapshot.basis), "Basis belongs to another snapshot target")
    _require(all(item.target_id in targets for item in snapshot.disclosures), "Disclosure belongs to another snapshot target")
    reads = _unique(actual_read_keys, "actual basis read")
    _require(reads <= keys, "Actual read set contains a basis outside the snapshot")
    return {basis.key: basis for basis in snapshot.basis}, reads


def _read_bases(keys, catalog, reads):
    unique = _unique(keys, "claim or review basis")
    _require(unique <= set(catalog), "Referenced basis is outside the snapshot")
    _require(unique <= reads, "Referenced basis was not actually read")
    return [catalog[key] for key in keys]


def _quantity(key, catalog, reads):
    _require(key in catalog and key in reads, "Quantity is outside the snapshot or was not actually read")
    basis = catalog[key]
    _require(basis.kind == "quantity", "A quantity token or table must reference a quantity basis")
    value = basis.data.get("value")
    _require(type(value) in {int, float}, "A reported quantity requires a numeric value")
    _require(type(value) is int or math.isfinite(value), "A reported quantity must be finite")
    return basis


def _text_quantities(text, basis_keys, catalog, reads):
    for key in _QUANTITY.findall(text):
        _require(key in basis_keys, "A text quantity is missing from its claim's bound bases")
        _quantity(key, catalog, reads)
    remaining = _QUANTITY.sub("", text)
    _require("{{" not in remaining and "}}" not in remaining, "Malformed or unsupported report placeholder")
    _require(not _NUMBER.search(remaining), "Scientific numbers in claim text require quantity tokens")


def _source_location(basis, run_id):
    data, ref = basis.data, basis.data.get("ref", {})
    _require(isinstance(ref, dict), "Source reference lacks a precise location")
    source = data.get("source", {})
    _require(isinstance(source, dict) and bool(source.get("source_id")), "Source reference lacks its source identity")
    document = data.get("document_id", ref.get("document_id"))
    span = data.get("span_id", ref.get("span_id"))
    page = data.get("page", ref.get("page"))
    _require(bool(document) and bool(span) and span == basis.object_id, "Source reference does not identify its exact document and span")
    _require(type(page) is int and page >= 1, "Source reference lacks a valid page")
    _require(ref.get("run_id") == run_id and ref.get("document_id") == document and ref.get("span_id") == span,
             "Source reference belongs to another run or document revision")
    _require(ref.get("page") == page and type(ref.get("start")) is int and type(ref.get("end")) is int
             and 0 <= ref["start"] < ref["end"], "Source reference lacks a precise text interval")
    _require(isinstance(data.get("text"), str) and bool(data["text"]), "Source reference lacks actual source text")


def _conditions(bases):
    values = set()
    for basis in bases:
        fields = [basis.data.get("conditions", [])]
        content = basis.data.get("content", {})
        if isinstance(content, dict):
            fields.extend((content.get("conditions", []), content.get("scope", [])))
        for field in fields:
            for value in field if isinstance(field, (list, tuple)) else [field]:
                if isinstance(value, str):
                    values.add(value)
    return values


def validate_content(snapshot: ReportSnapshot, content: ReportContent, actual_read_keys: tuple) -> None:
    """Check exact references, data types, reading and structural completeness.

    This function does not decide whether a passage supports a paraphrase. It
    also cannot authenticate an author/reviewer identity; storage owns that gate.
    """
    catalog, reads = _catalog(snapshot, actual_read_keys)
    claims = _unique([claim.key for claim in content.claims], "claim key")
    blocks = _unique([entry.key for entry in (*content.sections, *content.tables)], "report block")
    _require(not blocks & {"title", "abstract"}, "Report block key collides with required title or abstract")
    abstract = _unique(content.abstract_claim_keys, "abstract claim")
    sections = set()
    for section in content.sections:
        sections |= _unique(section.claim_keys, "section claim")
    _require(abstract <= claims and sections <= claims and abstract | sections == claims,
             "Every report claim must occur in a valid abstract or section")
    _require(_unique(content.disclosure_keys, "report disclosure") == {item.key for item in snapshot.disclosures},
             "Report must retain the complete snapshot disclosure set", "report_coverage")
    for claim in content.claims:
        bases = _read_bases(claim.basis_keys, catalog, reads)
        _text_quantities(claim.text, claim.basis_keys, catalog, reads)
        _text_quantities(claim.uncertainty, claim.basis_keys, catalog, reads)
        bound_conditions = _conditions(bases)
        _require(all(not _NUMBER.search(condition) or condition in bound_conditions for condition in claim.conditions),
                 "A numeric condition must be copied exactly from its bound source or design")
        spans = [basis for basis in bases if basis.kind == "span"]
        for span in spans:
            _source_location(span, snapshot.run_id)
        artifact_kinds = {basis.data.get("kind") for basis in bases if basis.kind == "artifact"}
        if claim.kind == "literature":
            _require(bool(spans), "A literature claim must cite an exact source span")
        elif claim.kind == "hypothesis":
            _require(bool(artifact_kinds & _DESIGN), "A hypothesis must bind its design artifact")
        elif claim.kind == "observation":
            _require(any(basis.kind == "quantity" for basis in bases) or bool(artifact_kinds & _OBSERVATION),
                     "An observation must bind an experiment result, analysis or measured quantity; plans are not results")
        if claim.quote is not None:
            _require(bool(claim.quote), "A quote must be nonempty")
            matches = [basis for basis in spans if claim.quote in basis.data["text"]]
            _require(len(matches) == 1 and matches[0].data["text"].count(claim.quote) == 1,
                     "A quote must match one exact source location without ambiguous repeated text")
    for table in content.tables:
        for key in _unique(table.quantity_keys, "table quantity"):
            _quantity(key, catalog, reads)


def _location(content, location):
    if location == "title":
        return content.title
    if location == "abstract":
        return content.abstract_claim_keys
    if location == "disclosures":
        return content.disclosure_keys
    if location == "structure":
        return (content.abstract_claim_keys, content.sections, content.tables)
    if location.startswith("claim:"):
        key = location.removeprefix("claim:")
        return next((claim for claim in content.claims if claim.key == key), None)
    for prefix, entries in (("heading:", content.sections), ("table:", content.tables)):
        if location.startswith(prefix):
            key = location.removeprefix(prefix)
            return next((entry for entry in entries if entry.key == key), None)
    return None


def validate_review(snapshot: ReportSnapshot, content: ReportContent, report_id: str,
                    review: ReportReview, actual_read_keys: tuple, *, original_content=None,
                    original_findings=()) -> None:
    """Validate independent review coverage and explicit resolution provenance."""
    validate_content(snapshot, content, actual_read_keys)
    catalog, reads = _catalog(snapshot, actual_read_keys)
    _require(review.report_id == report_id, "Review names another report version", "report_review")
    claims = {claim.key: claim for claim in content.claims}
    _require(_unique([item.claim_key for item in review.items], "review item") == set(claims),
             "Review must cover every exact report claim", "report_coverage")
    expected_blocks = {"title", "abstract", *(section.key for section in content.sections), *(table.key for table in content.tables)}
    _require(_unique(review.covered_blocks, "review block") == expected_blocks,
             "Review must cover title, abstract, every section and every table", "report_coverage")
    _require(_unique(review.disclosure_keys, "review disclosure") == set(content.disclosure_keys),
             "Review must cover every mandatory disclosure", "report_coverage")
    for item in review.items:
        _read_bases(item.basis_keys, catalog, reads)
        _require(set(claims[item.claim_key].basis_keys) <= set(item.basis_keys),
                 "Review item omits one of the claim's exact bases", "report_coverage")
    current_findings = _unique([finding.key for finding in review.findings], "review finding")
    prior = [item if isinstance(item, ReportFinding) else ReportFinding.model_validate(item) for item in original_findings]
    prior_keys = _unique([finding.key for finding in prior], "original review finding")
    resolved = _unique(review.resolved_finding_keys, "resolved finding")
    _require(resolved <= prior_keys and not resolved & current_findings,
             "Resolved findings must name original issues and cannot remain open", "report_review")
    if review.verdict == "accepted":
        _require(all(item.verdict == "accepted" for item in review.items) and not review.findings,
                 "Accepted review cannot contain negative items or unresolved findings", "report_review")
        _require(prior_keys <= resolved, "Accepted review must explicitly resolve every original finding", "report_review")
    if resolved:
        _require(review.verdict == "accepted" and original_content is not None,
                 "Finding resolution requires a passing new review and the original report content", "report_review")
        if not isinstance(original_content, ReportContent):
            original_content = ReportContent.model_validate(original_content)
        for finding in prior:
            if finding.key not in resolved:
                continue
            before, after = _location(original_content, finding.location), _location(content, finding.location)
            _require(before is not None and after is not None and before != after,
                     "Finding resolution requires an actual change at the affected location", "report_review")
