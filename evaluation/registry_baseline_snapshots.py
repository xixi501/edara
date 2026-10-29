"""Verify explicitly declared dirty-baseline source snapshots without extraction."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import subprocess
from typing import Mapping
import zipfile


_SCHEMA = "edara.registry-baseline-snapshots/v1"
_SCOPE = "edara.feature-registry-scope/v2"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_MODES = {"recovered_historical_inputs", "fresh_registration_baseline"}


def _fail(message):
    from .feature_registry import FeatureRegistryError
    raise FeatureRegistryError(message)


def _mapping(value, label):
    if not isinstance(value, Mapping):
        _fail(f"{label} must be an object")
    return value


def _keys(value, expected, label):
    value = _mapping(value, label)
    if set(value) != set(expected):
        _fail(f"{label} fields differ")
    return value


def _sha(value, label):
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        _fail(f"{label} must be a lowercase SHA256")
    return value


def _relative(value, label):
    if (not isinstance(value, str) or not value or "\\" in value
            or PurePosixPath(value).is_absolute() or PureWindowsPath(value).drive
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        _fail(f"{label} must be a plain repository-relative path")
    return value


def _inside(root, value, label):
    relative = _relative(value, label)
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        _fail(f"{label} must be a file inside the repository")
    return path


def _pairs(value):
    result = {}
    for key, item in value:
        if key in result:
            _fail(f"duplicate JSON key: {key}")
        result[key] = item
    return result


def _same_json(left, right):
    encode = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return encode(left) == encode(right)


def _digest_stream(handle):
    digest = hashlib.sha256()
    size = 0
    while chunk := handle.read(1024 * 1024):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _features(value, label):
    if not isinstance(value, list):
        _fail(f"{label} must be a list")
    result = {}
    for item in value:
        item = _mapping(item, label)
        identity = item.get("feature_id")
        if not isinstance(identity, str) or not identity or identity in result:
            _fail(f"{label} has an absent or duplicate feature identity")
        result[identity] = item
    return result


def _baseline_inputs(baseline, label):
    values = baseline.get("inputs")
    if not isinstance(values, list) or not values:
        _fail(f"{label}.inputs must be a nonempty list")
    result = {}
    for item in values:
        item = _keys(item, {"path", "sha256"}, label + ".inputs")
        path = _relative(item["path"], label + ".inputs.path")
        if path in result:
            _fail(f"{label}.inputs contains a duplicate path")
        result[path] = _sha(item["sha256"], label + ".inputs.sha256")
    return result


def _verify_commits(root, commits):
    commits = sorted(commits)
    env = os.environ.copy()
    for key in list(env):
        if key in {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                   "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                   "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"} or key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            env.pop(key, None)
    env.update(GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1")
    result = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "cat-file",
                             "--batch-check=%(objectname) %(objecttype)"],
                            input=("\n".join(commits) + "\n").encode("ascii"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=30)
    if result.returncode:
        _fail("baseline parent commits cannot be verified in local Git")
    actual = result.stdout.decode("ascii").splitlines()
    if actual != [identity + " commit" for identity in commits]:
        _fail("baseline parent must name an existing local Git commit")
    return env


def verify_working_tree_baselines(registry, root):
    """Return only declared, fully verified FIDs; never infer a historical patch."""
    from .feature_registry import FeatureRegistryError
    try:
        return _verify(registry, root)
    except FeatureRegistryError:
        raise
    except Exception as error:
        raise FeatureRegistryError("working-tree baseline snapshot verification failed: " + str(error)) from error


def _verify(registry, root):
    from .feature_registry import STATUS_VALUES, canonical_input_bundle_sha256
    registry = _mapping(registry, "registry")
    scope = registry.get("validation_scope")
    if scope is None:
        return {"feature_ids": set(), "summary": {}}
    scope = _mapping(scope, "validation_scope")
    if "working_tree_baseline_snapshots" not in scope:
        return {"feature_ids": set(), "summary": {}}
    if scope.get("schema_version") != _SCOPE:
        _fail("working_tree_baseline_snapshots requires scope/v2")
    declared = _mapping(scope["working_tree_baseline_snapshots"], "working_tree_baseline_snapshots")
    if not declared:
        return {"feature_ids": set(), "summary": {}}
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        _fail("baseline snapshot repository root is not a directory")
    features = _features(registry.get("features"), "registry.features")
    documents, archives = {}, {}
    commits, verified, recovered, fresh, used_members = set(), set(), [], [], set()
    input_count = 0

    def document(reference, label):
        reference = _keys(reference, {"path", "sha256"}, label)
        expected = _sha(reference["sha256"], label + ".sha256")
        path = _inside(root, reference["path"], label + ".path")
        if path not in documents:
            data = path.read_bytes()
            documents[path] = (hashlib.sha256(data).hexdigest(), json.loads(data.decode("utf8"), object_pairs_hook=_pairs))
        actual, value = documents[path]
        if actual != expected:
            _fail(f"{label} SHA256 mismatch")
        return value, path

    with ExitStack() as stack:
        def archive(reference):
            reference = _keys(reference, {"path", "sha256"}, "baseline archive")
            expected = _sha(reference["sha256"], "baseline archive.sha256")
            path = _inside(root, reference["path"], "baseline archive.path")
            if path not in archives:
                handle = stack.enter_context(path.open("rb"))
                actual, _ = _digest_stream(handle)
                if actual != expected:
                    _fail("baseline archive SHA256 mismatch")
                handle.seek(0)
                value = stack.enter_context(zipfile.ZipFile(handle, "r"))
                infos = value.infolist()
                members = {}
                for info in infos:
                    if info.filename in members:
                        _fail("baseline archive contains a duplicate member")
                    _sha(info.filename, "baseline archive member name")
                    kind = stat.S_IFMT(info.external_attr >> 16)
                    if info.is_dir() or kind not in {0, stat.S_IFREG} or info.flag_bits & 1:
                        _fail("baseline archive members must be unencrypted regular files")
                    members[info.filename] = info
                sizes = {}
                for name, info in members.items():
                    with value.open(info, "r") as member:
                        digest, size = _digest_stream(member)
                    if digest != name or size != info.file_size:
                        _fail("baseline archive member content SHA256 or size mismatch")
                    sizes[name] = size
                archives[path] = (actual, sizes)
            actual, sizes = archives[path]
            if actual != expected:
                _fail("baseline archive SHA256 mismatch")
            return path, sizes

        manifests = set()
        for identity, reference in declared.items():
            if not isinstance(identity, str) or identity not in features:
                _fail("baseline snapshot names an unknown feature")
            reference = _keys(reference, {"manifest", "sha256"}, "baseline snapshot declaration")
            manifest, manifest_path = document({"path": reference["manifest"], "sha256": reference["sha256"]}, "baseline snapshot manifest")
            manifests.add(manifest_path)
            manifest = _keys(manifest, {"schema_version", "archive", "prior_registry", "entries"}, "baseline snapshot manifest")
            if manifest["schema_version"] != _SCHEMA:
                _fail("unsupported baseline snapshot manifest schema")
            entries = _mapping(manifest["entries"], "baseline snapshot entries")
            if identity not in entries:
                _fail("baseline snapshot entry is missing")
            entry = _keys(entries[identity], {"baseline", "previous_baseline", "mode", "inputs"}, "baseline snapshot entry")
            if entry["mode"] not in _MODES:
                _fail("unsupported baseline snapshot mode")
            feature = features[identity]
            baseline = _mapping(feature.get("baseline"), "feature baseline")
            if baseline.get("dirty") is not True:
                _fail("working-tree baseline snapshot requires dirty=True")
            if not _same_json(entry["baseline"], baseline):
                _fail("snapshot baseline differs from the current Registry baseline")
            commit = baseline.get("commit")
            if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
                _fail("baseline parent must be a full local Git commit identity")
            commits.add(commit)
            wanted = _baseline_inputs(baseline, "feature baseline")
            if baseline.get("input_bundle_sha256") != canonical_input_bundle_sha256(baseline["inputs"]):
                _fail("snapshot baseline input bundle is not canonical")
            prior, _ = document(manifest["prior_registry"], "prior Registry")
            previous = _features(_mapping(prior, "prior Registry").get("features"), "prior Registry.features")
            if identity not in previous or not _same_json(previous[identity].get("baseline"), entry["previous_baseline"]):
                _fail("previous baseline differs from the preserved prior Registry")
            if entry["mode"] == "recovered_historical_inputs":
                before = _mapping(entry["previous_baseline"], "previous baseline")
                strip = lambda value: {key: item for key, item in value.items() if key != "input_bundle_sha256"}
                if not _same_json(strip(baseline), strip(before)):
                    _fail("recovered historical baseline changed beyond bundle normalization")
                recovered.append(identity)
            else:
                if feature.get("status") not in STATUS_VALUES or feature["status"] == "accepted":
                    _fail("fresh registration baseline requires a non-accepted feature")
                fresh.append(identity)
            inputs = entry["inputs"]
            if not isinstance(inputs, list) or not inputs:
                _fail("snapshot inputs must be a nonempty list")
            supplied = {}
            zip_path, sizes = archive(manifest["archive"])
            for item in inputs:
                item = _keys(item, {"path", "sha256", "size", "member"}, "snapshot input")
                path = _relative(item["path"], "snapshot input.path")
                digest = _sha(item["sha256"], "snapshot input.sha256")
                if path in supplied:
                    _fail("snapshot inputs contain a duplicate path")
                supplied[path] = digest
                if item["member"] != digest:
                    _fail("snapshot input member must equal its SHA256")
                if type(item["size"]) is not int or item["size"] < 0:
                    _fail("snapshot input size must be a nonnegative integer")
                if digest not in sizes or sizes[digest] != item["size"]:
                    _fail("snapshot input member is missing or has a different size")
                used_members.add((zip_path, digest))
            if supplied != wanted:
                _fail("snapshot inputs do not exactly cover the baseline path/SHA256 set")
            input_count += len(inputs)
            verified.add(identity)
        _verify_commits(root, commits)
    return {"feature_ids": verified, "summary": {
        "working_tree_baseline_feature_count": len(verified),
        "working_tree_baseline_recovered_historical_count": len(recovered),
        "working_tree_baseline_fresh_registration_count": len(fresh),
        "working_tree_baseline_recovered_feature_ids": sorted(recovered),
        "working_tree_baseline_fresh_feature_ids": sorted(fresh),
        "working_tree_baseline_input_count": input_count,
        "working_tree_baseline_unique_input_members": len(used_members),
        "working_tree_baseline_manifest_count": len(manifests),
        "working_tree_baseline_archive_count": len(archives),
        "working_tree_baseline_historical_patch_content_verified": False,
        "working_tree_baseline_validation": "input_snapshot_bytes_and_recorded_baselines_only",
    }}