from edara.agent.paper_draft import build_claim_evidence_manifest, export_latex_bundle


def test_paper_manifest_uses_only_committed_result_materials():
    package = {
        "state_ref": {"run_id": "r", "revision": 1, "head_sha256": "a" * 64},
        "materials": [
            {"ref": {"sha256": "result"}, "value": {
                "schema_version": "edara.experiment-result/v3",
                "execution_card_sha256": "card",
            }},
            {"ref": {"sha256": "card"}, "value": {
                "research_question": "What does this local test measure?",
                "non_goals": ["No general claim"],
            }},
            {"ref": {"sha256": "review"}, "value": {
                "schema_version": "edara.experiment-result-review/v1",
                "result_sha256": "result", "verdict": "inconclusive",
            }},
        ],
    }
    manifest = build_claim_evidence_manifest(package)
    assert manifest["scientific_validity"] == "not_established"
    assert manifest["claims"] == [{
        "claim": "What does this local test measure?",
        "status": "inconclusive", "evidence": ["result"],
        "limitations": ["No general claim"],
    }]
    assert manifest["references"] == [{"ref": "result", "kind": "experiment_result",
                                        "schema_version": "edara.experiment-result/v3"}]


def test_paper_manifest_does_not_invent_claim_without_bound_card_or_result():
    package = {"state_ref": {"run_id": "r", "revision": 1, "head_sha256": "a" * 64},
               "materials": [{"ref": {"sha256": "result"}, "value": {
                   "schema_version": "edara.experiment-result/v3",
                   "execution_card_sha256": "missing"}}]}
    manifest = build_claim_evidence_manifest(package)
    assert manifest["claims"] == []
    assert manifest["references"] == []


def test_latex_bundle_preserves_bound_claim_and_scope(tmp_path):
    package = {
        "state_ref": {"run_id": "r", "revision": 1, "head_sha256": "a" * 64},
        "question": "Does the local mechanism change the measured error?",
        "result_ref": "result-ref",
        "scientific_interpretation": {"verdict": "inconclusive"},
        "non_goals": ["No general model claim"],
    }
    root = export_latex_bundle(package, tmp_path / "paper")
    manifest = __import__("json").loads((root / "claim-evidence.json").read_text(encoding="utf-8"))
    assert manifest["claims"][0]["evidence"] == ["result-ref"]
    assert "inconclusive" in (root / "paper.tex").read_text(encoding="utf-8")
    assert (root / "references.bib").is_file()
