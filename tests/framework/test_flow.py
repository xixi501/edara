from __future__ import annotations

from edara.framework.flow.runner import run_existing
from edara.framework.flow.full import run_full

from tests.framework.test_p2_slice import _runner
from tests.framework.test_bench_adapter import _case


def test_flow_resumes_p2_through_p3_and_p4b(tmp_path):
    runner = _runner(tmp_path)
    try:
        p2 = runner.run()
        assert p2["status"] == "done"
    finally:
        runner.close()
    result = run_existing(tmp_path / "workspace", mode="fake", repeats=2)
    assert result["status"] == "done"
    assert result["p3"]["proposal_id"]
    assert result["p4b"]["verdict"] in {"provisional_positive", "inconclusive"}
    assert (tmp_path / "workspace" / "flow.json").exists()


def test_full_fake_row_pipeline(tmp_path):
    case = _case(tmp_path, refs=3)
    from edara.framework.bench.case import materialize
    materialize(case, pdf_root=tmp_path / "papers", output_dir=tmp_path / "row")
    result = run_full(tmp_path / "row" / "row.json", tmp_path / "full", mode="fake")
    assert result["status"] == "done"
    assert result["p3"]["proposal_id"]
    assert result["p4b"]["verdict"] in {"provisional_positive", "inconclusive"}
