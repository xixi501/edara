"""One atomic authority for money, account windows and dispatch claims."""
from __future__ import annotations

import hashlib
import json
import math
from ..domain.contracts import FrameworkError
from ..domain.workspace import Quote, Claim, AccountLimits, ScopedBlob, AdmissionWait
from ..domain.live import LiveRunConfig
from .run_repository import dump
from .blobs import canonical
from .workspace import account_row_limits


# One immutable release fact per operation. The slot release and its trace are
# written in one transaction; nothing else may rewrite either of them.
SLOT_RELEASE_SQL = """
CREATE TABLE IF NOT EXISTS account_slot_releases(
 operation_id TEXT PRIMARY KEY REFERENCES operations,
 run_id TEXT NOT NULL,
 account_id TEXT NOT NULL,
 rate_group TEXT NOT NULL,
 phase TEXT NOT NULL,
 released_at REAL NOT NULL,
 reason TEXT NOT NULL,
 data TEXT NOT NULL)
"""
THROTTLE_RULE = "edara.framework-recorded-provider-throttle/v1"


def confirmed_unsent_diagnostic(reason):
    """Recognize only the transport's pre-HTTP proof and its bounded wait annotation."""
    try:
        from ..providers.live import _json
        value = _json(reason)
    except (TypeError, ValueError):
        return None
    keys = {"rule_version", "phase", "exception_class"}
    if (not isinstance(value, dict) or value.get("rule_version") != "edara.connect-before-http/v1"
            or value.get("phase") != "connect" or not isinstance(value.get("exception_class"), str)
            or value["exception_class"] not in {"ConnectError", "ConnectTimeout"}
            or set(value) not in (keys, keys | {"original_diagnostic", "confirmed_unsent_recovery"})):
        return None
    if set(value) == keys:
        return value
    try:
        original = _json(value["original_diagnostic"])
    except (TypeError, ValueError):
        return None
    record = value["confirmed_unsent_recovery"]
    if (original != {key: value[key] for key in keys} or not isinstance(record, dict)
            or set(record) != {"policy", "max_additional_retries", "failed_send_count", "recorded_at", "retry_at"}
            or record["policy"] != "edara.confirmed-unsent-recovery/v1"
            or type(record["max_additional_retries"]) is not int or record["max_additional_retries"] != 3
            or type(record["failed_send_count"]) is not int or record["failed_send_count"] < 1
            or type(record["recorded_at"]) not in {int, float} or not math.isfinite(record["recorded_at"])):
        return None
    expected = record["recorded_at"] + 5 * 2 ** (record["failed_send_count"] - 1) if record["failed_send_count"] <= 3 else None
    if (record["retry_at"] != expected or expected is not None
            and (type(record["retry_at"]) not in {int, float} or not math.isfinite(record["retry_at"]))):
        return None
    return value


def _confirmed_recovery(repo, db, row):
    from .model_recovery_adapter import retained_hold
    if (repo.workspace.identity["mode"] != "live" or row["kind"] not in {"model", "summary"}
            or row["phase"] != "not_sent" or row["response_ref"] or row["hold"] != retained_hold(db,row['operation_id']) or row["slot_active"] or row["cost"] is not None
            or db.execute("SELECT 1 FROM operation_raw_responses WHERE operation_id=?", (row["operation_id"],)).fetchone()
            or db.execute("SELECT 1 FROM operation_metering WHERE operation_id=?", (row["operation_id"],)).fetchone()):
        return None
    attempt = db.execute("SELECT number,phase,diagnostic FROM attempts WHERE operation_id=? ORDER BY number DESC LIMIT 1", (row["operation_id"],)).fetchone()
    if attempt is None or tuple(attempt) != (row["send_count"], "not_sent", row["diagnostic"]):
        return None
    from .live_binding import config_for
    config = config_for(repo, db)
    policy = config.confirmed_unsent_recovery if config else None
    proof = confirmed_unsent_diagnostic(row["diagnostic"])
    record = proof.get("confirmed_unsent_recovery") if proof else None
    if (policy is None or not isinstance(record, dict) or record["policy"] != policy.policy
            or record["failed_send_count"] != row["send_count"]):
        return None
    fact = {"operation_id": row["operation_id"], "retry_at": record["retry_at"], "send_count": row["send_count"],
            "exhausted": row["send_count"] >= 1 + policy.max_additional_retries, "policy": policy.policy}
    from .execution_maintenance import unsent_grant
    return unsent_grant(repo, db, row, fact)


class ResourceLedger:
    def __init__(self,repository):
        self.repo=repository
        self.workspace=repository.workspace

    def prepare(self,operation_id,task,request,quote=None,kind="model"):
        with self.workspace.transaction() as db:
            self._prepare(db, operation_id, task, request, quote, kind)

    def _prepare(self, db, operation_id, task, request, quote=None, kind="model", *, publish=True, capacity_admitted=False):
        quote=Quote.model_validate((quote or Quote()).model_dump(mode="json"))
        if not isinstance(operation_id,str) or not operation_id or kind not in {"model","job","subject","search","fetch","decisions","summary"}:
            raise FrameworkError("invalid_operation","Explicit operation identity and kind are required.")
        self.repo._check_task(db,task)
        info=self.repo._info(db)
        from .live_binding import operation_account
        account_id, rate_group = operation_account(self.repo, db, task, request, quote, kind)
        decision = request.get("prepared_call", {}).get("capacity_decision")
        if decision is not None:
            budget = decision["budget_snapshot"]
            if (budget.get("operation_id"), budget.get("run_id"), budget.get("task_id")) != (operation_id, self.repo.run_id, task.task_id):
                raise FrameworkError("identity_conflict", "Capacity decision belongs to another operation or task")
        row=db.execute("SELECT * FROM operations WHERE operation_id=?",(operation_id,)).fetchone()
        if row:
            encoded = canonical(request)
            ref = ScopedBlob(run_id=self.repo.run_id, sha256=hashlib.sha256(encoded).hexdigest(), size_bytes=len(encoded))
            if (row["run_id"],row["task_id"],row["request_ref"],row["quote"],row["kind"])!=(self.repo.run_id,task.task_id,dump(ref),dump(quote),kind):
                raise FrameworkError("identity_conflict","Operation identity differs from its original request or owner.")
            self.repo.blobs.get(ref)
            return ref
        from .research_progress import require_current_execution
        require_current_execution(self.repo, db)
        from .model_recovery_adapter import pending_operation
        pending_operation(self.repo, db, task, operation_id)
        if self.workspace.identity["mode"] == "live" and kind in {"model", "summary"}:
            prepared = request.get("prepared_call", {})
            if prepared.get("response_protocol", "native") == "native":
                from ..providers.live import validate_native_tools
                validate_native_tools(prepared.get("body", {}).get("tools", []))
        if request.get("prepared_call", {}).get("capacity_decision") is not None and not capacity_admitted:
            raise FrameworkError("capacity_admission_required", "Maximum capacity requires atomic planning and claim")
        if publish:
            ref=self.repo.blobs.put(request)
        else:
            encoded = canonical(request)
            ref = ScopedBlob(run_id=self.repo.run_id, sha256=hashlib.sha256(encoded).hexdigest(), size_bytes=len(encoded))
        if hasattr(self.repo, "authorize_operation"):
            self.repo.authorize_operation(task, kind, request, db=db)
        if kind=="job" and task.role!="experiment": raise FrameworkError("unauthorized","Task cannot start an experiment.")
        from ..domain.study import STUDY_MODEL_KINDS
        if kind in {"model", "summary"} and task.role=="experiment" and task.work_kind not in STUDY_MODEL_KINDS:
            raise FrameworkError("unauthorized","An execution-only task cannot call a scientific model.")
        if kind == "subject" and (task.work_kind != "execute_experiment" or "subject" not in task.allowed_capabilities):
            raise FrameworkError("unauthorized", "Subject requests require an explicitly authorized execution task.")
        db.execute("INSERT INTO operations(operation_id,run_id,task_id,campaign_id,account_id,rate_group,kind,request_ref,quote,phase) VALUES (?,?,?,?,?,?,?,?,?,'prepared')",
            (operation_id,self.repo.run_id,task.task_id,info["campaign_id"],account_id,rate_group,kind,dump(ref),dump(quote)))
        if self.workspace.identity["mode"] == "live" and kind in {"search", "fetch"}:
            from .public_get import register
            register(db, operation_id, kind, request, self.repo.live_config())
        if kind == "job":
            resource_key = request.get("resource_key", "fake")
            if not isinstance(resource_key, str) or not resource_key:
                raise FrameworkError("invalid_resource", "A job needs a stable backend resource key")
            db.execute("INSERT INTO operation_resources VALUES (?,?)", (operation_id, resource_key))
        scope_id=task.budget_scope_id
        seen=set()
        while scope_id:
            if scope_id in seen: raise FrameworkError("invalid_budget","Budget scope ancestry is cyclic.")
            seen.add(scope_id)
            scope=db.execute("SELECT * FROM scopes WHERE scope_id=?",(scope_id,)).fetchone()
            if not scope or scope["campaign_id"]!=info["campaign_id"]:
                raise FrameworkError("unauthorized","Budget scope is outside the run's campaign.")
            db.execute("INSERT INTO operation_scopes VALUES (?,?)",(operation_id,scope_id))
            scope_id=scope["parent_id"]
        if self.workspace.identity["mode"] == "live":
            from .live_binding import config_for
            config = config_for(self.repo, db)
            campaign = db.execute("SELECT limit_microusd FROM campaigns WHERE campaign_id=?", (info["campaign_id"],)).fetchone()
            if config.generation_limit_microusd + config.evaluation_limit_microusd > campaign[0]:
                raise FrameworkError("invalid_budget", "Frozen live sublimits exceed the actual campaign")
            # These shared constraints apply across every run, so creating a
            # new run cannot spend the evaluation reserve on generation.
            for name, limit in (("generation", config.generation_limit_microusd), ("evaluation", config.evaluation_limit_microusd)):
                shared = "campaign:" + info["campaign_id"] + ":" + name
                existing = db.execute("SELECT limit_microusd,parent_id FROM scopes WHERE scope_id=?", (shared,)).fetchone()
                expected_parent = "campaign:" + info["campaign_id"]
                if existing and tuple(existing) != (limit, expected_parent):
                    raise FrameworkError("identity_conflict", "Live campaign sublimits cannot be reset by another run")
                db.execute("INSERT OR IGNORE INTO scopes VALUES (?,?,?,?,0)", (shared, info["campaign_id"], expected_parent, limit))
            shared = "campaign:" + info["campaign_id"] + (":evaluation" if task.work_kind == "external_evaluation" else ":generation")
            db.execute("INSERT OR IGNORE INTO operation_scopes VALUES (?,?)", (operation_id, shared))

        return ref

    def _row(self,db,operation_id):
        return self.repo._operation(db,operation_id)

    def maximum_call(self, operation_id, task, messages, tools, *, model_identity, parameters=None):
        """Choose and claim a new maximum request in one budget transaction.

        A resource wait publishes neither an operation nor a request blob. Once
        recorded, a request is immutable and is never resized during replay.
        """
        from langchain_core.messages import messages_to_dict
        from ..domain.live import PreparedModelCall
        from ..providers.live import prepare_call, verify_prepared_call
        from .live_binding import config_for, select_profile
        from .capacity import budget_snapshot, model_request

        with self.workspace.transaction() as db:
            self.repo._check_task(db, task)
            config = config_for(self.repo, db)
            if config is None:
                raise FrameworkError("live_not_ready", "Maximum requests require frozen live roles")
            purpose, profile = select_profile(config, task, model_identity)
            if getattr(profile, "capacity_policy", None) != "max_available/v1":
                raise FrameworkError("invalid_capacity_policy", "Atomic maximum admission requires its explicit policy")
            kind = "summary" if purpose == "summary" else "model"
            row = db.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
            if row:
                row = self.repo._operation(db, operation_id, task.task_id)
                request = self.repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
                if (request.get("model_identity") != model_identity or request.get("purpose") != purpose
                        or request.get("task") != task.model_dump(mode="json")
                        or request.get("messages") != messages_to_dict(messages) or request.get("tools") != tools
                        or request.get("capacity_parameters") != dict(parameters or {})):
                    raise FrameworkError("identity_conflict", "Maximum request differs from its original logical input")
                prepared = PreparedModelCall.model_validate(request["prepared_call"])
                verify_prepared_call(profile, prepared, messages=messages, tools=tools, parameters=dict(parameters or {}))
                self._prepare(db, operation_id, task, request, prepared.quote, kind)
                return prepared, self._claim(db, operation_id)
            from .research_progress import require_current_execution
            require_current_execution(self.repo, db)
            budget = budget_snapshot(self.repo, db, task, operation_id)
            try:
                prepared = prepare_call(profile, messages, tools, parameters=parameters, capacity_budget=budget)
            except FrameworkError as error:
                # A parallel request may currently reserve the whole remainder
                # but settle below that bound. Wait without publishing a stale
                # allocation. Unknown holds are never presumed releasable.
                pending = db.execute("SELECT 1 FROM operations o WHERE campaign_id=? AND hold>0 "
                    "AND (phase='dispatching' OR (phase='received_unsettled' AND NOT EXISTS "
                    "(SELECT 1 FROM operation_metering m WHERE m.operation_id=o.operation_id))) LIMIT 1",
                    (budget["campaign_id"],)).fetchone()
                if error.code == "budget_exhausted" and pending:
                    raise AdmissionWait("Known in-flight request holds the remaining budget", None) from error
                raise
            request = model_request(task, messages, tools, profile, model_identity, purpose, prepared, parameters)
            reference = self._prepare(db, operation_id, task, request, prepared.quote, kind,
                                      publish=False, capacity_admitted=True)
            claim = self._claim(db, operation_id)
            if claim.status == "waiting":
                raise AdmissionWait(claim.reason or "Waiting for maximum request admission", claim.retry_at)
            if claim.status != "granted":
                raise FrameworkError("identity_conflict", "A new maximum request did not receive its first claim")
            if self.repo.blobs.put(request) != reference:
                raise FrameworkError("identity_conflict", "Capacity request bytes changed before publication")
            return prepared, claim

    def preview_capacity(self, operation_id, task, messages, tools, profile, *, parameters=None):
        """Zero-write prospective planning against an existing task's ledger.

        The proposed profile is explicit; this preview does not replace the
        task's frozen role or authorize executing a changed historical request.
        """
        from ..providers.live import prepare_call
        from .capacity import budget_snapshot

        with self.workspace.connection() as db:
            db.execute("BEGIN")
            budget = budget_snapshot(self.repo, db, task, operation_id, purpose="preview")
            return prepare_call(profile, messages, tools, parameters=parameters, capacity_budget=budget)

    def claim(self,operation_id):
        with self.workspace.transaction() as db:
            return self._claim(db, operation_id)

    def _claim(self, db, operation_id):
        from .model_recovery_adapter import recovery as model_recovery, retained_hold, pending_operation
        row=self._row(db,operation_id)
        if row["response_ref"] or db.execute("SELECT 1 FROM operation_raw_responses WHERE operation_id=?", (operation_id,)).fetchone():
            return Claim(status="received",operation_id=operation_id)
        replacement = model_recovery(self.repo,db,row)
        if row["phase"] == "dispatching" or row['phase']=='outcome_unknown' and replacement is None:
            return Claim(status="unknown",operation_id=operation_id,reason="A prior dispatch may have reached the backend.")
        if row["phase"] not in {"prepared","not_sent"} and replacement is None:
            raise FrameworkError("invalid_operation","Operation is not claimable.")
        if replacement:
            if replacement['exhausted']:
                raise FrameworkError('model_recovery_exhausted','P24-X18 bounded replacements exhausted or transfer is ineligible')
            if self.workspace.clock() < replacement['retry_at']:
                return Claim(status='waiting',operation_id=operation_id,reason='Persisted P24-X18 recovery backoff',retry_at=replacement['retry_at'])
        recovery = _confirmed_recovery(self.repo, db, row)
        if recovery is not None:
            if recovery["exhausted"]:
                raise FrameworkError("resource_limit", "Confirmed-unsent connection recovery exhausted its three additional retries")
            if self.workspace.clock() < recovery["retry_at"]:
                return Claim(status="waiting", operation_id=operation_id,
                    reason="Confirmed-unsent connection recovery is waiting for its persisted deadline", retry_at=recovery["retry_at"])
        task=self.repo._task(db,row["task_id"])
        pending_operation(self.repo, db, task, operation_id)
        from .research_progress import require_current_execution
        require_current_execution(self.repo, db)
        if hasattr(self.repo, "check_dispatch_dependencies"):
            self.repo.check_dispatch_dependencies(db, task)
        info=self.repo._info(db)
        if info["paused"] or (info["stopped"] and task.work_kind != "external_evaluation"):
            return Claim(status="waiting",operation_id=operation_id,reason="Run is paused or stopped.")
        if db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?",(self.repo.run_id,task.task_id)).fetchone()[0]:
            raise FrameworkError("cancelled","Task authorization was cancelled.")
        if not self.repo._current(db,self.repo._reads(db,task.task_id)):
            raise FrameworkError("stale_dependency","Task inputs changed before dispatch.")
        if self.workspace.identity["mode"] == "live" and row["kind"] in {"search", "fetch", "model", "summary"}:
            if row["kind"] in {"search", "fetch"}:
                from .public_get import check
                check(db, operation_id)
            from .cooldowns import active
            cooling = active(db, row["account_id"], self.workspace.clock())
            if cooling is not None:
                reason = ("Shared literature service is cooling down after HTTP 429."
                          if row["kind"] in {"search", "fetch"}
                          else "Account is cooling down after a recorded provider throttle.")
                return Claim(status="waiting", operation_id=operation_id,
                    reason=reason, retry_at=cooling["until"])
        if row["kind"] == "fetch" and self.workspace.identity["mode"] == "live":
            from .fulltexts import check_fetch_admission
            reason = check_fetch_admission(db, row["campaign_id"], operation_id)
            if reason:
                return Claim(status="waiting", operation_id=operation_id, reason=reason)
        quote=Quote.model_validate_json(row["quote"])
        campaign=db.execute("SELECT * FROM campaigns WHERE campaign_id=?",(row["campaign_id"],)).fetchone()
        if campaign["blocked"]:
            return Claim(status="waiting",operation_id=operation_id,reason="Campaign is frozen after an accounting overrun.")
        attempts=db.execute("SELECT COALESCE(SUM(send_count),0) FROM operations WHERE run_id=? AND task_id=? AND kind IN ('model','summary','decisions')",(self.repo.run_id,task.task_id)).fetchone()[0]
        if task.resources.max_model_calls is not None and (
                (row["kind"] in {"model","summary","decisions"} and attempts>=task.resources.max_model_calls)
                or (recovery is None and replacement is None and row["send_count"]>=3)):
            raise FrameworkError("resource_limit","Cumulative task or retry allowance is exhausted.")
        if self.workspace.identity["mode"] == "live" and row["kind"] in {"model", "summary"}:
            from .live_binding import config_for
            from decimal import Decimal
            config = config_for(self.repo, db)
            if any(model.capacity_policy for model in config.models.values()) and task.resources.budget_usd > 0:
                spent, held = db.execute("SELECT COALESCE(SUM(cost),0),COALESCE(SUM(hold),0) "
                    "FROM operations WHERE run_id=? AND task_id=?", (self.repo.run_id, task.task_id)).fetchone()
                if spent + held + quote.cost_bound_microusd > int(Decimal(str(task.resources.budget_usd)) * 1_000_000):
                    return Claim(status="waiting", operation_id=operation_id,
                                 reason="Original reservation would exceed the cumulative task budget.")
        scopes=db.execute("SELECT s.* FROM scopes s JOIN operation_scopes o USING(scope_id) WHERE o.operation_id=?",(operation_id,)).fetchall()
        for scope in scopes:
            used=db.execute("SELECT COALESCE(SUM(o.hold),0),COALESCE(SUM(o.cost),0),COALESCE(SUM(o.send_count),0) FROM operations o JOIN operation_scopes s USING(operation_id) WHERE s.scope_id=?",(scope["scope_id"],)).fetchone()
            if used[0]+used[1]+quote.cost_bound_microusd>scope["limit_microusd"]:
                return Claim(status="waiting",operation_id=operation_id,reason="Budget reservation would exceed a cumulative scope.")
            if task.resources.max_model_calls is not None and scope["call_limit"] > 0 and used[2]>=scope["call_limit"]:
                raise FrameworkError("resource_limit","Ancestor operation allowance is exhausted.")
        now=float(self.workspace.clock())
        # Never allow a backward wall clock to reset a rate window.
        last=db.execute("SELECT MAX(at) FROM rate_events").fetchone()[0]
        now=max(now,last or now)
        if row["kind"]=="job":
            group = db.execute("SELECT resource_key FROM operation_resources WHERE operation_id=?", (operation_id,)).fetchone()
            key = group[0] if group else "fake"
            active=db.execute("SELECT COUNT(*) FROM operations o LEFT JOIN operation_resources r USING(operation_id) "
                "WHERE o.kind='job' AND o.slot_active=1 AND COALESCE(r.resource_key,'fake')=?", (key,)).fetchone()[0]
            if active>=1: return Claim(status="waiting",operation_id=operation_id,reason="Experiment backend slot is occupied.")
        else:
            for group in ("*",row["rate_group"]):
                entry=db.execute("SELECT limits FROM accounts WHERE account_id=? AND rate_group=?",(row["account_id"],group)).fetchone()
                if not entry: raise FrameworkError("invalid_account","Account rate group is not configured.")
                limits=AccountLimits.model_validate_json(entry[0])
                clause="account_id=?"+(" AND rate_group=?" if group!="*" else "")
                args=(row["account_id"],group) if group!="*" else (row["account_id"],)
                if limits.minimum_interval_seconds:
                    last_send = db.execute("SELECT MAX(at) FROM rate_events WHERE " + clause, args).fetchone()[0]
                    if last_send is not None and now < last_send + limits.minimum_interval_seconds:
                        return Claim(status="waiting", operation_id=operation_id, reason="Provider minimum request interval.",
                                     retry_at=last_send + limits.minimum_interval_seconds)
                active=db.execute("SELECT COUNT(*) FROM operations WHERE kind!='job' AND slot_active=1 AND "+clause,args).fetchone()[0]
                if active>=limits.concurrent:
                    return Claim(status="waiting",operation_id=operation_id,reason="Account concurrent request limit is occupied.")
                events=db.execute("SELECT at,tokens FROM rate_events WHERE "+clause+" AND at>? ORDER BY at",(*args,now-60)).fetchall()
                second=[event for event in events if event[0]>now-1]
                if len(second)>=limits.requests_per_second:
                    return Claim(status="waiting",operation_id=operation_id,reason="Account request-per-second limit.",retry_at=second[0][0]+1)
                if len(events)>=limits.requests_per_minute:
                    return Claim(status="waiting",operation_id=operation_id,reason="Account request-per-minute limit.",retry_at=events[0][0]+60)
                if sum(event[1] for event in events)+quote.token_bound>limits.tokens_per_minute:
                    return Claim(status="waiting",operation_id=operation_id,reason="Account token window limit.",retry_at=events[0][0]+60 if events else None)
        attempt=row["send_count"]+1
        changed=db.execute("UPDATE operations SET phase='dispatching',send_count=?,hold=?,slot_active=1,diagnostic=NULL WHERE operation_id=? AND phase=? AND send_count=?",
                           (attempt,retained_hold(db,operation_id)+quote.cost_bound_microusd,operation_id,row['phase'],row['send_count'])).rowcount
        if changed!=1: raise FrameworkError("identity_conflict","Operation was claimed concurrently.")
        db.execute("INSERT INTO attempts VALUES (?,?,'dispatching',NULL)",(operation_id,attempt))
        if row["kind"]!="job":
            db.execute("INSERT INTO rate_events VALUES (?,?,?,?,?,?)",(operation_id,attempt,row["account_id"],row["rate_group"],quote.token_bound,now))
        return Claim(status="granted",operation_id=operation_id)

    def capture(self,operation_id,response):
        ref=self.repo.blobs.put(response)
        cooldown = None
        if self.workspace.identity["mode"] == "live":
            with self.workspace.connection() as db:
                original = self._row(db, operation_id)
                if original["kind"] in {"search", "fetch"} and not original["response_ref"]:
                    from .live_binding import config_for
                    fallback = config_for(self.repo, db).retrieval.rate_limit_fallback_seconds
                else:
                    fallback = None
            if fallback is not None:
                from .cooldowns import inspect_response
                cooldown = inspect_response(response, observed_at=self.workspace.clock(), fallback_seconds=fallback)
        with self.workspace.transaction() as db:
            row=self._row(db,operation_id)
            if row["phase"] not in {"dispatching","outcome_unknown","received_unsettled","received"}:
                raise FrameworkError("invalid_operation","Cannot record a response before dispatch.")
            if row["response_ref"] and row["response_ref"]!=dump(ref):
                raise FrameworkError("identity_conflict","An immutable response cannot be replaced.")
            if not row["response_ref"]:
                db.execute("UPDATE operations SET response_ref=?,phase=CASE WHEN cost IS NULL THEN 'received_unsettled' ELSE 'received' END,slot_active=0 WHERE operation_id=?",(dump(ref),operation_id))
                if cooldown is not None:
                    from .cooldowns import record
                    record(db, self._row(db, operation_id), dump(ref), cooldown)

    def capture_raw(self, operation_id, response):
        """Archive HTTP bytes before parsing; a saved raw return is never resent."""
        ref = self.repo.blobs.put(response)
        with self.workspace.transaction() as db:
            row = self._row(db, operation_id)
            if row["phase"] not in {"dispatching", "outcome_unknown", "received_unsettled", "received"}:
                raise FrameworkError("invalid_operation", "Raw response has no dispatch claim")
            prior = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (operation_id,)).fetchone()
            if prior and prior[0] != dump(ref):
                raise FrameworkError("identity_conflict", "An immutable raw response cannot be replaced")
            if not prior:
                db.execute("INSERT INTO operation_raw_responses VALUES (?,?)", (operation_id, dump(ref)))
                db.execute("UPDATE operations SET phase='received_unsettled',slot_active=0 WHERE operation_id=?", (operation_id,))
                self._record_account_throttle(db, operation_id, dump(ref), response)

    def _record_account_throttle(self, db, operation_id, response_ref, response):
        """Record one bounded account cooldown for a throttling model response.

        The fact shares the literature `service_cooldowns` table and its
        `active()` reader, so one account deadline governs every claimant of
        that account. Nothing else changes: the raw response is already saved,
        the slot is already released, and no request is ever resent.
        """
        if self.workspace.identity["mode"] != "live" or not isinstance(response, dict):
            return
        status = response.get("status_code")
        if status not in {429, 503}:
            return
        row = self._row(db, operation_id)
        if row["kind"] not in {"model", "summary"}:
            return
        from .live_binding import config_for
        config = config_for(self.repo, db)
        entry = config.account_limits.get(row["account_id"]) if config is not None else None
        seconds = float(entry.cooldown_seconds if entry is not None else AccountLimits().cooldown_seconds)
        observed_at = float(self.workspace.clock())
        fact = {"rule_version": THROTTLE_RULE, "operation_id": operation_id, "run_id": row["run_id"],
            "account_id": row["account_id"], "rate_group": row["rate_group"], "response_ref": response_ref,
            "observed_at": observed_at, "until": observed_at + seconds, "status_code": int(status),
            "cooldown_seconds": seconds, "basis": "recorded_provider_throttle"}
        db.execute("INSERT INTO service_cooldowns VALUES (?,?,?,?,?,?,?)", (operation_id, row["account_id"],
            row["rate_group"], response_ref, observed_at, observed_at + seconds, dump(fact)))

    def settle_raw(self, operation_id, metering):
        """Formatting failures are billed too; missing usage keeps the money hold."""
        from ..domain.live import Metering
        metering = Metering.model_validate(metering)
        with self.workspace.transaction() as db:
            row = self._row(db, operation_id)
            if not db.execute("SELECT 1 FROM operation_raw_responses WHERE operation_id=?", (operation_id,)).fetchone():
                raise FrameworkError("invalid_accounting", "Metering needs the original raw response")
            quote = Quote.model_validate_json(row["quote"])
            if metering.pricing_version != quote.pricing_version:
                raise FrameworkError("identity_conflict", "Metering must use the prepared price version")
            prior = db.execute("SELECT data FROM operation_metering WHERE operation_id=?", (operation_id,)).fetchone()
            if prior and prior[0] != dump(metering):
                raise FrameworkError("identity_conflict", "Saved metering cannot be rewritten")
            db.execute("INSERT OR IGNORE INTO operation_metering VALUES (?,?)", (operation_id, dump(metering)))
            if metering.status == "unknown":
                if metering.cost_microusd is not None:
                    raise FrameworkError("invalid_accounting", "Unknown usage cannot claim a known cost")
                return
            cost = metering.cost_microusd
            if cost is None:
                raise FrameworkError("invalid_accounting", "Metered usage requires a cost")
            if row["cost"] is not None and row["cost"] != cost:
                raise FrameworkError("identity_conflict", "A settled bill cannot change")
            from .model_recovery_adapter import retained_hold, record_settlement
            record_settlement(db,row,metering)
            db.execute("UPDATE operations SET phase='received',cost=?,hold=?,slot_active=0 WHERE operation_id=?", (cost, retained_hold(db,operation_id), operation_id))
            db.execute("UPDATE attempts SET phase='received' WHERE operation_id=? AND number=?", (operation_id, row["send_count"]))
            if metering.input_tokens is not None and metering.output_tokens is not None:
                db.execute("UPDATE rate_events SET tokens=? WHERE operation_id=? AND number=?",
                    (metering.input_tokens + metering.output_tokens, operation_id, row["send_count"]))
            if cost > quote.cost_bound_microusd:
                db.execute("UPDATE campaigns SET blocked=1 WHERE campaign_id=?", (row["campaign_id"],))

    def receive(self,operation_id,response,cost_microusd):
        if cost_microusd is not None and (type(cost_microusd) is not int or cost_microusd<0):
            raise FrameworkError("invalid_accounting","Actual simulated cost must be a nonnegative integer or unknown.")
        self.capture(operation_id,response)
        with self.workspace.transaction() as db:
            row=self._row(db,operation_id)
            if row["cost"] is not None:
                if row["cost"]!=cost_microusd: raise FrameworkError("identity_conflict","Settled cost cannot be rewritten.")
                return
            if cost_microusd is None: return  # Raw response known; monetary hold remains conservative.
            quote=Quote.model_validate_json(row["quote"])
            from .model_recovery_adapter import retained_hold
            db.execute("UPDATE operations SET phase='received',cost=?,hold=?,slot_active=0 WHERE operation_id=?",(cost_microusd,retained_hold(db,operation_id),operation_id))
            db.execute("UPDATE attempts SET phase='received' WHERE operation_id=? AND number=?",(operation_id,row["send_count"]))
            if cost_microusd>quote.cost_bound_microusd:
                db.execute("UPDATE campaigns SET blocked=1 WHERE campaign_id=?",(row["campaign_id"],))

    def not_sent(self,operation_id,reason):
        with self.workspace.transaction() as db:
            row=self._row(db,operation_id)
            if row["phase"] == "not_sent":
                return
            if (row["response_ref"] or db.execute("SELECT 1 FROM operation_raw_responses WHERE operation_id=?", (operation_id,)).fetchone()
                    or row["phase"] not in {"dispatching","not_sent"}):
                raise FrameworkError("invalid_operation","Only proven pre-send failure can release a dispatch reservation.")
            if self.workspace.identity["mode"] == "live" and row["kind"] in {"model", "summary"}:
                from .live_binding import config_for
                config = config_for(self.repo, db)
                policy = config.confirmed_unsent_recovery if config else None
                proof = confirmed_unsent_diagnostic(reason)
                if policy is not None and proof is not None and "confirmed_unsent_recovery" not in proof:
                    recorded = float(self.workspace.clock())
                    retry_at = (recorded + policy.base_delay_seconds * 2 ** (row["send_count"] - 1)
                                if row["send_count"] <= policy.max_additional_retries else None)
                    reason = dump({**proof, "original_diagnostic": reason, "confirmed_unsent_recovery": {
                        "policy": policy.policy, "max_additional_retries": policy.max_additional_retries,
                        "failed_send_count": row["send_count"], "recorded_at": recorded, "retry_at": retry_at}})
            from .model_recovery_adapter import retained_hold
            db.execute("UPDATE operations SET phase='not_sent',hold=?,slot_active=0,diagnostic=? WHERE operation_id=?",(retained_hold(db,operation_id),reason,operation_id))
            db.execute("UPDATE attempts SET phase='not_sent',diagnostic=? WHERE operation_id=? AND number=?",(reason,operation_id,row["send_count"]))
            # The operation never reached the account, so remove only this attempt's rate reservation.
            db.execute("DELETE FROM rate_events WHERE operation_id=? AND number=?",(operation_id,row["send_count"]))

    def confirmed_unsent_recovery(self, task_id, reason=None):
        """Read the current recorded connection wait without refreshing its deadline."""
        with self.workspace.connection() as db:
            task = self.repo._task(db, task_id)
            if (task.work_kind == "external_evaluation"
                    or db.execute("SELECT 1 FROM commits WHERE run_id=? AND task_id=?", (self.repo.run_id, task_id)).fetchone()
                    or db.execute("SELECT cancelled FROM tasks WHERE run_id=? AND task_id=?", (self.repo.run_id, task_id)).fetchone()[0]):
                return None
            for row in db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=? AND kind IN ('model','summary') ORDER BY rowid DESC LIMIT 1",
                                  (self.repo.run_id, task_id)):
                if reason is not None:
                    proof = confirmed_unsent_diagnostic(row["diagnostic"])
                    if (proof or {}).get("original_diagnostic", row["diagnostic"]) != reason:
                        continue
                return _confirmed_recovery(self.repo, db, row)
        return None

    def unknown(self,operation_id,reason,closed_get=None):
        release = None
        if closed_get is not None:
            from .public_get import prepare_release
            try:
                release = prepare_release(self.repo, operation_id, closed_get)
            except FrameworkError:
                self.unknown(operation_id, reason)
                raise
        with self.workspace.transaction() as db:
            row=self._row(db,operation_id)
            if row["response_ref"] or db.execute("SELECT 1 FROM operation_raw_responses WHERE operation_id=?", (operation_id,)).fetchone(): return
            if row["phase"] == "outcome_unknown":
                if release is not None:
                    from .public_get import commit_release
                    commit_release(db, row, release)
                return
            if row["phase"] not in {"dispatching","outcome_unknown"}: raise FrameworkError("invalid_operation","No uncertain dispatch exists.")
            db.execute("UPDATE operations SET phase='outcome_unknown',diagnostic=? WHERE operation_id=?",(reason,operation_id))
            db.execute("UPDATE attempts SET phase='outcome_unknown',diagnostic=? WHERE operation_id=? AND number=?",(reason,operation_id,row["send_count"]))
            from .model_recovery_adapter import on_unknown
            on_unknown(self.repo, db, self._row(db,operation_id))
            if release is not None:
                from .public_get import commit_release
                commit_release(db, self._row(db, operation_id), release)

    def row(self,operation_id):
        with self.workspace.connection() as db:
            row=self._row(db,operation_id)
            return self._export(db,row)

    def _export(self,db,row):
        result={"operation_id":row["operation_id"],"run_id":row["run_id"],"task_id":row["task_id"],"kind":row["kind"],
            "phase":row["phase"],"send_count":row["send_count"],"reserved_microusd":row["hold"],"cost_microusd":row["cost"],
            "slot_active":bool(row["slot_active"]),"diagnostic":row["diagnostic"],"quote":json.loads(row["quote"]),
            "request":self.repo.blobs.get(ScopedBlob.model_validate_json(row["request_ref"])),
            "response":self.repo.blobs.get(ScopedBlob.model_validate_json(row["response_ref"])) if row["response_ref"] else None,
            "consumed_by":tuple(r[0] for r in db.execute("SELECT owner_id FROM consumption WHERE run_id=? AND operation_id=?",(self.repo.run_id,row["operation_id"]))),
            "attempts":[dict(r) for r in db.execute("SELECT number,phase,diagnostic FROM attempts WHERE operation_id=? ORDER BY number",(row["operation_id"],))],
            "actual_paid_cost_microusd":0 if self.workspace.identity["mode"] == "simulation" else None,
            "accounting_mode":self.workspace.identity["mode"]}
        raw = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?", (row["operation_id"],)).fetchone()
        if raw:
            result["raw_response"] = self.repo.blobs.get(ScopedBlob.model_validate_json(raw[0]))
        metering = db.execute("SELECT data FROM operation_metering WHERE operation_id=?", (row["operation_id"],)).fetchone()
        if metering:
            result["metering"] = json.loads(metering[0])
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_get_releases'").fetchone():
            released = db.execute("SELECT data FROM public_get_releases WHERE run_id=? AND operation_id=?",
                (self.repo.run_id, row["operation_id"])).fetchone()
            if released:
                result["public_get_slot_release"] = json.loads(released[0])
        from .model_recovery_adapter import uncertain_attempts, unsettled_attempts, retained_hold
        uncertain = uncertain_attempts(db,row['operation_id'])
        if uncertain:
            result['uncertain_attempt_history'] = uncertain
            result['uncertain_attempts'] = unsettled_attempts(db,row['operation_id'])
            result['uncertain_attempts_held_microusd'] = retained_hold(db,row['operation_id'])
        return result

    def rows(self):
        with self.workspace.connection() as db:
            return [self._export(db,r) for r in db.execute("SELECT * FROM operations WHERE run_id=? ORDER BY rowid",(self.repo.run_id,)).fetchall()]

    def summary(self):
        with self.workspace.connection() as db:
            info=self.repo._info(db)
            campaign=db.execute("SELECT * FROM campaigns WHERE campaign_id=?",(info["campaign_id"],)).fetchone()
            hold,spent=db.execute("SELECT COALESCE(SUM(hold),0),COALESCE(SUM(cost),0) FROM operations WHERE campaign_id=?",(info["campaign_id"],)).fetchone()
            result = {"campaign_id":info["campaign_id"],"limit_microusd":campaign["limit_microusd"],"spent_microusd":spent,
                    "held_microusd":hold,"available_microusd":campaign["limit_microusd"]-spent-hold,
                    "blocked":bool(campaign["blocked"]),
                    "actual_paid_cost_microusd":0 if self.workspace.identity["mode"] == "simulation" else None,
                    "mode":self.workspace.identity["mode"]}
            if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_retrieval_limits'").fetchone()
                    and db.execute("SELECT 1 FROM campaign_retrieval_limits WHERE campaign_id=?", (info["campaign_id"],)).fetchone()):
                from .fulltexts import usage
                result["retrieval"] = usage(db, info["campaign_id"])
            if (self.workspace.identity["mode"] == "live"
                    and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_cooldowns'").fetchone()):
                from .cooldowns import active
                cooling = []
                for account in db.execute("SELECT DISTINCT account_id FROM operations WHERE run_id=?", (self.repo.run_id,)):
                    fact = active(db, account[0], self.workspace.clock())
                    if fact is not None:
                        cooling.append({"account_id": account[0], "retry_at": fact["until"]})
                if cooling:
                    result["provider_cooldowns"] = cooling
            return result


def account_limits_report(workspace):
    """Read-only account limits, held send slots and configuration differences.

    The accounts table is never written here: a difference between a frozen
    configuration and a stored row is reported, never reconciled.
    """
    with workspace.connection() as db:
        accounts = [{"account_id": row["account_id"], "rate_group": row["rate_group"],
                     "limits": json.loads(row["limits"])}
                    for row in db.execute("SELECT account_id,rate_group,limits FROM accounts "
                                          "ORDER BY account_id,rate_group")]
        leaked = [{"operation_id": row["operation_id"], "run_id": row["run_id"], "phase": row["phase"],
                   "diagnostic": row["diagnostic"]}
                  for row in db.execute("SELECT operation_id,run_id,phase,diagnostic FROM operations "
                                        "WHERE slot_active=1 ORDER BY operation_id")]
        differences = []
        for row in db.execute("SELECT run_id,data FROM live_configs ORDER BY run_id"):
            config = LiveRunConfig.model_validate_json(row["data"])
            for account_id, limits in sorted(config.account_limits.items()):
                stored = db.execute("SELECT limits FROM accounts WHERE account_id=? AND rate_group='*'",
                                    (account_id,)).fetchone()
                if stored is not None and stored[0] == account_row_limits(limits):
                    continue
                differences.append({"run_id": row["run_id"], "account_id": account_id,
                    "configured": json.loads(dump(limits)),
                    "stored": json.loads(stored[0]) if stored else None})
    return {"status": "ok", "accounts": accounts, "leaked_slots": leaked,
            "configured_differences": differences}


def release_leaked_slot(workspace, *, account_id, operation_id, reason):
    """Release exactly one confirmed leaked slot and keep an immutable trace.

    Only an `outcome_unknown` operation that still holds its slot may be
    released, and only for the account it belongs to. The money hold, the raw
    response, the unknown outcome and the no-resend rule all stay in place.
    """
    if not isinstance(reason, str) or not reason.strip():
        raise FrameworkError("invalid_reason", "An explicit non-empty release reason is required.")
    with workspace.transaction() as db:
        db.execute(SLOT_RELEASE_SQL)
        row = db.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()
        if row is None:
            raise FrameworkError("invalid_operation", "Unknown operation; no slot was released.")
        if row["account_id"] != account_id:
            raise FrameworkError("identity_conflict", "Operation belongs to another account.")
        if row["phase"] != "outcome_unknown" or row["slot_active"] != 1:
            raise FrameworkError("not_leaked", "Only an outcome_unknown operation holding its slot can be released.")
        if db.execute("SELECT 1 FROM account_slot_releases WHERE operation_id=?", (operation_id,)).fetchone():
            raise FrameworkError("identity_conflict", "This operation already has an immutable release fact.")
        released_at = float(workspace.clock())
        fact = {"rule_version": "edara.framework-account-slot-release/v1", "operation_id": operation_id,
            "run_id": row["run_id"], "account_id": row["account_id"], "rate_group": row["rate_group"],
            "phase_before": row["phase"], "slot_active_before": 1, "slot_active_after": 0,
            "send_count": row["send_count"], "reserved_microusd": row["hold"],
            "diagnostic": row["diagnostic"], "released_at": released_at, "reason": reason}
        changed = db.execute("UPDATE operations SET slot_active=0 WHERE operation_id=? AND phase='outcome_unknown' "
                             "AND slot_active=1", (operation_id,)).rowcount
        if changed != 1:
            raise FrameworkError("identity_conflict", "Operation changed while releasing its slot.")
        db.execute("INSERT INTO account_slot_releases VALUES (?,?,?,?,?,?,?,?)", (operation_id, row["run_id"],
            row["account_id"], row["rate_group"], row["phase"], released_at, reason, dump(fact)))
    return fact
