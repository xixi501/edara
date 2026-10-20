"""Evidence bindings for the existing candidate, selection and final-review gates."""
from __future__ import annotations

import json

from ..design import rules
from ..domain.contracts import FrameworkError
from ..domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT


def enabled(settings):
    return settings.get("scientific_coverage_contract") == SCIENTIFIC_COVERAGE_CONTRACT


def required(repo, db, target_id):
    return enabled(json.loads(repo._question(db, target_id)["data"]))


def evidence_sources(repo, db, record):
    """Exact source identities, not a count of atoms or a claim of independence."""
    if record["kind"] not in {"atom", "statement", "relation"}:
        return set()
    spans = repo._artifact_spans(db, record["artifact_id"])
    target_id = repo._task(db, record["task_id"]).target_id
    return {document.source_id for document in repo._target_documents(db, target_id)
            if any(span.span_id in spans for span in document.spans)}


def validate_evidence(repo, db, assessment, records):
    """A review may cite only exact current source evidence actually delivered."""
    from ..domain.proposal import CandidateAssessment
    value = CandidateAssessment.model_validate(assessment)

    def source_evidence(identities):
        sources = set()
        for identity in identities:
            record = records.get(identity)
            if (record is None or record["kind"] not in {"atom", "statement", "relation"}
                    or not repo._artifact_usable(db, record)):
                raise FrameworkError("unread_artifact", "Contribution and claim evidence must be actually read, current independently reviewed source versions")
            sources.update(evidence_sources(repo, db, record))
        return sources

    for rubric in value.rubrics or ():
        if not set(rubric.artifact_ids) <= records.keys():
            raise FrameworkError("unread_artifact", "Early rubric judgments cite objects outside the actual read set")
    for claim in value.claims or ():
        source_evidence(claim.evidence_ids)
    for work in value.contribution.nearest_work if value.contribution else ():
        if work.source_id not in source_evidence(work.evidence_ids):
            raise FrameworkError("unread_artifact", "Nearest-work comparison must bind that exact source through its actual evidence")


def assessment_current(repo, db, record):
    """Shared by menu, submission, selection and manifest qualification."""
    if not required(repo, db, record["target_id"]):
        return True
    from .material_coverage import scoped_source_state, reassessment_due
    candidate = repo._any_artifact(db, record["data"]["candidate_id"])
    try:
        rules.validate_assessment(candidate, record["data"], strict=True)
        task = repo._task(db, record["task_id"])
        records = {read.artifact_id: repo._any_artifact(db, read.artifact_id)
                   for read in repo._proposal_reads(db, task.task_id)}
        validate_evidence(repo, db, record["data"], records)
    except FrameworkError:
        return False
    return bool(candidate["current"] and scoped_source_state(repo, db, record)["current"]
                and not reassessment_due(repo, db, record))


def require_assessment(repo, db, record, *, approval=False):
    if not assessment_current(repo, db, record):
        raise FrameworkError("material_coverage", "Candidate coverage or contribution review no longer binds the current scientific scope")
    if approval and required(repo, db, record["target_id"]):
        from .material_coverage import scoped_source_state, selectable
        if not selectable(record["data"]) or not scoped_source_state(repo, db, record)["selectable"]:
            raise FrameworkError("material_coverage", "Candidate selection retains an unresolved coverage or exploration gap")


def validate_final(repo, db, record):
    """Use the same rubric applicability and obligation rules at final delivery."""
    if not required(repo, db, record["target_id"]):
        return
    task = repo._task(db, record["task_id"])
    candidate = repo._any_artifact(db, record["data"]["candidate_id"])
    plan = repo._any_artifact(db, record["data"]["plan_id"])
    reads = {read.artifact_id for read in repo._proposal_reads(db, task.task_id)}
    rules.validate_review(record["data"], reads, strict=True,
                          candidate=candidate, obligations=plan["data"]["obligations"])
