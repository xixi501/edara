import json

import pytest

from edara.agent.paper_draft import build_claim_evidence_manifest, export_latex_bundle
from edara.agent.paper_phase import build_paper_materials
from edara.errors import ArtifactValidationError
from test_paper_phase import _manuscript, _paper_payload


def _package():
    materials = build_paper_materials(_paper_payload())
    return dict(materials=materials, manuscript=_manuscript(materials,
        evidence=[materials['bindings']['primary_execution_sha256']]))


def test_manifest_preserves_reviewed_claim_and_analysis_reference():
    package = _package()
    manifest = build_claim_evidence_manifest(package)
    assert manifest['claims'][0]['claim'] == package['manuscript']['claims'][0]['text']
    assert manifest['claims'][0]['evidence_sha256'] == [package['materials']['bindings']['primary_execution_sha256']]


def test_source_export_rejects_old_unbound_package():
    with pytest.raises(ArtifactValidationError, match='manuscript and materials'):
        build_claim_evidence_manifest(dict(result_ref='result', question='Unbound claim'))


def test_latex_bundle_preserves_citations_and_claim_manifest(tmp_path):
    package = _package()
    root = export_latex_bundle(package, tmp_path/'paper')
    assert json.loads((root/'claim-evidence.json').read_text()) == build_claim_evidence_manifest(package)
    assert r'\cite{source1}' in (root/'paper.tex').read_text()
    assert 'Prior work' in (root/'references.bib').read_text()
    with pytest.raises(Exception, match='empty destination'):
        export_latex_bundle(package, root)
