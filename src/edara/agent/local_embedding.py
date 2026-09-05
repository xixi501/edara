from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Sequence
import numpy as np
from .store_v2 import StateStoreError, _checked_path, canonical_bytes, digest

MODEL_ID = "BAAI/bge-m3"


MODEL_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"


RESOURCE_SCHEMA = "edara.local-embedding-resource/v1"


REQUIRED_FILES = (
    "config.json", "pytorch_model.bin", "sentencepiece.bpe.model",
    "special_tokens_map.json", "tokenizer.json", "tokenizer_config.json", "README.md",
)


def configure_process_storage(root: Path) -> None:
    """Keep model-library caches and Python scratch beside the resource root.

    Configure this process before importing model libraries. No user-wide or
    machine-wide environment settings are changed.
    """
    root = _checked_path(root)
    if sys.platform == "win32" and root.drive.casefold() != "d:":
        raise StateStoreError("Local embedding resources and scratch require the D drive.")
    paths = {
        "HF_HOME": root / ".cache" / "huggingface",
        "HF_HUB_CACHE": root / ".cache" / "huggingface" / "hub",
        "HF_XET_CACHE": root / ".xet-cache",
        "TORCH_HOME": root / ".cache" / "torch",
        "XDG_CACHE_HOME": root / ".cache",
        "TEMP": root / ".tmp",
        "TMP": root / ".tmp",
        "TMPDIR": root / ".tmp",
    }
    for path in set(paths.values()):
        _checked_path(path).mkdir(parents=True, exist_ok=True)
    for name, path in paths.items():
        os.environ[name] = str(path)
    # tempfile caches its first selected directory; environment alone is not
    # enough when another component has already requested a temporary file.
    tempfile.tempdir = str(paths["TEMP"])
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"


def verify_local_resource(root: Path) -> dict[str, object]:
    root = _checked_path(root)
    if not root.is_dir():
        raise StateStoreError("Local embedding resource is unavailable; prepare it explicitly.")
    manifest_path = _checked_path(root / "resource-manifest.json")
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    fields = {"schema_version", "model_id", "revision", "license", "files", "source_url"}
    if (not isinstance(manifest, dict) or set(manifest) != fields or canonical_bytes(manifest) != raw
            or manifest["schema_version"] != RESOURCE_SCHEMA or manifest["model_id"] != MODEL_ID
            or manifest["revision"] != MODEL_REVISION or manifest["license"] != "MIT"
            or manifest["source_url"] != f"https://huggingface.co/{MODEL_ID}/tree/{MODEL_REVISION}"):
        raise StateStoreError("Embedding resource identity differs from the approved model.")
    entries = manifest["files"]
    if (not isinstance(entries, list) or len(entries) != len(REQUIRED_FILES)
            or {row.get("path") for row in entries if isinstance(row, dict)} != set(REQUIRED_FILES)):
        raise StateStoreError("Embedding resource manifest does not cover the exact required files.")
    for row in entries:
        if not isinstance(row, dict) or set(row) != {"path", "sha256", "size_bytes", "source_object_id"}:
            raise StateStoreError("Embedding file identity fields differ.")
        path = _checked_path(root / row["path"])
        hasher = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(block)
        if path.stat().st_size != row["size_bytes"] or hasher.hexdigest() != row["sha256"]:
            raise StateStoreError("Local embedding file hash or size differs.")
    return manifest


class LocalBGEEncoder:
    dimensions = 1024

    def __init__(self, root: Path) -> None:
        manifest = verify_local_resource(root)
        configure_process_storage(root)
        import torch
        from transformers import AutoModel, AutoTokenizer

        torch.set_num_threads(4)
        self._torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(str(root), local_files_only=True,
            trust_remote_code=False, use_fast=True, cache_dir=str(root / ".cache" / "huggingface" / "hub"))
        self.model = AutoModel.from_pretrained(str(root), local_files_only=True, trust_remote_code=False,
            use_safetensors=False, weights_only=True, dtype=torch.float32,
            cache_dir=str(root / ".cache" / "huggingface" / "hub"))
        self.model.to("cpu").eval()
        if int(self.model.config.hidden_size) != self.dimensions:
            raise StateStoreError("Embedding dimension differs from the frozen profile.")
        self.identity = {"model_id": MODEL_ID, "revision": MODEL_REVISION, "license": "MIT",
            "resource_manifest_sha256": digest(manifest), "device": "cpu", "dtype": "float32",
            "dimensions": self.dimensions, "normalize": True, "pooling": "cls", "batch_size": 4,
            "threads": 4, "maximum_tokens": 768, "torch_version": version("torch"),
            "transformers_version": version("transformers")}

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise StateStoreError("Embedding input must contain nonempty text.")
        result = []
        for start in range(0, len(texts), 4):
            batch = list(texts[start:start + 4])
            encoded = self.tokenizer(batch, padding=True, truncation=False, return_tensors="pt")
            if encoded["input_ids"].shape[1] > 768:
                raise StateStoreError("Embedding input exceeds its token bound; chunk it explicitly.")
            with self._torch.inference_mode():
                output = self.model(**encoded).last_hidden_state[:, 0]
                normalized = self._torch.nn.functional.normalize(output, p=2, dim=1)
                result.append(normalized.cpu().numpy().astype(np.float32))
        return np.concatenate(result) if result else np.empty((0, self.dimensions), dtype=np.float32)

    def chunk_spans(self, text: str) -> list[tuple[int, int]]:
        """Paragraph-first windows with exact original character offsets."""
        spans = []
        budget = 768 - self.tokenizer.num_special_tokens_to_add(pair=False)
        for paragraph in re.finditer(r"[^\n]+(?:\n(?!\s*\n)[^\n]+)*", text):
            value = paragraph.group()
            offsets = self.tokenizer(value, add_special_tokens=False, return_offsets_mapping=True,
                                      truncation=False)["offset_mapping"]
            start = 0
            while start < len(offsets):
                end = min(start + budget, len(offsets))
                first = offsets[start][0]
                # A substring can tokenize differently at its new boundary.
                # Shorten the window before encoding; retain the original span.
                while True:
                    last = offsets[end - 1][1]
                    length = len(self.tokenizer(value[first:last])["input_ids"])
                    if length <= 768:
                        break
                    if end - start <= 1:
                        raise StateStoreError("A source token cannot fit the chunk bound.")
                    end = max(start + 1, end - (length - 768))
                if last > first:
                    span = (paragraph.start() + first, paragraph.start() + last)
                    spans.append(span)
                if end == len(offsets):
                    break
                start = end - min(96, end - start - 1)
        return spans
