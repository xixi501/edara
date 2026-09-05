"""Frozen synthetic research-memory retrieval comparison; no generation calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
import edara.agent.research_memory as memory_module
import edara.agent.local_embedding as embedding_module

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edara.agent.research_memory import (
    MEMORY_CODEC, MemoryQuery, ResearchMemoryIndex, build_memory_item, validate_memory_transition,
)
from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, ObjectCodec, StateUpdate, canonical_bytes, digest


def evaluate(corpus, scratch: Path, *, encoder=None):
    if not corpus["documents"] or not corpus["queries"]:
        raise ValueError("The retrieval corpus and query set must be nonempty.")
    documents = {row["id"]: row for row in corpus["documents"]}
    if len(documents) != len(corpus["documents"]):
        raise ValueError("Duplicate corpus document IDs.")
    for query in corpus["queries"]:
        if not query["relevant_ids"] or not set(query["relevant_ids"]) <= set(documents):
            raise ValueError("Every query requires known relevance labels.")
        for key in query["relevant_ids"]:
            row = documents[key]
            if query["role"] not in row["roles"] or query["scope"] != row["scope"] or row["status"] not in query["statuses"]:
                raise ValueError("Relevance labels exceed the query's visible scope.")
    result = {"schema_version": "edara.memory-retrieval-benchmark/v1",
              "corpus_sha256": digest(corpus), "corpus_kind": corpus["kind"],
              "scope": "fixed synthetic records; no real-run or scientific-quality acceptance",
              "model_identity": None if encoder is None else dict(encoder.identity), "modes": {}}
    source_codec = ObjectCodec("source", "fixture.memory-source/v1", lambda value: value)
    with AgentStateStoreV2.create(scratch, codecs=[source_codec, MEMORY_CODEC],
            validators={"memory": validate_memory_transition}, source_manifest={"corpus_sha256": digest(corpus)},
            run_id="memory-benchmark-" + digest(corpus)[:32]) as store:
        items = {}
        updates = []
        for key, row in documents.items():
            source = store.put_object("source", {"schema_version": "fixture.memory-source/v1",
                "text": row["text"], "visibility": "agent_visible", "allowed_roles": row["roles"]})
            updates.append(StateUpdate("sources", key, source))
            items[key] = build_memory_item(source_ref=source, text_field="text", source_text=row["text"],
                start=0, end=len(row["text"]), roles=row["roles"], research_scope=row["scope"], status=row["status"])
        store.commit(store.head(), CommitBatch(tuple(updates)))
        updates = []
        for key, row in documents.items():
            items[key]["relations"] = [{"target_id": items[edge["target_id"]]["memory_id"], "relation": edge["relation"]}
                                       for edge in row["relations"]]
            ref = store.put_object("research_memory", items[key])
            updates.append(StateUpdate("memories", items[key]["memory_id"], ref))
        store.commit(store.head(), CommitBatch(tuple(updates)))
        lookup = {item["memory_id"]: key for key, item in items.items()}
        for mode in (["lexical_baseline", "hybrid"] if encoder else ["lexical_baseline"]):
            indexes, measurements = {}, []
            try:
                for query in corpus["queries"]:
                    scope = (query["role"], query["scope"], tuple(query["statuses"]))
                    if scope not in indexes:
                        started = time.perf_counter()
                        index = ResearchMemoryIndex(store.view(), role=scope[0], research_scope=scope[1],
                            statuses=scope[2], encoder=encoder if mode == "hybrid" else None, mode=mode)
                        indexes[scope] = (index, time.perf_counter() - started)
                    index, build_seconds = indexes[scope]
                    started = time.perf_counter()
                    found = index.query(MemoryQuery(store.head(), scope[0], scope[1], query["text"], limit=10))
                    elapsed = time.perf_counter() - started
                    retrieved = [lookup[hit.memory_id] for hit in found.hits]
                    relevant = set(query["relevant_ids"])
                    source_ok = all(hit.text == documents[lookup[hit.memory_id]]["text"]
                                    and hit.source_ref.as_dict() == items[lookup[hit.memory_id]]["source_ref"]
                                    for hit in found.hits)
                    allowed = all(scope[0] in documents[key]["roles"] and documents[key]["scope"] == scope[1]
                                  and documents[key]["status"] in scope[2] for key in retrieved)
                    measurements.append({"query_id": query["id"], "retrieved_ids": retrieved,
                        "relevant_ids": query["relevant_ids"], "recall_at_10": len(relevant & set(retrieved)) / len(relevant),
                        "source_bindings_valid": source_ok, "scope_valid": allowed,
                        "query_seconds": elapsed, "index_build_seconds": build_seconds, "index_sha256": index.index_sha256})
                result["modes"][mode] = {"queries": measurements,
                    "recall_at_10": sum(row["recall_at_10"] for row in measurements) / len(measurements),
                    "source_bindings_valid": all(row["source_bindings_valid"] for row in measurements),
                    "scope_valid": all(row["scope_valid"] for row in measurements)}
            finally:
                for index, _ in indexes.values():
                    index.close()
        result["state_audit"] = store.verify()["verdict"]
    if encoder is None:
        result["verdict"] = "inconclusive"
        result["hybrid"] = "not_run"
    else:
        lexical, hybrid = result["modes"]["lexical_baseline"], result["modes"]["hybrid"]
        result["checks"] = {"recall_at_10": hybrid["recall_at_10"],
            "not_worse_than_lexical_baseline": hybrid["recall_at_10"] >= lexical["recall_at_10"],
            "source_bindings_valid": hybrid["source_bindings_valid"], "scope_valid": hybrid["scope_valid"]}
        result["verdict"] = "passed" if (hybrid["recall_at_10"] >= 0.9
            and result["checks"]["not_worse_than_lexical_baseline"]
            and hybrid["source_bindings_valid"] and hybrid["scope_valid"] and result["state_audit"] == "passed") else "failed"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=ROOT / "evaluation/manifests/agent-memory-queries-v1.json")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--embedding-resource", type=Path)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.exists() or output.is_relative_to(ROOT):
        raise ValueError("Use a new external output directory.")
    corpus = json.loads(args.corpus.read_bytes())
    encoder = None
    if args.embedding_resource is not None:
        from edara.agent.local_embedding import LocalBGEEncoder
        encoder = LocalBGEEncoder(args.embedding_resource)
    output.mkdir(parents=True)
    # Only this newly created, reproducible benchmark scratch is removed.
    # The frozen corpus and full query result report remain available.
    with tempfile.TemporaryDirectory(prefix="scratch-", dir=output) as scratch:
        result = evaluate(corpus, Path(scratch), encoder=encoder)
    sources = {"tools/agent_memory_benchmark.py": Path(__file__),
               "edara/agent/research_memory.py": Path(memory_module.__file__),
               "edara/agent/local_embedding.py": Path(embedding_module.__file__)}
    result["source_sha256"] = {name: hashlib.sha256(path.read_bytes()).hexdigest()
                               for name, path in sources.items()}
    (output / "retrieval.json").write_bytes(canonical_bytes(result))
    print(json.dumps({"verdict": result["verdict"], "recall_at_10": {
        name: row["recall_at_10"] for name, row in result["modes"].items()}}), flush=True)
    return 1 if result["verdict"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
