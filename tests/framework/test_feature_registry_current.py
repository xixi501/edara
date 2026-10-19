"""Current references remain strict while legacy records bind frozen Git bytes."""
from copy import deepcopy
import hashlib
import json

import pytest

from evaluation import feature_registry as registry


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    commit = registry.HISTORICAL_REGISTRY_COMMIT
    baseline = b"original implementation\n"
    result = b'{"schema_version":"fixture-result/v1","passed":true}\r\n'

    def feature(identifier, source, test):
        inputs = [{"path": source, "sha256": sha(baseline)}]
        return dict(feature_id=identifier, title="Fixture", stages=["cross-stage"],
            status="accepted", problem="Fixture problem", expected_behavior="Fixture behavior",
            non_goals=["No live execution"], consumers=["Fixture"],
            dependencies=dict(components=[], feature_ids=[]),
            baseline=dict(branch="fixture", commit=commit, dirty=False, dirty_patch_sha256=None,
                input_bundle_sha256=registry.canonical_input_bundle_sha256(inputs),
                inputs=inputs, observation="Frozen input"),
            implementation=dict(boundary="Fixture", commits=[commit], paths=[source]),
            acceptance=dict(fixed_tests=[test], metrics=[dict(metric_id="passed",
                evidence_field="passed", operator="eq", target=True)],
                historical_backtest=dict(applicable=False, cases=[], manifest=None, reason="Offline")),
            authoritative_docs=["README.md"], rollback=dict(commits=[commit],
                preserve_evidence=True, strategy="git_revert"),
            result=dict(bound_commit=commit, evidence_boundary="repository",
                location="evaluation/result.json", schema_version="fixture-result/v1",
                sha256=sha(result), verdict=True, verdict_field="passed"))

    legacy = feature("P24-X1", "src/edara/agent/old.py", "tests/test_old.py::test_old")
    current = feature("P333-X1", "src/edara/framework/current.py",
                      "tests/framework/test_current.py::test_current")
    frozen = dict(features=[current, legacy], registry_id=registry.REGISTRY_ID,
                  schema_version=registry.REGISTRY_SCHEMA, status_values=list(registry.STATUS_VALUES))
    snapshot = registry.canonical_json_bytes(frozen)
    value = deepcopy(frozen)
    value["validation_scope"] = dict(schema_version=registry.SCOPE_SCHEMA,
        current_feature_prefix="P333-", contract="Frozen historical entries; strict current references.",
        historical_snapshot=dict(commit=commit, path=registry.HISTORICAL_REGISTRY_PATH, sha256=sha(snapshot)),
        historical_result_snapshots={key: dict(commit=commit, line_endings="crlf")
                                     for key in ("P24-X1", "P333-X1")})
    git = {(commit, registry.HISTORICAL_REGISTRY_PATH): snapshot,
           (commit, current["implementation"]["paths"][0]): baseline,
           (commit, legacy["implementation"]["paths"][0]): baseline,
           (commit, "evaluation/result.json"): result.replace(b"\r\n", b"\n")}

    def read_git(root, objects):
        try:
            return {key: git[key] for key in objects}
        except KeyError as error:
            raise registry.FeatureRegistryError("baseline Git object cannot be resolved") from error

    monkeypatch.setattr(registry, "_git_file_bytes_batch", read_git)
    for name, raw in {
        "docs/docset.json": b'{"documents":[{"path":"README.md"}]}',
        "README.md": b"Fixture documentation\n",
        "src/edara/framework/current.py": baseline,
        "tests/framework/test_current.py": b"def test_current():\n    pass\n",
        "evaluation/result.json": result,
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    return tmp_path, value, git


def load(fixture):
    root, value, _ = fixture
    path = root / "registry.json"
    path.write_bytes(registry.canonical_json_bytes(value))
    summary = {}
    result = registry.load_feature_registry(path, repo_root=root, validation=summary)
    return result, summary


def test_historical_code_and_tests_may_be_absent_without_rewriting_acceptance(fixture):
    root, value, _ = fixture
    assert not (root / "src/edara/agent/old.py").exists()
    before = deepcopy(value["features"][1])
    loaded, summary = load(fixture)
    assert loaded["features"][1] == before
    assert summary["current_feature_count"] == summary["historical_feature_count"] == 1
    assert summary["frozen_result_count"] == 2
    assert summary["current_result_count"] == 0
    assert summary["historical_acceptance_is_current_acceptance"] is False
    assert summary["workspace_runtime_evidence"] == "not_read"


@pytest.mark.parametrize("path", ["src/edara/framework/current.py", "tests/framework/test_current.py"])
def test_missing_current_reference_is_rejected(fixture, path):
    (fixture[0] / path).unlink()
    with pytest.raises(registry.FeatureRegistryError, match="does not exist"):
        load(fixture)


def test_missing_current_test_interface_is_rejected(fixture):
    (fixture[0] / "tests/framework/test_current.py").write_text("def renamed(): pass\n")
    with pytest.raises(registry.FeatureRegistryError, match="test node does not exist"):
        load(fixture)


@pytest.mark.parametrize("tamper", ["entry", "snapshot_hash", "snapshot_commit", "result_reference", "encoding"])
def test_historical_tampering_is_rejected(fixture, tamper):
    _, value, _ = fixture
    scope = value["validation_scope"]
    if tamper == "entry":
        value["features"][1]["expected_behavior"] = "Changed historical claim"
    elif tamper == "snapshot_hash":
        scope["historical_snapshot"]["sha256"] = "0" * 64
    elif tamper == "snapshot_commit":
        scope["historical_snapshot"]["commit"] = "0" * 40
    elif tamper == "result_reference":
        scope["historical_result_snapshots"]["P24-X1"]["commit"] = "0" * 40
    else:
        scope["historical_result_snapshots"]["P24-X1"]["line_endings"] = "git"
    with pytest.raises(registry.FeatureRegistryError):
        load(fixture)


def test_new_result_is_verified_against_current_raw_bytes(fixture):
    root, value, _ = fixture
    raw = b'{"schema_version":"fixture-result/v1","passed":true,"new":true}\n'
    (root / "evaluation/new-result.json").write_bytes(raw)
    result = value["features"][0]["result"]
    result.update(location="evaluation/new-result.json", sha256=sha(raw))
    _, summary = load(fixture)
    assert summary["current_result_count"] == 1
    (root / "evaluation/new-result.json").write_bytes(raw + b" ")
    with pytest.raises(registry.FeatureRegistryError, match="result SHA-256 mismatch"):
        load(fixture)


def test_current_maintenance_resolves_fields_without_rebinding_historical_result(fixture):
    root, value, _ = fixture
    original = deepcopy(value["features"][0]["result"])
    value["features"][0]["maintenance"] = {"fix": dict(status="in_progress",
        evidence="evaluation/result.json#maintenance.fix", baseline_commit=registry.HISTORICAL_REGISTRY_COMMIT)}
    (root / "evaluation/result.json").write_text(json.dumps(dict(maintenance=dict(fix=dict(
        status="in_progress", baseline_commit=registry.HISTORICAL_REGISTRY_COMMIT)))), encoding="utf-8")
    loaded, summary = load(fixture)
    assert loaded["features"][0]["result"] == original
    assert summary["current_result_count"] == 0
    value["features"][0]["maintenance"]["fix"]["status"] = "accepted"
    with pytest.raises(registry.FeatureRegistryError, match="accepted maintenance"):
        load(fixture)


def test_current_maintenance_rejects_missing_evidence_fragment(fixture):
    fixture[1]["features"][0]["maintenance"] = {"fix": dict(status="in_progress",
        evidence="evaluation/result.json#maintenance.missing")}
    with pytest.raises(registry.FeatureRegistryError, match="field cannot be resolved"):
        load(fixture)


def test_windows_registry_checkout_does_not_change_the_validation_boundary(fixture):
    root, value, _ = fixture
    path = root / "registry.json"
    path.write_bytes(registry.canonical_json_bytes(value).replace(b"\n", b"\r\n"))
    assert registry.load_feature_registry(path, repo_root=root)["validation_scope"] == value["validation_scope"]


def test_historical_entry_cannot_receive_a_current_validation_report(fixture):
    loaded, summary = load(fixture)
    with pytest.raises(registry.FeatureRegistryError, match="historical feature"):
        registry.build_validation_report(loaded, feature_id="P24-X1",
            source_commit=registry.HISTORICAL_REGISTRY_COMMIT, validation=summary)
