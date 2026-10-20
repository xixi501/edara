"""Stage 3 module boundary. IDs and application transactions belong to storage.

ScienceRepository extends RunRepository (host protocol unchanged):
  package(task) -> TaskPackage
  catalog(task) -> list[dict] (metadata only; does not mark reading)
  record_search(task, operation_id, candidates: tuple[SourceCandidate, ...]) -> dict
  searches(task) -> list[dict]
  add_source(task, candidate: SourceCandidate, search_id: str) -> Source
  record_document(task, source_id, raw: bytes, parsed: ParsedDocument,
                  operation_id: str) -> DocumentRevision
  documents(task) -> tuple[DocumentRevision, ...]
  read_span(task, span_id) -> dict (text, ref, context; records returned spans)
  science_reads(task_id) -> tuple[ReadRecord, ...]
  artifacts(task) -> list[dict] (authorized full review/author input)
  submit(task, result: ScienceResult) -> Receipt
  inspect(kind, identity=None) -> JSON value (run scoped, read only)

AsyncCalls.raw(operation_id, task, request:dict, send: async -> dict,
               *, kind='decisions', quote=None) -> dict
  Response envelope: {'payload': <raw JSON>, 'simulation_cost_microusd': int|None}.
  kinds: search, fetch, decisions, summary (chat summaries may use invoke).
  prepare/claim/capture/settle uses ResourceLedger, never a second ledger.

LiteratureService(repo, calls, transport, parser):
  async search(task, operation_id, provider, query) -> dict
  async acquire(task, operation_id, search_id, candidate_index) -> dict
  async locate(task, query='', operation_id=None) -> list[dict]
  read_span(task, span_id) -> dict
Transport is explicit, fixture-only at public CLI; raw requests never read env.
Parser.parse(raw:bytes) -> ParsedDocument (fixed child for Docling).
DoclingParser(python, resources, workspace=run_root, resources_sha256,
              workspace_lock=shared_workspace_root, timeout=600).
  Cache is run-local, parser slot is workspace-wide. PDF bbox is top-left points.
  Raw search responses are captured before normalization; source facts derive
  candidates/status from the saved provider payload.

ContextBuilder(repo).build(task) -> dict containing TaskPackage, full mandatory
source spans, authorized artifacts and catalog. A separate compactable working
history is held in the create_agent graph. Token/coverage checks run on the
actual final prepared messages. Summarization uses the recorded async boundary.

Selector.select(task, operation_id, query, candidates: tuple[SelectionCandidate],
                limit:int) -> SelectionResult (async for both implementations).
Candidate and result coverage is exact; required entries bypass top-k filtering.

Runtime scientific task kinds: acquire, extract, review, synthesize, resolve_gap.
Role reviewer exclusively handles review; other kinds use evidence. Generic host
keeps first-completion behavior. Policy uses visible research observations only.
"""
