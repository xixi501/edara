"""Registry history is explicit, immutable evidence, never a missing-file fallback."""
from copy import deepcopy
import hashlib
import json

import pytest

from evaluation import feature_registry as registry


BASE = "b" * 40
HISTORY = "c" * 40
OTHER = "d" * 40
OLD_ID = "P222-X1"
LEGACY_ID = "P333-X1"
NEW_ID = "P333-X44"
LEGACY_PATH = "src/legacy.py"
LEGACY_NODE = "tests/test_legacy.py::TestHistorical::test_saved[one]"
RESULT_PATH = "evidence/original.json"
RESULT_BYTES = b'{"schema_version":"fixture-result/v1","status":"passed"}\n'
BASE_BYTES = b"BASELINE = True\n"
TEST_BYTES = b"class TestHistorical:\n    def test_saved(self):\n        pass\n"


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _feature(identity, *, current=False):
    inputs = [{"path": "src/baseline.py", "sha256": _sha(BASE_BYTES)}]
    return {
        "feature_id": identity, "title": "Bound reference fixture", "stages": ["governance"],
        "status": "in_progress" if current else "accepted", "problem": "Preserve exact evidence",
        "expected_behavior": "Resolve only explicitly declared references", "non_goals": ["No scientific acceptance"],
        "consumers": ["Registry validator"], "dependencies": {"components": [], "feature_ids": []},
        "baseline": {"branch": "fixture", "commit": BASE, "dirty": False, "dirty_patch_sha256": None,
                     "inputs": inputs, "input_bundle_sha256": registry.canonical_input_bundle_sha256(inputs),
                     "observation": "Fixed bytes"},
        "implementation": {"boundary": "Reference validation only", "commits": [] if current else [BASE],
                           "paths": ["src/current.py" if current else LEGACY_PATH]},
        "acceptance": {"fixed_tests": ["tests/test_current.py::test_current" if current else LEGACY_NODE],
                       "historical_backtest": {"applicable": False, "cases": [], "manifest": None,
                                               "reason": "No historical run execution"},
                       "metrics": [{"metric_id": "exact_binding", "evidence_field": "exact_binding",
                                    "operator": "eq", "target": True}]},
        "authoritative_docs": ["README.md"],
        "result": None if current else {"bound_commit": BASE, "evidence_boundary": "repository",
                   "location": RESULT_PATH, "schema_version": "fixture-result/v1", "sha256": _sha(RESULT_BYTES),
                   "verdict": "passed", "verdict_field": "status"},
        "rollback": {"strategy": "git_revert", "commits": [] if current else [BASE], "preserve_evidence": True},
    }


@pytest.fixture
def registry_case(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    for directory in ("src", "tests", "docs", "evidence"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / "src/current.py").write_text("CURRENT = True\n")
    (root / "tests/test_current.py").write_text("def test_current():\n    pass\n")
    (root / "README.md").write_text("Fixture\n")
    (root / "docs/docset.json").write_text(json.dumps({"documents": [{"path": "README.md"}]}))
    old, legacy, new = _feature(OLD_ID), _feature(LEGACY_ID), _feature(NEW_ID, current=True)
    frozen = json.dumps({"features": [old, legacy]}, sort_keys=True).encode()
    scope = {"schema_version": registry.SCOPE_SCHEMA_V2, "current_feature_prefix": "P333-",
             "historical_snapshot": {"commit": registry.HISTORICAL_REGISTRY_COMMIT,
                 "path": registry.HISTORICAL_REGISTRY_PATH, "sha256": _sha(frozen)},
             "historical_result_snapshots": {}, "contract": "History remains separate from current acceptance",
             "historical_reference_snapshots": {LEGACY_ID: [{"commit": HISTORY,
                 "implementation_paths": [LEGACY_PATH], "fixed_tests": [LEGACY_NODE]}]}}
    data = {"schema_version": registry.REGISTRY_SCHEMA, "registry_id": registry.REGISTRY_ID,
            "status_values": list(registry.STATUS_VALUES), "features": [deepcopy(old), deepcopy(legacy), new],
            "validation_scope": scope}
    objects = {(registry.HISTORICAL_REGISTRY_COMMIT, registry.HISTORICAL_REGISTRY_PATH): frozen,
               (registry.HISTORICAL_REGISTRY_COMMIT, RESULT_PATH): RESULT_BYTES,
               (BASE, "src/baseline.py"): BASE_BYTES,
               (HISTORY, LEGACY_PATH): b"HISTORICAL = True\n",
               (HISTORY, LEGACY_NODE.split("::", 1)[0]): TEST_BYTES}
    calls = []

    def git_bytes(repo_root, requested):
        assert repo_root == root
        calls.extend(requested)
        result = {}
        for key in requested:
            if key not in objects:
                raise registry.FeatureRegistryError(f"baseline Git object cannot be resolved: {key}")
            result[key] = objects[key]
        return result

    monkeypatch.setattr(registry, "_git_file_bytes_batch", git_bytes)
    return {"root": root, "data": data, "objects": objects, "calls": calls}


def _load(case):
    path = case["root"] / "registry.json"
    path.write_text(json.dumps(case["data"], ensure_ascii=False, indent=2) + "\n")
    summary = {}
    result = registry.load_feature_registry(path, repo_root=case["root"], validation=summary)
    return result, summary


def test_v2_historical_references_validate_exact_git_files_and_nodes(registry_case):
    case = registry_case
    assert not (case["root"] / LEGACY_PATH).exists()
    original_result = deepcopy(case["data"]["features"][1]["result"])
    _, summary = _load(case)
    assert (HISTORY, LEGACY_PATH) in case["calls"]
    assert (HISTORY, LEGACY_NODE.split("::", 1)[0]) in case["calls"]
    assert summary["historical_reference_feature_count"] == 1
    assert summary["historical_implementation_file_count"] == 1
    assert summary["historical_fixed_test_node_count"] == 1
    assert summary["historical_reference_blob_count"] == 2
    assert summary["historical_references_are_current_implementation"] is False
    assert summary["current_implementation_reference_count"] == 1
    assert summary["current_test_reference_count"] == 1
    assert summary["historical_acceptance_is_current_acceptance"] is False
    assert case["data"]["features"][1]["result"] == original_result


@pytest.mark.parametrize("identity", [NEW_ID, "P333-X96"])
def test_historical_reference_cannot_cover_a_new_feature(registry_case, identity):
    case = registry_case
    case["data"]["features"][2]["feature_id"] = identity
    case["data"]["validation_scope"]["historical_reference_snapshots"] = {identity: [{
        "commit": HISTORY, "implementation_paths": ["src/current.py"],
        "fixed_tests": ["tests/test_current.py::test_current"]}]}
    case["objects"][(HISTORY, "src/current.py")] = b"CURRENT = True\n"
    case["objects"][(HISTORY, "tests/test_current.py")] = b"def test_current(): pass\n"
    with pytest.raises(registry.FeatureRegistryError, match="existing frozen current-prefix feature"):
        _load(case)


@pytest.mark.parametrize("reference", ["implementation", "test_node"])
def test_undeclared_current_reference_remains_required(registry_case, reference):
    case = registry_case
    feature = case["data"]["features"][1]
    if reference == "implementation":
        feature["implementation"]["paths"].append("src/missing_current.py")
        expected = "implementation path does not exist"
    else:
        feature["acceptance"]["fixed_tests"].append("tests/test_current.py::test_missing")
        expected = "current fixed test node does not exist"
    with pytest.raises(registry.FeatureRegistryError, match=expected):
        _load(case)


@pytest.mark.parametrize("case_name", ["bad_commit", "missing_revision", "missing_blob", "missing_node",
    "extra_file", "extra_node", "overlap", "duplicate_commit", "unsupported_schema", "empty_reference",
    "empty_feature_references", "missing_map", "extra_field", "foreign_namespace", "absolute_path", "invalid_test_syntax"])
def test_invalid_historical_reference_is_rejected(registry_case, case_name):
    case = registry_case
    scope = case["data"]["validation_scope"]
    reference = scope["historical_reference_snapshots"][LEGACY_ID][0]
    if case_name == "bad_commit":
        reference["commit"] = "HEAD"
    elif case_name == "missing_revision":
        reference["commit"] = OTHER
    elif case_name == "missing_blob":
        del case["objects"][(HISTORY, LEGACY_PATH)]
        (case["root"] / LEGACY_PATH).write_text("CURRENT_CANNOT_SUBSTITUTE = True\n")
    elif case_name == "missing_node":
        case["objects"][(HISTORY, LEGACY_NODE.split("::", 1)[0])] = b"def test_other(): pass\n"
    elif case_name == "extra_file":
        reference["implementation_paths"].append("src/not_declared.py")
    elif case_name == "extra_node":
        reference["fixed_tests"].append("tests/test_legacy.py::test_not_declared")
    elif case_name == "overlap":
        duplicate = deepcopy(reference)
        duplicate["commit"] = OTHER
        scope["historical_reference_snapshots"][LEGACY_ID].append(duplicate)
    elif case_name == "duplicate_commit":
        reference["fixed_tests"] = []
        scope["historical_reference_snapshots"][LEGACY_ID].append({
            "commit": HISTORY, "implementation_paths": [], "fixed_tests": [LEGACY_NODE]})
    elif case_name == "unsupported_schema":
        scope["schema_version"] = "edara.feature-registry-scope/v99"
    elif case_name == "empty_reference":
        reference["implementation_paths"] = reference["fixed_tests"] = []
    elif case_name == "empty_feature_references":
        scope["historical_reference_snapshots"][LEGACY_ID] = []
    elif case_name == "missing_map":
        del scope["historical_reference_snapshots"]
    elif case_name == "extra_field":
        reference["allow_missing"] = True
    elif case_name == "foreign_namespace":
        scope["historical_reference_snapshots"] = {OLD_ID: [reference]}
    elif case_name == "absolute_path":
        reference["implementation_paths"] = ["/outside.py"]
    elif case_name == "invalid_test_syntax":
        case["objects"][(HISTORY, LEGACY_NODE.split("::", 1)[0])] = b"def broken(:\n"
    with pytest.raises(registry.FeatureRegistryError):
        _load(case)


@pytest.mark.parametrize("guard", ["snapshot_sha", "historical_record", "original_result", "changed_current_result"])
def test_original_frozen_snapshot_and_results_remain_guarded(registry_case, guard):
    case = registry_case
    if guard == "snapshot_sha":
        case["data"]["validation_scope"]["historical_snapshot"]["sha256"] = "f" * 64
        expected = "historical registry snapshot SHA-256 mismatch"
    elif guard == "historical_record":
        case["data"]["features"][0]["problem"] = "Unauthorized historical edit"
        expected = "historical entry differs"
    elif guard == "original_result":
        case["objects"][(registry.HISTORICAL_REGISTRY_COMMIT, RESULT_PATH)] = RESULT_BYTES + b" "
        expected = "result SHA-256 mismatch"
    else:
        result = case["data"]["features"][1]["result"]
        result["location"] = "evidence/new.json"
        (case["root"] / result["location"]).write_text('{"status":"failed"}')
        expected = "result SHA-256 mismatch"
    with pytest.raises(registry.FeatureRegistryError, match=expected):
        _load(case)


def test_explicit_retired_references_do_not_require_last_implementation_commit(registry_case):
    case = registry_case
    case["data"]["features"][1]["status"] = "retired"
    _load(case)
    assert (BASE, LEGACY_PATH) not in case["calls"]
    assert (BASE, LEGACY_NODE.split("::", 1)[0]) not in case["calls"]


def test_v1_keeps_current_paths_and_does_not_accept_v2_declarations(registry_case):
    case = registry_case
    scope = case["data"]["validation_scope"]
    scope["schema_version"] = registry.SCOPE_SCHEMA
    with pytest.raises(registry.FeatureRegistryError, match="fields differ"):
        _load(case)
    del scope["historical_reference_snapshots"]
    with pytest.raises(registry.FeatureRegistryError, match="implementation path does not exist"):
        _load(case)
    (case["root"] / LEGACY_PATH).write_text("CURRENT = True\n")
    (case["root"] / LEGACY_NODE.split("::", 1)[0]).write_bytes(TEST_BYTES)
    _, summary = _load(case)
    assert "historical_reference_feature_count" not in summary


def test_v1_retired_references_keep_the_original_commit_requirement(registry_case):
    case = registry_case
    scope = case["data"]["validation_scope"]
    scope["schema_version"] = registry.SCOPE_SCHEMA
    del scope["historical_reference_snapshots"]
    case["data"]["features"][1]["status"] = "retired"
    with pytest.raises(registry.FeatureRegistryError, match="Git object cannot be resolved"):
        _load(case)
    case["objects"][(BASE, LEGACY_PATH)] = b"LEGACY = True\n"
    case["objects"][(BASE, LEGACY_NODE.split("::", 1)[0])] = TEST_BYTES
    _load(case)


@pytest.mark.parametrize("field", ["source_version", "source_sha256", "source_tree_sha256"])
def test_maintenance_source_identities_require_same_named_evidence(tmp_path, field):
    value = "a" * 64
    entry = {"status": "in_progress", "evidence": "proof.json#item", field: value}
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps({"item": {field: value}}))
    registry._validate_maintenance({"fix": entry}, "maintenance")
    registry._verify_maintenance(tmp_path, {"fix": entry})
    entry[field] = "not-a-sha256"
    with pytest.raises(registry.FeatureRegistryError, match="lowercase SHA-256"):
        registry._validate_maintenance({"fix": entry}, "maintenance")
    entry[field] = value
    other = "source_sha256" if field == "source_version" else "source_version"
    proof.write_text(json.dumps({"item": {other: value}}))
    with pytest.raises(registry.FeatureRegistryError, match="differs from its evidence"):
        registry._verify_maintenance(tmp_path, {"fix": entry})


def test_accepted_maintenance_still_requires_explicit_accepted_evidence(tmp_path):
    (tmp_path / "proof.json").write_text(json.dumps({"item": {"status": "passed"}}))
    entry = {"status": "accepted", "evidence": "proof.json#item"}
    with pytest.raises(registry.FeatureRegistryError, match="accepted maintenance lacks accepted evidence"):
        registry._verify_maintenance(tmp_path, {"fix": entry})


def test_direct_repository_verification_rejects_overlapping_history(registry_case):
    case = registry_case
    declarations = case["data"]["validation_scope"]["historical_reference_snapshots"][LEGACY_ID]
    duplicate = deepcopy(declarations[0])
    duplicate["commit"] = OTHER
    declarations.append(duplicate)
    with pytest.raises(registry.FeatureRegistryError, match="unique and non-overlapping"):
        registry._verify_repository_references(case["data"], case["root"])



def _dirty_baseline(case, *, separate_input=True):
    baseline = case["data"]["features"][2]["baseline"]
    baseline["dirty"] = True
    baseline["dirty_patch_sha256"] = "a" * 64
    if separate_input:
        baseline["inputs"] = [{"path": "src/uncommitted.py", "sha256": _sha(b"UNCOMMITTED = True\n")}]
        baseline["input_bundle_sha256"] = registry.canonical_input_bundle_sha256(baseline["inputs"])
    return baseline


def _saved_baseline_declaration(case):
    case["data"]["validation_scope"]["working_tree_baseline_snapshots"] = {
        NEW_ID: {"manifest": "evidence/saved-baseline.json", "sha256": "e" * 64}}


def _mock_baseline_verifier(monkeypatch, verifier):
    import sys
    import types
    module = types.ModuleType("evaluation.registry_baseline_snapshots")
    module.verify_working_tree_baselines = verifier
    monkeypatch.setitem(sys.modules, module.__name__, module)


def test_dirty_baseline_without_saved_snapshot_remains_git_bound(registry_case):
    case = registry_case
    _dirty_baseline(case)
    with pytest.raises(registry.FeatureRegistryError, match="Git object cannot be resolved"):
        _load(case)
    assert (BASE, "src/uncommitted.py") in case["calls"]


def test_verified_working_tree_baseline_skips_only_its_git_inputs(registry_case, monkeypatch):
    case = registry_case
    before = deepcopy(_dirty_baseline(case))
    _saved_baseline_declaration(case)
    verified_calls = []

    def verify(data, root):
        assert data == case["data"] and root == case["root"]
        verified_calls.append(NEW_ID)
        return {"feature_ids": {NEW_ID}, "summary": {"working_tree_baseline_feature_count": 1}}

    _mock_baseline_verifier(monkeypatch, verify)
    _, summary = _load(case)
    assert verified_calls == [NEW_ID]
    assert (BASE, "src/uncommitted.py") not in case["calls"]
    assert (BASE, "src/baseline.py") in case["calls"]
    assert summary["working_tree_baseline_feature_count"] == 1
    assert case["data"]["features"][2]["baseline"] == before


def test_v1_rejects_working_tree_baseline_snapshots(registry_case):
    case = registry_case
    scope = case["data"]["validation_scope"]
    scope["schema_version"] = registry.SCOPE_SCHEMA
    del scope["historical_reference_snapshots"]
    _saved_baseline_declaration(case)
    with pytest.raises(registry.FeatureRegistryError, match="fields differ"):
        _load(case)


def test_working_tree_snapshot_failure_never_falls_back_to_git(registry_case, monkeypatch):
    case = registry_case
    _dirty_baseline(case, separate_input=False)
    _saved_baseline_declaration(case)

    def reject(data, root):
        raise registry.FeatureRegistryError("saved baseline archive hash mismatch")

    _mock_baseline_verifier(monkeypatch, reject)
    with pytest.raises(registry.FeatureRegistryError, match="archive hash mismatch"):
        _load(case)
    assert (BASE, "src/baseline.py") not in case["calls"]


@pytest.mark.parametrize("returned", [set(), {NEW_ID, LEGACY_ID}])
def test_working_tree_verifier_must_cover_exactly_declared_features(registry_case, monkeypatch, returned):
    case = registry_case
    _dirty_baseline(case)
    _saved_baseline_declaration(case)
    _mock_baseline_verifier(monkeypatch, lambda data, root: {"feature_ids": returned, "summary": {}})
    with pytest.raises(registry.FeatureRegistryError, match="exactly the declarations"):
        _load(case)


@pytest.mark.parametrize("invalid", ["absolute_manifest", "parent_manifest", "bad_hash", "extra_field"])
def test_working_tree_baseline_declaration_has_a_strict_schema(registry_case, invalid):
    case = registry_case
    _saved_baseline_declaration(case)
    reference = case["data"]["validation_scope"]["working_tree_baseline_snapshots"][NEW_ID]
    if invalid == "absolute_manifest":
        reference["manifest"] = "/outside.json"
    elif invalid == "parent_manifest":
        reference["manifest"] = "../outside.json"
    elif invalid == "bad_hash":
        reference["sha256"] = "not-a-hash"
    else:
        reference["allow_missing"] = True
    with pytest.raises(registry.FeatureRegistryError):
        _load(case)



@pytest.mark.parametrize("object_type", ["tree", "blob", "tag"])
def test_git_batch_requires_actual_commit_before_reading_paths(tmp_path, monkeypatch, object_type):
    from types import SimpleNamespace
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert command[-1].startswith("--batch-check")
        return SimpleNamespace(returncode=0, stdout=(BASE + " " + object_type + "\n").encode(), stderr=b"")

    monkeypatch.setattr(registry.subprocess, "run", run)
    with pytest.raises(registry.FeatureRegistryError, match="existing local Git commit"):
        registry._git_file_bytes_batch(tmp_path, [(BASE, "src/value.py")])
    assert len(calls) == 1


def test_git_batch_reuses_isolated_environment_for_type_and_blob_reads(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    redirects = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                 "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                 "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0",
                 "GIT_CONFIG_VALUE_0"}
    for key in redirects:
        monkeypatch.setenv(key, "untrusted-environment")
    monkeypatch.setenv("GIT_NO_REPLACE_OBJECTS", "0")
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "0")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    monkeypatch.setenv("GIT_OPTIONAL_LOCKS", "1")
    original = b"ORIGINAL_COMMIT_BYTES\n"
    replaced = b"REPLACEMENT_OR_REDIRECTED_BYTES\n"
    seen = []

    def run(command, **kwargs):
        env = kwargs.get("env", os.environ)
        seen.append(dict(env))
        safe = not redirects.intersection(env) and env.get("GIT_NO_REPLACE_OBJECTS") == "1"
        if command[-1].startswith("--batch-check"):
            kind = "commit" if safe else "tree"
            return SimpleNamespace(returncode=0, stdout=(BASE + " " + kind + "\n").encode(), stderr=b"")
        assert command[-1] == "--batch"
        raw = original if safe else replaced
        header = ("e" * 40 + " blob " + str(len(raw)) + "\n").encode()
        return SimpleNamespace(returncode=0, stdout=header + raw + b"\n", stderr=b"")

    monkeypatch.setattr(registry.subprocess, "run", run)
    assert registry._git_file_bytes_batch(tmp_path, [(BASE, "src/value.py")]) == {(BASE, "src/value.py"): original}
    assert len(seen) == 2 and seen[0] == seen[1]
    for env in seen:
        assert not redirects.intersection(env)
        assert env["GIT_NO_REPLACE_OBJECTS"] == env["GIT_NO_LAZY_FETCH"] == "1"
        assert env["GIT_TERMINAL_PROMPT"] == env["GIT_OPTIONAL_LOCKS"] == "0"


def test_real_git_tree_cannot_impersonate_commit_under_ambient_redirection(tmp_path, monkeypatch):
    from pathlib import Path
    from evaluation.registry_baseline_snapshots import _verify_commits
    root = Path(__file__).resolve().parents[2]
    env = _verify_commits(root, {registry.HISTORICAL_REGISTRY_COMMIT})
    command = ["git", "--no-optional-locks", "-C", str(root)]
    commit = registry.subprocess.check_output([*command, "rev-parse", "HEAD"], env=env).decode().strip()
    tree = registry.subprocess.check_output([*command, "rev-parse", "HEAD^{tree}"], env=env).decode().strip()
    original = registry.subprocess.check_output([*command, "show", commit + ":README.md"], env=env)
    assert registry.subprocess.check_output([*command, "show", tree + ":README.md"], env=env) == original
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE"):
        monkeypatch.setenv(key, str(tmp_path / "not-the-authorized-repository"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.worktree")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(tmp_path))
    monkeypatch.setenv("GIT_NO_REPLACE_OBJECTS", "0")
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "0")
    assert registry._git_file_bytes_batch(root, [(commit, "README.md")]) == {(commit, "README.md"): original}
    with pytest.raises(registry.FeatureRegistryError, match="existing local Git commit"):
        registry._git_file_bytes_batch(root, [(tree, "README.md")])


def test_closed_docset_manifest_and_docs_directory_have_zero_unregistered_markdown():
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    docset = json.loads((repo_root / "docs" / "docset.json").read_text(encoding="utf-8"))

    assert docset["schema_version"] == "edara.public-docset/v2"
    assert docset["target_manual_document_count"] == 13
    assert docset["policies"]["manual_markdown_set"] == "closed"

    documents = docset["documents"]
    assert len(documents) == 13
    registered_paths = [item["path"] for item in documents]
    assert len(set(registered_paths)) == 13

    for rel_path in registered_paths:
        assert (repo_root / rel_path).is_file(), f"Missing registered doc: {rel_path}"

    docs_markdown = {
        path.relative_to(repo_root).as_posix()
        for path in (repo_root / "docs").rglob("*.md")
    }
    unregistered_docs_md = sorted(docs_markdown - set(registered_paths))
    assert unregistered_docs_md == [], f"Unregistered markdown under docs/: {unregistered_docs_md}"


def test_repository_feature_registry_manifest_validates_all_paths_tests_and_docs():
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    manifest_path = repo_root / "evaluation" / "manifests" / "feature-registry-v1.json"
    assert manifest_path.is_file()

    summary = {}
    loaded = registry.load_feature_registry(manifest_path, repo_root=repo_root, validation=summary)
    assert "validation_scope" not in loaded
    assert len(loaded["features"]) >= 9

    feature_ids = {feature["feature_id"] for feature in loaded["features"]}
    expected_ids = {
        "P333-X901",
        "P333-X902",
        "P333-X903",
        "P400-X1",
        "P400-X2",
        "P400-X3",
        "P400-X4",
        "P400-X5",
        "P400-X6",
    }
    assert expected_ids <= feature_ids

    docset = json.loads((repo_root / "docs" / "docset.json").read_text(encoding="utf-8"))
    docset_paths = {item["path"] for item in docset["documents"]}
    test_trees = {}

    for feature in loaded["features"]:
        assert set(feature["authoritative_docs"]) <= docset_paths
        if feature["status"] != "retired":
            for impl_path in feature["implementation"]["paths"]:
                assert (repo_root / impl_path).is_file(), f"Missing implementation path: {impl_path}"
            for node in feature["acceptance"]["fixed_tests"]:
                registry._verify_test_node(repo_root, node, test_trees)

