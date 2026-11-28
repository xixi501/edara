"""Prepare and bind isolated Docling parser resources to the current machine.

DoclingParser enforces two strict reproducibility invariants:
1. Every model file inside --resources-dir is hashed in resource-manifest.json
   without symlinks or junctions (docling_version == "2.113.0").
2. The parser interpreter version and installed package dict inside
   resource-manifest.json must match the local --parser-python environment.

Usage:
  # Offline mode (after unpacking edara-docling-weights-v2.113.0.tar.gz):
  python tools/prepare_parser_resources.py \
      --parser-python /path/to/venv-parser/bin/python \
      --resources-dir /path/to/parser-resources \
      --skip-download \
      --write-config /path/to/parser_config.json

  # Online mode (downloads pinned Docling/RapidOCR artifacts from HuggingFace):
  python tools/prepare_parser_resources.py \
      --parser-python /path/to/venv-parser/bin/python \
      --resources-dir /path/to/parser-resources \
      --write-config /path/to/parser_config.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from edara.framework.p1a.parser import DOCLING_VERSION, DoclingParser  # noqa: E402

MANIFEST_SCHEMA = "edara.framework-parser-resources/v1"

PINNED_REVISIONS: dict[str, str] = {
    "docling-project/docling-layout-heron": "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8",
    "docling-project/docling-models": "fc0f2d45e2218ea24bce5045f58a389aed16dc23",
}

EXPECTED_MODEL_FILES: tuple[str, ...] = (
    "docling-project--docling-layout-heron/config.json",
    "docling-project--docling-layout-heron/model.safetensors",
    "docling-project--docling-layout-heron/preprocessor_config.json",
    "docling-project--docling-models/model_artifacts/tableformer/accurate/tableformer_accurate.safetensors",
    "docling-project--docling-models/model_artifacts/tableformer/accurate/tm_config.json",
    "RapidOcr/onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "RapidOcr/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
    "RapidOcr/onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
    "RapidOcr/resources/fonts/FZYTK.TTF",
)

_ENV_PROBE_SCRIPT = (
    "import importlib.metadata as m, json, sys; "
    "print(json.dumps({'python': sys.version.split()[0], "
    "'packages': {d.metadata['Name'].lower().replace('_', '-'): d.version for d in m.distributions()}}))"
)

_DOWNLOAD_SCRIPT = r"""
import json, shutil, sys
from pathlib import Path

resources_dir = Path(sys.argv[1]).resolve()
revisions = json.loads(sys.argv[2])
resources_dir.mkdir(parents=True, exist_ok=True)

from huggingface_hub import snapshot_download

layout_dir = resources_dir / "docling-project--docling-layout-heron"
snapshot_download(
    repo_id="docling-project/docling-layout-heron",
    revision=revisions["docling-project/docling-layout-heron"],
    local_dir=str(layout_dir),
    allow_patterns=["config.json", "model.safetensors", "preprocessor_config.json"],
)

models_dir = resources_dir / "docling-project--docling-models"
snapshot_download(
    repo_id="docling-project/docling-models",
    revision=revisions["docling-project/docling-models"],
    local_dir=str(models_dir),
    allow_patterns=[
        "model_artifacts/tableformer/accurate/tableformer_accurate.safetensors",
        "model_artifacts/tableformer/accurate/tm_config.json",
    ],
)

try:
    from docling.utils.model_downloader import download_models
    download_models(output_dir=resources_dir, with_rapidocr=True, with_layout=False, with_tableformer=False)
except Exception as exc:
    print(f"[prepare_parser_resources] note: docling RapidOCR helper returned {exc}; checking existing RapidOcr files", file=sys.stderr)

# Remove .cache metadata directories created by huggingface_hub so only clean artifacts remain
for sub in (layout_dir, models_dir):
    cache_dir = sub / ".cache"
    if cache_dir.exists():
        shutil.rmtree(cache_dir, ignore_errors=True)
"""


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return bool(reparse and (attrs & reparse))
    except OSError:
        return False


def _sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def probe_parser_environment(parser_python: Path) -> dict[str, Any]:
    """Query interpreter version and installed distributions using the exact DoclingParser contract."""
    py = Path(parser_python).absolute()
    if not py.exists():
        raise FileNotFoundError(f"Parser Python executable not found: {py}")
    proc = subprocess.run(
        [str(py), "-I", "-c", _ENV_PROBE_SCRIPT],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    info = json.loads(proc.stdout)
    if not isinstance(info, dict) or "python" not in info or "packages" not in info:
        raise ValueError("Unexpected output from parser environment probe")
    return info


def collect_resource_files(
    resources_dir: Path,
    *,
    expected_files: tuple[str, ...] = EXPECTED_MODEL_FILES,
    allow_custom_files: bool = False,
) -> list[dict[str, Any]]:
    """Validate and hash all model files under resources_dir (excluding manifests)."""
    root = Path(resources_dir).resolve(strict=True)
    if _is_link_or_junction(root):
        raise ValueError(f"Resources directory cannot be a symlink or junction: {root}")

    if not allow_custom_files:
        missing = [rel for rel in expected_files if not (root / rel).is_file()]
        if missing:
            raise FileNotFoundError(
                "Missing required Docling/RapidOCR model files under "
                f"{root}: {missing}. Either run without --skip-download or unpack "
                "edara-docling-weights-v2.113.0.tar.gz into --resources-dir."
            )
        rel_paths = list(expected_files)
    else:
        rel_paths = sorted(
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and p.name not in {"resource-manifest.json", "windows-resource-manifest.json"}
        )
        if not rel_paths:
            raise FileNotFoundError(f"No model artifact files found under {root}")

    entries: list[dict[str, Any]] = []
    for rel in rel_paths:
        target = root / rel
        if not target.is_file():
            raise FileNotFoundError(f"Missing model file: {target}")
        for parent in (target, *target.parents):
            if parent == root.parent:
                break
            if _is_link_or_junction(parent):
                raise ValueError(f"Parser resources cannot contain symlinks or junctions: {parent}")
        digest, size = _sha256_file(target)
        entries.append({"path": rel, "sha256": digest, "size": size})
    return entries


def prepare_parser_resources(
    *,
    parser_python: Path,
    resources_dir: Path,
    skip_download: bool = False,
    allow_custom_files: bool = False,
    skip_version_check: bool = False,
    timeout: int = 600,
    max_slots: int = 3,
    write_config: Path | None = None,
) -> dict[str, Any]:
    """Download (optional), write resource-manifest.json, verify via DoclingParser, and emit parser_config."""
    py = Path(parser_python).absolute()
    res_dir = Path(resources_dir).resolve()

    if not skip_download:
        res_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [str(py), "-I", "-c", _DOWNLOAD_SCRIPT, str(res_dir), json.dumps(PINNED_REVISIONS)],
            check=True,
        )

    env_info = probe_parser_environment(py)
    installed_docling = env_info["packages"].get("docling")
    if not skip_version_check and installed_docling != DOCLING_VERSION:
        raise RuntimeError(
            f"Parser environment has docling=={installed_docling!r}, but E-DARA requires "
            f"docling=={DOCLING_VERSION!r}. Install with: "
            f"{py} -m pip install -r requirements/framework-parser.lock.txt"
        )

    file_entries = collect_resource_files(
        res_dir,
        expected_files=EXPECTED_MODEL_FILES,
        allow_custom_files=allow_custom_files,
    )

    manifest = {
        "docling_version": DOCLING_VERSION,
        "files": file_entries,
        "packages": dict(sorted(env_info["packages"].items())),
        "python": env_info["python"],
        "revisions": dict(PINNED_REVISIONS),
        "schema": MANIFEST_SCHEMA,
    }
    manifest_path = res_dir / "resource-manifest.json"
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)
    resources_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    # Self-verify against the exact runtime DoclingParser checks
    with tempfile.TemporaryDirectory(prefix="edara-parser-check-") as tmp_ws:
        verifier = DoclingParser(
            python=py,
            resources=res_dir,
            workspace=Path(tmp_ws),
            resources_sha256=resources_sha256,
            timeout=timeout,
            max_slots=max_slots,
            warm_pool=True,
        )
        verifier._verify_resources(manifest)
        verifier._verify_environment(manifest)

    parser_config = {
        "python": str(py),
        "resources": str(res_dir),
        "resources_sha256": resources_sha256,
        "timeout": int(timeout),
        "max_slots": int(max_slots),
        "warm_pool": True,
    }
    if write_config is not None:
        cfg_path = Path(write_config).resolve()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(parser_config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "status": "verified",
        "manifest_path": str(manifest_path),
        "file_count": len(file_entries),
        "parser_python_version": env_info["python"],
        "docling_version": installed_docling or DOCLING_VERSION,
        "parser_config": parser_config,
        "config_path": str(Path(write_config).resolve()) if write_config else None,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Prepare and bind isolated Docling parser resources for E-DARA.")
    ap.add_argument("--parser-python", type=Path, required=True, help="Path to isolated parser venv python executable")
    ap.add_argument("--resources-dir", type=Path, required=True, help="Directory holding Docling + RapidOCR weights")
    ap.add_argument("--skip-download", action="store_true", help="Bind existing offline weights without network access")
    ap.add_argument("--allow-custom-files", action="store_true", help="Hash all non-manifest files (for custom fixtures)")
    ap.add_argument("--skip-version-check", action="store_true", help="Skip docling==2.113.0 package version check")
    ap.add_argument("--timeout", type=int, default=600, help="Per-PDF parse timeout in seconds (default: 600)")
    ap.add_argument("--max-slots", type=int, default=3, help="Warm Docling worker pool slots 1..8 (default: 3)")
    ap.add_argument("--write-config", type=Path, default=None, help="Output path for ready-to-use parser_config.json")
    args = ap.parse_args(argv)

    result = prepare_parser_resources(
        parser_python=args.parser_python,
        resources_dir=args.resources_dir,
        skip_download=args.skip_download,
        allow_custom_files=args.allow_custom_files,
        skip_version_check=args.skip_version_check,
        timeout=args.timeout,
        max_slots=args.max_slots,
        write_config=args.write_config,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
