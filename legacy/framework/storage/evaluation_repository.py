"""One immutable external evaluation round, isolated from generation context."""
from __future__ import annotations
import json
from ..domain.contracts import FrameworkError, ResourceScope
from ..domain.workspace import Task, ScopedBlob, Receipt
from .workspace import dump
from .science_sources import digest


class EvaluationMixin:
    def report_failure(self, task_id, code, message):
        task = self.task(task_id)
        if task.work_kind != "external_evaluation":
            return super().report_failure(task_id, code, message)
        with self.workspace.transaction() as db:
            self._evaluation_packet(db, task)
            db.execute("INSERT OR IGNORE INTO failures VALUES (?,?,?,?)", (self.run_id, task_id, code, message))
        # Independent evaluation failures are facts, never research wakeups.

    def _evaluation_packet(self, db, task):
        self._check_task(db, task)
        if task.work_kind != "external_evaluation":
            raise FrameworkError("unauthorized", "This task cannot read private evaluation inputs")
        row = db.execute("SELECT packet_ref FROM evaluation_tasks WHERE run_id=? AND task_id=?",
                         (self.run_id, task.task_id)).fetchone()
        if not row:
            raise FrameworkError("unauthorized", "No evaluation packet is authorized for this task")
        return self.blobs.get(ScopedBlob.model_validate_json(row[0]))

    def evaluation_package(self, task):
        with self.workspace.connection() as db:
            return self._evaluation_packet(db, task)

    def prepare_evaluation(self, manifest_id, private_reference):
        from ..evaluation.proposal import build_requests
        self.verify_source_version()
        config = self.live_config()
        if config is None or self.workspace.identity["mode"] != "live":
            raise FrameworkError("live_not_ready", "External judging requires the frozen live configuration")
        private_hash = digest(private_reference)
        with self.workspace.connection() as db:
            old = db.execute("SELECT manifest_id,data FROM evaluation_sessions WHERE run_id=?", (self.run_id,)).fetchone()
            if old:
                saved = json.loads(old[1])
                if old[0] != manifest_id or saved["private_reference_hash"] != private_hash:
                    raise FrameworkError("identity_conflict", "This pilot permits one external evaluation of one frozen Proposal")
                return tuple(self._task(db, key) for key in saved["task_ids"])
        built = build_requests(self, manifest_id, config, private_reference)
        from ..domain.live import LiveRunConfig
        config = LiveRunConfig.model_validate(config)
        packets = []
        for request in built["requests"]:
            task_id = self.run_id + ":evaluation:" + request["judge_role"] + ":" + request["metric"]
            packet = dict(request, model_profile=config.models[request["judge_role"]].model_dump(mode="json"))
            packets.append((task_id, packet, self.blobs.put(packet)))
        projection = built["projection"]
        with self.workspace.transaction() as db:
            if not self._info(db)["stopped"]:
                raise FrameworkError("proposal_not_evaluable", "Research generation is still open")
            manifest = self._any_artifact(db, manifest_id)
            if not manifest["current"] or manifest["content_hash"] != projection["manifest_sha256"]:
                raise FrameworkError("stale_dependency", "The evaluated Proposal changed during preparation")
            info = self._info(db)
            for task_id, packet, reference in packets:
                profile = config.models[packet["judge_role"]]
                task = Task(task_id=task_id, run_id=self.run_id, parent_task_id=self.run_id + ":policy",
                    target_id=manifest["target_id"], goal="Independently evaluate the frozen Proposal: " + packet["metric"],
                    role="reviewer", work_kind="external_evaluation", subject_id=packet["judge_role"],
                    allowed_capabilities=(), materials=(), budget_scope_id=task_id,
                    account_id=profile.account_id, rate_group=profile.rate_group, input_artifact_ids=(manifest_id,),
                    resources=ResourceScope(max_model_calls=None, max_tool_calls=None, provider_mode="live",
                        budget_usd=config.evaluation_limit_microusd / 1_000_000))
                db.execute("INSERT INTO scopes VALUES (?,?,?,?,0)",
                    (task_id, info["campaign_id"], self.run_id + ":evaluation", config.evaluation_limit_microusd))
                db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (self.run_id, task_id, dump(task)))
                db.execute("INSERT INTO evaluation_tasks VALUES (?,?,?)", (self.run_id, task_id, dump(reference)))
            session = {"projection": projection, "private_reference_hash": private_hash,
                       "task_ids": [key for key, _, _ in packets]}
            db.execute("INSERT INTO evaluation_sessions VALUES (?,?,?)", (self.run_id, manifest_id, dump(session)))
            return tuple(self._task(db, key) for key in session["task_ids"])

    def authorize_operation(self, task, kind, request, db=None):
        if task.work_kind != "external_evaluation":
            return super().authorize_operation(task, kind, request, db=db)
        if db is None:
            with self.workspace.connection() as connection:
                return self.authorize_operation(task, kind, request, connection)
        packet = self._evaluation_packet(db, task)
        actual = request.get("prepared_call", {}).get("body", {}).get("messages")
        if kind != "model" or request.get("tools") or actual != packet["messages"]:
            raise FrameworkError("unauthorized", "External judging can send only its frozen private packet, without tools or summaries")

    def check_dispatch_dependencies(self, db, task):
        if task.work_kind != "external_evaluation":
            return super().check_dispatch_dependencies(db, task)
        packet = self._evaluation_packet(db, task)
        session = json.loads(db.execute("SELECT data FROM evaluation_sessions WHERE run_id=?", (self.run_id,)).fetchone()[0])
        projection = session["projection"]
        manifest = self._any_artifact(db, packet["manifest_id"])
        if (not self._info(db)["stopped"] or not manifest["current"]
                or manifest["content_hash"] != projection["manifest_sha256"]
                or packet["projection_hash"] != projection["projection_hash"]):
            raise FrameworkError("stale_dependency", "External evaluation no longer has a current frozen Proposal")

    def submit_evaluation(self, task, call_id, score):
        from ..evaluation.proposal import validate_score
        with self.workspace.transaction() as db:
            packet = self._evaluation_packet(db, task)
            score = validate_score(score, packet["metric"])
            evaluation_id = task.task_id + ":result"
            saved = db.execute("SELECT data FROM external_evaluations WHERE run_id=? AND evaluation_id=?",
                               (self.run_id, evaluation_id)).fetchone()
            if saved:
                value = json.loads(saved[0])
                if value["call_id"] != call_id or value["score"] != score:
                    raise FrameworkError("identity_conflict", "An external score cannot be replaced")
                return value
            row = self._operation(db, call_id, task.task_id)
            if not row["response_ref"]:
                raise FrameworkError("unbound_response", "An external score needs its saved model response")
            response = self.blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
            request = self.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
            self.authorize_operation(task, row["kind"], request, db)
            try:
                actual = json.loads(response["data"]["content"])
            except (KeyError, ValueError, TypeError) as exc:
                raise FrameworkError("unbound_response", "External score is not complete saved JSON") from exc
            if actual != score:
                raise FrameworkError("unbound_response", "Submitted external score differs from its saved response")
            self.check_dispatch_dependencies(db, task)
            value = {"evaluation_id": evaluation_id, "manifest_id": packet["manifest_id"],
                "projection_hash": packet["projection_hash"], "judge_id": task.subject_id,
                "model_family": packet["model_family"], "metric": packet["metric"],
                "call_id": call_id, "status": "valid", "score": score}
            reference = self.blobs.put(value)
            receipt = Receipt(commit_id=evaluation_id, run_id=self.run_id, task_id=task.task_id, target_id=task.target_id,
                              status="recorded", content=reference, dependencies=())
            self._consume(db, task.task_id, (call_id,), evaluation_id)
            db.execute("INSERT INTO external_evaluations VALUES (?,?,?,?,?,?,?)", (self.run_id, evaluation_id,
                task.task_id, packet["manifest_id"], task.subject_id, packet["metric"], dump(value)))
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, evaluation_id,
                task.task_id, task.target_id, reference.sha256, dump(receipt)))
            # No research completion event: scores never re-enter Policy.
            return value

    def evaluation_status(self):
        with self.workspace.connection() as db:
            results = [json.loads(r[0]) for r in db.execute("SELECT data FROM external_evaluations WHERE run_id=? ORDER BY rowid", (self.run_id,))]
            tasks = [self._task(db, r[0]) for r in db.execute("SELECT task_id FROM evaluation_tasks WHERE run_id=? ORDER BY rowid", (self.run_id,))]
            calls = [dict(r) for r in db.execute("SELECT o.task_id,o.operation_id,o.phase,o.cost,o.hold,o.send_count FROM operations o "
                "JOIN evaluation_tasks t USING(run_id,task_id) WHERE o.run_id=?", (self.run_id,))]
            failures = [dict(r) for r in db.execute("SELECT f.task_id,f.code,f.message FROM failures f "
                "JOIN evaluation_tasks t USING(run_id,task_id) WHERE f.run_id=?", (self.run_id,))]
            return {"run_id": self.run_id, "planned_calls": len(tasks), "completed": len(results), "results": results, "calls": calls, "failures": failures}
