"""Report authorization extends the existing target-scoped control process."""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError, ResourceScope
from ..domain.proposal import ArtifactRead
from ..domain.reporting import REPORT_KINDS, ReportTaskPackage
from ..domain.science import ReadRecord
from ..domain.workspace import Assignment, ScopedBlob, Receipt
from .proposal_repository import ProposalRepository
from .study_repository import StudyRepository
from .report_snapshots import freeze_report_inputs, get_snapshot, scope_fingerprint, snapshot_current
from .report_submission import ReportSubmission
from .run_repository import RunRepository
from .science_sources import digest
from .workspace import dump


class ReportingMixin(ReportSubmission):
    reporting = True

    def report_failure(self, task_id, code, message):
        task = self.task(task_id)
        if code != "stale_dependency" or task.work_kind not in REPORT_KINDS:
            return super().report_failure(task_id, code, message)
        with self.workspace.transaction() as db:
            if self._receipt(db, task_id) is not None: return
            received = tuple(r[0] for r in db.execute(
                "SELECT operation_id FROM operations WHERE run_id=? AND task_id=? AND response_ref IS NOT NULL "
                "AND phase IN ('received','received_unsettled') ORDER BY rowid", (self.run_id, task_id)))
            body = {"kind": "stale_execution", "reason": message, "partial_response_ids": list(received)}
            receipt = Receipt(commit_id=task_id + ":result", run_id=self.run_id, task_id=task_id,
                target_id=task.target_id, status="stale", content=self.blobs.put(body), dependencies=(), reason=message)
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, receipt.commit_id,
                task_id, task.target_id, digest(body), dump(receipt)))
            if received: self._consume(db, task_id, received, receipt.commit_id)
            self._event(db, task_id, "stale", receipt.commit_id)

    def _report_session(self, db, target_id, snapshot_id=None):
        query = "SELECT snapshot_id,data FROM report_sessions WHERE run_id=? AND json_extract(data,'$.target_id')=?"
        args = [self.run_id, target_id]
        if snapshot_id:
            query += " AND snapshot_id=?"; args.append(snapshot_id)
        row = db.execute(query + " ORDER BY rowid DESC LIMIT 1", args).fetchone()
        return json.loads(row["data"]) if row else None

    def _report_record(self, db, identity):
        row = db.execute("SELECT data FROM report_artifacts WHERE run_id=? AND report_artifact_id=?", (self.run_id, identity)).fetchone()
        if row is None: raise FrameworkError("unauthorized", "Report belongs to another run")
        record = json.loads(row[0])
        if self.blobs.get(ScopedBlob.model_validate(record["content"])) != record["draft"]:
            raise FrameworkError("corrupt_state", "Report differs from its immutable response content")
        from ..domain.reporting import ReportDraft
        from ..reporting.bindings import persisted_claims
        claims, bindings = persisted_claims(get_snapshot(self, db, record["snapshot_id"]), identity,
            ReportDraft.model_validate(record["draft"]).content)
        if record.get("claims") != claims or record.get("bindings") != bindings:
            raise FrameworkError("corrupt_state", "Program claim identities or evidence bindings differ from the saved report")
        return record

    def _view(self, db, row):
        view = super()._view(db, row)
        target = row["target_id"]
        session = self._report_session(db, target)
        scope = scope_fingerprint(self, db, target)
        stage = {"scope": scope, "snapshot_id": None, "report_id": None, "review_id": None,
            "verdict": "not_reviewed", "stale": False, "findings": [], "revision_used": False}
        if session:
            stage.update(session)
            snapshot = get_snapshot(self, db, session["snapshot_id"])
            stage["stale"] = snapshot.view_fingerprints[target] != scope
            if session.get("review_id"):
                stage["findings"] = self._report_record(db, session["review_id"])["draft"]["review"]["findings"]
        stage["scope"] = scope
        stage["revision_used"] = bool(db.execute("SELECT 1 FROM tasks WHERE run_id=? AND json_extract(data,'$.target_id')=? AND json_extract(data,'$.work_kind')='revise_report'", (self.run_id, target)).fetchone())
        view["report"] = stage
        return view

    def legal_actions(self, observation):
        base = super().legal_actions(observation)
        if observation.paused or observation.stopped:
            return base
        # Scientific facts can still require scientific action. Report tasks do
        # not take over research routing or grant a fresh revision allowance.
        if any(a["action"] in {"select", "dispatch", "close_gaps"} for a in base):
            return base
        actions = []
        for view in observation.research:
            target, stage = view["target_id"], view["report"]
            pending = [t for t in observation.tasks if t.target_id == target and t.task_id in observation.pending_task_ids]
            if pending: continue
            failed = [t for t in observation.tasks if t.target_id == target and t.work_kind in REPORT_KINDS
                and t.task_id in observation.blocked_task_ids and (t.subject_id or "").startswith(target + ":report:" + stage["scope"][:12])]
            if failed: continue
            if stage["stale"] or not stage.get("report_id"):
                kind = "write_report"
            elif not stage.get("review_id"):
                kind = "review_report"
            elif stage["verdict"] != "accepted" and stage["findings"] and not stage["revision_used"]:
                kind = "revise_report"
            else:
                continue
            subject = target + ":report:" + stage["scope"][:12] + ":" + kind
            if kind != "write_report": subject += ":" + stage["report_id"]
            assignment = Assignment(target_id=target, subject_id=subject,
                role="reviewer" if kind == "review_report" else "design", work_kind=kind)
            actions.append({"action": "dispatch", "assignments": [assignment.model_dump(mode="json")]})
        if observation.pending_task_ids:
            actions.extend(a for a in base if a["action"] in {"wait", "cancel"})
        elif not actions:
            actions.append({"action": "stop"})
        return actions

    def _assignment_capabilities(self, assignment):
        if assignment.work_kind in REPORT_KINDS:
            return ("read_claim_basis", "read_quantity")
        return super()._assignment_capabilities(assignment)

    def _assignment_resources(self, assignment):
        if assignment.work_kind in REPORT_KINDS:
            return ResourceScope(max_model_calls=128, max_tool_calls=128)
        return super()._assignment_resources(assignment)

    def _make_proposal_package(self, db, task, historical_ids=()):
        if task.work_kind not in REPORT_KINDS:
            return super()._make_proposal_package(db, task, historical_ids=historical_ids)
        if task.work_kind == "write_report":
            self._save_manifest(db, self._task(db, self.run_id + ":policy"), task.target_id)
            snapshot = freeze_report_inputs(self, db, (task.target_id,))
            state = self._report_session(db, task.target_id, snapshot.snapshot_id)
            if state is None:
                state = {"target_id": task.target_id, "snapshot_id": snapshot.snapshot_id,
                    "report_id": None, "review_id": None, "verdict": "not_reviewed"}
                db.execute("INSERT INTO report_sessions VALUES (?,?,?)", (self.run_id, snapshot.snapshot_id, dump(state)))
            package = ReportTaskPackage(package_id=task.package_id, run_id=self.run_id, task_id=task.task_id,
                target_id=task.target_id, snapshot_id=snapshot.snapshot_id)
        else:
            state = self._report_session(db, task.target_id)
            if state is None or not state.get("report_id"):
                raise FrameworkError("report_scope", "Review/revision requires an exact author report")
            original_report = state.get("original_report_id")
            original_review = state.get("original_review_id")
            if task.work_kind == "revise_report":
                previous = db.execute("SELECT COUNT(*) FROM tasks WHERE run_id=? AND json_extract(data,'$.target_id')=? AND json_extract(data,'$.work_kind')='revise_report'", (self.run_id, task.target_id)).fetchone()[0]
                if previous > 1: raise FrameworkError("revision_exhausted", "The report has already used its single revision")
                original_report, original_review = state["report_id"], state["review_id"]
                state.update(original_report_id=original_report, original_review_id=original_review)
                db.execute("UPDATE report_sessions SET data=? WHERE run_id=? AND snapshot_id=?", (dump(state), self.run_id, state["snapshot_id"]))
            package = ReportTaskPackage(package_id=task.package_id, run_id=self.run_id, task_id=task.task_id,
                target_id=task.target_id, snapshot_id=state["snapshot_id"], report_id=state["report_id"],
                original_report_id=original_report, original_review_id=original_review)
        snapshot = get_snapshot(self, db, package.snapshot_id)
        if not snapshot_current(self, db, snapshot): raise FrameworkError("stale_dependency", "Report snapshot changed before authorization")
        if task.resources.max_tool_calls is not None and len(snapshot.basis) + 1 > task.resources.max_tool_calls:
            raise FrameworkError("context_capacity", "Report scope exceeds its explicit read allowance; split the report task")
        return package

    def _package(self, db, task):
        if task.work_kind not in REPORT_KINDS:
            return super()._package(db, task)
        self._check_task(db, task)
        row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=? AND package_id=?", (self.run_id, task.task_id, task.package_id)).fetchone()
        if row is None: raise FrameworkError("unauthorized", "Report task has no saved package")
        return ReportTaskPackage.model_validate_json(row[0])

    def report_package(self, task):
        with self.workspace.connection() as db:
            package = self._package(db, task)
            snapshot = get_snapshot(self, db, package.snapshot_id)
            result = package.model_dump(mode="json")
            result["snapshot"] = snapshot.model_dump(mode="json")
            if package.report_id:
                result["content"] = self._report_record(db, package.report_id)["draft"]["content"]
            if package.original_report_id:
                result["original_content"] = self._report_record(db, package.original_report_id)["draft"]["content"]
                review = self._report_record(db, package.original_review_id)["draft"]["review"]
                result["findings"] = review["findings"]
            return result

    def read_claim_basis(self, task, key):
        with self.workspace.transaction() as db:
            package = self._package(db, task)
            if "read_claim_basis" not in task.allowed_capabilities:
                raise FrameworkError("unauthorized", "Task cannot read report evidence")
            snapshot = get_snapshot(self, db, package.snapshot_id)
            basis = next((b for b in snapshot.basis if b.key == key), None)
            if basis is None: raise FrameworkError("scope_violation", "Evidence is outside this report snapshot")
            db.execute("INSERT OR IGNORE INTO report_reads VALUES (?,?,?,?)", (self.run_id, task.task_id, snapshot.snapshot_id, key))
            if basis.kind == "span":
                locations = [{"ref": basis.data["ref"], "text": basis.data["text"]}, *basis.data.get("context", ())]
                for item in locations:
                    ref = item["ref"]
                    record = ReadRecord(run_id=self.run_id, task_id=task.task_id, document_id=ref["document_id"],
                        span_id=ref["span_id"], text_sha256=ref["text_sha256"])
                    db.execute("INSERT OR IGNORE INTO science_reads VALUES (?,?,?,?)", (self.run_id, task.task_id, record.span_id, dump(record)))
            elif basis.kind in {"artifact", "quantity"}:
                actual = self._any_artifact(db, basis.object_id)
                if actual["content_hash"] != basis.content_hash:
                    raise FrameworkError("corrupt_state", "Frozen report evidence content changed")
                read = ArtifactRead(artifact_id=basis.object_id, content_hash=basis.content_hash, kind=actual["kind"])
                db.execute("INSERT OR IGNORE INTO proposal_reads VALUES (?,?,?,?)", (self.run_id, task.task_id, basis.object_id, dump(read)))
            return basis.model_dump(mode="json")

    def read_quantity(self, task, key):
        package = self.report_package(task)
        if "read_quantity" not in task.allowed_capabilities or not any(b["key"] == key and b["kind"] == "quantity" for b in package["snapshot"]["basis"]):
            raise FrameworkError("scope_violation", "Quantity is outside its explicit catalog")
        return self.read_claim_basis(task, key)

    def report_reads(self, task_id):
        with self.workspace.connection() as db:
            task = self._task(db, task_id); package = self._package(db, task)
            return tuple(r[0] for r in db.execute("SELECT basis_key FROM report_reads WHERE run_id=? AND task_id=? AND snapshot_id=? ORDER BY basis_key", (self.run_id, task_id, package.snapshot_id)))

    def authorize_operation(self, task, kind, request, db=None):
        if task.work_kind not in REPORT_KINDS:
            return super().authorize_operation(task, kind, request, db=db)
        if kind not in {"model", "summary"}: raise FrameworkError("unauthorized", "Report tasks cannot fetch new sources or execute experiments")
        if db is None:
            with self.workspace.connection() as connection: self._package(connection, task)
        else: self._package(db, task)

    def check_dispatch_dependencies(self, db, task):
        if task.work_kind not in REPORT_KINDS:
            return super().check_dispatch_dependencies(db, task)
        package = self._package(db, task)
        if not snapshot_current(self, db, get_snapshot(self, db, package.snapshot_id)):
            raise FrameworkError("stale_dependency", "Report inputs changed before the next send")

    def record_tool_use(self, task, operation_id, name, arguments):
        if task.work_kind not in REPORT_KINDS:
            return super().record_tool_use(task, operation_id, name, arguments)
        if name not in task.allowed_capabilities: raise FrameworkError("unauthorized", "Unapproved report tool")
        return super().record_tool_use(task, operation_id, name, arguments)

    def inspect(self, kind, identity=None):
        if kind not in {"report", "report_review", "report_snapshot", "delivery", "export_operation", "compilation"}:
            return super().inspect(kind, identity)
        with self.workspace.connection() as db:
            if kind == "report_snapshot":
                return [get_snapshot(self, db, r[0]).model_dump(mode="json") for r in db.execute("SELECT snapshot_id FROM report_snapshots WHERE run_id=? ORDER BY rowid", (self.run_id,)) if identity is None or r[0] == identity]
            if kind in {"report", "report_review"}:
                return [self._report_record(db, r[0]) for r in db.execute("SELECT report_artifact_id,kind FROM report_artifacts WHERE run_id=? ORDER BY rowid", (self.run_id,))
                    if (r[1] == "review_report") == (kind == "report_review") and (identity is None or r[0] == identity)]
            table, column = ("research_deliveries", "delivery_id") if kind in {"delivery", "export_operation"} else ("report_compilations", "operation_id")
            return [json.loads(r[1]) for r in db.execute(f"SELECT {column},data FROM {table} WHERE run_id=? ORDER BY rowid", (self.run_id,))
                    if (identity is None or r[0] == identity) and (kind != "delivery" or "published_files" in json.loads(r[1]))]


class ReportingProposalRepository(ReportingMixin, ProposalRepository):
    pass


class ReportingStudyRepository(ReportingMixin, StudyRepository):
    pass


def create_reporting_run(workspace, profile_name, campaign_id, account_id="fake", scope_limit=None, rate_group="default"):
    from ..profiles.reporting import profile
    settings = profile(profile_name)
    base = workspace.create_run(settings["base_profile"], campaign_id, account_id, scope_limit, rate_group)
    with workspace.transaction() as db:
        for row in db.execute("SELECT target_id,data FROM questions WHERE run_id=?", (base.run_id,)).fetchall():
            question = json.loads(row["data"]); question["report_enabled"] = True
            db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id=?", (dump(question), base.run_id, row["target_id"]))
        db.execute("UPDATE scopes SET call_limit=1024 WHERE scope_id=?", (base.run_id,))
        db.execute("UPDATE scopes SET call_limit=896 WHERE scope_id LIKE ?", (base.run_id + ":target:%",))
        db.execute("UPDATE scopes SET call_limit=128 WHERE scope_id=?", (base.run_id + ":policy",))
        root = base._task(db, base.run_id + ":policy")
        root = root.model_copy(update={"resources": root.resources.model_copy(update={"max_model_calls": 128})})
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(root), base.run_id, root.task_id))
    return workspace.run(base.run_id)
