from __future__ import annotations

import json
import sys
from pathlib import Path
import pytest
from tools.agent_memory_benchmark import evaluate, main

CORPUS = Path(__file__).resolve().parents[1] / "evaluation/manifests/agent-memory-queries-v1.json"


def test_frozen_lexical_comparison_keeps_scope_and_reports_hybrid_not_run(tmp_path):
    corpus = json.loads(CORPUS.read_bytes())
    report = evaluate(corpus, tmp_path / "store")
    assert report["verdict"] == "inconclusive"
    assert report["hybrid"] == "not_run"
    assert report["state_audit"] == "passed"
    lexical = report["modes"]["lexical_baseline"]
    assert lexical["source_bindings_valid"] and lexical["scope_valid"]
    assert len(lexical["queries"]) == len(corpus["queries"])
    assert all(row["recall_at_10"] == len(set(row["retrieved_ids"]) & set(row["relevant_ids"])) / len(row["relevant_ids"])
               for row in lexical["queries"])
    for row in lexical["queries"]:
        if row["query_id"] not in {"private-q", "historical-q"}:
            assert not {"private-review", "other-scope", "old-parser", "old-optimizer"} & set(row["retrieved_ids"])


def test_benchmark_rejects_relevance_labels_outside_role_scope(tmp_path):
    corpus = json.loads(CORPUS.read_bytes())
    corpus["queries"][0]["relevant_ids"] = ["private-review"]
    with pytest.raises(ValueError, match="visible scope"):
        evaluate(corpus, tmp_path / "store")
    assert not (tmp_path / "store").exists()


def test_benchmark_cli_removes_only_its_reproducible_scratch(tmp_path, monkeypatch):
    output = tmp_path / "report"
    sentinel = tmp_path / "keep.txt"
    sentinel.write_text("user file", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["benchmark", "--corpus", str(CORPUS), "--output-dir", str(output)])
    assert main() == 0
    assert {path.name for path in output.iterdir()} == {"retrieval.json"}
    report = json.loads((output / "retrieval.json").read_bytes())
    assert report["verdict"] == "inconclusive"
    import hashlib
    import edara.agent.research_memory as installed_memory
    assert report["source_sha256"]["edara/agent/research_memory.py"] == hashlib.sha256(
        Path(installed_memory.__file__).read_bytes()).hexdigest()
    assert sentinel.read_text(encoding="utf-8") == "user file"
