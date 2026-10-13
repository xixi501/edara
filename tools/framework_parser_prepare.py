"""Explicit preparation only: download public parser resources into a new directory.

Run with the isolated parser interpreter and --download. Runtime parsing never
calls this tool. It neither reads old research caches nor contacts research APIs.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys


def prepare(root):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    manifest_path = root / "resource-manifest.json"
    if manifest_path.exists():
        raise ValueError("A prepared resource directory is immutable; use a new directory")
    os.environ["HF_HOME"] = str(root / ".download-cache")
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"
    from huggingface_hub import HfApi, hf_hub_download
    from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel
    downloads = (
        ("docling-project/docling-layout-heron", "main", ("config.json", "preprocessor_config.json", "model.safetensors")),
        ("docling-project/docling-models", "v2.3.0", ("model_artifacts/tableformer/accurate/tm_config.json",
            "model_artifacts/tableformer/accurate/tableformer_accurate.safetensors")),
    )
    revisions = {}
    files = []
    for repository, revision, names in downloads:
        sha = HfApi(token=False).model_info(repository, revision=revision).sha
        revisions[repository] = sha
        for name in names:
            path = Path(hf_hub_download(repository, name, revision=sha, local_dir=root / repository.replace("/", "--"), token=False))
            files.append(path)
    RapidOcrModel.download_models(backend="onnxruntime", lang="english", local_dir=root / "RapidOcr")
    files.extend(path for path in (root / "RapidOcr").rglob("*") if path.is_file())
    entries = []
    for path in sorted(files):
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        entries.append({"path": path.relative_to(root).as_posix(), "sha256": digest, "size": path.stat().st_size})
    packages = {d.metadata["Name"].lower().replace("_", "-"): d.version for d in importlib.metadata.distributions()}
    if packages["docling"] != "2.113.0":
        raise ValueError("Wrong Docling version")
    manifest = {"schema": "edara.framework-parser-resources/v1", "docling_version": packages["docling"],
                "python": sys.version.split()[0], "packages": packages, "revisions": revisions, "files": entries}
    data = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
    with manifest_path.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    print(json.dumps({"manifest": str(manifest_path), "sha256": hashlib.sha256(data).hexdigest(), "files": len(entries)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", required=True, type=Path)
    parser.add_argument("--download", action="store_true", required=True)
    args = parser.parse_args()
    prepare(args.resources)
