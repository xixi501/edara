from copy import deepcopy
import hashlib
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace
import zipfile

import pytest

from evaluation.feature_registry import FeatureRegistryError, canonical_input_bundle_sha256
from evaluation import registry_baseline_snapshots as snapshots


COMMIT = "a" * 40


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True), encoding="utf8")
    return digest(path.read_bytes())


@pytest.fixture(autouse=True)
def local_git_only(monkeypatch):
    calls = []
    def run(command, **kwargs):
        assert command[:2] == ["git", "--no-optional-locks"]
        assert "cat-file" in command and any(x.startswith("--batch-check=") for x in command)
        assert kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_NO_REPLACE_OBJECTS"] == "1"
        assert "GIT_DIR" not in kwargs["env"]
        commits = kwargs["input"].decode("ascii").splitlines()
        calls.append(commits)
        return SimpleNamespace(returncode=0, stdout="".join(x + " commit\n" for x in commits).encode(), stderr=b"")
    monkeypatch.setattr(snapshots.subprocess, "run", run)
    return calls


def case(tmp_path, *, mode="recovered_historical_inputs", count=1, payload=b'print("saved")\r\n\x00\xff'):
    root = tmp_path / "repo"
    root.mkdir()
    archive_path = root / "sources.zip"
    prior_path = root / "prior.json"
    manifest_path = root / "snapshot.json"
    features, prior_features, entries = [], [], {}
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(digest(payload), payload)
    for index in range(count):
        identity = f"P333-X{101 + index}"
        inputs = [{"path": f"src/input{index}.py", "sha256": digest(payload)}]
        baseline = {"branch": "codex/fixture", "commit": COMMIT, "dirty": True,
                    "dirty_patch_sha256": "b" * 64, "inputs": inputs,
                    "input_bundle_sha256": canonical_input_bundle_sha256(inputs), "observation": "captured source bytes"}
        previous = deepcopy(baseline)
        if mode == "fresh_registration_baseline":
            previous["inputs"] = [{"path": "src/unrecovered.py", "sha256": digest(b"older unavailable bytes")}]
            previous["observation"] = "historical registration retained, not reconstructed"
            previous["input_bundle_sha256"] = canonical_input_bundle_sha256(previous["inputs"])
        else:
            previous["input_bundle_sha256"] = digest(json.dumps(inputs, sort_keys=True).encode())
        features.append({"feature_id": identity, "status": "in_progress", "baseline": baseline})
        prior_features.append({"feature_id": identity, "baseline": previous})
        entries[identity] = {"baseline": deepcopy(baseline), "previous_baseline": deepcopy(previous), "mode": mode,
                             "inputs": [{"path": inputs[0]["path"], "sha256": digest(payload), "size": len(payload), "member": digest(payload)}]}
    manifest = {"schema_version": "edara.registry-baseline-snapshots/v1",
                "archive": {"path": "sources.zip", "sha256": digest(archive_path.read_bytes())},
                "prior_registry": {"path": "prior.json", "sha256": write_json(prior_path, {"features": prior_features})},
                "entries": entries}
    sha = write_json(manifest_path, manifest)
    registry = {"features": features, "validation_scope": {"schema_version": "edara.feature-registry-scope/v2",
                "working_tree_baseline_snapshots": {f["feature_id"]: {"manifest": "snapshot.json", "sha256": sha} for f in features}}}
    return SimpleNamespace(root=root, registry=registry, manifest=manifest, manifest_path=manifest_path,
                           prior_path=prior_path, archive_path=archive_path, payload=payload,
                           feature=features[0], entry=entries[features[0]["feature_id"]])


def refresh(value, *, archive=False, prior=False):
    if archive:
        value.manifest["archive"]["sha256"] = digest(value.archive_path.read_bytes())
    if prior:
        value.manifest["prior_registry"]["sha256"] = digest(value.prior_path.read_bytes())
    sha = write_json(value.manifest_path, value.manifest)
    for item in value.registry["validation_scope"]["working_tree_baseline_snapshots"].values():
        item["sha256"] = sha


def verify(value):
    return snapshots.verify_working_tree_baselines(value.registry, value.root)


@pytest.mark.parametrize("payload", [b'print("saved")\r\n\x00\xff', b""])
def test_exact_source_bytes_are_verified_without_extraction_or_execution(tmp_path, local_git_only, payload):
    value = case(tmp_path, payload=payload)
    before = value.prior_path.read_bytes()
    result = verify(value)
    assert result["feature_ids"] == {"P333-X101"}
    assert result["summary"]["working_tree_baseline_recovered_historical_count"] == 1
    assert result["summary"]["working_tree_baseline_fresh_registration_count"] == 0
    assert result["summary"]["working_tree_baseline_historical_patch_content_verified"] is False
    assert not (value.root / "src").exists()
    assert value.prior_path.read_bytes() == before
    assert local_git_only == [[COMMIT]]


def test_fresh_registration_preserves_unrecovered_prior_baseline(tmp_path):
    value = case(tmp_path, mode="fresh_registration_baseline")
    prior = value.prior_path.read_bytes()
    result = verify(value)
    assert result["summary"]["working_tree_baseline_recovered_feature_ids"] == []
    assert result["summary"]["working_tree_baseline_fresh_feature_ids"] == ["P333-X101"]
    assert value.entry["previous_baseline"] != value.entry["baseline"]
    assert value.prior_path.read_bytes() == prior
    assert result["summary"]["working_tree_baseline_historical_patch_content_verified"] is False


def test_shared_manifest_and_archive_are_cached_only_within_one_validation(tmp_path, monkeypatch):
    value = case(tmp_path, count=2)
    original = zipfile.ZipFile
    opened = []
    def counted(*args, **kwargs):
        opened.append(args[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(snapshots.zipfile, "ZipFile", counted)
    result = verify(value)
    assert len(opened) == 1
    assert result["summary"]["working_tree_baseline_input_count"] == 2
    assert result["summary"]["working_tree_baseline_unique_input_members"] == 1
    assert result["summary"]["working_tree_baseline_manifest_count"] == 1
    value.manifest_path.write_bytes(value.manifest_path.read_bytes() + b" ")
    with pytest.raises(FeatureRegistryError, match="SHA256 mismatch"):
        verify(value)


@pytest.mark.parametrize("target", ["manifest_path", "archive_path", "prior_path"])
def test_tampered_artifact_hash_is_rejected(tmp_path, target):
    value = case(tmp_path)
    path = getattr(value, target)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(FeatureRegistryError, match="SHA256 mismatch"):
        verify(value)


def test_previous_baseline_must_equal_prior_registry_record(tmp_path):
    value = case(tmp_path)
    value.entry["previous_baseline"]["observation"] = "fabricated old record"
    refresh(value)
    with pytest.raises(FeatureRegistryError, match="previous baseline"):
        verify(value)


def test_current_baseline_must_equal_snapshot_entry(tmp_path):
    value = case(tmp_path)
    value.feature["baseline"]["observation"] = "different current registration"
    with pytest.raises(FeatureRegistryError, match="current Registry baseline"):
        verify(value)


def test_recovered_mode_only_allows_bundle_format_normalization(tmp_path):
    value = case(tmp_path)
    value.feature["baseline"]["observation"] = "new source baseline falsely called recovered"
    value.entry["baseline"] = deepcopy(value.feature["baseline"])
    refresh(value)
    with pytest.raises(FeatureRegistryError, match="changed beyond bundle"):
        verify(value)


def test_fresh_mode_cannot_replace_an_accepted_feature_baseline(tmp_path):
    value = case(tmp_path, mode="fresh_registration_baseline")
    value.feature["status"] = "accepted"
    with pytest.raises(FeatureRegistryError, match="non-accepted"):
        verify(value)


def test_snapshot_requires_a_dirty_baseline(tmp_path):
    value = case(tmp_path)
    value.feature["baseline"]["dirty"] = False
    with pytest.raises(FeatureRegistryError, match="dirty=True"):
        verify(value)


@pytest.mark.parametrize("fault", ["missing", "extra", "duplicate", "member", "size", "bool_size", "digest"])
def test_member_binding_and_input_coverage_are_exact(tmp_path, fault):
    value = case(tmp_path)
    item = value.entry["inputs"][0]
    if fault == "missing":
        value.entry["inputs"] = []
    elif fault == "extra":
        value.entry["inputs"].append({**item, "path": "src/extra.py"})
    elif fault == "duplicate":
        value.entry["inputs"].append(dict(item))
    elif fault == "member":
        item["member"] = "f" * 64
    elif fault == "size":
        item["size"] += 1
    elif fault == "bool_size":
        item["size"] = True
    else:
        item["sha256"] = item["member"] = "e" * 64
    refresh(value)
    with pytest.raises(FeatureRegistryError):
        verify(value)


def test_duplicate_baseline_paths_are_rejected(tmp_path):
    value = case(tmp_path)
    value.feature["baseline"]["inputs"] *= 2
    value.entry["baseline"] = deepcopy(value.feature["baseline"])
    refresh(value)
    with pytest.raises(FeatureRegistryError, match="duplicate path"):
        verify(value)


def test_zip_duplicate_member_is_rejected_even_when_archive_hash_is_updated(tmp_path):
    value = case(tmp_path)
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(value.archive_path, "a") as archive:
            archive.writestr(digest(value.payload), value.payload)
    refresh(value, archive=True)
    with pytest.raises(FeatureRegistryError, match="duplicate member"):
        verify(value)


def test_member_payload_cannot_change_under_an_old_content_name(tmp_path):
    value = case(tmp_path)
    with zipfile.ZipFile(value.archive_path, "w") as archive:
        archive.writestr(digest(value.payload), b"replacement bytes")
    refresh(value, archive=True)
    with pytest.raises(FeatureRegistryError, match="content SHA256"):
        verify(value)


def test_unreferenced_symlink_member_is_rejected_without_extraction(tmp_path):
    value = case(tmp_path)
    payload = b"../../outside"
    info = zipfile.ZipInfo(digest(payload))
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(value.archive_path, "a") as archive:
        archive.writestr(info, payload)
    refresh(value, archive=True)
    with pytest.raises(FeatureRegistryError, match="regular files"):
        verify(value)
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize("location", ["manifest", "archive", "prior_registry"])
def test_artifact_path_cannot_escape_repository(tmp_path, location):
    value = case(tmp_path)
    if location == "manifest":
        value.registry["validation_scope"]["working_tree_baseline_snapshots"]["P333-X101"]["manifest"] = "../outside.json"
    else:
        value.manifest[location]["path"] = "../outside"
        refresh(value)
    with pytest.raises(FeatureRegistryError, match="repository-relative"):
        verify(value)


def test_artifact_symlink_to_outside_repository_is_rejected(tmp_path):
    value = case(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_bytes(value.manifest_path.read_bytes())
    link = value.root / "linked.json"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("This host cannot create fixture symlinks")
    value.registry["validation_scope"]["working_tree_baseline_snapshots"]["P333-X101"]["manifest"] = "linked.json"
    with pytest.raises(FeatureRegistryError, match="inside the repository"):
        verify(value)


@pytest.mark.parametrize("object_type", ["missing", "blob", "tree", "tag"])
def test_parent_is_a_real_local_commit_not_another_object(tmp_path, monkeypatch, object_type):
    value = case(tmp_path)
    monkeypatch.setattr(snapshots.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=(COMMIT + " " + object_type + "\n").encode(), stderr=b""))
    with pytest.raises(FeatureRegistryError, match="existing local Git commit"):
        verify(value)


def test_git_error_is_not_ignored(tmp_path, monkeypatch):
    value = case(tmp_path)
    monkeypatch.setattr(snapshots.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"", stderr=b"fixture error"))
    with pytest.raises(FeatureRegistryError, match="local Git"):
        verify(value)


def test_undeclared_feature_receives_no_snapshot_exemption(tmp_path, local_git_only):
    value = case(tmp_path, count=2)
    del value.registry["validation_scope"]["working_tree_baseline_snapshots"]["P333-X102"]
    assert verify(value)["feature_ids"] == {"P333-X101"}
    before = len(local_git_only)
    del value.registry["validation_scope"]["working_tree_baseline_snapshots"]
    assert snapshots.verify_working_tree_baselines(value.registry, tmp_path / "absent") == {"feature_ids": set(), "summary": {}}
    assert len(local_git_only) == before


def test_unknown_declared_feature_is_rejected(tmp_path):
    value = case(tmp_path)
    declared = value.registry["validation_scope"]["working_tree_baseline_snapshots"]
    declared["P333-X999"] = declared.pop("P333-X101")
    with pytest.raises(FeatureRegistryError, match="unknown feature"):
        verify(value)


def test_snapshot_declaration_requires_scope_v2(tmp_path):
    value = case(tmp_path)
    value.registry["validation_scope"]["schema_version"] = "edara.feature-registry-scope/v1"
    with pytest.raises(FeatureRegistryError, match="scope/v2"):
        verify(value)


def test_duplicate_json_field_cannot_override_manifest(tmp_path):
    value = case(tmp_path)
    raw = value.manifest_path.read_text()
    raw = raw[:-1] + ', "entries": {}}'
    value.manifest_path.write_text(raw)
    ref = value.registry["validation_scope"]["working_tree_baseline_snapshots"]["P333-X101"]
    ref["sha256"] = digest(value.manifest_path.read_bytes())
    with pytest.raises(FeatureRegistryError, match="duplicate JSON key"):
        verify(value)

@pytest.mark.parametrize("field", ["baseline", "previous_baseline"])
def test_baseline_boolean_type_cannot_be_changed_to_an_equal_integer(tmp_path, field):
    value = case(tmp_path)
    value.entry[field]["dirty"] = 1
    refresh(value)
    with pytest.raises(FeatureRegistryError, match="baseline"):
        verify(value)
