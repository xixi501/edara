"""Explicit resource preparation; the runtime encoder never downloads weights."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edara.agent.local_embedding import (
    MODEL_ID, MODEL_REVISION, REQUIRED_FILES, RESOURCE_SCHEMA,
    configure_process_storage, verify_local_resource,
)
from edara.agent.store_v2 import _checked_path, canonical_bytes


def prepare(root: Path) -> dict[str, object]:
    root = _checked_path(root)
    if root.is_relative_to(ROOT) or (sys.platform == "win32" and root.drive.casefold() != "d:"):
        raise ValueError("Model resources require an explicit external D-drive directory.")
    root.mkdir(parents=True, exist_ok=True)
    if (root / "resource-manifest.json").exists():
        return verify_local_resource(root)
    # The largest file is approximately 2.27 GB; reserve space for a partial
    # download and its final copy. No unrelated caches or model variants follow.
    if shutil.disk_usage(root).free < 6_000_000_000:
        raise ValueError("Insufficient free space for bounded model preparation.")
    configure_process_storage(root)
    from huggingface_hub import HfApi, hf_hub_download

    info = HfApi(endpoint="https://huggingface.co", token=False).model_info(
        MODEL_ID, revision=MODEL_REVISION, files_metadata=True)
    if info.sha != MODEL_REVISION or info.card_data.license != "mit":
        raise ValueError("Remote model revision or license differs.")
    remote = {row.rfilename: row for row in info.siblings}
    if any(remote[name].size is None for name in REQUIRED_FILES) or sum(remote[name].size for name in REQUIRED_FILES) > 3_000_000_000:
        raise ValueError("Total model resource size exceeds its preparation budget.")
    entries = []
    for name in REQUIRED_FILES:
        metadata = remote[name]
        if metadata.size is None or metadata.size > 2_500_000_000:
            raise ValueError("Remote resource size is unavailable or exceeds its bound.")
        print("Preparing " + name, flush=True)
        path = Path(hf_hub_download(MODEL_ID, name, revision=MODEL_REVISION, local_dir=root,
            endpoint="https://huggingface.co", token=False))
        sha256 = hashlib.sha256()
        git_sha1 = hashlib.sha1(b"blob " + str(metadata.size).encode() + b"\0")
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                sha256.update(block)
                git_sha1.update(block)
        remote_id = metadata.lfs.sha256 if metadata.lfs is not None else metadata.blob_id
        actual = sha256.hexdigest() if metadata.lfs is not None else git_sha1.hexdigest()
        if path.stat().st_size != metadata.size or actual != remote_id:
            raise ValueError("Downloaded resource differs from its frozen source identity.")
        entries.append({"path": name, "sha256": sha256.hexdigest(), "size_bytes": metadata.size,
                        "source_object_id": remote_id})
    manifest = {"schema_version": RESOURCE_SCHEMA, "model_id": MODEL_ID, "revision": MODEL_REVISION,
        "license": "MIT", "source_url": f"https://huggingface.co/{MODEL_ID}/tree/{MODEL_REVISION}",
        "files": sorted(entries, key=lambda row: row["path"])}
    with (root / "resource-manifest.json").open("xb") as handle:
        handle.write(canonical_bytes(manifest))
    return verify_local_resource(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resource-dir", type=Path, required=True)
    parser.add_argument("--authorize-download", action="store_true", required=True)
    args = parser.parse_args()
    prepare(args.resource_dir)
    print("Pinned embedding resource verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
