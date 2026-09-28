"""Evidence-bound paper phase after an explicit Policy research stop."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from pathlib import Path

from edara.errors import ArtifactValidationError
from . import api_analysis as analysis
from .skill_contracts import canonical_sha256
from .store_v2 import ObjectRef, StateRef, StateStoreError
from .task_state import read_task_root

PAPER_MATERIALS_SCHEMA = "edara.paper-materials/v1"
PAPER_MANUSCRIPT_SCHEMA = "edara.paper-manuscript/v1"
PAPER_REVIEW_SCHEMA = "edara.paper-review/v1"
PAPER_EXPORT_SCHEMA = "edara.paper-export/v1"
PAPER_CONFIG_SCHEMA = "edara.paper-runtime-config/v1"

MANUSCRIPT_SECTIONS = (
    "introduction",
    "related_work",
    "method",
    "experiment",
    "results",
    "discussion",
    "limitations",
    "conclusion",
)

PAPER_ANALYSIS_INPUTS = (
    "execution_card_sha256", "collection_sha256", "analysis_plan_sha256",
    "primary_execution_sha256", "verification_sha256", "result_review_sha256",
)


def _content_id(prefix, body):
    return prefix + "-" + canonical_sha256(body)


def _text(value, label, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ArtifactValidationError(f"{label} is invalid.")
    return value


def _sha(value, label, *, optional=False):
    if value is None and optional:
        return None
    if (not isinstance(value, str) or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)):
        raise ArtifactValidationError(f"{label} must be a sha256.")
    return value


def _texts(value, label, *, allow_empty=False):
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ArtifactValidationError(f"{label} must be a nonempty list.")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ArtifactValidationError(f"{label} contains invalid text.")
    return list(value)


def _content_record(schema, body):
    return {**body, "schema_version": schema}


def paper_runtime_config(view):
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root["config_capsule"])))
    setting = config.get("paper")
    if not isinstance(setting, Mapping) or set(setting) != {
            "schema_version", "language", "tectonic_executable"}:
        raise StateStoreError("Paper runtime configuration is missing or invalid.")
    if setting["schema_version"] != PAPER_CONFIG_SCHEMA or setting["language"] != "en":
        raise StateStoreError("Paper runtime configuration differs from the frozen contract.")
    _text(setting["tectonic_executable"], "Paper compiler executable")
    return dict(setting)


def paper_configured(view):
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root["config_capsule"])))
    return "paper" in config


def export_accepted_paper(store, output, *, reference=None, export_sha256=None):
    from .runtime import local_directory

    view = store.view(reference)
    exports_by_sha = {value.sha256: (key, value)
                      for key, value in view.references("research_artifacts")
                      if value.object_schema == PAPER_EXPORT_SCHEMA}
    exports = list(exports_by_sha.values())
    if export_sha256 is not None:
        if not isinstance(export_sha256, str) or len(export_sha256) != 64:
            raise StateStoreError("Paper export digest is invalid.")
        exports = [item for item in exports if item[1].sha256 == export_sha256]
    if len(exports) != 1:
        raise StateStoreError("Export requires one explicitly selected accepted paper artifact in the fixed state.")
    export_ref = exports[0][1]
    export = validate_paper_export(view.read_object(export_ref))
    review_ref = view.reference("research_artifacts", export["review_sha256"])
    manuscript_ref = view.reference("research_artifacts", export["manuscript_sha256"])
    materials_ref = view.reference("research_artifacts", export["materials_sha256"])
    if review_ref is None or manuscript_ref is None or materials_ref is None:
        raise StateStoreError("Accepted paper export lacks its source materials.")
    review = validate_paper_review(view.read_object(review_ref))
    manuscript = validate_paper_manuscript(view.read_object(manuscript_ref))
    validate_paper_materials(view.read_object(materials_ref))
    if review["verdict"] != "accepted":
        raise StateStoreError("Paper output is not independently accepted.")
    source = store.run_dir / "reports" / ("paper-" + manuscript_ref.sha256[:12])
    required = {"paper.tex": "latex_sha256", "references.bib": "bib_sha256",
                "claim-evidence.json": "manifest_sha256", "paper.pdf": "pdf_sha256"}
    if any(not (source / name).is_file() for name in required):
        raise StateStoreError("Accepted paper files are incomplete.")
    contents = {name: (source / name).read_bytes() for name in required}
    for name, field in required.items():
        if hashlib.sha256(contents[name]).hexdigest() != export[field]:
            raise StateStoreError(f"Accepted paper file differs from its committed content: {name}.")
    if len(contents["paper.pdf"]) != export["pdf_size_bytes"]:
        raise StateStoreError("Accepted paper PDF size differs from its committed size.")
    destination = local_directory(output, must_exist=False)
    if destination.exists() and any(destination.iterdir()):
        raise StateStoreError("Paper export requires an empty destination.")
    destination.mkdir(parents=True, exist_ok=True)
    for name, data in contents.items():
        (destination / name).write_bytes(data)
    return {"paper_export_sha256": export_ref.sha256,
            "pdf_sha256": export["pdf_sha256"],
            "output": str(destination)}


def build_claim_manifest(manuscript):
    return {
        "schema_version": "edara.paper-claim-evidence/v1",
        "scientific_validity": "not_established",
        "source_state_ref": manuscript["source_state_ref"],
        "manuscript_id": manuscript["manuscript_id"],
        "claims": [
            {
                "claim_id": claim["claim_id"],
                "claim": claim["text"],
                "status": claim["status"],
                "evidence_sha256": list(claim["evidence_sha256"]),
                "citation_ids": list(claim["citation_ids"]),
                "locations": [dict(item) for item in claim["locations"]],
                "result_refs": [dict(item) for item in claim["result_refs"]],
            }
            for claim in manuscript["claims"]
        ],
    }


def validate_paper_materials(value):
    fields = {"schema_version", "materials_id", "source_state_ref", "objective",
              "evidence_view", "sources", "method", "experiment_plan", "bindings",
              "execution_card", "collection_card", "collection", "analysis_plan", "primary_execution",
              "independent_execution", "verification", "result_review"}
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] != PAPER_MATERIALS_SCHEMA:
        raise ArtifactValidationError("Paper materials fields are invalid.")
    StateRef.parse(value["source_state_ref"])
    _text(value["objective"], "Paper objective")
    if not isinstance(value["sources"], list):
        raise ArtifactValidationError("Paper source index must be a list.")
    source_ids = []
    for source in value["sources"]:
        if not isinstance(source, Mapping) or set(source) != {
                "source_id", "title", "source_locator", "source_quote", "evidence_ids"}:
            raise ArtifactValidationError("Paper source index item fields are invalid.")
        source_ids.append(_text(source["source_id"], "Paper source ID"))
        _text(source["title"], "Paper source title")
        _text(source["source_locator"], "Paper source locator", optional=True)
        _text(source["source_quote"], "Paper source quote")
        _texts(source["evidence_ids"], "Paper source evidence IDs", allow_empty=True)
    if len(source_ids) != len(set(source_ids)):
        raise ArtifactValidationError("Paper source IDs are duplicated.")
    bindings = value["bindings"]
    if not isinstance(bindings, Mapping) or set(bindings) != set(PAPER_ANALYSIS_INPUTS) | {
            "independent_execution_sha256", "collection_card_sha256"}:
        raise ArtifactValidationError("Paper analysis bindings differ.")
    for key, digest in bindings.items():
        _sha(digest, "Paper analysis binding")
        if canonical_sha256(value[key.removesuffix("_sha256")]) != digest:
            raise ArtifactValidationError("Paper analysis material differs from its binding.")
    from .proposal_contracts import validate_complete_execution_card, validate_proposal_evidence_view
    from .subject_api import validate_subject_collection
    card = validate_complete_execution_card(value["execution_card"])
    collection = validate_subject_collection(value["collection"])
    analysis.validate_collection_binding(card, collection, value["collection_card"])
    plan = analysis.validate_plan(value["analysis_plan"])
    if card['analysis_plan'] != plan:
        raise ArtifactValidationError("Paper analysis plan differs from its reviewed execution card.")
    primary = analysis.validate_execution(value["primary_execution"])
    independent = analysis.validate_execution(value["independent_execution"])
    verification = analysis.validate_verification(value["verification"])
    review = analysis.validate_review(value["result_review"])
    validate_proposal_evidence_view(value["evidence_view"])
    for name in ("evidence_view", "method", "experiment_plan"):
        if canonical_sha256(value[name]) != card[name + "_sha256"]:
            raise ArtifactValidationError("Paper proposal context belongs to another execution card.")
    if collection["status"] != "complete":
        raise ArtifactValidationError("Paper requires its complete API collection.")
    for execution in (primary, independent):
        if (not execution["passed"] or execution["analysis_plan_sha256"] != bindings["analysis_plan_sha256"]
                or execution["collection_sha256"] != bindings["collection_sha256"]):
            raise ArtifactValidationError("Paper execution belongs to another or failed analysis.")
    if primary["environment_image"] != independent["environment_image"]:
        raise ArtifactValidationError("Paper independent analyses used different environments.")
    for key in ("analysis_plan_sha256", "primary_execution_sha256", "independent_execution_sha256"):
        if verification[key] != bindings[key]:
            raise ArtifactValidationError("Paper verification belongs to another analysis.")
    comparison = analysis.compare_results(plan, primary["result"], independent["result"])
    if not comparison["passed"] or comparison != {key: verification[key] for key in ("passed", "checks")}:
        raise ArtifactValidationError("Paper requires independently matching analysis results.")
    for key in PAPER_ANALYSIS_INPUTS[:-1]:
        if review[key] != bindings[key]:
            raise ArtifactValidationError("Paper result review belongs to another analysis.")
    if not review["scientifically_valid"]:
        raise ArtifactValidationError("Paper requires an accepted scientific result review.")
    body = {key: value[key] for key in fields if key not in {"materials_id", "schema_version"}}
    expected = _content_id("paper-materials", body)
    if value["materials_id"] != expected:
        raise ArtifactValidationError("Paper materials identity is not content-derived.")
    return dict(value)


def validate_paper_manuscript(value):
    fields = {"schema_version", "manuscript_id", "source_state_ref", "materials_sha256",
              "language", "title", "abstract", "sections", "claims"}
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] != PAPER_MANUSCRIPT_SCHEMA:
        raise ArtifactValidationError("Paper manuscript fields are invalid.")
    StateRef.parse(value["source_state_ref"])
    _sha(value["materials_sha256"], "Paper manuscript materials")
    if value["language"] != "en":
        raise ArtifactValidationError("Paper manuscript language must be en.")
    _text(value["title"], "Paper title")
    _text(value["abstract"], "Paper abstract")
    if not isinstance(value["sections"], Mapping) or set(value["sections"]) != set(MANUSCRIPT_SECTIONS):
        raise ArtifactValidationError("Paper manuscript sections are incomplete.")
    for name, text in value["sections"].items():
        _text(text, f"Paper section {name}")
    claim_ids = []
    if not isinstance(value["claims"], list) or not value["claims"]:
        raise ArtifactValidationError("Paper manuscript requires explicit claims.")
    for claim in value["claims"]:
        if not isinstance(claim, Mapping) or set(claim) != {
                "claim_id", "text", "status", "evidence_sha256", "citation_ids",
                "locations", "result_refs"}:
            raise ArtifactValidationError("Paper claim fields are invalid.")
        claim_ids.append(_text(claim["claim_id"], "Paper claim ID"))
        _text(claim["text"], "Paper claim text")
        if claim["status"] not in {"supported", "refuted", "inconclusive", "limitation"}:
            raise ArtifactValidationError("Paper claim status is invalid.")
        for digest in _texts(claim["evidence_sha256"], "Paper claim evidence", allow_empty=True):
            _sha(digest, "Paper claim evidence")
        _texts(claim["citation_ids"], "Paper claim citations", allow_empty=True)
        locations = claim["locations"]
        if not isinstance(locations, list) or not locations:
            raise ArtifactValidationError("Paper claims require paragraph locations.")
        for location in locations:
            if not isinstance(location, Mapping) or set(location) != {"section", "paragraph"}:
                raise ArtifactValidationError("Paper claim location fields are invalid.")
            section = location["section"]
            if section not in MANUSCRIPT_SECTIONS or type(location["paragraph"]) is not int or location["paragraph"] < 1:
                raise ArtifactValidationError("Paper claim location is invalid.")
            paragraphs = [part for part in str(value["sections"][section]).split("\n\n") if part.strip()]
            if location["paragraph"] > len(paragraphs):
                raise ArtifactValidationError("Paper claim paragraph is outside the manuscript.")
        refs = claim["result_refs"]
        if not isinstance(refs, list) or (claim["status"] in {"supported", "refuted", "inconclusive"} and not refs):
            raise ArtifactValidationError("Result-bearing paper claims require quantity bindings.")
        for ref in refs:
            if not isinstance(ref, Mapping) or set(ref) != {
                    "execution_sha256", "quantity_key", "unit", "value", "lower_bound", "upper_bound"}:
                raise ArtifactValidationError("Paper result binding fields are invalid.")
            _sha(ref["execution_sha256"], "Paper result execution")
            _text(ref["quantity_key"], "Paper result quantity")
            _text(ref["unit"], "Paper result unit")
            for key in ("value", "lower_bound", "upper_bound"):
                if ref[key] is not None and (type(ref[key]) not in {int, float} or not math.isfinite(ref[key])):
                    raise ArtifactValidationError("Paper result binding values are invalid.")
            if ((ref["lower_bound"] is None) != (ref["upper_bound"] is None)):
                raise ArtifactValidationError("Paper result binding ranges require both bounds.")
            if ref["value"] is None and (ref["lower_bound"] is None or ref["upper_bound"] is None):
                raise ArtifactValidationError("Paper result binding needs a value or range.")
            if (ref["lower_bound"] is not None and ref["upper_bound"] is not None
                    and ref["lower_bound"] > ref["upper_bound"]):
                raise ArtifactValidationError("Paper result binding range is invalid.")
    if len(claim_ids) != len(set(claim_ids)):
        raise ArtifactValidationError("Paper claim IDs are duplicated.")
    body = {key: value[key] for key in fields if key not in {"manuscript_id", "schema_version"}}
    expected = _content_id("paper-manuscript", body)
    if value["manuscript_id"] != expected:
        raise ArtifactValidationError("Paper manuscript identity is not content-derived.")
    return dict(value)


def validate_paper_review(value):
    fields = {"schema_version", "review_id", "source_state_ref", "manuscript_sha256",
              "materials_sha256", "reviewer_identity", "reviewer_receipt_sha256",
              "verdict", "issues", "checked_claim_ids", "created_at"}
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] != PAPER_REVIEW_SCHEMA:
        raise ArtifactValidationError("Paper review fields are invalid.")
    StateRef.parse(value["source_state_ref"])
    _sha(value["manuscript_sha256"], "Paper review manuscript")
    _sha(value["materials_sha256"], "Paper review materials")
    if not isinstance(value["reviewer_identity"], Mapping):
        raise ArtifactValidationError("Paper reviewer identity is invalid.")
    _sha(value["reviewer_receipt_sha256"], "Paper reviewer receipt")
    if value["verdict"] not in {"accepted", "revision_required", "rejected"}:
        raise ArtifactValidationError("Paper review verdict is invalid.")
    _text(value["created_at"], "Paper review creation time")
    if not isinstance(value["issues"], list):
        raise ArtifactValidationError("Paper review issues must be a list.")
    for issue in value["issues"]:
        if not isinstance(issue, Mapping) or set(issue) != {
                "issue_id", "kind", "claim_id", "message", "evidence_sha256"}:
            raise ArtifactValidationError("Paper review issue fields are invalid.")
        _text(issue["issue_id"], "Paper review issue ID")
        if issue["kind"] not in {
                "unsupported_claim", "numeric_mismatch", "citation_mismatch",
                "overclaim", "missing_limitation", "structure", "scientific_revision", "other"}:
            raise ArtifactValidationError("Paper review issue kind is invalid.")
        _text(issue["claim_id"], "Paper review claim", optional=True)
        _text(issue["message"], "Paper review message")
        for digest in _texts(issue["evidence_sha256"], "Paper review evidence", allow_empty=True):
            _sha(digest, "Paper review evidence")
    if value["verdict"] == "accepted" and value["issues"]:
        raise ArtifactValidationError("Accepted paper review cannot contain unresolved issues.")
    if any(issue["kind"] == "scientific_revision" for issue in value["issues"]) and value["verdict"] != "rejected":
        raise ArtifactValidationError("Scientific paper revision must return to research Policy.")
    _texts(value["checked_claim_ids"], "Paper checked claims", allow_empty=True)
    body = {key: value[key] for key in fields if key not in {"review_id", "schema_version"}}
    expected = _content_id("paper-review", body)
    if value["review_id"] != expected:
        raise ArtifactValidationError("Paper review identity is not content-derived.")
    return dict(value)


def validate_paper_export(value):
    fields = {"schema_version", "export_id", "source_state_ref", "manuscript_sha256",
              "review_sha256", "materials_sha256", "latex_sha256", "bib_sha256",
              "manifest_sha256", "pdf_sha256", "pdf_size_bytes", "compiler",
              "compile_exit_code", "created_at"}
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] != PAPER_EXPORT_SCHEMA:
        raise ArtifactValidationError("Paper export fields are invalid.")
    StateRef.parse(value["source_state_ref"])
    for key in ("manuscript_sha256", "review_sha256", "materials_sha256",
                "latex_sha256", "bib_sha256", "manifest_sha256", "pdf_sha256"):
        _sha(value[key], f"Paper export {key}")
    if type(value["pdf_size_bytes"]) is not int or value["pdf_size_bytes"] <= 0:
        raise ArtifactValidationError("Paper PDF size is invalid.")
    _text(value["compiler"], "Paper compiler")
    if value["compile_exit_code"] != 0:
        raise ArtifactValidationError("Paper export cannot claim successful compilation.")
    _text(value["created_at"], "Paper export creation time")
    body = {key: value[key] for key in fields if key not in {"export_id", "schema_version"}}
    expected = _content_id("paper-export", body)
    if value["export_id"] != expected:
        raise ArtifactValidationError("Paper export identity is not content-derived.")
    return dict(value)


def build_paper_materials(payload):
    """Build a paper package from the single native API-analysis handoff."""
    values = {str(item["ref"]["sha256"]): item["value"] for item in payload.get("materials", [])
              if isinstance(item, Mapping) and isinstance(item.get("value"), Mapping)}
    required = dict(payload.get("paper_inputs") or {})
    if set(required) != set(PAPER_ANALYSIS_INPUTS):
        raise StateStoreError("Paper export lacks the frozen analysis input bindings.")
    for key, digest in required.items():
        _sha(digest, key)
    def get(key):
        value = values.get(required[key])
        if not isinstance(value, Mapping) or canonical_sha256(value) != required[key]:
            raise StateStoreError("Paper material is missing or differs from its committed hash.")
        return dict(value)
    verification = analysis.validate_verification(get("verification_sha256"))
    required["independent_execution_sha256"] = verification["independent_execution_sha256"]
    execution_card = get("execution_card_sha256")
    collection = get("collection_sha256")
    required["collection_card_sha256"] = collection["execution_card_sha256"]
    collection_card = get("collection_card_sha256")
    analysis_plan = get("analysis_plan_sha256")
    primary = get("primary_execution_sha256")
    independent = get("independent_execution_sha256")
    result_review = get("result_review_sha256")
    evidence_view = values.get(execution_card["evidence_view_sha256"], {})
    sources = []
    candidates = {candidate["candidate_id"]: candidate for item in values.values()
                  if item.get("schema_version") == "edara.paper-candidate-set/v2"
                  for candidate in item["candidates"]}
    for item in evidence_view.get("evidence", []):
        statement = values.get(item["statement_sha256"], {})
        candidate = candidates.get(statement.get("candidate_id"))
        if candidate is None:
            raise StateStoreError("Paper citation lacks its committed source metadata.")
        locations = candidate["access_locations"]
        locator = ("https://doi.org/" + candidate["doi"] if candidate.get("doi") else
                   "https://arxiv.org/abs/" + candidate["arxiv_id"] if candidate.get("arxiv_id") else
                   locations[0]["locator"] if locations else None)
        sources.append(dict(source_id=f"source-{len(sources) + 1}", title=candidate["title"],
            source_locator=locator, source_quote=item["source_quote"], evidence_ids=[item["evidence_id"]]))
    objective = str(execution_card.get("research_question") or analysis_plan.get("question") or "Exploratory research")
    body = dict(source_state_ref=payload["state_ref"], objective=objective,
        evidence_view=evidence_view, sources=sources, method=values.get(str(execution_card.get("method_sha256")), {}),
        experiment_plan=values.get(str(execution_card.get("experiment_plan_sha256")), {}),
        bindings=required, execution_card=execution_card, collection_card=collection_card, collection=collection,
        analysis_plan=analysis_plan, primary_execution=primary, independent_execution=independent,
        verification=verification, result_review=result_review)
    return validate_paper_materials(_content_record(PAPER_MATERIALS_SCHEMA,
        {"materials_id": _content_id("paper-materials", body), **body}))


def paper_evidence_issues(manuscript, materials):
    """Deterministic checks that do not replace the independent paper reviewer."""
    validate_paper_manuscript(manuscript)
    validate_paper_materials(materials)
    source_ids = {item["source_id"] for item in materials["sources"]}
    evidence_ids = set(materials["bindings"].values())
    result_ids = {materials["bindings"][name] for name in (
        "primary_execution_sha256", "independent_execution_sha256", "result_review_sha256")}
    issues = []
    for claim in manuscript["claims"]:
        if not set(claim["citation_ids"]) <= source_ids:
            issues.append(dict(issue_id="paper-evidence-citation-" + claim["claim_id"],
                kind="citation_mismatch", claim_id=claim["claim_id"],
                message="Claim cites a source outside the fixed paper materials.",
                evidence_sha256=[]))
        if not set(claim["evidence_sha256"]) <= evidence_ids:
            issues.append(dict(issue_id="paper-evidence-claim-" + claim["claim_id"],
                kind="unsupported_claim", claim_id=claim["claim_id"],
                message="Claim lacks a committed result/review binding.",
                evidence_sha256=[]))
        if claim["status"] in {"supported", "refuted"} and not set(claim["evidence_sha256"]) & result_ids:
            issues.append(dict(issue_id="paper-evidence-empty-" + claim["claim_id"],
                kind="unsupported_claim", claim_id=claim["claim_id"],
                message="Result-bearing claim has no evidence reference.",
                evidence_sha256=[]))
        for location in claim["locations"]:
            if claim["text"] not in [part for part in manuscript["sections"][location["section"]].split("\n\n") if part.strip()][location["paragraph"] - 1]:
                issues.append(dict(issue_id="paper-evidence-location-" + claim["claim_id"],
                    kind="structure", claim_id=claim["claim_id"],
                    message="Claim text is not present at its declared paragraph location.",
                    evidence_sha256=[]))
                break
        if claim["status"] in {"supported", "refuted"} and any(
                marker in claim["text"].lower() for marker in ("hypothesis", "exploratory", "accept_limited")):
            issues.append(dict(issue_id="paper-evidence-overclaim-" + claim["claim_id"],
                kind="overclaim", claim_id=claim["claim_id"],
                message="Exploratory or limited acceptance cannot be written as a verified fact.",
                evidence_sha256=[]))
        execution_results = {
            materials["bindings"]["primary_execution_sha256"]: materials["primary_execution"],
            materials["bindings"]["independent_execution_sha256"]: materials["independent_execution"],
        }
        quantities_by_execution = {}
        for execution_sha, execution in execution_results.items():
            quantities_by_execution[execution_sha] = {item["key"]: item for item in execution["result"]["quantities"]}
        for ref in claim["result_refs"]:
            item = quantities_by_execution.get(ref["execution_sha256"], {}).get(ref["quantity_key"])
            if item is None:
                issues.append(dict(issue_id="paper-evidence-result-" + claim["claim_id"],
                    kind="numeric_mismatch", claim_id=claim["claim_id"],
                    message="Claim quantity binding does not point to a committed result.", evidence_sha256=[]))
                continue
            if item["unit"] != ref["unit"] or item["value"] is None:
                issues.append(dict(issue_id="paper-evidence-result-unit-" + claim["claim_id"],
                    kind="numeric_mismatch", claim_id=claim["claim_id"],
                    message="Claim quantity binding has a unit or missing-value mismatch.", evidence_sha256=[]))
            elif ref["value"] is not None and not math.isclose(item["value"], ref["value"], rel_tol=1e-12, abs_tol=1e-12):
                issues.append(dict(issue_id="paper-evidence-result-value-" + claim["claim_id"],
                    kind="numeric_mismatch", claim_id=claim["claim_id"],
                    message="Claim quantity binding value differs from the committed result.", evidence_sha256=[]))
            elif (ref["lower_bound"] is not None and
                  (item["value"] < ref["lower_bound"] or item["value"] > ref["upper_bound"])):
                issues.append(dict(issue_id="paper-evidence-result-range-" + claim["claim_id"],
                    kind="numeric_mismatch", claim_id=claim["claim_id"],
                    message="Claim quantity binding value is outside its declared range.", evidence_sha256=[]))
    if not manuscript["sections"]["limitations"].strip():
        issues.append(dict(issue_id="paper-missing-limitations", kind="missing_limitation",
            claim_id=None, message="Limitations section is empty.", evidence_sha256=[]))
    return issues


def manuscript_tex(manuscript, references):
    replacements = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "_": r"\_",
                    "#": r"\#", "$": r"\$", "{": r"\{", "}": r"\}",
                    "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    escape = lambda text: "".join(replacements.get(char, char) for char in str(text))
    citation_keys = {source["source_id"]: "source" + str(index)
                     for index, source in enumerate(references, 1)}
    lines = [
        "\\documentclass{article}",
        "\\usepackage[utf8]{inputenc}",
        "\\usepackage{hyperref}",
        "\\title{" + escape(manuscript["title"]) + "}",
        "\\begin{document}",
        "\\maketitle",
        "\\begin{abstract}", escape(manuscript["abstract"]), "\\end{abstract}",
    ]
    titles = {
        "introduction": "Introduction",
        "related_work": "Related Work",
        "method": "Method",
        "experiment": "Experimental Setup",
        "results": "Results",
        "discussion": "Discussion",
        "limitations": "Limitations",
        "conclusion": "Conclusion",
    }
    for name in MANUSCRIPT_SECTIONS:
        lines.extend(["\\section{" + titles[name] + "}", escape(manuscript["sections"][name])])
    lines.extend(["\\section{Evidence-bound claims}", "\\begin{itemize}"])
    for claim in manuscript["claims"]:
        citations = [citation_keys[source_id] for source_id in claim["citation_ids"]]
        suffix = " \\cite{" + ",".join(citations) + "}" if citations else ""
        lines.append("\\item \\textbf{" + escape(claim["status"]) + "}: " + escape(claim["text"]) + suffix)
    lines.extend(["\\end{itemize}", "\\section*{References}", "\\bibliographystyle{plain}", "\\bibliography{references}", "\\end{document}"])
    bib = []
    for source in references:
        key = citation_keys[source["source_id"]]
        title = escape(source["title"])
        locator = source.get("source_locator")
        if locator:
            bib.append("@misc{" + key + ",\n  title={" + title + "},\n  howpublished={" + escape(locator) + "}\n}")
        else:
            bib.append("@misc{" + key + ",\n  title={" + title + "}\n}")
    return "\n".join(lines) + "\n", "\n\n".join(bib) + "\n"
