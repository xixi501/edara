from __future__ import annotations

from edara.framework.flow.runner import run_existing

from tests.framework.test_p2_slice import _runner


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
