"""Authorized evidence pairing for relevance only, independent of scientific review."""
from __future__ import annotations

import asyncio
import hashlib

from ..domain.contracts import FrameworkError
from ..domain.science import SelectionCandidate
from ..providers.decisions import FixtureDecisionsTransport, Selector
from ..storage.blobs import canonical


async def rank_evidence(repo, task, calls, operation_id):
    if repo.task(task.task_id) != task or "rank_evidence" not in task.allowed_capabilities:
        raise FrameworkError("scope_violation", "Evidence ranking is outside the saved task authorization")
    package = await asyncio.to_thread(repo.package, task)
    artifacts = await asyncio.to_thread(repo.artifacts, task)
    if any(item["artifact_id"] not in package.artifact_ids for item in artifacts):
        raise FrameworkError("scope_violation", "Evidence pairing received an unauthorized artifact")
    if len({item["artifact_id"] for item in artifacts}) != len(artifacts):
        raise FrameworkError("invalid_candidates", "Evidence objects must have unique identities")
    atoms = [item for item in artifacts if item["kind"] == "atom"]
    statements = [item for item in artifacts if item["kind"] == "statement"]
    counter_statements = {item["data"]["statement_id"] for item in artifacts
        if item["kind"] == "relation" and item["data"]["relation"] in {"contradicts", "bounds"}}
    required = set(package.required_span_ids)
    pairs, candidates = {}, []
    for atom in atoms:
        for statement in statements:
            identity = "pair-" + hashlib.sha256(canonical(
                [task.run_id, atom["artifact_id"], statement["artifact_id"]])).hexdigest()[:24]
            pairs[identity] = {"pair_id": identity, "atom_id": atom["artifact_id"],
                               "statement_id": statement["artifact_id"]}
            spans = set(atom["data"].get("span_ids", ())) | set(statement["data"].get("span_ids", ()))
            text = canonical({"atom": {"artifact_id": atom["artifact_id"], **atom["data"]},
                              "statement": {"artifact_id": statement["artifact_id"], **statement["data"]}}).decode()
            candidates.append(SelectionCandidate(candidate_id=identity, text=text,
                required=bool(spans & required) or statement["artifact_id"] in counter_statements))
    if not candidates:
        return []
    selector = Selector(package.selector, calls, FixtureDecisionsTransport())
    result = await selector.select(task, operation_id, package.question, tuple(candidates), len(candidates))
    return [{**pairs[identity], "score": result.scores[identity]} for identity in result.selected_ids]
