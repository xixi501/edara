"""Stage 4 integration boundary (storage owns IDs and application transactions).

ProposalRepository extends ScienceRepository; proposal=True. Stage 3 task kinds
continue through its inherited services, using the profile's literature input.
Proposal work kinds are domain.proposal.PROPOSAL_KINDS.

package(task) -> ProposalTaskPackage for proposal tasks, otherwise TaskPackage.
artifacts(task) -> full authorized immutable records (also records actual reads).
read_artifact(task, artifact_id) -> record with artifact_id, kind, data,
    content_hash, task_id, subject_id, current. Reject unauthorized/cross-run IDs.
proposal_reads(task_id) -> tuple[ArtifactRead, ...].
submit(task, ProposalResult) -> Receipt; bound to actual saved structured response,
    source reads and artifact reads; stale drafts retain content and fees.
inspect(kind, identity=None) adds proposal, candidate, comparison, selection,
    revision, dependency and invalidation to existing scientific inspections.

Runtime execute_proposal_worker uses create_agent, ScienceRecordedModel,
science_middleware, ToolStrategy(ProposalDraft, handle_errors=False). Tools:
read_artifact(artifact_id: str), read_span(span_id: str). Full context is injected
by existing ContextBuilder through repository package/artifacts methods. Return
ProposalResult. All execution tool batches must be checked before dispatch.

Policy sees observation.research entries with a `proposal` fact dictionary.
Legal actions contain exact DecisionDraft-compatible assignments or selection
references (without reason). Select is a Policy decision, never reviewer mutation.
Candidate subject IDs, legal input IDs, briefs and revision budgets come from
storage. Models see actual content/briefs, never profile name or scenario answers.

design/rules.py provides pure validation, never ledger writes or model calls:
bind_materials(candidate, artifacts) -> tuple[MaterialUse,...]
validate_assessment(candidate_record, assessment) -> None
assessment_selectable(assessment) -> bool
validate_comparison(comparison, candidate_records, assessment_records) -> None
validate_method(candidate_record, method) -> None
validate_plan(method_record, plan, obligations) -> None
validate_review(review, allowed_artifact_ids) -> None
validate_revision(old_payload, new_payload, revision, findings) -> None
stage_obligations(work_kind) -> tuple[str,...]
Artifacts passed to these functions are dictionaries with artifact_id/kind/data.
Rules raise FrameworkError with precise codes; semantic resolution additionally
requires an independent reviewer in storage. No lexical score approves science.

Submission atomically validates dependencies, writes immutable versions and
read dependencies, consumes response IDs, creates invalidations and notification.
Revision quota is reserved at authorization by (run,lineage,kind), never refunded
by rename, new task, supplemental evidence or downstream candidate changes.
"""
