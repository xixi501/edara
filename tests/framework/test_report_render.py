"""Numbers, citations and disclosures share one frozen rendering source."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.reporting import (
    ReportBasis, ReportClaimDraft, ReportContent, ReportDisclosure, ReportSection,
    ReportSnapshot, ReportTable,
)
from edara.framework.reporting.render import FORMULA_VERSION, render_report


def fixture_report(language="zh-CN", metric="mse"):
    passage = ReportBasis(key="source-a", kind="span", target_id="goal", object_id="span-a", content_hash="a" * 64,
        data={"source": {"source_id": "paper-a", "title": "A bounded method & its limits", "authors": ["Fixture Author"],
                         "doi": "10.0000/fixture", "arxiv_id": None, "version": "v1"},
              "text": "The method has limited applicability.", "document_id": "doc-a", "span_id": "span-a", "page": 2,
              "review": [{"verdict": "accepted", "review_id": "review-a"}]})
    quantity = ReportBasis(key="quantity-a", kind="quantity", target_id="goal", object_id="analysis-a", content_hash="b" * 64,
        data={"value": -.125, "unit": "squared estimate" if metric == "mse" else "squared probability", "metric": metric, "key": "estimate", "unit_id": None,
              "direction": "lower", "groups": {"baseline": "baseline", "candidate": "shrinkage"},
              "independent_unit": "dataset", "n": 4, "interval_method": "normal_95", "analysis_id": "analysis-a",
              "aggregation": "mean_loss_within_unit", "confidence": .95,
              "result_id": "result-a", "analysis_spec_id": "spec-a", "verification_id": "verification-a",
              "verification_status": "verified", "scientific_observation": "negative"})
    disclosure = ReportDisclosure(key="negative-a", target_id="goal", kind="negative", object_ids=("result-a",),
                                 text="原阴性结果保留。The original negative result is retained.")
    snapshot = ReportSnapshot(run_id="run-a", snapshot_id="snapshot-a", target_ids=("goal",), manifest_ids=("manifest-a",),
        source_version="fixture-source", basis=(passage, quantity), disclosures=(disclosure,),
        scientific_states={"goal": {"scientific_observation": "negative"}}, dependencies=(), view_fingerprints={"goal": "c" * 64}, as_of="2026-10-14T10:00:00Z")
    content = ReportContent(title="受审研究报告 / Reviewed research report", language=language,
        claims=(ReportClaimDraft(key="literature", kind="literature", text="方法有适用边界。The method has limited applicability.",
                                basis_keys=("source-a",), relation="bounds", conditions=("Original conditions apply.",),
                                quote="The method has limited applicability."),
                ReportClaimDraft(key="result", kind="observation", text="配对改善 / Paired improvement: {{quantity:quantity-a}}.",
                                 basis_keys=("quantity-a",), relation="contradicts", uncertainty="This is a fixture, not a scientific conclusion.")),
        abstract_claim_keys=("result",), sections=(ReportSection(key="background", heading="来源与条件 / Sources", claim_keys=("literature",)),
                                                 ReportSection(key="results", heading="结果 / Results", claim_keys=("result",))),
        tables=(ReportTable(key="values", title="冻结数值 / Frozen quantities", quantity_keys=("quantity-a",)),), disclosure_keys=("negative-a",))
    return snapshot, content


def test_numbers_inline_citations_and_disclosures_are_bound_and_deterministic():
    snapshot, content = fixture_report()
    files = render_report(snapshot, content)
    assert files == render_report(snapshot, content)
    assert set(files) == {"report.md", "report.tex", "references.bib", "claim-evidence.json"}
    assert b"{{quantity:" not in files["report.md"] + files["report.tex"]
    assert files["report.md"].count(b"-0.125") == 3
    manifest = json.loads(files["claim-evidence.json"])
    assert manifest["tables"][0]["rows"][0]["value"] == -.125
    assert manifest["tables"][0]["rows"][0]["data"]["result_id"] == "result-a"
    assert manifest["claims"][1]["locations"] == [{"block": "abstract", "occurrence": 1}, {"block": "results", "occurrence": 2}]
    citation = manifest["references"][0]["key"]
    tex = files["report.tex"].decode()
    assert "\\cite{" + citation + "}" in tex
    assert "\\bibliography{references}" in tex
    assert "year=" not in files["references.bib"].decode()
    assert "原阴性结果保留" in tex
    omitted = content.model_copy(update={"disclosure_keys": ()})
    assert "原阴性结果保留" in render_report(snapshot, omitted)["report.md"].decode()


def test_tex_and_bibliography_payloads_cannot_be_executed():
    snapshot, content = fixture_report()
    injected = r"\input{secret}\write18{run} & 100% # _ $"
    claims = (content.claims[0].model_copy(update={"text": injected}), content.claims[1])
    content = content.model_copy(update={"title": injected, "claims": claims})
    files = render_report(snapshot, content)
    text = files["report.tex"].decode()
    assert r"\input{secret}" not in text and r"\write18{run}" not in text
    assert r"\textbackslash{}input\{secret\}" in text
    assert r"\&" in files["references.bib"].decode()


@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), True, "0.25"])
def test_missing_or_nonfinite_quantities_never_become_zero(value):
    snapshot, content = fixture_report()
    quantity = snapshot.basis[1].model_copy(update={"data": {**snapshot.basis[1].data, "value": value}})
    snapshot = snapshot.model_copy(update={"basis": (snapshot.basis[0], quantity)})
    with pytest.raises(FrameworkError):
        render_report(snapshot, content)


def test_missing_quantity_and_conflicting_source_metadata_fail_explicitly():
    snapshot, content = fixture_report()
    claim = content.claims[1].model_copy(update={"text": "{{quantity:missing}}"})
    with pytest.raises(FrameworkError):
        render_report(snapshot, content.model_copy(update={"claims": (content.claims[0], claim)}))
    other = snapshot.basis[0].model_copy(update={"key": "source-b", "data": {**snapshot.basis[0].data,
        "source": {**snapshot.basis[0].data["source"], "title": "Conflicting title"}}})
    claims = (content.claims[0].model_copy(update={"basis_keys": ("source-a", "source-b")}), content.claims[1])
    with pytest.raises(FrameworkError):
        render_report(snapshot.model_copy(update={"basis": (*snapshot.basis, other)}), content.model_copy(update={"claims": claims}))


@pytest.mark.parametrize("language", ["zh-CN", "en"])
@pytest.mark.parametrize("metric", ["mse", "brier"])
def test_snapshot_cutoff_and_fixed_formula_bind_exact_analysis(language, metric):
    snapshot, content = fixture_report(language, metric)
    files = render_report(snapshot, content)
    manifest = json.loads(files["claim-evidence.json"])
    assert manifest["snapshot_as_of"] == snapshot.as_of
    assert manifest["snapshot_notice"] in files["report.md"].decode()
    assert manifest["snapshot_notice"] in files["report.tex"].decode()
    assert ("不保证其内容在当前仍然有效" if language == "zh-CN" else "does not guarantee current validity") in manifest["snapshot_notice"]
    formula, = manifest["formulas"]
    assert {key: formula[key] for key in ("analysis_id", "analysis_spec_id", "formula_version", "metric")} == {
        "analysis_id": "analysis-a", "analysis_spec_id": "spec-a", "formula_version": FORMULA_VERSION, "metric": metric}
    assert len(formula["latex"]) == 4
    assert "(\\widehat{\\theta}_{igj}-\\theta_i)^2" in formula["latex"][0] if metric == "mse" else "(p_{igj}-y_i)^2" in formula["latex"][0]
    assert formula["latex"][2] == r"\Delta_i=\overline{L}_{i,b}-\overline{L}_{i,c}"
    for expression in formula["latex"]:
        assert expression in files["report.md"].decode() and expression in files["report.tex"].decode()
    assert files["report.tex"].count(b"\\begin{gathered}") == 1
    assert files["report.tex"].count(b"\\[") == 1
    binding = manifest["claims"][1]["bindings"][0]
    assert binding["analysis_id"] == "analysis-a" and binding["analysis_spec_id"] == "spec-a"
    assert binding["formula_version"] == FORMULA_VERSION
    assert manifest["tables"][0]["rows"][0]["value"] == -.125
    assert manifest["tables"][0]["rows"][0]["data"]["confidence"] == .95


@pytest.mark.parametrize("field,replacement", [
    ("metric", None), ("metric", "accuracy"), ("direction", None), ("direction", "higher"),
    ("aggregation", None), ("aggregation", "mean_of_all_records"),
    ("analysis_id", None), ("analysis_spec_id", None),
])
def test_formula_requires_explicit_supported_definition_and_version(field, replacement):
    snapshot, content = fixture_report()
    data = dict(snapshot.basis[1].data)
    if replacement is None:
        data.pop(field)
    else:
        data[field] = replacement
    changed = snapshot.basis[1].model_copy(update={"data": data})
    files = render_report(snapshot.model_copy(update={"basis": (snapshot.basis[0], changed)}), content)
    assert json.loads(files["claim-evidence.json"])["formulas"] == []
    assert b"\\ell_{igj}" not in files["report.tex"] and b"$$" not in files["report.md"]
    assert snapshot.as_of in files["report.md"].decode()


def test_formulas_deduplicate_quantities_but_keep_distinct_analysis_versions():
    snapshot, content = fixture_report()
    quantity = snapshot.basis[1]
    per_unit = quantity.model_copy(update={"key": "unit-a", "data": {**quantity.data,
        "key": "improvement", "unit_id": "unit-a"}})
    later = quantity.model_copy(update={"key": "quantity-b", "object_id": "analysis-b", "data": {
        **quantity.data, "analysis_id": "analysis-b", "analysis_spec_id": "spec-b", "metric": "brier"}})
    snapshot = snapshot.model_copy(update={"basis": (*snapshot.basis, per_unit, later)})
    table = content.tables[0].model_copy(update={"quantity_keys": (quantity.key, per_unit.key, later.key)})
    files = render_report(snapshot, content.model_copy(update={"tables": (table,)}))
    formulas = json.loads(files["claim-evidence.json"])["formulas"]
    assert len(formulas) == 2
    assert formulas[0]["basis_keys"] == ["quantity-a", "unit-a"]
    assert formulas[1]["analysis_id"] == "analysis-b" and formulas[1]["analysis_spec_id"] == "spec-b"
    assert "analysis-b" in files["report.md"].decode() and "spec-b" in files["report.md"].decode()


def test_formula_version_labels_cannot_execute_tex():
    snapshot, content = fixture_report()
    injected = r"analysis-\input{secret}"
    quantity = snapshot.basis[1].model_copy(update={"data": {**snapshot.basis[1].data,
        "analysis_id": injected, "latex": r"\input{secret}"}})
    files = render_report(snapshot.model_copy(update={"basis": (snapshot.basis[0], quantity)}), content)
    assert r"\input{secret}" not in files["report.tex"].decode()
    formula, = json.loads(files["claim-evidence.json"])["formulas"]
    assert formula["analysis_id"] == injected and all(r"\input" not in text for text in formula["latex"])
