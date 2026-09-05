from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path
import pytest
from edara.agent.local_embedding import MODEL_ID, MODEL_REVISION, REQUIRED_FILES, RESOURCE_SCHEMA, LocalBGEEncoder, configure_process_storage, verify_local_resource
from edara.agent.store_v2 import StateStoreError, canonical_bytes

def resource(tmp_path):
    rows = []
    for name in REQUIRED_FILES:
        content = b"fixture only, never load as model weights: " + name.encode()
        (tmp_path / name).write_bytes(content)
        rows.append({"path": name, "sha256": hashlib.sha256(content).hexdigest(),
                     "size_bytes": len(content), "source_object_id": "fixture-not-remote"})
    manifest = {"schema_version": RESOURCE_SCHEMA, "model_id": MODEL_ID, "revision": MODEL_REVISION,
        "license": "MIT", "source_url": f"https://huggingface.co/{MODEL_ID}/tree/{MODEL_REVISION}", "files": rows}
    (tmp_path / "resource-manifest.json").write_bytes(canonical_bytes(manifest))
    return manifest


def test_local_resource_hashes_and_revision_are_verified_before_loading(tmp_path):
    manifest = resource(tmp_path)
    assert verify_local_resource(tmp_path) == manifest
    (tmp_path / "config.json").write_bytes(b"changed")
    with pytest.raises(StateStoreError, match="hash"):
        LocalBGEEncoder(tmp_path)
    manifest["revision"] = "wrong"
    (tmp_path / "resource-manifest.json").write_bytes(canonical_bytes(manifest))
    with pytest.raises(StateStoreError, match="identity"):
        verify_local_resource(tmp_path)


def test_no_implicit_download_when_local_resource_is_missing(tmp_path):
    with pytest.raises(StateStoreError, match="prepare"):
        LocalBGEEncoder(tmp_path / "missing")


@pytest.mark.parametrize("boundary_extra", [0, 1])
def test_chunking_preserves_offsets_and_limits_without_truncation(boundary_extra):
    class Tokenizer:
        def num_special_tokens_to_add(self, pair):
            return 2

        def __call__(self, text, **kwargs):
            if kwargs.get("return_offsets_mapping"):
                assert kwargs["truncation"] is False
                return {"offset_mapping": [(i, i + 1) for i in range(len(text))]}
            return {"input_ids": [0] * (len(text) + 2 + boundary_extra)}

    encoder = LocalBGEEncoder.__new__(LocalBGEEncoder)
    encoder.tokenizer = Tokenizer()
    text = "甲" * 1200 + "\n\n" + "乙" * 900
    spans = encoder.chunk_spans(text)
    assert spans == [(0, 766 - boundary_extra), (670 - boundary_extra, 1200),
                     (1202, 1968 - boundary_extra), (1872 - boundary_extra, 2102)]
    assert all(len(encoder.tokenizer(text[start:end])["input_ids"]) <= 768 for start, end in spans)
    assert all(char == "\n" or any(start <= i < end for start, end in spans)
               for i, char in enumerate(text))


def test_resource_storage_overrides_default_caches_and_cached_temp_directory(tmp_path, monkeypatch):
    names = ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE", "TORCH_HOME", "XDG_CACHE_HOME",
             "TEMP", "TMP", "TMPDIR", "HF_HUB_DISABLE_TELEMETRY")
    for name in names:
        monkeypatch.setenv(name, str(tmp_path / "old-default"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "old-default"))
    root = tmp_path / "model-resource"
    configure_process_storage(root)
    for name in names[:-1]:
        assert Path(os.environ[name]).is_relative_to(root)
        assert Path(os.environ[name]).is_dir()
    with tempfile.TemporaryFile() as handle:
        handle.write(b"scratch")
    assert Path(tempfile.gettempdir()).is_relative_to(root)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows resource-drive boundary")
def test_resource_storage_rejects_system_drive_before_writing(monkeypatch):
    def unexpected_mkdir(*args, **kwargs):
        pytest.fail("Drive rejection must happen before creating any directory.")

    monkeypatch.setattr(Path, "mkdir", unexpected_mkdir)
    with pytest.raises(StateStoreError, match="D drive"):
        configure_process_storage(Path(os.environ["SystemRoot"]))
