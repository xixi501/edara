from __future__ import annotations

from edara.framework.experiments.cache import ExperimentCache


def test_cache_layout_is_grouped_under_one_root(tmp_path):
    cache = ExperimentCache(tmp_path / "experiment-cache")
    assert cache.framework("owner/repo", "abc123").is_dir()
    assert cache.dataset("ClassEval", "v1").is_dir()
    assert cache.model("deepseek", "flash").is_dir()
    assert cache.run("exp-1").is_dir()
    assert cache.artifact("exp-1").is_dir()
    layout = cache.layout()
    assert layout["directories"]["frameworks"].startswith(str(tmp_path))


def test_cache_slug_cannot_escape_root(tmp_path):
    cache = ExperimentCache(tmp_path / "experiment-cache")
    path = cache.run("../../outside")
    assert cache.root / "runs" in path.parents
