"""Report acceptance binds received model content and actual delivered evidence."""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError
from ..domain.reporting import REPORT_KINDS, ReportResult
from ..domain.workspace import Receipt, ScopedBlob
from ..reporting.bindings import validate_content, validate_review, persisted_claims
from ..reporting.catalog import report_directory
from .report_snapshots import get_snapshot, snapshot_current
from .science_sources import digest
from .workspace import dump


def request_coverage(repo, db, task, result, snapshot):
    expected = {b.key: b.model_dump(mode="json") for b in snapshot.basis}
    found, packages = set(), []

    def scan(value):
        if isinstance(value, dict):
            if isinstance(value.get("key"), str) and value["key"] in expected and value == expected[value["key"]]:
                found.add(value["key"])
            if value.get("kind") == "report_package": packages.append(value)
            for item in value.values(): scan(item)
        elif isinstance(value, (list, tuple)):
            for item in value: scan(item)
        elif isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            try: parsed = json.loads(value)
            except ValueError: return
            if not isinstance(parsed, str): scan(parsed)

    for operation in result.call_ids:
        row = repo._operation(db, operation, task.task_id)
        request = repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
        before = len(packages)
        scan(request.get("messages", ()))
        if "/summary/" not in operation and len(packages) == before:
            raise FrameworkError("unbound_context", "A report request omitted its mandatory snapshot")
    expected_package = repo.report_package(task)
    expected_package["snapshot"] = report_directory(snapshot)
    expected_context = {"kind": "report_package", "work_kind": task.work_kind, **expected_package}
    if not packages or any(p != expected_context for p in packages):
        raise FrameworkError("unbound_context", "Actual report context differs from its exact author content, original findings or snapshot")
    if not set(result.basis_read_keys) <= found:
        raise FrameworkError("unread_evidence", "Recorded report reads were not delivered to the model")


class ReportSubmission:
    def submit(self, task, result):
        if task.work_kind not in REPORT_KINDS:
            return super().submit(task, result)
        result = ReportResult.model_validate(result)
        fingerprint = digest(result.model_dump(mode="json"))
        content = self.blobs.put(result.draft.model_dump(mode="json"))
        with self.workspace.transaction() as db:
            self._check_task(db, task)
            old = db.execute("SELECT fingerprint FROM commits WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()
            if old:
                if old[0] != fingerprint: raise FrameworkError("identity_conflict", "Report submission identity changed")
                return self._receipt(db, task.task_id)
            package = self._package(db, task)
            snapshot = get_snapshot(self, db, package.snapshot_id)
            if result.snapshot_id != snapshot.snapshot_id or result.draft.kind != task.work_kind:
                raise FrameworkError("scope_violation", "Report result differs from its authorized task")
            if task.role != ("reviewer" if task.work_kind == "review_report" else "design"):
                raise FrameworkError("unauthorized", "Report author and reviewer are separate roles")
            actual = tuple(r[0] for r in db.execute("SELECT basis_key FROM report_reads WHERE run_id=? AND task_id=? AND snapshot_id=? ORDER BY basis_key",
                (self.run_id, task.task_id, snapshot.snapshot_id)))
            if result.basis_read_keys != actual or result.read_set != self._science_reads(db, task.task_id) or result.artifact_read_set != self._proposal_reads(db, task.task_id):
                raise FrameworkError("unbound_source", "Report result differs from its actual read sets")
            self._bind_response(db, task.task_id, result.call_ids, result.draft)
            request_coverage(self, db, task, result, snapshot)
            cancelled = db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()[0]
            stale = not snapshot_current(self, db, snapshot)
            state = self._report_session(db, task.target_id, snapshot.snapshot_id)
            if not cancelled and not stale:
                draft = result.draft
                if draft.kind == "review_report":
                    author = self._report_record(db, package.report_id)
                    if author["task_id"] == task.task_id or self._task(db, author["task_id"]).role == "reviewer":
                        raise FrameworkError("unauthorized", "The author cannot approve their own report")
                    if draft.review.report_id != package.report_id:
                        raise FrameworkError("unbound_review", "Review targets a different report version")
                    original, findings = None, ()
                    if package.original_report_id:
                        original = self._report_record(db, package.original_report_id)["draft"]["content"]
                        prior = self._report_record(db, package.original_review_id)["draft"]["review"]
                        findings = prior["findings"]
                    from ..domain.reporting import ReportContent
                    validate_review(snapshot, ReportContent.model_validate(author["draft"]["content"]), package.report_id,
                        draft.review, actual, original_content=ReportContent.model_validate(original) if original else None,
                        original_findings=findings)
                else:
                    validate_content(snapshot, draft.content, actual)
                    if draft.kind == "revise_report":
                        if draft.original_report_id != package.original_report_id:
                            raise FrameworkError("revision_scope", "Report revision changed its original version")
                        review = self._report_record(db, package.original_review_id)["draft"]["review"]
                        if set(draft.addressed_finding_keys) != {f["key"] for f in review["findings"]}:
                            raise FrameworkError("revision_scope", "Revision must retain every original finding")
                        if draft.content.model_dump(mode="json") == self._report_record(db, package.original_report_id)["draft"]["content"]:
                            raise FrameworkError("ineffective_revision", "Unchanged text does not resolve report findings")
                identity = "report-" + digest([self.run_id, task.task_id, draft.kind])[:24]
                record = {"artifact_id": identity, "kind": draft.kind, "task_id": task.task_id,
                    "snapshot_id": snapshot.snapshot_id, "target_id": task.target_id,
                    "draft": draft.model_dump(mode="json"), "content": content.model_dump(mode="json"), "content_hash": content.sha256}
                record["claims"], record["bindings"] = persisted_claims(snapshot, identity, draft.content)
                db.execute("INSERT INTO report_artifacts VALUES (?,?,?,?,?,?)", (self.run_id, identity, task.task_id, snapshot.snapshot_id, draft.kind, dump(record)))
                if draft.kind == "review_report":
                    state.update(review_id=identity, verdict=draft.review.verdict)
                else:
                    state.update(report_id=identity, review_id=None, verdict="not_reviewed")
                db.execute("UPDATE report_sessions SET data=? WHERE run_id=? AND snapshot_id=?", (dump(state), self.run_id, snapshot.snapshot_id))
            receipt = Receipt(commit_id=task.task_id + ":result", run_id=self.run_id, task_id=task.task_id,
                target_id=task.target_id, status="rejected" if cancelled else "stale" if stale else "recorded", content=content,
                dependencies=(), reason="Cancelled report task" if cancelled else "Report evidence changed" if stale else None)
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, receipt.commit_id, task.task_id, task.target_id, fingerprint, dump(receipt)))
            self._consume(db, task.task_id, result.call_ids, receipt.commit_id)
            self._event(db, task.task_id, receipt.status if receipt.status != "recorded" else "committed", receipt.commit_id)
            return receipt
