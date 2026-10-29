from __future__ import annotations

import json
from pathlib import Path

import pytest

from edara.framework.bench.case import (list_cases, load_public_case, materialize, p2_manifest_for_row,
                                         papers_for_row)
from edara.framework.bench.pipeline import run_row
from edara.framework.bench.cli import main as bench_main
from edara.framework.domain.contracts import FrameworkError


def _case(tmp_path: Path, *, refs: int = 3, extra: dict | None = None) -> Path:
    root = tmp_path / "papers"
    root.mkdir()
    references = []
    for index in range(refs):
        ref_id = f"ref-{index}"
        (root / f"{ref_id}.md").write_text(
            f"# Paper {index}\n\n## Abstract\n\nMarker-{index} statement.\n\n"
            f"## Method\n\nPaper {index} uses a distinct method.\n\n"
            f"## Results\n\nPaper {index} reports a result.\n", encoding="utf-8")
        references.append({"reference_id": ref_id, "title": f"Paper {index}",
                           "authors": ["A"], "doi": None, "arxiv_id": None,
                           "version": "v1", "pdf_url": f"https://example.org/{ref_id}.pdf"})
    value = {"schema_version": "edara.ai-idea-bench-case/v1", "case_id": "row-test",
             "split": "development", "setting": "development", "topic": "A test topic",
             "references": references, "source_boundary": "fixture"}
    if extra:
        value.update(extra)
    path = tmp_path / "case.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_public_case_accepts_three_to_five_references(tmp_path):
    case = load_public_case(_case(tmp_path, refs=3))
    assert case["case_id"] == "row-test"
    assert len(case["references"]) == 3


def test_private_answer_field_is_rejected(tmp_path):
    path = _case(tmp_path, extra={"answer": {"reference_idea": "secret"}})
    with pytest.raises(FrameworkError) as error:
        load_public_case(path)
    assert error.value.code == "invalid_public_case"


def test_materialize_and_papers_for_row(tmp_path):
    case_path = _case(tmp_path, refs=5)
    output = tmp_path / "row"
    result = materialize(case_path, pdf_root=tmp_path / "papers", output_dir=output)
    assert result["references"] == 5
    row = json.loads((output / "row.json").read_text(encoding="utf-8"))
    assert "answer" not in row
    assert len(list((output / "inputs").iterdir())) == 5
    papers = papers_for_row(output / "row.json")
    assert len(papers) == 5
    assert papers[0].reference_id == "ref-0"


def test_missing_reference_file_fails_closed(tmp_path):
    case_path = _case(tmp_path, refs=3)
    (tmp_path / "papers" / "ref-1.md").unlink()
    with pytest.raises(FrameworkError) as error:
        materialize(case_path, pdf_root=tmp_path / "papers", output_dir=tmp_path / "row")
    assert error.value.code == "reference_file_missing"


def test_list_and_cli(tmp_path, capsys):
    case_path = _case(tmp_path, refs=3)
    assert list_cases(tmp_path)[0]["case_id"] == "row-test"
    assert bench_main(["inspect", "--case", str(case_path)]) == 0
    assert bench_main(["list", "--root", str(tmp_path)]) == 0
    assert bench_main(["materialize", "--case", str(case_path), "--pdf-root",
                       str(tmp_path / "papers"), "--output", str(tmp_path / "row")]) == 0
    assert bench_main(["papers", "--row", str(tmp_path / "row" / "row.json")]) == 0


def test_p2_manifest_from_row(tmp_path):
    case_path = _case(tmp_path, refs=3)
    output = tmp_path / "row"
    materialize(case_path, pdf_root=tmp_path / "papers", output_dir=output)
    manifest = p2_manifest_for_row(output / "row.json")
    assert len(manifest["documents"]) == 3
    assert manifest["documents"][0]["reference_id"] == "ref-0"


def test_run_row_fake_end_to_end(tmp_path):
    case_path = _case(tmp_path, refs=3)
    row = tmp_path / "input-row"
    materialize(case_path, pdf_root=tmp_path / "papers", output_dir=row)
    result = run_row(row / "row.json", tmp_path / "pipeline", mode="fake")
    assert result["status"] == "done"
    assert result["p3"]["proposal_status"] == "accepted_with_limits"
    assert result["p4b"]["status"] == "evaluated"
    assert (tmp_path / "pipeline" / "proposal.md").exists()
    assert (tmp_path / "pipeline" / "p4b_baseline_report.md").exists()
    assert (tmp_path / "pipeline" / "pipeline.json").exists()
