from edara.agent.subject_api_analysis import check_response_coverage


def _record(condition, replicate, status="completed"):
    return {"condition_id": condition, "replicate": replicate,
            "request_sha256": "a" * 64, "response_sha256": "b" * 64, "status": status}


def test_subject_response_coverage_is_independent_of_model_numbers():
    records = [_record("single", 0), _record("discussion", 0)]
    checked = check_response_coverage(records, conditions=["single", "discussion"], repetitions=1)
    assert checked["complete"] is True


def test_subject_response_coverage_reports_missing_and_duplicate_groups():
    checked = check_response_coverage(
        [_record("single", 0), _record("single", 0)],
        conditions=["single", "discussion"], repetitions=1,
    )
    assert checked["complete"] is False
    assert {item["kind"] for item in checked["issues"]} == {"duplicate_group", "missing_group"}


def test_round_robin_coverage_requires_every_agent_round():
    records = [
        {**_record("discussion", 0), "agent_id": agent, "round": round_number}
        for agent in ("critic", "judge")
        for round_number in range(2)
    ]
    checked = check_response_coverage(
        records,
        conditions=["discussion"],
        repetitions=1,
        agents=["critic", "judge"],
        rounds=2,
    )
    assert checked["complete"] is True
    assert checked["protocol"] == "round_robin"
    assert checked["expected_count"] == 4
    missing = records[:-1]
    checked = check_response_coverage(
        missing,
        conditions=["discussion"],
        repetitions=1,
        agents=["critic", "judge"],
        rounds=2,
    )
    assert checked["complete"] is False
    assert any(item["kind"] == "missing_group" for item in checked["issues"])
