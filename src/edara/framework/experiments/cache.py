"""Canonical D-drive cache layout for experiment assets.

Everything the experiment agent downloads or produces is grouped under one
root. Secrets are never stored here; they stay in the OS credential store.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from ..domain.contracts import FrameworkError


DEFAULT_ROOT = Path(os.environ.get("EDARA_EXPERIMENT_CACHE", Path.cwd() / "experiment-cache"))
LAYOUT = ("frameworks", "datasets", "models", "images", "runs", "artifacts", "tmp", "locks")


def _slug(value: str, *, limit: int = 80) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value)).strip("-._")
    if not value:
        raise FrameworkError("invalid_cache_key", "empty cache key")
    return value[:limit]


class ExperimentCache:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or DEFAULT_ROOT).resolve()
        for name in LAYOUT:
            (self.root / name).mkdir(parents=True, exist_ok=True)

    def _under(self, *parts: str) -> Path:
        path = (self.root.joinpath(*parts)).resolve()
        if path != self.root and self.root not in path.parents:
            raise FrameworkError("cache_escape", str(path))
        return path

    def framework(self, repo: str, commit: str) -> Path:
        owner, name = (repo.rstrip("/").split("/")[-2:] + ["repo"])[:2]
        path = self._under("frameworks", _slug(owner), _slug(name), _slug(commit))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def dataset(self, name: str, version: str = "default") -> Path:
        path = self._under("datasets", _slug(name), _slug(version))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def model(self, name: str, version: str = "default") -> Path:
        path = self._under("models", _slug(name), _slug(version))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def image(self, name: str, tag: str = "latest") -> Path:
        path = self._under("images", _slug(name))
        path.mkdir(parents=True, exist_ok=True)
        return path / (_slug(tag) + ".tar")

    def run(self, run_id: str) -> Path:
        path = self._under("runs", _slug(run_id))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def artifact(self, run_id: str) -> Path:
        path = self._under("artifacts", _slug(run_id))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def tmp(self, name: str = "build") -> Path:
        path = self._under("tmp", _slug(name))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def layout(self) -> dict:
        return {"root": str(self.root), "directories": {name: str(self.root / name) for name in LAYOUT}}
