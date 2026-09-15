"""Evidence-bound paper phase after an explicit Policy research stop."""
from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path

from edara.errors import ArtifactValidationError
from .experiment_cycle import (
    EXPERIMENT_RESULT_SCHEMA,
    ISOLATED_RESULT_SCHEMA,
    GROUPED_RESULT_SCHEMA,
    _content_id,
)
from .grouped_measurements import COLLECTION_RESULT_SCHEMA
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

_RESULT_SCHEMAS = {
    EXPERIMENT_RESULT_SCHEMA,
    ISOLATED_RESULT_SCHEMA,
    GROUPED_RESULT_SCHEMA,
    COLLECTION_RESULT_SCHEMA,
}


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
            "schema_version", "language", "tectonic_executable", "max_revision_rounds"}:
        raise StateStoreError("Paper runtime configuration is missing or invalid.")
    if (setting["schema_version"] != PAPER_CONFIG_SCHEMA or setting["language"] != "en"
            or type(setting["max_revision_rounds"]) is not int
            or setting["max_revision_rounds"] != 1):
        raise StateStoreError("Paper runtime configuration differs from the frozen contract.")
    _text(setting["tectonic_executable"], "Paper compiler executable")
    return dict(setting)


def paper_configured(view):
    root = read_task_root(view)
    config = json.loads(view.read_blob(ObjectRef.parse(root["config_capsule"])))
    return "paper" in config


def export_accepted_paper(store, output, *, reference=None):
    from .runtime import local_directory

    view = store.view(reference)
    exports = [(key, value) for key, value in view.references("research_artifacts")
               if value.object_schema == PAPER_EXPORT_SCHEMA]
    if len(exports) != 1:
        raise StateStoreError("Export requires exactly one accepted paper artifact in the fixed state.")
    export = validate_paper_export(view.read_object(exports[0][1]))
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
    required = ("paper.tex", "references.bib", "claim-evidence.json", "paper.pdf")
    if any(not (source / name).is_file() for name in required):
        raise StateStoreError("Accepted paper files are incomplete.")
    destination = local_directory(output, must_exist=False)
    if destination.exists() and any(destination.iterdir()):
        raise StateStoreError("Paper export requires an empty destination.")
    destination.mkdir(parents=True, exist_ok=True)
    for name in required:
        shutil.copyfile(source / name, destination / name)
    return {"paper_export_sha256": exports[0][1].sha256,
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
            }
            for claim in manuscript["claims"]
        ],
    }


def validate_paper_materials(value):
    fields = {"schema_version", "materials_id", "source_state_ref", "objective",
              "anchor", "evidence_view", "sources", "method", "experiment_plan",
              "execution_card", "measurement_plan", "implementation_review",
              "results", "research_cycles", "feedback_decisions"}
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
    if not isinstance(value["results"], list):
        raise ArtifactValidationError("Paper result material must be a list.")
    for result in value["results"]:
        if not isinstance(result, Mapping) or set(result) != {
                "result_sha256", "execution_card_sha256", "result", "review",
                "verification", "measurements", "limitations"}:
            raise ArtifactValidationError("Paper result material fields are invalid.")
        _sha(result["result_sha256"], "Paper result identity")
        _sha(result["execution_card_sha256"], "Paper result card")
        if not isinstance(result["result"], Mapping) or not isinstance(result["review"], Mapping):
            raise ArtifactValidationError("Paper result and review must be objects.")
        _texts(result["limitations"], "Paper result limitations", allow_empty=True)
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
    for claim in value["claims"]:
        if not isinstance(claim, Mapping) or set(claim) != {
                "claim_id", "text", "status", "evidence_sha256", "citation_ids"}:
            raise ArtifactValidationError("Paper claim fields are invalid.")
        claim_ids.append(_text(claim["claim_id"], "Paper claim ID"))
        _text(claim["text"], "Paper claim text")
        if claim["status"] not in {"supported", "refuted", "inconclusive", "limitation"}:
            raise ArtifactValidationError("Paper claim status is invalid.")
        for digest in _texts(claim["evidence_sha256"], "Paper claim evidence", allow_empty=True):
            _sha(digest, "Paper claim evidence")
        _texts(claim["citation_ids"], "Paper claim citations", allow_empty=True)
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
    for issue in value["issues"]:
        if not isinstance(issue, Mapping) or set(issue) != {
                "issue_id", "kind", "claim_id", "message", "evidence_sha256"}:
            raise ArtifactValidationError("Paper review issue fields are invalid.")
        _text(issue["issue_id"], "Paper review issue ID")
        if issue["kind"] not in {
                "unsupported_claim", "numeric_mismatch", "citation_mismatch",
                "overclaim", "missing_limitation", "structure", "other"}:
            raise ArtifactValidationError("Paper review issue kind is invalid.")
        _text(issue["claim_id"], "Paper review claim", optional=True)
        _text(issue["message"], "Paper review message")
        for digest in _texts(issue["evidence_sha256"], "Paper review evidence", allow_empty=True):
            _sha(digest, "Paper review evidence")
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
    """Compact the fixed native export into a paper-writing and review input."""
    materials = payload.get("materials")
    if not isinstance(materials, list):
        raise StateStoreError("Paper export lacks committed materials.")
    values = {
        str(item["ref"]["sha256"]): item["value"]
        for item in materials
        if isinstance(item, Mapping) and isinstance(item.get("value"), Mapping)
    }
    source_index = {}
    sources = []
    for value in values.values():
        if value.get("schema_version") != "edara.proposal-evidence-view/v3":
            continue
        for item in value.get("materials", []):
            key = (str(item.get("title")), str(item.get("source_locator")))
            if key not in source_index:
                source_id = f"source-{len(sources) + 1}"
                source_index[key] = source_id
                sources.append(dict(source_id=source_id, title=key[0], source_locator=key[1],
                    source_quote=str(item.get("source_quote", "")), evidence_ids=[]))
            source_index[key]
    results = []
    reviews = [value for value in values.values()
               if str(value.get("schema_version", "")).startswith("edara.experiment-result-review/")]
    for sha, result in values.items():
        if result.get("schema_version") not in _RESULT_SCHEMAS:
            continue
        card = values.get(str(result.get("execution_card_sha256")), {})
        review = next((item for item in reviews if item.get("result_sha256") == sha), {})
        verification = values.get(str(result.get("verification_sha256")), {})
        results.append(dict(result_sha256=sha,
            execution_card_sha256=str(result.get("execution_card_sha256")),
            result=dict(result), review=dict(review or {}), verification=dict(verification or {}),
            measurements=list(result.get("measurements", [])),
            limitations=list((review or {}).get("limitations", card.get("non_goals", [])))))
    anchor = next((dict(value) for value in values.values()
                   if value.get("schema_version") == "edara.problem-anchor/v1"), {})
    evidence_view = next((dict(value) for value in values.values()
        if str(value.get("schema_version", "")).startswith("edara.proposal-evidence-view/")), {})
    experiment_plan = next((dict(value) for value in values.values()
        if value.get("schema_version") in {"edara.minimum-experiment-plan/v2",
                                           "edara.complete-experiment-plan/v1"}), {})
    execution_card = next((dict(value) for value in values.values()
        if value.get("schema_version") in {"edara.diagnostic-execution-card/v2",
                                           "edara.complete-execution-card/v1"}), {})
    method = next((dict(value) for value in values.values()
                   if value.get("schema_version") == "edara.method-design/v1"), {})
    measurement_plan = next((dict(value) for value in values.values()
        if str(value.get("schema_version", "")).startswith("edara.experiment-measurement-plan/")), {})
    implementation_review = next((dict(value) for value in values.values()
        if str(value.get("schema_version", "")).startswith("edara.experiment-implementation-review/")), {})
    objective = ""
    for value in values.values():
        if value.get("schema_version") == "edara.research-topic-input/v2":
            objective = str(value.get("source_text", ""))
            break
    if not objective:
        objective = str(anchor.get("research_question") or execution_card.get("research_question") or "Exploratory research")
    feedback = [dict(value) for value in values.values()
                if value.get("schema_version") == "edara.experiment-feedback-decision/v3"]
    body = dict(source_state_ref=payload["state_ref"], objective=objective, anchor=anchor,
        evidence_view=evidence_view, sources=sources, method=method,
        experiment_plan=experiment_plan, execution_card=execution_card,
        measurement_plan=measurement_plan, implementation_review=implementation_review,
        results=results, research_cycles=list(payload.get("research_cycles", [])),
        feedback_decisions=feedback)
    return validate_paper_materials(_content_record(PAPER_MATERIALS_SCHEMA,
        {"materials_id": _content_id("paper-materials", body), **body}))


def paper_evidence_issues(manuscript, materials):
    """Deterministic checks that do not replace the independent paper reviewer."""
    validate_paper_manuscript(manuscript)
    validate_paper_materials(materials)
    source_ids = {item["source_id"] for item in materials["sources"]}
    result_ids = {item["result_sha256"] for item in materials["results"]}
    review_ids = {str(item["review"].get("result_sha256")) for item in materials["results"] if item["review"]}
    evidence_ids = result_ids | review_ids
    issues = []
    for claim in manuscript["claims"]:
        if not set(claim["citation_ids"]) <= source_ids:
            issues.append(dict(issue_id="paper-evidence-citation-" + claim["claim_id"],
                kind="citation_mismatch", claim_id=claim["claim_id"],
                message="Claim cites a source outside the fixed paper materials.",
                evidence_sha256=[]))
        if claim["status"] in {"supported", "refuted"} and not set(claim["evidence_sha256"]) <= evidence_ids:
            issues.append(dict(issue_id="paper-evidence-claim-" + claim["claim_id"],
                kind="unsupported_claim", claim_id=claim["claim_id"],
                message="Claim lacks a committed result/review binding.",
                evidence_sha256=[]))
        if claim["status"] in {"supported", "refuted"} and not claim["evidence_sha256"]:
            issues.append(dict(issue_id="paper-evidence-empty-" + claim["claim_id"],
                kind="unsupported_claim", claim_id=claim["claim_id"],
                message="Result-bearing claim has no evidence reference.",
                evidence_sha256=[]))
    if not manuscript["sections"]["limitations"].strip():
        issues.append(dict(issue_id="paper-missing-limitations", kind="missing_limitation",
            claim_id=None, message="Limitations section is empty.", evidence_sha256=[]))
    return issues


def manuscript_tex(manuscript, references):
    escape = lambda text: str(text).replace("\\", "\\textbackslash{}").replace("&", "\\&").replace("%", "\\%").replace("_", "\\_").replace("#", "\\#")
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
        lines.append("\\item \\textbf{" + escape(claim["status"]) + "}: " + escape(claim["text"]))
    lines.extend(["\\end{itemize}", "\\section*{References}", "\\bibliographystyle{plain}", "\\bibliography{references}", "\\end{document}"])
    bib = []
    for source in references:
        key = source["source_id"].replace("-", "")
        title = escape(source["title"])
        locator = source.get("source_locator")
        if locator:
            bib.append("@misc{" + key + ",\n  title={" + title + "},\n  url={" + locator + "}\n}")
        else:
            bib.append("@misc{" + key + ",\n  title={" + title + "}\n}")
    return "\n".join(lines) + "\n", "\n\n".join(bib) + "\n"
