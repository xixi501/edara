"""Stage 6 reporting contracts across independently implemented modules.

Root owns storage/report_repository.py and its snapshot, authorization, submit,
dependencies, money and export transactions. Reporting is a mode on the existing
run, not a second persistent execution queue. New author/reviewer tasks use the
existing host and task graph, with work kinds in domain.reporting.REPORT_KINDS.

repo.report_package(task) -> dict: snapshot (ReportSnapshot model_dump),
report_id/content for reviews, original_report_id/content/findings for revisions.
repo.read_claim_basis(task, key) -> ReportBasis model_dump; records actual reads.
repo.read_quantity(task, key) -> same, requiring basis.kind == quantity.
repo.report_reads(task_id) -> tuple[str, ...] of actual basis keys.
repo.submit(task, ReportResult) -> Receipt: saved-response binding and actual
read-set checks, source dependency check, immutable artifact and event atomically.

runtime/reporting.py execute_report_worker(task, repo, calls, checkpointer)
-> ReportResult, with real create_agent, typed read_claim_basis/read_quantity,
ReportDraft ToolStrategy(handle_errors=False), one authorized tool per response,
and the same recorded-model/checkpoint identities as other workers.
providers/reporting_fake.py ReportFakeModel generates only from visible messages
and tool returns, never profile IDs or expected verdicts. Reviewer is independent.

reporting/render.py render_report(snapshot: ReportSnapshot, content: ReportContent)
-> dict[str, bytes] including report.md, report.tex, references.bib and
claim-evidence.json. Basis keys are short references. Numbers are inserted only
through {{quantity:KEY}} tokens or ReportTable.quantity_keys, resolved by program.
Literature basis.data contains source metadata plus exact original text, location
and review facts. Quantity basis.data contains value, unit, metric, direction,
groups, independent_unit, n, interval_method, exact analysis/result/spec/check IDs.
All escaped content comes from this structure; no author-supplied TeX execution.
Disclosures are always emitted from snapshot, not synthesized from draft prose.

reporting/compiler.py check_compiler_environment(receipt: dict) -> dict;
compile_report(source_files: dict[str, bytes], environment: dict, work_dir: Path)
-> dict with status, files: dict[str, bytes], diagnostic, environment_sha256,
input_sha256. Root converts bytes to immutable blobs and CompileReceipt.
Preparation is explicit; runtime uses only pinned Tectonic 0.17.0/bundle/fonts.
Compiler failures preserve the accepted text and never trigger scientific calls.
"""
