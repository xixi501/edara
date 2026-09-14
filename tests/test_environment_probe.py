from edara.agent.environment_probe import validate_summary


def test_resource_summary_is_content_bound():
    value = {
        "schema_version": "edara.execution-resource-summary/v1",
        "host": {"platform": "test", "python": "3"},
        "disk": {"root": "D:/", "free_bytes": 1, "total_bytes": 2},
        "container": {"status": "unavailable"}, "gpu": {"status": "unavailable"},
        "model_candidates": [],
    }
    import hashlib
    from edara.agent.contracts import canonical_json_bytes
    value["probe_sha256"] = hashlib.sha256(canonical_json_bytes(value)).hexdigest()
    assert validate_summary(value)["probe_sha256"]
