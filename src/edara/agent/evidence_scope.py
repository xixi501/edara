"""Model-only projections for a gap-bound evidence supplement.

The invocation retains the complete, immutable plan and atom-set hashes.
These projections are not replacement scientific artifacts: graph merge and
coverage continue to consume the complete plan.
"""
from __future__ import annotations

from edara.errors import ArtifactValidationError


def model_evidence_scope(plan, atom_set, gap):
    if gap is None:
        return plan, atom_set
    needs = [item for item in plan["needs"]
             if item["atom_id"] == gap["atom_id"]
             and item["need"] == gap["required_relation"]]
    atoms = [item for item in atom_set["atoms"] if item["atom_id"] == gap["atom_id"]]
    if gap["status"] != "open" or len(needs) != 1 or len(atoms) != 1:
        raise ArtifactValidationError(
            "Evidence supplement gap must bind one open, planned atom and evidence need.")
    # Deliberately omit content-derived IDs: a projection must not pretend to
    # be the original full artifact under that artifact's identity.
    return {"needs": needs}, {"atoms": atoms}


def validate_result_scope(prepared, result, read_json):
    """Audit only the new contracts; historical broad results retain their rules."""
    call, spec = prepared["invocation"], prepared["skill_spec"]
    versions = {"evidence.statement.extract": {"v4", "v5", "v6"}, "evidence.relation.review": {"v3", "v4", "v5"}}
    capability = call["capability_id"]
    if capability not in versions or result["status"] != "completed":
        return
    from .research_evidence_contracts import (
        validate_evidence_gap, validate_evidence_query_plan, validate_technical_atom_set,
        validate_research_artifact_collection, validate_evidence_relation, validate_evidence_statement,
        RESEARCH_ARTIFACT_COLLECTION_SCHEMA, RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA,
    )
    inputs = call["inputs"]
    empty_contract = spec["skill_version"] in {"evidence.statement.extract": {"v5", "v6"}, "evidence.relation.review": {"v4", "v5"}}[capability]
    if not empty_contract:
        # Older broad contracts still require their original nonempty indexes,
        # even though they do not use the later gap-scope audit below.
        indexes = ([result["outputs"]["statement_index_sha256"]]
                   if capability == "evidence.statement.extract" else
                   [inputs["statement_index_sha256"], result["outputs"]["relation_index_sha256"]])
        for sha in indexes:
            if validate_research_artifact_collection(read_json(sha))["schema_version"] != RESEARCH_ARTIFACT_COLLECTION_SCHEMA:
                raise ArtifactValidationError("Historical evidence contracts require their nonempty v1 collection.")
    if spec["skill_version"] not in versions[capability]:
        return
    gap_sha = inputs["evidence_gap_sha256"]
    gap = None if gap_sha == "0" * 64 else validate_evidence_gap(read_json(gap_sha))
    plan, atoms = model_evidence_scope(
        validate_evidence_query_plan(read_json(inputs["evidence_plan_sha256"])),
        validate_technical_atom_set(read_json(inputs["atom_set_sha256"])), gap)
    statement_sha = (result["outputs"]["statement_index_sha256"]
                     if capability == "evidence.statement.extract" else inputs["statement_index_sha256"])
    statements = validate_research_artifact_collection(read_json(statement_sha))
    if (statements["collection_kind"] != "evidence_statements"
            or statements["source_sha256"] != inputs["evidence_plan_sha256"]):
        raise ArtifactValidationError("Scoped evidence statements must retain their complete plan binding.")
    empty = not statements["items"]
    if empty and (not empty_contract or gap is None or statements["schema_version"] != RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA):
        raise ArtifactValidationError("Empty evidence candidates require the new contract and one open planned gap.")
    if capability == "evidence.statement.extract" and empty_contract:
        if result["outputs"]["statement_count"] != len(statements["items"]):
            raise ArtifactValidationError("Evidence statement count differs from its actual collection.")
        if empty and (result["reason_code"] != "no_source_bound_statement_candidates" or result["outcome"] != "inconclusive"):
            raise ArtifactValidationError("Empty evidence extraction must retain its inconclusive observation.")
    if capability == "evidence.relation.review":
        relations = validate_research_artifact_collection(read_json(result["outputs"]["relation_index_sha256"]))
        if relations["collection_kind"] != "evidence_relations" or relations["source_sha256"] != statement_sha:
            raise ArtifactValidationError("Scoped evidence relations must retain their statement binding.")
        if empty:
            if (relations["schema_version"] != RESEARCH_ARTIFACT_COLLECTION_V2_SCHEMA
                    or relations["items"] or result["reason_code"] != "no_statement_candidates_to_review"
                    or result["outcome"] != "inconclusive"
                    or any(result["usage"].get(field, 0) != 0 for field in ("model_calls", "network_requests", "cost_microusd", "input_tokens", "output_tokens"))):
                raise ArtifactValidationError("Empty relation review must retain zero assessments and zero model usage.")
            pairs = []
        else:
            from .research_model_ports import GLMEvidenceReviewer
            pairs, _ = GLMEvidenceReviewer.relation_messages(evidence_plan=plan, atom_set=atoms,
                statements=[dict(validate_evidence_statement(read_json(sha)), artifact_sha256=sha)
                            for sha in statements["items"]])
        expected = {(p["target_atom"]["atom_id"], p["statement"]["statement_sha256"], p["requested_need"])
                    for p in pairs}
        allowed = {(n["atom_id"], n["need"]) for n in plan["needs"]}
        observed, accepted = [], 0
        for sha in relations["items"]:
            relation = validate_evidence_relation(read_json(sha))
            if ((relation["target_atom_id"], relation["requested_need"]) not in allowed
                    or relation["statement_sha256"] not in statements["items"]):
                raise ArtifactValidationError("Evidence relation result exceeds its explicit supplement scope.")
            observed.append((relation["target_atom_id"], relation["statement_sha256"], relation["requested_need"]))
            accepted += relation["status"] == "accepted"
        if len(observed) != len(set(observed)) or set(observed) != expected:
            raise ArtifactValidationError("Evidence relation result must cover every frozen candidate pair exactly once.")
        if result["outputs"]["accepted_count"] != accepted:
            raise ArtifactValidationError("Evidence relation accepted count differs from its complete assessments.")
