def test_v2_benchmark_reports_control_only_and_removes_synthetic_stores(tmp_path):
    from tools.state_store_v2_benchmark import run
    output = tmp_path / "benchmark"
    report = run(output, counts=(2, 4))
    assert report["checks"]["workload_final_state_matches"] is True
    assert {row["version"] for row in report["samples"]} == {"v2"}
    assert all(row["control_logical_bytes"] > 0 and row["scientific_artifact_bytes"] == 0 for row in report["samples"])
    assert report["feature_acceptance_verdict"] == "not_run"
    assert sorted(p.name for p in output.iterdir()) == ["report.json"]
