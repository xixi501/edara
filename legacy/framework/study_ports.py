"""Stage 5 integration boundary. IDs, fees and atomic submissions belong to storage.

StudyRepository extends ProposalRepository; study=True. Study artifacts reuse the
immutable proposal_artifacts/dependency/read tables; only explicit execution and
resource facts use study_* tables. Old Proposal manifests remain not_run.

package(task) -> StudyTaskPackage for STUDY_KINDS; artifacts/read_artifact record
actual authorized reads. No evaluator resource enters a worker package.
submit(task, StudyResult) validates saved response/actual requests/reads and saves
versions, consumes responses and notifies in one transaction.
execution_request(task) -> ExecutionRequest for execute_experiment only.
prepare_analysis(task) -> dict of saved analysis/verification artifact records;
deterministic calculations precede the model interpretation and are idempotent.

runtime/study.py execute_study_worker follows runtime/proposal.py with StudyDraft,
ScienceRecordedModel and science_middleware; typed read_artifact/read_span tools.
Policy fake chooses only actual legal_actions from actual observations. It must
not see a profile name, expected outcome, or evaluator truth.

Real job service implements existing Jobs protocol submit(task, spec=None),
status(task), collect(task)->Receipt, cancel(task); status returns
BackendObservation. Task graph dispatches by work_kind, never experiment role.
Model work kinds are STUDY_MODEL_KINDS; execute_experiment uses no model.

DockerBackend(root, config, fault=None): prepare(request)->BackendObservation,
start(job_key)->BackendObservation, status(job_key)->BackendObservation,
collect(job_key)->CollectedOutput, cancel(job_key)->BackendObservation.
Backend owns durable external-operation intents and raw backend facts; no budget
or scientific mutation. config has explicit local endpoint/frozen image identity.
prepare creates container; start is separately claimed and never blindly retried.
fault(boundary, job_key) supports deterministic subprocess exit injection.

analysis.primary.calculate(spec, observations, truth)->AnalysisResult and
analysis.reference.calculate(spec, observations, truth)->AnalysisResult select
units independently from raw data. analysis.verification.verify(spec, raw, truth,
primary)->VerificationReport compares selection, exclusions, n, per-unit and
final statistics. Raw observations: records of unit_id/group/value/repetition;
truth maps unit_id to numeric outcome, available only to deterministic evaluator.
No primary intermediate is an input to reference.calculate.

HTTP requests use providers.subject.SubjectTransport with explicit endpoint.
It receives whitelisted SubjectRequest only, returns exact request/response bytes
and metering. Ledger integration stays in root-owned service, one operation per
sample/arm/repetition/subject/round. Fixture server logs every reception before
computing a response. No server-side dedup hides duplicate sends.
"""
