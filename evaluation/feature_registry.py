from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from io import BytesIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Mapping, Sequence


REGISTRY_SCHEMA = "edara.feature-registry/v1"
REPORT_SCHEMA = "edara.feature-registry-validation-report/v1"
REGISTRY_ID = "edara-public-features"
HISTORICAL_REGISTRY_COMMIT = "a025370d9b3869695df9fa363912bba8705ed516"
HISTORICAL_REGISTRY_PATH = "evaluation/manifests/feature-registry-v1.json"
SCOPE_SCHEMA = "edara.feature-registry-scope/v1"
SCOPE_SCHEMA_V2 = "edara.feature-registry-scope/v2"
MAINTENANCE_SOURCE_FIELDS = ("source_version", "source_sha256", "source_tree_sha256")
STATUS_VALUES = ("planned", "in_progress", "blocked", "accepted", "retired")
STAGE_VALUES = {
    "governance",
    "cross-stage",
    *(f"stage-{index}" for index in range(6)),
}

_FEATURE_ID = re.compile(r"P[0-9]+(?:-P[0-9]+)*-(?:(?:W|E|X)[0-9]+|X[0-9]+-W[0-9]+)\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class FeatureRegistryError(ValueError):
    """Raised when the feature registry violates its frozen contract."""


def _expect_keys(value: Mapping[str, object], expected: set[str], label: str) -> None:
    actual = set(value)
    if actual != expected:
        raise FeatureRegistryError(
            f"{label} fields differ: missing={sorted(expected - actual)}, "
            f"unknown={sorted(actual - expected)}"
        )


def _mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise FeatureRegistryError(f"{label} must be an object")
    return value


def _sequence(value: object, label: str) -> Sequence[object]:
    if not isinstance(value, list):
        raise FeatureRegistryError(f"{label} must be an array")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "\n" in value or "\r" in value:
        raise FeatureRegistryError(f"{label} must be a non-empty single-line string")
    return value


def _strings(value: object, label: str, *, required: bool = True) -> list[str]:
    values = _sequence(value, label)
    parsed = [_text(item, f"{label} item") for item in values]
    if required and not parsed:
        raise FeatureRegistryError(f"{label} must not be empty")
    if len(parsed) != len(set(parsed)):
        raise FeatureRegistryError(f"{label} must not contain duplicates")
    return parsed


def _relative_path(value: object, label: str) -> str:
    text = _text(value, label)
    posix = PurePosixPath(text)
    windows = PureWindowsPath(text)
    if (
        posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or ".." in posix.parts
        or "\\" in text
    ):
        raise FeatureRegistryError(f"{label} must be a relative POSIX path")
    return text


def _sha256(value: object, label: str) -> str:
    text = _text(value, label)
    if not _SHA256.fullmatch(text):
        raise FeatureRegistryError(f"{label} must be a lowercase SHA-256")
    return text


def _commit(value: object, label: str) -> str:
    text = _text(value, label)
    if not _COMMIT.fullmatch(text):
        raise FeatureRegistryError(f"{label} must be a full lowercase Git commit")
    return text


def canonical_input_bundle_sha256(inputs: Sequence[Mapping[str, str]]) -> str:
    encoded = json.dumps(
        list(inputs), ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def canonical_json_bytes(value: Mapping[str, object]) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _validate_baseline(value: object, label: str) -> None:
    baseline = _mapping(value, label)
    _expect_keys(
        baseline,
        {
            "branch",
            "commit",
            "dirty",
            "dirty_patch_sha256",
            "input_bundle_sha256",
            "inputs",
            "observation",
        },
        label,
    )
    _text(baseline["branch"], f"{label}.branch")
    _commit(baseline["commit"], f"{label}.commit")
    if not isinstance(baseline["dirty"], bool):
        raise FeatureRegistryError(f"{label}.dirty must be boolean")
    patch_sha = baseline["dirty_patch_sha256"]
    if baseline["dirty"]:
        _sha256(patch_sha, f"{label}.dirty_patch_sha256")
    elif patch_sha is not None:
        raise FeatureRegistryError(
            f"{label}.dirty_patch_sha256 must be null for a clean baseline"
        )
    _text(baseline["observation"], f"{label}.observation")
    inputs: list[dict[str, str]] = []
    for index, item in enumerate(_sequence(baseline["inputs"], f"{label}.inputs")):
        entry = _mapping(item, f"{label}.inputs[{index}]")
        _expect_keys(entry, {"path", "sha256"}, f"{label}.inputs[{index}]")
        inputs.append(
            {
                "path": _relative_path(
                    entry["path"], f"{label}.inputs[{index}].path"
                ),
                "sha256": _sha256(
                    entry["sha256"], f"{label}.inputs[{index}].sha256"
                ),
            }
        )
    if not inputs:
        raise FeatureRegistryError(f"{label}.inputs must not be empty")
    if len({item["path"] for item in inputs}) != len(inputs):
        raise FeatureRegistryError(f"{label}.inputs paths must be unique")
    expected = _sha256(
        baseline["input_bundle_sha256"], f"{label}.input_bundle_sha256"
    )
    if canonical_input_bundle_sha256(inputs) != expected:
        raise FeatureRegistryError(f"{label}.input_bundle_sha256 mismatch")


def _validate_historical_backtest(value: object, label: str) -> None:
    backtest = _mapping(value, label)
    _expect_keys(backtest, {"applicable", "cases", "manifest", "reason"}, label)
    applicable = backtest["applicable"]
    if not isinstance(applicable, bool):
        raise FeatureRegistryError(f"{label}.applicable must be boolean")
    cases = _strings(backtest["cases"], f"{label}.cases", required=False)
    if applicable:
        _relative_path(backtest["manifest"], f"{label}.manifest")
        if not cases or backtest["reason"] is not None:
            raise FeatureRegistryError(
                f"{label} applicable entries require cases and a null reason"
            )
    else:
        if backtest["manifest"] is not None or cases:
            raise FeatureRegistryError(
                f"{label} non-applicable entries cannot name a manifest or cases"
            )
        _text(backtest["reason"], f"{label}.reason")


def _validate_result(value: object, label: str) -> Mapping[str, object] | None:
    if value is None:
        return None
    result = _mapping(value, label)
    _expect_keys(
        result,
        {
            "bound_commit",
            "evidence_boundary",
            "location",
            "schema_version",
            "sha256",
            "verdict",
            "verdict_field",
        },
        label,
    )
    _commit(result["bound_commit"], f"{label}.bound_commit")
    if result["evidence_boundary"] not in {"repository", "workspace_runtime"}:
        raise FeatureRegistryError(f"{label}.evidence_boundary is unsupported")
    _relative_path(result["location"], f"{label}.location")
    _text(result["schema_version"], f"{label}.schema_version")
    _sha256(result["sha256"], f"{label}.sha256")
    if not isinstance(result["verdict"], (bool, str)):
        raise FeatureRegistryError(f"{label}.verdict must be boolean or string")
    _text(result["verdict_field"], f"{label}.verdict_field")
    return result


def _validate_feature(value: object, index: int) -> Mapping[str, object]:
    label = f"features[{index}]"
    feature = _mapping(value, label)
    _expect_keys(
        feature,
        {
            "acceptance",
            "authoritative_docs",
            "baseline",
            "consumers",
            "dependencies",
            "expected_behavior",
            "feature_id",
            "implementation",
            "non_goals",
            "problem",
            "result",
            "rollback",
            "stages",
            "status",
            "title",
        } | ({"maintenance"} if "maintenance" in feature else set()),
        label,
    )
    feature_id = _text(feature["feature_id"], f"{label}.feature_id")
    if not _FEATURE_ID.fullmatch(feature_id):
        raise FeatureRegistryError(f"{label}.feature_id is invalid")
    _text(feature["title"], f"{label}.title")
    stages = _strings(feature["stages"], f"{label}.stages")
    if not set(stages) <= STAGE_VALUES:
        raise FeatureRegistryError(f"{label}.stages contains an unsupported stage")
    if feature["status"] not in STATUS_VALUES:
        raise FeatureRegistryError(f"{label}.status is unsupported")
    _text(feature["problem"], f"{label}.problem")
    _text(feature["expected_behavior"], f"{label}.expected_behavior")
    _strings(feature["non_goals"], f"{label}.non_goals")
    _strings(feature["consumers"], f"{label}.consumers")
    if "maintenance" in feature:
        _validate_maintenance(feature["maintenance"], f"{label}.maintenance")

    dependencies = _mapping(feature["dependencies"], f"{label}.dependencies")
    _expect_keys(dependencies, {"components", "feature_ids"}, f"{label}.dependencies")
    _strings(
        dependencies["components"],
        f"{label}.dependencies.components",
        required=False,
    )
    _strings(
        dependencies["feature_ids"],
        f"{label}.dependencies.feature_ids",
        required=False,
    )
    _validate_baseline(feature["baseline"], f"{label}.baseline")

    implementation = _mapping(feature["implementation"], f"{label}.implementation")
    _expect_keys(
        implementation, {"boundary", "commits", "paths"}, f"{label}.implementation"
    )
    _text(implementation["boundary"], f"{label}.implementation.boundary")
    commits = _strings(
        implementation["commits"],
        f"{label}.implementation.commits",
        required=False,
    )
    for commit in commits:
        _commit(commit, f"{label}.implementation.commits")
    if feature["status"] == "retired" and not commits:
        raise FeatureRegistryError(f"{label} retired status requires a historical source commit")
    paths = _strings(implementation["paths"], f"{label}.implementation.paths")
    for path in paths:
        _relative_path(path, f"{label}.implementation.paths")

    acceptance = _mapping(feature["acceptance"], f"{label}.acceptance")
    _expect_keys(
        acceptance,
        {"fixed_tests", "historical_backtest", "metrics"},
        f"{label}.acceptance",
    )
    tests = _strings(acceptance["fixed_tests"], f"{label}.acceptance.fixed_tests")
    for node in tests:
        _relative_path(node.split("::", 1)[0], f"{label}.acceptance.fixed_tests")
        if "::" not in node:
            raise FeatureRegistryError(
                f"{label}.acceptance.fixed_tests must use pytest node IDs"
            )
    metrics = _sequence(acceptance["metrics"], f"{label}.acceptance.metrics")
    if not metrics:
        raise FeatureRegistryError(f"{label}.acceptance.metrics must not be empty")
    metric_ids: list[str] = []
    for metric_index, metric_value in enumerate(metrics):
        metric_label = f"{label}.acceptance.metrics[{metric_index}]"
        metric = _mapping(metric_value, metric_label)
        _expect_keys(
            metric, {"evidence_field", "metric_id", "operator", "target"}, metric_label
        )
        metric_ids.append(_text(metric["metric_id"], f"{metric_label}.metric_id"))
        _text(metric["evidence_field"], f"{metric_label}.evidence_field")
        if metric["operator"] not in {"eq", "gte", "lte"}:
            raise FeatureRegistryError(f"{metric_label}.operator is unsupported")
        if not isinstance(metric["target"], (bool, int, float, str)):
            raise FeatureRegistryError(f"{metric_label}.target must be scalar")
    if len(metric_ids) != len(set(metric_ids)):
        raise FeatureRegistryError(f"{label}.acceptance metric IDs must be unique")
    _validate_historical_backtest(
        acceptance["historical_backtest"], f"{label}.acceptance.historical_backtest"
    )

    docs = _strings(feature["authoritative_docs"], f"{label}.authoritative_docs")
    for path in docs:
        _relative_path(path, f"{label}.authoritative_docs")
    result = _validate_result(feature["result"], f"{label}.result")

    rollback = _mapping(feature["rollback"], f"{label}.rollback")
    _expect_keys(
        rollback, {"commits", "preserve_evidence", "strategy"}, f"{label}.rollback"
    )
    if rollback["strategy"] != "git_revert":
        raise FeatureRegistryError(f"{label}.rollback.strategy must be git_revert")
    rollback_commits = _strings(
        rollback["commits"], f"{label}.rollback.commits", required=False
    )
    for commit in rollback_commits:
        _commit(commit, f"{label}.rollback.commits")
    if rollback["preserve_evidence"] is not True:
        raise FeatureRegistryError(f"{label}.rollback must preserve evidence")

    if feature["status"] == "accepted":
        if not commits or result is None or not rollback_commits:
            raise FeatureRegistryError(
                f"{label} accepted status requires commits, result, and rollback"
            )
        if result["bound_commit"] not in commits:
            raise FeatureRegistryError(
                f"{label}.result.bound_commit must be an implementation commit"
            )
        if not set(commits) <= set(rollback_commits):
            raise FeatureRegistryError(
                f"{label}.rollback must cover all implementation commits"
            )
        if result["verdict"] not in {True, "passed", "accepted"}:
            raise FeatureRegistryError(
                f"{label}.result.verdict does not accept the feature"
            )
    return feature


def _validate_maintenance(value: object, label: str) -> None:
    for name, item in _mapping(value, label).items():
        entry = _mapping(item, f"{label}.{name}")
        if entry.get("status") not in STATUS_VALUES:
            raise FeatureRegistryError(f"{label}.{name}.status is unsupported")
        _evidence_reference(entry.get("evidence"), f"{label}.{name}.evidence")
        for key, value in entry.items():
            if key in {"git_commit", "baseline_commit"}:
                _commit(value, f"{label}.{name}.{key}")
            elif key in MAINTENANCE_SOURCE_FIELDS:
                _sha256(value, f"{label}.{name}.{key}")
            elif key == "implementation_evidence":
                _evidence_reference(value, f"{label}.{name}.{key}")
            elif isinstance(value, dict) and "status" in value:
                _validate_maintenance({key: value}, f"{label}.{name}")


def _evidence_reference(value: object, label: str) -> tuple[str, str]:
    path, separator, fragment = _text(value, label).partition("#")
    _relative_path(path, label)
    if not separator or not fragment or any(not part for part in fragment.split(".")):
        raise FeatureRegistryError(f"{label} requires a JSON field fragment")
    return path, fragment


def _validate_scope(value: object) -> Mapping[str, object]:
    scope = _mapping(value, "validation_scope")
    fields = {"schema_version", "current_feature_prefix", "historical_snapshot",
              "historical_result_snapshots", "contract"}
    if scope.get("schema_version") == SCOPE_SCHEMA_V2:
        fields.add("historical_reference_snapshots")
        if "working_tree_baseline_snapshots" in scope:
            fields.add("working_tree_baseline_snapshots")
    _expect_keys(scope, fields, "validation_scope")
    if scope["schema_version"] not in {SCOPE_SCHEMA, SCOPE_SCHEMA_V2} or scope["current_feature_prefix"] != "P333-":
        raise FeatureRegistryError("unsupported current feature scope")
    _text(scope["contract"], "validation_scope.contract")
    snapshot = _mapping(scope["historical_snapshot"], "historical_snapshot")
    _expect_keys(snapshot, {"commit", "path", "sha256"}, "historical_snapshot")
    if snapshot["commit"] != HISTORICAL_REGISTRY_COMMIT or snapshot["path"] != HISTORICAL_REGISTRY_PATH:
        raise FeatureRegistryError("historical registry snapshot must retain the frozen migration boundary")
    _sha256(snapshot["sha256"], "historical_snapshot.sha256")
    for feature_id, reference in _mapping(scope["historical_result_snapshots"], "historical_result_snapshots").items():
        if not _FEATURE_ID.fullmatch(feature_id):
            raise FeatureRegistryError("historical result feature ID is invalid")
        _expect_keys(_mapping(reference, feature_id), {"commit", "line_endings"}, feature_id)
        _commit(reference["commit"], feature_id + ".commit")
        if reference["line_endings"] not in {"git", "crlf"}:
            raise FeatureRegistryError("historical result line endings must be explicit")
    if scope["schema_version"] == SCOPE_SCHEMA_V2:
        references = _mapping(scope["historical_reference_snapshots"], "historical_reference_snapshots")
        if not references:
            raise FeatureRegistryError("historical reference snapshots must not be empty")
        for feature_id, declarations in references.items():
            if not isinstance(feature_id, str) or not _FEATURE_ID.fullmatch(feature_id):
                raise FeatureRegistryError("historical reference feature ID is invalid")
            declarations = _sequence(declarations, feature_id + ".historical_reference_snapshots")
            if not declarations:
                raise FeatureRegistryError("historical reference declarations must not be empty")
            commits, paths, nodes = set(), set(), set()
            for declaration in declarations:
                reference = _mapping(declaration, feature_id + ".historical_reference")
                _expect_keys(reference, {"commit", "implementation_paths", "fixed_tests"}, feature_id)
                commit = _commit(reference["commit"], feature_id + ".historical_reference.commit")
                files = _strings(reference["implementation_paths"], feature_id + ".implementation_paths", required=False)
                tests = _strings(reference["fixed_tests"], feature_id + ".fixed_tests", required=False)
                if not files and not tests:
                    raise FeatureRegistryError("historical reference must name files or test nodes")
                for path in files:
                    _relative_path(path, feature_id + ".implementation_paths")
                for node in tests:
                    _relative_path(node.split("::", 1)[0], feature_id + ".fixed_tests")
                    if "::" not in node:
                        raise FeatureRegistryError("historical fixed tests must use pytest node IDs")
                if commit in commits or paths.intersection(files) or nodes.intersection(tests):
                    raise FeatureRegistryError("historical reference declarations must be unique and non-overlapping")
                commits.add(commit)
                paths.update(files)
                nodes.update(tests)
        baselines = _mapping(scope.get("working_tree_baseline_snapshots", {}), "working_tree_baseline_snapshots")
        for feature_id, declaration in baselines.items():
            if not isinstance(feature_id, str) or not _FEATURE_ID.fullmatch(feature_id):
                raise FeatureRegistryError("working-tree baseline feature ID is invalid")
            reference = _mapping(declaration, feature_id + ".working_tree_baseline_snapshot")
            _expect_keys(reference, {"manifest", "sha256"}, feature_id + ".working_tree_baseline_snapshot")
            _relative_path(reference["manifest"], feature_id + ".working_tree_baseline_snapshot.manifest")
            _sha256(reference["sha256"], feature_id + ".working_tree_baseline_snapshot.sha256")
    return scope


def _git_file_bytes_batch(
    repo_root: Path, objects: Sequence[tuple[str, str]]
) -> dict[tuple[str, str], bytes]:
    unique_objects = list(dict.fromkeys(objects))
    if not unique_objects:
        return {}
    from .registry_baseline_snapshots import _verify_commits
    commits = {_commit(commit, "Git reference commit") for commit, _ in unique_objects}
    for _, path in unique_objects:
        _relative_path(path, "Git reference path")
    expressions = [f"{commit}:{path}" for commit, path in unique_objects]
    try:
        env = _verify_commits(repo_root, commits)
        completed = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(repo_root), "cat-file", "--batch"],
            input=("\n".join(expressions) + "\n").encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            env=env,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FeatureRegistryError("baseline Git object batch cannot be read") from exc
    if completed.returncode != 0:
        raise FeatureRegistryError("baseline Git object batch cannot be read")

    stream = BytesIO(completed.stdout)
    resolved: dict[tuple[str, str], bytes] = {}
    for key, expression in zip(unique_objects, expressions):
        header = stream.readline()
        if not header or not header.endswith(b"\n"):
            raise FeatureRegistryError(
                f"baseline Git object response is malformed: {expression}"
            )
        header_fields = header[:-1].split()
        if len(header_fields) == 2 and header_fields[1] == b"missing":
            raise FeatureRegistryError(
                f"baseline Git object cannot be resolved: {expression}"
            )
        if len(header_fields) != 3 or header_fields[1] != b"blob":
            raise FeatureRegistryError(
                f"baseline Git object is not a blob: {expression}"
            )
        try:
            size = int(header_fields[2])
        except ValueError as exc:
            raise FeatureRegistryError(
                f"baseline Git object response is malformed: {expression}"
            ) from exc
        content = stream.read(size)
        if len(content) != size or stream.read(1) != b"\n":
            raise FeatureRegistryError(
                f"baseline Git object response is malformed: {expression}"
            )
        resolved[key] = content
    if stream.read(1):
        raise FeatureRegistryError("baseline Git object batch has trailing data")
    return resolved


def _resolved_field(payload: object, dotted_path: str) -> object:
    current = payload
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise FeatureRegistryError(
                f"result verdict field cannot be resolved: {dotted_path}"
            )
        current = current[part]
    return current


def _verify_result_file(feature_id: str, result: Mapping[str, object], path: Path) -> None:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise FeatureRegistryError(f"{feature_id} result cannot be read") from exc
    _verify_result_bytes(feature_id, result, raw)


def _verify_result_bytes(feature_id: str, result: Mapping[str, object], raw: bytes) -> None:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FeatureRegistryError(f"{feature_id} result cannot be read") from exc
    if hashlib.sha256(raw).hexdigest() != result["sha256"]:
        raise FeatureRegistryError(f"{feature_id} result SHA-256 mismatch")
    if not isinstance(payload, dict) or payload.get("schema_version") != result["schema_version"]:
        raise FeatureRegistryError(f"{feature_id} result schema mismatch")
    if _resolved_field(payload, str(result["verdict_field"])) != result["verdict"]:
        raise FeatureRegistryError(f"{feature_id} result verdict mismatch")


def _frozen_registry(registry, root):
    scope = registry.get("validation_scope")
    if scope is None:
        return {}, {}
    snapshot = scope["historical_snapshot"]
    key = (snapshot["commit"], snapshot["path"])
    raw = _git_file_bytes_batch(root, [key])[key]
    if hashlib.sha256(raw).hexdigest() != snapshot["sha256"]:
        raise FeatureRegistryError("historical registry snapshot SHA-256 mismatch")
    try:
        frozen = {feature["feature_id"]: feature for feature in json.loads(raw)["features"]}
    except (ValueError, KeyError, TypeError) as error:
        raise FeatureRegistryError("historical registry snapshot is invalid") from error
    current = {feature["feature_id"]: feature for feature in registry["features"]}
    historical_ids = {key for key in frozen if not key.startswith(scope["current_feature_prefix"])}
    if {key for key in current if not key.startswith(scope["current_feature_prefix"])} != historical_ids:
        raise FeatureRegistryError("historical feature index differs from its frozen snapshot")
    for key in historical_ids:
        if current[key] != frozen[key]:
            raise FeatureRegistryError(f"{key} historical entry differs from its frozen snapshot")
    overrides = scope["historical_result_snapshots"]
    if any(key not in frozen or frozen[key].get("result") is None for key in overrides):
        raise FeatureRegistryError("historical result snapshot does not name frozen evidence")
    objects = []
    for key, feature in frozen.items():
        result = feature.get("result")
        if result and result["evidence_boundary"] == "repository":
            objects.append((overrides.get(key, snapshot)["commit"], result["location"]))
    results = _git_file_bytes_batch(root, objects)
    for key, feature in frozen.items():
        result = feature.get("result")
        if result and result["evidence_boundary"] == "repository":
            reference = overrides.get(key, snapshot)
            raw = results[reference["commit"], result["location"]]
            if reference.get("line_endings") == "crlf":
                raw = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            _verify_result_bytes(key, result, raw)
    summary = {
        "current_feature_prefix": scope["current_feature_prefix"],
        "historical_snapshot_commit": snapshot["commit"],
        "historical_feature_count": len(historical_ids),
        "frozen_result_count": sum(feature.get("result") is not None for feature in frozen.values()),
        "historical_result_snapshots": overrides,
        "historical_acceptance_is_current_acceptance": False,
        "workspace_runtime_evidence": "not_read",
    }
    return frozen, summary


def _verify_test_node(root, node, trees):
    path, *names = node.split("::")
    if path not in trees:
        try:
            trees[path] = ast.parse((root / path).read_text(encoding="utf-8-sig")).body
        except (OSError, SyntaxError, UnicodeError) as error:
            raise FeatureRegistryError(f"current fixed test cannot be parsed: {path}") from error
    _verify_test_node_body(node, names, trees[path], "current")


def _verify_test_node_body(node, names, body, origin):
    for name in names:
        child = next((item for item in body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and item.name == name.split("[", 1)[0]), None)
        if child is None:
            raise FeatureRegistryError(f"{origin} fixed test node does not exist: {node}")
        body = child.body


def _historical_reference_bindings(registry, root, frozen):
    scope = registry.get("validation_scope", {})
    if scope.get("schema_version") != SCOPE_SCHEMA_V2:
        return {}, {}
    _validate_scope(scope)
    features = {feature["feature_id"]: feature for feature in registry["features"]}
    bindings, objects = {}, []
    for feature_id, references in scope["historical_reference_snapshots"].items():
        if feature_id not in frozen or feature_id not in features or not feature_id.startswith(scope["current_feature_prefix"]):
            raise FeatureRegistryError("historical references require an existing frozen current-prefix feature")
        feature = features[feature_id]
        files, tests = {}, {}
        for reference in references:
            declared_files, declared_tests = reference["implementation_paths"], reference["fixed_tests"]
            if not set(declared_files) <= set(feature["implementation"]["paths"]) or not set(declared_tests) <= set(feature["acceptance"]["fixed_tests"]):
                raise FeatureRegistryError(f"{feature_id} historical reference is not declared by that feature")
            commit = reference["commit"]
            files.update((path, commit) for path in declared_files)
            tests.update((node, commit) for node in declared_tests)
            objects.extend((commit, path) for path in declared_files)
            objects.extend((commit, node.split("::", 1)[0]) for node in declared_tests)
        bindings[feature_id] = {"implementation_paths": files, "fixed_tests": tests}
    blobs = _git_file_bytes_batch(root, objects)
    trees = {}
    for references in bindings.values():
        for node, commit in references["fixed_tests"].items():
            path, *names = node.split("::")
            key = (commit, path)
            if key not in trees:
                try:
                    trees[key] = ast.parse(blobs[key].decode("utf-8-sig")).body
                except (SyntaxError, UnicodeError) as error:
                    raise FeatureRegistryError(f"historical fixed test cannot be parsed: {commit}:{path}") from error
            _verify_test_node_body(node, names, trees[key], "historical")
    return bindings, {
        "historical_reference_feature_count": len(bindings),
        "historical_implementation_file_count": sum(len(value["implementation_paths"]) for value in bindings.values()),
        "historical_fixed_test_node_count": sum(len(value["fixed_tests"]) for value in bindings.values()),
        "historical_reference_blob_count": len(blobs),
        "historical_references_are_current_implementation": False,
        "current_implementation_reference_count": 0,
        "current_test_reference_count": 0,
    }


def _verify_maintenance(root, value):
    for entry in value.values():
        evidence = []
        for key in ("evidence", "implementation_evidence"):
            if key not in entry:
                continue
            path, fragment = _evidence_reference(entry[key], key)
            try:
                payload = json.loads((root / path).read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise FeatureRegistryError(f"maintenance evidence cannot be read: {path}") from error
            evidence.append(_mapping(_resolved_field(payload, fragment), entry[key]))
        for key in ("git_commit", "baseline_commit", *MAINTENANCE_SOURCE_FIELDS):
            if key in entry and not any(item.get(key) == entry[key] for item in evidence):
                raise FeatureRegistryError(f"maintenance {key} differs from its evidence")
        if entry["status"] == "accepted" and not any(
                str(item.get("status", "")).startswith("accepted") for item in evidence):
            raise FeatureRegistryError("accepted maintenance lacks accepted evidence")
        for key, child in entry.items():
            if isinstance(child, dict) and "status" in child:
                _verify_maintenance(root, {key: child})


def _verify_repository_references(
    registry: Mapping[str, object], repo_root: Path
) -> dict[str, object]:
    root = repo_root.resolve(strict=True)
    frozen, summary = _frozen_registry(registry, root)
    historical_references, reference_summary = _historical_reference_bindings(registry, root, frozen)
    summary.update(reference_summary)
    features = [feature for feature in registry["features"]
                if not frozen or feature["feature_id"].startswith(registry["validation_scope"]["current_feature_prefix"])]
    summary.update(current_feature_count=len(features), current_result_count=0)
    test_trees = {}
    docset_path = root / "docs" / "docset.json"
    try:
        docset = json.loads(docset_path.read_text(encoding="utf-8"))
        authoritative_docs = {
            item["path"] for item in docset["documents"] if isinstance(item, dict)
        }
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise FeatureRegistryError("docs/docset.json cannot be resolved") from exc

    # Source-repository baselines are provenance references. They must match the
    # frozen migration manifest exactly; all other baselines require local Git.
    origins_path = root / "evaluation/manifests/migration-origin-v1.json"
    external = {}
    if origins_path.is_file():
        try:
            origins = json.loads(origins_path.read_text(encoding="utf-8"))
            if origins["schema_version"] != "edara.migration-origin/v1":
                raise ValueError("unsupported migration origin")
            external = origins["external_baselines"]
        except (KeyError, ValueError, OSError) as exc:
            raise FeatureRegistryError("migration baselines cannot be read") from exc
    external_ids = set()
    for feature in features:
        feature_id = feature["feature_id"]
        if feature_id in external:
            if feature["baseline"] != external[feature_id]:
                raise FeatureRegistryError(f"{feature_id} external baseline mismatch")
            external_ids.add(feature_id)

    working_tree_ids = set()
    scope = registry.get("validation_scope", {})
    if scope.get("schema_version") == SCOPE_SCHEMA_V2 and "working_tree_baseline_snapshots" in scope:
        from .registry_baseline_snapshots import verify_working_tree_baselines
        verified = verify_working_tree_baselines(registry, root)
        working_tree_ids = verified["feature_ids"]
        if working_tree_ids != set(scope["working_tree_baseline_snapshots"]):
            raise FeatureRegistryError("working-tree baseline verification did not cover exactly the declarations")
        summary.update(verified["summary"])
    non_git_baselines = external_ids | working_tree_ids

    baseline_objects = [
        (feature["baseline"]["commit"], item["path"])
        for feature in features
        for item in feature["baseline"]["inputs"]
        if feature["feature_id"] not in non_git_baselines
    ]
    git_files = _git_file_bytes_batch(root, baseline_objects) if baseline_objects else {}
    retired_objects = []
    for feature in features:
        if feature["status"] == "retired":
            commits = feature["implementation"]["commits"]
            if not commits:
                raise FeatureRegistryError("Retired feature lacks its historical source commit")
            references = historical_references.get(feature["feature_id"], {})
            paths = [*(path for path in feature["implementation"]["paths"]
                       if path not in references.get("implementation_paths", {})),
                     *(node.split("::", 1)[0] for node in feature["acceptance"]["fixed_tests"]
                       if node not in references.get("fixed_tests", {}))]
            retired_objects.extend((commits[-1], path) for path in paths)
    if retired_objects:
        _git_file_bytes_batch(root, retired_objects)

    for feature in features:
        feature_id = feature["feature_id"]
        baseline = feature["baseline"]
        for item in ([] if feature_id in non_git_baselines else baseline["inputs"]):
            actual = hashlib.sha256(
                git_files[(baseline["commit"], item["path"])]
            ).hexdigest()
            if actual != item["sha256"]:
                raise FeatureRegistryError(
                    f"{feature_id} baseline input SHA-256 mismatch: {item['path']}"
                )
        references = historical_references.get(feature_id, {})
        for path in feature["implementation"]["paths"]:
            if path in references.get("implementation_paths", {}) or feature['status'] == 'retired':
                continue
            if reference_summary:
                summary["current_implementation_reference_count"] += 1
            if not (root / path).is_file():
                raise FeatureRegistryError(
                    f"{feature_id} implementation path does not exist: {path}"
                )
        for node in feature["acceptance"]["fixed_tests"]:
            path = node.split("::", 1)[0]
            if node in references.get("fixed_tests", {}) or feature['status'] == 'retired':
                continue
            if reference_summary:
                summary["current_test_reference_count"] += 1
            if not (root / path).is_file():
                raise FeatureRegistryError(
                    f"{feature_id} fixed test does not exist: {path}"
                )
            if frozen:
                _verify_test_node(root, node, test_trees)
        backtest = feature["acceptance"]["historical_backtest"]
        if backtest["applicable"] and not (root / backtest["manifest"]).is_file():
            raise FeatureRegistryError(
                f"{feature_id} historical manifest does not exist"
            )
        if not set(feature["authoritative_docs"]) <= authoritative_docs:
            raise FeatureRegistryError(
                f"{feature_id} authoritative docs are not registered in docset"
            )
        result = feature["result"]
        if "maintenance" in feature:
            _verify_maintenance(root, feature["maintenance"])
        if result and frozen.get(feature_id, {}).get("result") == result:
            continue  # Its immutable bytes were verified at the explicit historical boundary.
        if result and result["evidence_boundary"] == "repository":
            result_path = root / result["location"]
            if not result_path.is_file():
                raise FeatureRegistryError(
                    f"{feature_id} repository result does not exist"
                )
            _verify_result_file(feature_id, result, result_path)
            summary["current_result_count"] += 1
        elif result and result["evidence_boundary"] == "workspace_runtime":
            if frozen:
                raise FeatureRegistryError(f"{feature_id} new runtime evidence requires an explicitly authorized external audit")
            runtime_result = root.parent / result["location"]
            if runtime_result.is_file():
                _verify_result_file(feature_id, result, runtime_result)
    return summary


def load_feature_registry(
    path: Path, *, repo_root: Path | None = None, validation: dict | None = None
) -> Mapping[str, object]:
    try:
        raw = path.read_bytes()
        registry = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FeatureRegistryError("feature registry cannot be read") from exc
    root = _mapping(registry, "registry")
    _expect_keys(root, {"features", "registry_id", "schema_version", "status_values"}
                 | ({"validation_scope"} if "validation_scope" in root else set()), "registry")
    if "validation_scope" in root:
        _validate_scope(root["validation_scope"])
    if root["schema_version"] != REGISTRY_SCHEMA or root["registry_id"] != REGISTRY_ID:
        raise FeatureRegistryError("unsupported feature registry identity")
    if tuple(_strings(root["status_values"], "registry.status_values")) != STATUS_VALUES:
        raise FeatureRegistryError("registry.status_values must match the frozen model")
    features = [
        _validate_feature(value, index)
        for index, value in enumerate(_sequence(root["features"], "registry.features"))
    ]
    if not features:
        raise FeatureRegistryError("registry.features must not be empty")
    ids = [feature["feature_id"] for feature in features]
    if len(ids) != len(set(ids)):
        raise FeatureRegistryError("feature IDs must be unique")
    if "validation_scope" not in root and ids != sorted(ids):
        raise FeatureRegistryError("features must be sorted by feature ID")
    known_ids = set(ids)
    for feature in features:
        dependencies = set(feature["dependencies"]["feature_ids"])
        if feature["feature_id"] in dependencies or not dependencies <= known_ids:
            raise FeatureRegistryError(
                f"{feature['feature_id']} has invalid feature dependencies"
            )
    formatted = ((json.dumps(root, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                 if "validation_scope" in root else canonical_json_bytes(root))
    if raw.replace(b"\r\n", b"\n") != formatted:
        raise FeatureRegistryError("feature registry must use canonical JSON formatting")
    if repo_root is not None:
        summary = _verify_repository_references(root, repo_root)
        if validation is not None:
            validation.update(summary)
    return root


def build_validation_report(
    registry: Mapping[str, object], *, feature_id: str, source_commit: str,
    validation: Mapping[str, object] | None = None,
) -> dict[str, object]:
    if not _FEATURE_ID.fullmatch(feature_id):
        raise FeatureRegistryError("report feature ID is invalid")
    _commit(source_commit, "report source_commit")
    features = list(registry["features"])
    if feature_id not in {feature["feature_id"] for feature in features}:
        raise FeatureRegistryError("report feature is absent from the registry")
    if "validation_scope" in registry:
        prefix = registry["validation_scope"]["current_feature_prefix"]
        if not feature_id.startswith(prefix):
            raise FeatureRegistryError("a historical feature cannot receive a current validation report")
        features = [feature for feature in features if feature["feature_id"].startswith(prefix)]
    statuses = Counter(feature["status"] for feature in features)
    return {
        "checks": {
            "accepted_entries_complete": True,
            "authoritative_docs_resolved": True,
            "canonical_json": True,
            "feature_ids_unique": True,
            "repository_paths_resolved": True,
            "schema_valid": True,
        },
        "claims": {
            "engineering_governance_complete": True,
            "pipeline_complete": "not_evaluated",
            "release_readiness": "not_evaluated",
            "scientific_validity": "not_evaluated",
        },
        "external_actions": {
            "cost_usd": 0.0,
            "docker_invocations": 0,
            "downloads": 0,
            "gpu_invocations": 0,
            "model_calls": 0,
            "network_requests": 0,
        },
        "feature_count": len(features),
        "feature_id": feature_id,
        "registry_id": registry["registry_id"],
        "schema_version": REPORT_SCHEMA,
        "source_commit": source_commit,
        "status_counts": {
            status: statuses.get(status, 0) for status in STATUS_VALUES
        },
        "validation_passed": True,
        "validation_scope": dict(validation or {}),
    }


def write_validation_report(path: Path, report: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as handle:
            handle.write(canonical_json_bytes(report))
            handle.flush()
            os.fsync(handle.fileno())
            temporary = Path(handle.name)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
