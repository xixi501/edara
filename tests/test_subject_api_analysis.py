from edara.agent.subject_api_analysis import check_collection_coverage


def _record(condition, replicate, status="completed"):
    return {"condition_id": condition, "replicate": replicate,
            "request_sha256": "a" * 64, "response_sha256": "b" * 64, "status": status}


def test_collection_coverage_detects_item_and_agent_replacement_with_equal_counts():
    records = [dict(_record('sync', replicate), item_id=item, agent_id=agent,
        round=round_number, provider_raw_sha256='c' * 64, model_content_sha256='d' * 64)
        for item in ('first', 'second') for agent in ('analyst', 'critic')
        for replicate in range(2) for round_number in range(2)]
    dimensions = dict(items=['first', 'second'], agents=['analyst', 'critic'], repetitions=2,
                      conditions=[{'condition_id': 'sync', 'rounds': 2}])
    assert check_collection_coverage(records, **dimensions)['complete']
    records[-1] = dict(records[0])
    coverage = check_collection_coverage(records, **dimensions)
    assert coverage['observed_count'] == coverage['expected_count'] == 16
    assert not coverage['complete']
    assert {row['kind'] for row in coverage['issues']} == {'duplicate_group', 'missing_group'}
