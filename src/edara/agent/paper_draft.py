"""Evidence-bound provisional LaTeX export for completed experiments.

This module is deliberately deterministic: it formats already reviewed
materials and never invents scientific claims or runs model-generated code.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping


def build_claim_evidence_manifest(package: Mapping[str, object]) -> dict[str, object]:
    # `export` supplies the immutable native export rather than a hand-built
    # delivery package.  Derive claims from its committed artifact values.
    if "materials" in package and "result" not in package:
        values = {str(item["ref"]["sha256"]): item["value"]
                  for item in package.get("materials", [])
                  if isinstance(item, Mapping) and isinstance(item.get("value"), Mapping)}
        claims = []
        references = []
        result_schemas = {"edara.experiment-result/v3", "edara.grouped-experiment-result/v3",
                          "edara.experiment-collection-result/v1"}
        for sha, result in values.items():
            if result.get("schema_version") not in result_schemas:
                continue
            card = values.get(str(result.get("execution_card_sha256")), {})
            review = next((v for v in values.values()
                           if v.get("schema_version", "").startswith("edara.experiment-result-review/")
                           and v.get("result_sha256") == sha), None)
            # A result is eligible evidence only when it has a stable source
            # reference and a bound execution card.  Missing review or card
            # material remains a limitation rather than an invented claim.
            if not isinstance(card, Mapping) or not card.get("research_question"):
                continue
            references.append({"ref": sha, "kind": "experiment_result",
                               "schema_version": result.get("schema_version")})
            claims.append({"claim": str(card["research_question"]),
                           "status": str(review.get("verdict", "unreviewed") if review else "unreviewed"),
                           "evidence": [sha],
                           "limitations": list(card.get("non_goals", []))})
        return {"schema_version": "edara.paper-claim-evidence/v1",
                "scientific_validity": "not_established", "claims": claims,
                "limitations": ["Only committed experiment artifacts are eligible."],
                "references": references,
                "source_state_ref": package.get("state_ref")}
    result = package.get("result", {})
    review = package.get("scientific_interpretation")
    if isinstance(review, list):
        review = review[-1] if review else None
    claims = []
    references = []
    card = package.get("execution_card", {})
    question = package.get("question") or (card.get("research_question") if isinstance(card, Mapping) else None)
    if question is None:
        for item in package.get("materials", []):
            value = item.get("value", {}) if isinstance(item, Mapping) else {}
            if isinstance(value, Mapping) and value.get("research_question"):
                question = value["research_question"]
                break
    result_ref = package.get("result_ref")
    if question and isinstance(result_ref, str) and result_ref:
        claims.append({"claim": str(question), "status": "tested", "evidence": [result_ref]})
        references.append({"ref": result_ref, "kind": "experiment_result"})
    if isinstance(review, Mapping):
        verdict = review.get("verdict", "inconclusive")
        claims[0]["status"] = str(verdict)
        reviewed_result = review.get("result_sha256")
        if isinstance(reviewed_result, str) and reviewed_result:
            claims[0]["evidence"].append(reviewed_result)
    return {
        "schema_version": "edara.paper-claim-evidence/v1",
        "scientific_validity": "not_established",
        "claims": claims,
        "limitations": list(package.get("non_goals", [])),
        "references": references,
        "source_state_ref": package.get("state_ref"),
    }


def export_latex_bundle(package: Mapping[str, object], output: str | Path) -> Path:
    root = Path(output)
    root.mkdir(parents=True, exist_ok=True)
    manifest = build_claim_evidence_manifest(package)
    (root / "claim-evidence.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    title = str(package.get("question", "Exploratory experiment"))
    limitations = "\\\\".join(str(x).replace("&", "\\&") for x in manifest["limitations"])
    tex = "\\documentclass{article}\n\\usepackage[utf8]{inputenc}\n\\title{" + title.replace("&", "\\&") + "}\n\\begin{document}\n\\maketitle\n"
    tex += "\\section{Scope}\nThis is an evidence-bound exploratory report; scientific validity is not established.\n"
    tex += "\\section{Claim and evidence}\n\\begin{verbatim}\n" + json.dumps(manifest["claims"], ensure_ascii=False, indent=2) + "\\end{verbatim}\n"
    tex += "\\section{Limitations}\n" + limitations + "\n\\end{document}\n"
    (root / "paper.tex").write_text(tex, encoding="utf-8")
    (root / "references.bib").write_text("% References are populated only from verified source manifests.\n", encoding="utf-8")
    (root / "README.md").write_text("Compile with pdflatex paper.tex. Claims are limited to the bound evidence manifest.\n", encoding="utf-8")
    return root
