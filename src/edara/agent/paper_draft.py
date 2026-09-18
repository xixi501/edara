"""Deterministic source export of the current evidence-bound paper contract."""
from __future__ import annotations

import json
from pathlib import Path

from edara.errors import ArtifactValidationError
from .paper_phase import (build_claim_manifest, manuscript_tex, paper_evidence_issues,
                          validate_paper_manuscript, validate_paper_materials)
from .skill_contracts import canonical_sha256
from .store_v2 import StateStoreError


def _paper(package):
    if not isinstance(package, dict) or set(package) != {"manuscript", "materials"}:
        raise ArtifactValidationError("Paper source export requires manuscript and materials.")
    manuscript = validate_paper_manuscript(package["manuscript"])
    materials = validate_paper_materials(package["materials"])
    if manuscript["materials_sha256"] != canonical_sha256(materials) or paper_evidence_issues(manuscript, materials):
        raise ArtifactValidationError("Paper source export lacks bound evidence.")
    return manuscript, materials


def build_claim_evidence_manifest(package):
    manuscript, _ = _paper(package)
    return build_claim_manifest(manuscript)


def export_latex_bundle(package, output: str | Path) -> Path:
    manuscript, materials = _paper(package)
    root = Path(output)
    if root.exists() and any(root.iterdir()):
        raise StateStoreError("Paper source export requires an empty destination.")
    root.mkdir(parents=True, exist_ok=True)
    latex, bib = manuscript_tex(manuscript, materials["sources"])
    (root / "paper.tex").write_text(latex, encoding="utf-8")
    (root / "references.bib").write_text(bib, encoding="utf-8")
    (root / "claim-evidence.json").write_text(
        json.dumps(build_claim_manifest(manuscript), ensure_ascii=False, indent=2), encoding="utf-8")
    return root
