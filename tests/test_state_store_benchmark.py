def test_v2_benchmark_reports_control_only_and_removes_synthetic_stores(tmp_path):
    from tools.state_store_v2_benchmark import run
    output = tmp_path / "benchmark"
    report = run(output, counts=(2, 4))
    assert report["checks"]["workload_final_state_matches"] is True
    assert {row["version"] for row in report["samples"]} == {"v2"}
    assert all(row["control_logical_bytes"] > 0 and row["scientific_artifact_bytes"] == 0 for row in report["samples"])
    assert report["feature_acceptance_verdict"] == "not_run"
    assert sorted(p.name for p in output.iterdir()) == ["report.json"]


def test_research_benchmark_measures_incremental_reads_and_full_audit(tmp_path):
    from tools.state_store_v2_benchmark import run
    output = tmp_path / 'research-benchmark'
    report = run(output, counts=(1,), research_counts=(1, 2))
    first, second = report['research_samples']
    assert first['request_records'] < second['request_records']
    assert first['evidence_records'] < second['evidence_records']
    assert second['incremental']['new_chunks'] > 0
    for row in (first, second):
        assert row['unchanged']['object_reads'] == row['unchanged']['encoded_texts'] == 0
        assert row['raw_response_bytes'] > 0 and row['artifact_bytes'] > 0 and row['index_bytes'] > 0
        assert row['rebuilt_query_equal'] and row['audit_verdict'] == 'passed'
        assert row['incremental']['retrieval_units'] <= 6000
    assert sorted(p.name for p in output.iterdir()) == ['report.json']
