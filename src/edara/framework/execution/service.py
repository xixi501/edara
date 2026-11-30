"""Execution roots, cumulative budgets and cooperative control.

Operation attempts remain the accounting authority. This service only sums
their liabilities, including legacy calls that have no new operation binding.
The claim/CAS and frozen-scope ideas are adapted from the retired ResourceLedger.
"""
from __future__ import annotations

import json
import time
import uuid

from ..domain.contracts import FrameworkError
from .read_scope import read_scope
from .store import canonical, digest, has_table, initialize, now, row, rows, transaction


class RuntimeControlError(FrameworkError):
    """A control boundary which agents must not turn into a scientific fallback."""


from ..providers.resilience import DEFAULT_MODEL, DEFAULT_REVIEW

DEFAULT_RECOVERY = {'model_transport': DEFAULT_MODEL, 'core_review_completion': DEFAULT_REVIEW}
TERMINAL = {"completed", "stopped", "failed"}
LOCAL_KINDS = {"research_version", "research_contract", "research_promotion", "research_rollback", "research_restore", "research_response", "research_policy_change", "experiment_authorize", "research_round_start"}


class RuntimeService:
    def __init__(self, conn, *, clock=time.time):
        self.conn, self.clock = conn, clock

    def initialize(self):
        initialize(self.conn)

    def _command(self, key, request):
        if not key:
            raise FrameworkError("idempotency_required", "A stable command key is required")
        old = row(self.conn, "SELECT * FROM execution_commands WHERE idempotency_key=?", (key,))
        if old:
            if old["request_hash"] != digest(request):
                raise FrameworkError("idempotency_conflict", "The command key is bound to another request")
            return json.loads(old["result_json"])

    def _receipt(self, key, request, kind, execution_id, result):
        self.conn.execute("INSERT INTO execution_commands VALUES(?,?,?,?,?,?)",
                          (key, digest(request), kind, execution_id, canonical(result), now()))
        return result

    def _event(self, kind, reference, value):
        self.conn.execute("INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                          ("execution", kind, reference, canonical(value), now()))

    def _usage(self, scope_id):
        spent = held = unknown = unattributed = 0
        if scope_id == "topic":
            exclude = (" AND NOT EXISTS (SELECT 1 FROM execution_operations o WHERE o.operation_id=c.call_id)"
                       if has_table(self.conn, "execution_operations") else "")
            legacy = rows(self.conn, "SELECT c.* FROM calls c WHERE 1=1" + exclude) if has_table(self.conn, "calls") else []
            has_jobs = has_table(self.conn, "jobs")
            for item in legacy:
                spent += int(item["cost_microusd"] or 0)
                held += int(item["held_microusd"] or 0)
                if item["phase"] in {"unknown", "dispatching", "received_raw"}:
                    unknown += int(item["held_microusd"] or 0)
                if not (has_jobs and row(self.conn, "SELECT 1 FROM jobs WHERE job_id=?", (item["job_id"],))):
                    unattributed += int(item["cost_microusd"] or 0) + int(item["held_microusd"] or 0)
        if has_table(self.conn, "execution_attempts"):
            where, args = "", ()
            if scope_id.startswith("run:"):
                where, args = " WHERE execution_id=?", (scope_id[4:],)
            elif scope_id != "topic":
                where, args = " WHERE action_scope_id=?", (scope_id,)
            sums = row(self.conn, "SELECT COALESCE(SUM(cost_microusd),0) AS cost, "
                       "COALESCE(SUM(held_microusd),0) AS held, "
                       "COALESCE(SUM(CASE WHEN transport_status='outcome_unknown' OR billing_status='billing_unknown' "
                       "THEN held_microusd ELSE 0 END),0) AS unknown FROM execution_attempts" + where, args)
            spent += sums["cost"]
            held += sums["held"]
            unknown += sums["unknown"]
        return {"settled_cost_microusd": spent, "outstanding_hold_microusd": held,
                "unknown_hold_microusd": unknown, "inflight_hold_microusd": held - unknown,
                "legacy_unattributed_microusd": unattributed}

    def budget(self, scope_id="topic"):
        scope = row(self.conn, "SELECT * FROM execution_scopes WHERE scope_id=?", (scope_id,)) if has_table(self.conn, "execution_scopes") else None
        usage = self._usage(scope_id)
        limit = scope["limit_microusd"] if scope else None
        result = {"scope_id": scope_id, "initialized": scope is not None, "limit_microusd": limit,
                  "blocked": bool(scope and scope["blocked"]), **usage,
                  "available_microusd": None if limit is None else limit - usage["settled_cost_microusd"] - usage["outstanding_hold_microusd"]}
        result["budget_revision"] = digest(result)
        return result

    def open_budget(self, amount_microusd, *, idempotency_key, actor="user", reason="initial authorization"):
        self._amount(amount_microusd, zero=True)
        request = {"action": "open_budget", "amount": amount_microusd, "actor": actor, "reason": reason}
        with transaction(self.conn):
            old = self._command(idempotency_key, request)
            if old:
                return old
            if row(self.conn, "SELECT 1 FROM execution_scopes WHERE scope_id='topic'"):
                raise FrameworkError("budget_exists", "Use an explicit grant; a new run cannot reset the topic budget")
            # A missing historical upper bound is not a zero-cost liability.
            if (has_table(self.conn, "calls")
                    and row(self.conn, "SELECT 1 FROM calls WHERE provider='live' AND phase IN ('unknown','dispatching','received_raw') "
                            "AND COALESCE(held_microusd,0)=0 AND COALESCE(cost_microusd,0)=0 LIMIT 1")):
                raise FrameworkError("historical_liability_unknown", "Historical unknown calls have no bounded liability")
            if has_table(self.conn, "execution_operations") and has_table(self.conn, "execution_attempts"):
                op_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(execution_operations)")}
                provider_filter = "o.provider='live'" if "provider" in op_cols else "json_extract(o.profile_json,'$.effect_type') IS NULL"
                if row(
                    self.conn,
                    f"SELECT 1 FROM execution_attempts a JOIN execution_operations o ON o.operation_id=a.operation_id "
                    f"WHERE {provider_filter} "
                    f"AND (a.transport_status IN ('dispatching','outcome_unknown') "
                    f"OR (a.transport_status='response_captured' AND a.billing_status='billing_unknown')) "
                    f"AND COALESCE(a.held_microusd,0)=0 AND COALESCE(a.cost_microusd,0)=0 LIMIT 1",
                ):
                    raise FrameworkError("historical_liability_unknown", "Historical unknown calls have no bounded liability")
            usage = self._usage("topic")
            ceiling = usage["settled_cost_microusd"] + usage["outstanding_hold_microusd"] + amount_microusd
            self._amount(ceiling, zero=True)
            self.conn.execute("INSERT INTO execution_scopes VALUES('topic',NULL,'topic',?,0)", (ceiling,))
            self.conn.execute("INSERT INTO execution_grants VALUES(?,?,?,?,?,?,?)",
                              ("grant-" + uuid.uuid4().hex, "topic", amount_microusd, actor, reason, canonical(usage), now()))
            return self._receipt(idempotency_key, request, "budget_open", None, self.budget())

    @staticmethod
    def _amount(value, *, zero=False):
        if type(value) is not int or not (0 if zero else 1) <= value <= 9_223_372_036_854_775_807:
            raise FrameworkError("invalid_budget", "Budget must be an integer number of microUSD")

    def grant(self, scope_id, amount_microusd, *, idempotency_key, actor="user", reason=""):
        self._amount(amount_microusd)
        request = {"action": "grant", "scope_id": scope_id, "amount": amount_microusd, "actor": actor, "reason": reason}
        with transaction(self.conn):
            old = self._command(idempotency_key, request)
            if old:
                return old
            from .batch import topic_binding
            if topic_binding(self.conn):
                raise FrameworkError('batch_static_allocation', 'A batch retains its original static Topic allocation')
            scope = row(self.conn, "SELECT * FROM execution_scopes WHERE scope_id=?", (scope_id,))
            if not scope:
                raise FrameworkError("budget_scope_missing", scope_id)
            self._amount(scope["limit_microusd"] + amount_microusd)
            self.conn.execute("INSERT INTO execution_grants VALUES(?,?,?,?,?,NULL,?)",
                              ("grant-" + uuid.uuid4().hex, scope_id, amount_microusd, actor, reason, now()))
            self.conn.execute("UPDATE execution_scopes SET limit_microusd=limit_microusd+? WHERE scope_id=?", (amount_microusd, scope_id))
            result = self.budget(scope_id)
            self._event("budget_granted", scope_id, request)
            return self._receipt(idempotency_key, request, "budget_grant", None, result)

    def retains_budget_limit(self, scope_id, original_limit):
        """A frozen limit may advance only through the existing explicit grants.

        Walk back from the actual ceiling, verifying each immutable grant's
        command receipt. This also handles authorizations frozen after an older
        grant, without adding that grant twice or rewriting the authorization.
        """
        scope = row(self.conn, "SELECT limit_microusd FROM execution_scopes WHERE scope_id=?", (scope_id,))
        if not scope or type(original_limit) is not int or original_limit < 0:
            return False
        limit = scope["limit_microusd"]
        if limit == original_limit:
            return True
        for grant in rows(self.conn, "SELECT * FROM execution_grants WHERE scope_id=? AND opening_json IS NULL ORDER BY rowid DESC", (scope_id,)):
            if limit <= original_limit:
                return False
            request = {"action": "grant", "scope_id": scope_id, "amount": grant["amount_microusd"],
                       "actor": grant["actor"], "reason": grant["reason"]}
            receipt = row(self.conn, "SELECT 1 FROM execution_commands WHERE kind='budget_grant' AND request_hash=? "
                          "AND json_extract(result_json,'$.scope_id')=? AND json_extract(result_json,'$.limit_microusd')=?",
                          (digest(request), scope_id, limit))
            if not receipt or grant["amount_microusd"] <= 0:
                return False
            limit -= grant["amount_microusd"]
            if limit == original_limit:
                return True
        return False

    def submit(self, command, *, idempotency_key, source="human", actor="user", budget_microusd=0, config=None, execution_id=None):
        self._amount(budget_microusd, zero=True)
        frozen = dict(config or {})
        frozen.setdefault("recovery_policy", DEFAULT_RECOVERY)
        if frozen.get('scientific_predecessor_execution_id') and not (frozen.get('research_route_continuation') or {}).get('scientific_revision'):
            raise RuntimeControlError('research_route_continuation_invalid', 'Scientific ancestry requires its explicit bound continuation')
        from ..policy import research_rounds
        if (command.get("kind") in LOCAL_KINDS - {"research_round_start"} and research_rounds.active_id(self.conn)
                and frozen.get("round_id") != research_rounds.active_id(self.conn)):
            raise RuntimeControlError("research_round_changed", "Local commands must retain the draft's explicit round binding")
        research_rounds.validate_submission(self.conn, command, frozen)
        core_completion=False
        if frozen.get('core_completion_authorization') is not None:
            from .correction import validate_core_completion_authorization
            validate_core_completion_authorization(self.conn,command,frozen,source=source)
            core_completion=True
        if frozen.get('core_review_completion_authorization') is not None:
            from .correction import validate_core_review_completion_authorization
            validate_core_review_completion_authorization(self.conn,command,frozen,source=source)
            core_completion=True
        request = {"command": command, "source": source, "actor": actor, "budget_microusd": budget_microusd, "config": frozen}
        with transaction(self.conn):
            old = self._command(idempotency_key, request)
            if old:
                return self.get_execution(old["execution_id"])
            from .batch import guard_submission
            guard_submission(self.conn, command, frozen, idempotency_key, budget_microusd)
            if frozen.get('reviewed_preparation_handoff') is not None:
                raise RuntimeControlError('legacy_continuation_retired', 'Legacy reviewed_preparation_handoff is retired in v2')
            if frozen.get('mainline_transition') is not None:
                raise RuntimeControlError('legacy_continuation_retired', 'Legacy mainline_transition is retired in v2')
            if frozen.get("source_selection_transition") is not None:
                raise RuntimeControlError('legacy_continuation_retired', 'Legacy source_selection_transition is retired in v2')
            if frozen.get('research_route_continuation') is not None:
                raise RuntimeControlError('legacy_continuation_retired', 'Legacy research_route_continuation is retired in v2')
            if frozen.get("unstarted_execution_replacement") is not None:
                raise RuntimeControlError('legacy_continuation_retired', 'Legacy unstarted_execution_replacement is retired in v2')
            if frozen.get('retained_billing_liabilities') is not None or (command.get('kind') == 'policy' and frozen.get('engineering_predecessor_execution_id')):
                from .operations import OperationService
                fresh_startup=(command.get('kind')=='topic_bootstrap' and source in {'human','cli'}
                    and frozen.get('round_id')==research_rounds.processing_scope(self.conn)
                    and frozen.get('processing_policy')==research_rounds.FRESH_PROCESSING)
                if frozen.get('retained_billing_liabilities') is not None and ((source not in {'human', 'cli'} and (source, actor) != ('system', 'policy-commander')) or command.get('kind') != 'policy' and not fresh_startup and not core_completion):
                    raise RuntimeControlError('retained_billing_continuation_invalid', 'Only explicit Policy, fresh startup or exactly authorized Core completion may retain the original rejection')
                liability = frozen.get('retained_billing_liabilities')
                covered = set()
                if isinstance(liability, dict):
                    covered = {op.get('operation_id') for op in (liability.get('operations') or ()) if isinstance(op, dict) and op.get('operation_id')}
                blockers = OperationService.unresolved_operations(self.conn, covered=covered, include_not_sent=True)
                budget = self.budget()
                if budget['blocked'] or (liability is not None and budget['available_microusd'] is None) or (budget['available_microusd'] is not None and budget['available_microusd'] < 0):
                    blockers.append({'code': 'budget_unavailable'})
                if blockers:
                    raise RuntimeControlError('retained_billing_continuation_blocked', canonical(blockers))
            if budget_microusd > 0 and not self.budget()["initialized"]:
                self.open_budget(budget_microusd, idempotency_key="opening:" + idempotency_key, actor=actor)
            identity = execution_id or "exec-" + uuid.uuid4().hex
            exec_profile = frozen.get("execution_profile") or "linear_fast"
            auth_scope = frozen.get("authorization_scope") or "full_research"
            self.conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,execution_id,command_id,origin) "
                              "VALUES(?,'execution','execution_root','execution','queued',?,?,0,?,?,?,?)",
                              (identity, canonical(command), digest(request), now(), identity, idempotency_key, source))
            self.conn.execute(
                "INSERT INTO execution_state(execution_id,source,actor,config_json,config_sha256,"
                "execution_profile,authorization_scope,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (identity, source, actor, canonical(frozen), digest(frozen), exec_profile, auth_scope, now()),
            )
            self.conn.execute("INSERT INTO execution_scopes VALUES(?,'topic','run',?,0)", ("run:" + identity, budget_microusd))
            receipt={"execution_id":identity,"job_id":identity}
            self._receipt(idempotency_key, request, "submit", identity, receipt)
            self._event("execution_submitted", identity, request)
            return self.get_execution(identity)

    def _resolve_job_branch_id(self, execution_id, job_id, operation=None):
        """Resolve a job (or its operation/ancestor chain) to a research_tree_branches.branch_id if bound."""
        candidates = []
        if job_id:
            candidates.append(job_id)
        if operation and operation.get("job_id") and operation["job_id"] not in candidates:
            candidates.append(operation["job_id"])
        if not candidates or not has_table(self.conn, "jobs"):
            return None
        has_ckpts = has_table(self.conn, "research_tree_checkpoints")
        has_branches = has_table(self.conn, "research_tree_branches")
        ckpt_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(research_tree_checkpoints)")} if has_ckpts else set()
        branch_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(research_tree_branches)")} if has_branches else set()
        job_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(jobs)")}
        has_parent = "parent_job_id" in job_cols
        has_bindings = "input_bindings_json" in job_cols

        seen = set()
        queue = list(candidates)
        while queue:
            curr = queue.pop(0)
            if not curr or curr in seen or curr == execution_id:
                continue
            seen.add(curr)
            select_cols = "job_id, payload" + (", parent_job_id" if has_parent else "") + (", input_bindings_json" if has_bindings else "")
            jrow = row(self.conn, f"SELECT {select_cols} FROM jobs WHERE job_id=?", (curr,))
            if not jrow:
                continue
            for raw_json in (jrow.get("payload"), jrow.get("input_bindings_json") if has_bindings else None):
                if not raw_json:
                    continue
                try:
                    data = json.loads(raw_json)
                except (TypeError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                if isinstance(data.get("branch_id"), str) and data["branch_id"]:
                    return data["branch_id"]
                ckpt_id = data.get("checkpoint_id")
                if ckpt_id and has_ckpts and "checkpoint_id" in ckpt_cols and "branch_id" in ckpt_cols:
                    found = row(self.conn, "SELECT branch_id FROM research_tree_checkpoints WHERE checkpoint_id=?", (ckpt_id,))
                    if found and found.get("branch_id"):
                        return found["branch_id"]
                decision = data.get("decision") if isinstance(data.get("decision"), dict) else {}
                for key in ("version_id", "target_version", "target_version_id", "plan_version_id"):
                    ver_id = data.get(key) or decision.get(key)
                    if isinstance(ver_id, str) and ver_id:
                        if has_ckpts and {"version_id", "branch_id"} <= ckpt_cols:
                            if "execution_id" in ckpt_cols:
                                found = row(
                                    self.conn,
                                    "SELECT branch_id FROM research_tree_checkpoints WHERE version_id=? AND execution_id=? ORDER BY rowid DESC LIMIT 1",
                                    (ver_id, execution_id),
                                )
                            else:
                                found = row(
                                    self.conn,
                                    "SELECT branch_id FROM research_tree_checkpoints WHERE version_id=? ORDER BY rowid DESC LIMIT 1",
                                    (ver_id,),
                                )
                            if found and found.get("branch_id"):
                                return found["branch_id"]
                        if has_branches and {"origin_version_id", "branch_id"} <= branch_cols:
                            if "execution_id" in branch_cols:
                                found = row(
                                    self.conn,
                                    "SELECT branch_id FROM research_tree_branches WHERE origin_version_id=? AND execution_id=? ORDER BY rowid DESC LIMIT 1",
                                    (ver_id, execution_id),
                                )
                            else:
                                found = row(
                                    self.conn,
                                    "SELECT branch_id FROM research_tree_branches WHERE origin_version_id=? ORDER BY rowid DESC LIMIT 1",
                                    (ver_id,),
                                )
                            if found and found.get("branch_id"):
                                return found["branch_id"]
            if has_table(self.conn, "research_versions") and has_ckpts and {"version_id", "branch_id"} <= ckpt_cols:
                rv = row(self.conn, "SELECT version_id FROM research_versions WHERE job_id=? ORDER BY rowid DESC LIMIT 1", (curr,))
                if rv:
                    found = row(
                        self.conn,
                        "SELECT branch_id FROM research_tree_checkpoints WHERE version_id=? ORDER BY rowid DESC LIMIT 1",
                        (rv["version_id"],),
                    )
                    if found and found.get("branch_id"):
                        return found["branch_id"]
            if has_parent and jrow.get("parent_job_id") and jrow["parent_job_id"] not in seen:
                queue.append(jrow["parent_job_id"])
        return None

    def _is_panel_resilience_superseded_unknown(self, operation: dict | None) -> bool:
        """Return True ONLY for a frozen-hold `outcome_unknown` on a `panel-resilience/v1` review/arbiter seat.

        Preserves zero blind resend and full frozen billing hold (`held_microusd == quote_microusd`),
        while preventing a single timed-out reviewer/arbiter seat from isolating the entire branch
        against independent standby failover or conservative author revision.
        """
        if not isinstance(operation, dict) or (operation.get("profile") or {}).get("effect_type"):
            return False
        role = ((operation.get("request") or {}).get("output_contract") or {}).get("role")
        if role not in {"research_reviewer", "research_arbiter"}:
            return False
        attempts = operation.get("attempts") or []
        unknown_attempts = [a for a in attempts if a.get("transport_status") == "outcome_unknown"]
        if not unknown_attempts:
            return False
        if any(
            a.get("billing_status") != "billing_unknown"
            or int(a.get("held_microusd") or 0) != int(a.get("quote_microusd") or 0)
            for a in unknown_attempts
        ):
            return False
        if not (has_table(self.conn, "research_review_attempts") and has_table(self.conn, "research_review_bundles")):
            return False
        job_id = operation.get("job_id")
        if not job_id:
            return False
        rec = row(
            self.conn,
            "SELECT a.status, b.policy_json FROM research_review_attempts a "
            "JOIN research_review_bundles b ON b.bundle_id=a.bundle_id WHERE a.job_id=? LIMIT 1",
            (job_id,),
        )
        if not rec or rec.get("status") != "unknown":
            return False
        try:
            policy = json.loads(rec.get("policy_json") or "{}")
        except (TypeError, ValueError):
            return False
        return policy.get("panel_resilience") == "panel-resilience/v1"

    def get_execution(self, execution_id, *, _job_rows=None):
        if not has_table(self.conn, "execution_state"):
            return None
        value = row(self.conn, "SELECT s.*,j.status,j.result,j.payload,j.started_at,j.finished_at FROM execution_state s "
                    "JOIN jobs j ON j.job_id=s.execution_id WHERE s.execution_id=?", (execution_id,))
        if value:
            value.update(job_id=execution_id, config=json.loads(value.pop("config_json")),
                         budget=self.budget("run:" + execution_id), inflight=self.inflight(execution_id))
            value["command"] = json.loads(value.pop("payload"))
            value["result"] = json.loads(value["result"]) if value["result"] else None
            value["priority"] = json.loads(value["priority_json"]) if value.get("priority_json") else {}
            value["branch_states"] = json.loads(value["branch_states_json"]) if value.get("branch_states_json") else {}
            owner = row(self.conn, "SELECT * FROM execution_owner WHERE singleton=1")
            value["worker"] = ({"epoch": owner["epoch"], "heartbeat_at": owner["heartbeat_at"],
                                "lease_expires_at": owner["expires_at"],
                                "lease_valid": bool(owner["owner_id"] and (owner["expires_at"] or 0) > self.clock())}
                               if owner and owner["epoch"] == value["owner_epoch"] else None)
            value["worker_acknowledged_revision"] = value["acknowledged_revision"]
            value["pending_control"] = (value["desired_control"]
                                        if value["acknowledged_revision"] < value["control_revision"] else None)
            value["blocking_reasons"] = []
            if value["desired_control"] != "run":
                value["blocking_reasons"].append({"code": "control_" + value["desired_control"], "scope": "execution"})
            if value["error"]:
                value["blocking_reasons"].append({"code": "execution_error", "message": value["error"], "scope": "execution"})
            blocked_branch_ids = set()
            branch_outcome_unknown = {}
            if has_table(self.conn, "execution_attempts"):
                seen_unknown_ops = set()
                for attempt in rows(
                    self.conn,
                    "SELECT operation_id, job_id, held_microusd, number FROM execution_attempts "
                    "WHERE execution_id=? AND transport_status='outcome_unknown' ORDER BY rowid",
                    (execution_id,),
                ):
                    op_id = attempt["operation_id"]
                    if op_id in seen_unknown_ops:
                        continue
                    from .operations import OperationService
                    from ..providers.resilience import retained_transport
                    op = OperationService(self.conn).get(op_id)
                    if not retained_transport(self.conn, op) and not self._is_panel_resilience_superseded_unknown(op):
                        seen_unknown_ops.add(op_id)
                        branch_id = self._resolve_job_branch_id(execution_id, attempt.get("job_id"), op)
                        if branch_id:
                            blocked_branch_ids.add(branch_id)
                            branch_outcome_unknown.setdefault(branch_id, []).append({
                                "operation_id": op_id,
                                "job_id": attempt.get("job_id"),
                                "attempt_number": attempt.get("number"),
                                "held_microusd": int(attempt.get("held_microusd") or 0),
                            })
                            value["blocking_reasons"].append({
                                "code": "outcome_unknown",
                                "operation_id": op_id,
                                "job_id": attempt.get("job_id"),
                                "branch_id": branch_id,
                                "scope": "branch",
                            })
                        else:
                            value["blocking_reasons"].append({
                                "code": "outcome_unknown",
                                "operation_id": op_id,
                                "scope": "dependency",
                            })
            value["blocked_branch_ids"] = sorted(blocked_branch_ids)
            value["branch_outcome_unknown"] = branch_outcome_unknown
            job_rows = _job_rows if _job_rows is not None else rows(self.conn,
                "SELECT job_id,parent_job_id,kind,phase,status,error FROM jobs WHERE execution_id=? AND job_id<>? ORDER BY rowid DESC LIMIT 101",
                (execution_id, execution_id))
            value["jobs"], value["jobs_truncated"] = job_rows[:100], len(job_rows) > 100
            resumable = (value["status"] in {"paused", "waiting", "queued"} or
                         (value["status"] == "running" and not (value["worker"] or {}).get("lease_valid")))
            value["available_actions"] = (["resume", "pause", "stop"] if resumable else
                                          ["pause", "stop"] if value["status"] in {"running", "draining"} else [])
            value["resume_channel"] = ("http_or_cli" if value["command"].get("kind") in
                {"policy", "research_review", "research_review_recovery"} else "cli")
        return value

    def executions(self):
        if not has_table(self.conn, "execution_state"):
            return []
        identities = [item['execution_id'] for item in rows(self.conn, 'SELECT execution_id FROM execution_state ORDER BY rowid')]
        grouped = {identity: [] for identity in identities}
        if grouped:
            for job in rows(self.conn, 'SELECT execution_id,job_id,parent_job_id,kind,phase,status,error FROM jobs ORDER BY rowid DESC'):
                identity = job.pop('execution_id')
                if identity in grouped and job['job_id'] != identity and len(grouped[identity]) < 101:
                    grouped[identity].append(job)
        return [self.get_execution(identity, _job_rows=grouped[identity]) for identity in identities]

    def snapshot(self):
        return {"schema_version": "execution-state/v1", "executions": self.executions(), "budget": self.budget()}

    def bind_job(self, job_id, execution_id, parent_job_id=None, action_budget_microusd=None):
        with transaction(self.conn):
            job = row(self.conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
            root = self.get_execution(execution_id)
            if not job or not root:
                raise FrameworkError("execution_job_missing", "A real job and execution root are required")
            if job["execution_id"] and job["execution_id"] != execution_id:
                raise FrameworkError("execution_job_conflict", "A job cannot be reassigned to another run")
            parent = row(self.conn, "SELECT * FROM jobs WHERE job_id=?", (parent_job_id,)) if parent_job_id else None
            if parent_job_id and (not parent or parent["execution_id"] != execution_id):
                raise FrameworkError("execution_parent_conflict", "Parent job belongs to another execution")
            if parent_job_id and job.get("parent_job_id") and job["parent_job_id"] not in {parent_job_id, execution_id}:
                raise FrameworkError("execution_parent_conflict", "An existing job parent cannot be reassigned")
            scope = job["action_scope_id"] or (parent["action_scope_id"] if parent else None) or "action:" + job_id
            limit = root["budget"]["limit_microusd"] if action_budget_microusd is None else action_budget_microusd
            self._amount(limit, zero=True)
            existing_scope = row(self.conn, "SELECT * FROM execution_scopes WHERE scope_id=?", (scope,))
            if existing_scope and action_budget_microusd is not None:
                granted = row(self.conn, "SELECT COALESCE(SUM(amount_microusd),0) AS amount FROM execution_grants "
                              "WHERE scope_id=? AND opening_json IS NULL", (scope,))["amount"]
                if existing_scope["limit_microusd"] - granted != limit:
                    raise FrameworkError("action_budget_conflict", "An already bound action cap cannot silently change")
            self.conn.execute("INSERT OR IGNORE INTO execution_scopes VALUES(?,?,'action',?,0)", (scope, "run:" + execution_id, limit))
            self.conn.execute("UPDATE jobs SET execution_id=?,parent_job_id=COALESCE(parent_job_id,?),action_scope_id=?,origin=COALESCE(origin,?) WHERE job_id=?",
                              (execution_id, parent_job_id or execution_id, scope, root["source"], job_id))
            if job.get("input_bindings_json") is None:
                # Only this uninterrupted, pure read phase shares scientific
                # proofs. Earlier job writes and later publication stay outside
                # it; no owner, control or budget decision is memoized.
                with read_scope(self.conn, stable_transaction=True):
                    bindings = self._job_bindings(job, parent, root["config"])
                self.conn.execute("UPDATE jobs SET input_bindings_json=? WHERE job_id=?", (canonical(bindings), job_id))
            return row(self.conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))

    def _job_bindings(self, job, parent, config):
        bindings = json.loads(parent["input_bindings_json"]) if parent and parent.get("input_bindings_json") else {}
        if config.get("round_id"):
            bindings.setdefault("round_id", config["round_id"])
        if not has_table(self.conn, "research_heads"):
            return bindings
        from ..research.service import ResearchService
        contract = ResearchService(self.conn).current_contract()
        if contract:
            bindings.setdefault("topic_contract_version", contract["version_id"])
        payload = json.loads(job["payload"])
        tree_config = config.get("research_tree") or {}
        dfs = (tree_config.get("protocol") == "priority-dfs/v1" and
               config.get("authorization_scope") in {"research_preparation", "research_plan"})
        versions = set(bindings.get("version_ids", []))
        qualified_parents = set()
        if isinstance(payload, dict):
            explicit = payload.get("scientific_inputs")
            if explicit:
                bindings.update({k: v for k, v in explicit.items() if v is not None})
                versions.update(explicit.get("version_ids", []))
            if dfs:
                qualified_parents.update(payload.get("dependency_version_ids", []))
                decision = payload.get("decision") or {}
                qualified_parents.update(decision.get("parent_versions", []))
                versions.update(qualified_parents)
                if decision.get("target_version"):
                    versions.add(decision["target_version"])
            for key in ("version_id", "method_version_id", "idea_version_id", "candidate_version_id", "target_version_id"):
                if payload.get(key) and (job["phase"] in {"p2", "p3", "research", "research_review"}
                        or job["kind"].startswith("research_") or (has_table(self.conn, "research_versions") and
                            row(self.conn, "SELECT 1 FROM research_versions WHERE version_id=?", (payload[key],)))):
                    versions.add(payload[key])
            if payload.get("bundle_id") and has_table(self.conn, "research_review_bundles"):
                bundle = row(self.conn, "SELECT binding_json FROM research_review_bundles WHERE bundle_id=?", (payload["bundle_id"],))
                if bundle:
                    versions.add(json.loads(bundle["binding_json"])["version_id"])
        if dfs:
            from ..policy import tree_store
            if not tree_store.tree_enabled(self.conn):
                raise RuntimeControlError("runtime_tree_uninitialized", "The frozen DFS execution requires its research tree")
            bindings.pop("selection_revision", None)
            if "active_path_revision" not in bindings:
                bindings["active_path_revision"] = tree_store.current_cursor(self.conn)["revision"]
            if qualified_parents:
                from ..research.service import ResearchService
                research = ResearchService(self.conn)
                reviews = bindings.setdefault("parent_review_bindings", {})
                decision = payload.get('decision') or {}
                # A portfolio review deliberately spans every reviewed direction,
                # including an ineligible one; only its deterministic frontier is
                # selectable. Other DFS parents must remain exactly qualified.
                portfolio_review = decision.get('action') in {"review_portfolio", "compare_candidates"}
                for identity in sorted(qualified_parents):
                    qualification = research.eligibility(identity)
                    kind = decision.get('artifact_kind') or payload.get('kind')
                    authority = tree_store.draft_authority(self.conn, kind, sorted(qualified_parents))
                    if authority:
                        bindings.setdefault('draft_parent_bindings', {})[identity] = research.get_version(identity)['content_hash']
                        continue
                    if decision.get("action") == "compare_candidates":
                        continue  # Comparison binds current Idea content, never prior scientific qualification.
                    if qualification["qualification"] != "eligible" and not portfolio_review:
                        raise RuntimeControlError("runtime_inputs_changed", "An exact parent is no longer qualified: " + identity)
                    reviews.setdefault(identity, {key: qualification[key] for key in
                        ("review_bundle_id", "binding_fingerprint")})
        elif job["phase"] == "p3" or "method" in job["kind"] or job["kind"] == "design":
            from ..research.service import ResearchService
            research = ResearchService(self.conn)
            bindings.setdefault("selection_revision", research.selection_revision())
            selected = research.current_selection()
            if selected:
                versions.add(selected["version_id"])
        if versions:
            bindings["version_ids"] = sorted(versions)
        return bindings

    def check_job_dependencies(self, job_id):
        """Validate frozen scientific reads in the same transaction as send permission."""
        with read_scope(self.conn, stable_transaction=True):
            return self._check_job_dependencies(job_id)

    def _admitted_revision_input(self, job_id, version, issues, bindings):
        """An unchanged admitted draft may be read for repair, never as a parent."""
        if not version:
            return False
        has_admissions = has_table(self.conn, 'policy_science_admissions')
        has_exec_cmds = has_table(self.conn, 'execution_commands')
        has_res_cmds = has_table(self.conn, 'research_commands')
        if not (has_admissions or has_exec_cmds or has_res_cmds):
            return False
        from ..research.service import ResearchService
        research = ResearchService(self.conn)
        identity = version['version_id']
        if (research.head(version['artifact_id']) or {}).get('version_id') != identity:
            return False
        ancestors = rows(self.conn, 'WITH RECURSIVE chain AS ('
            'SELECT job_id,parent_job_id,execution_id,kind,payload FROM jobs WHERE job_id=? UNION ALL '
            'SELECT j.job_id,j.parent_job_id,j.execution_id,j.kind,j.payload FROM jobs j '
            'JOIN chain c ON j.job_id=c.parent_job_id AND j.execution_id=c.execution_id) '
            "SELECT * FROM chain WHERE kind='policy_author_artifact'", (job_id,))
        for action in ancestors:
            decision = json.loads(action['payload']).get('decision') or {}
            if (decision.get('action') != 'author_artifact' or decision.get('target_version') != identity
                    or decision.get('expected_head') != identity or identity in decision.get('parent_versions', [])
                    or decision.get('contract_version') != bindings.get('topic_contract_version')
                    or decision.get('mandate_version') != bindings.get('mandate_version')):
                continue
            admission = None
            if has_exec_cmds:
                cmd = row(
                    self.conn,
                    "SELECT result_json FROM execution_commands WHERE kind IN ('science_admission','research_admission','research_request','research_response') "
                    "AND (idempotency_key=? OR json_extract(result_json,'$.job_id')=?) ORDER BY rowid DESC LIMIT 1",
                    (f"admission:{action['job_id']}", action['job_id']),
                )
                if cmd and cmd.get('result_json'):
                    admission = json.loads(cmd['result_json'])
            if admission is None and has_res_cmds:
                cmd = row(
                    self.conn,
                    "SELECT result_json FROM research_commands WHERE kind IN ('science_admission','research_admission','research_request','research_response') "
                    "AND (idempotency_key=? OR json_extract(result_json,'$.job_id')=?) ORDER BY rowid DESC LIMIT 1",
                    (f"admission:{action['job_id']}", action['job_id']),
                )
                if cmd and cmd.get('result_json'):
                    admission = json.loads(cmd['result_json'])
            if admission is None and has_admissions:
                saved = row(self.conn, 'SELECT data_json FROM policy_science_admissions WHERE job_id=?', (action['job_id'],))
                admission = json.loads(saved['data_json']) if saved else None
            admission = admission or {}
            if admission.get('decision') != {k:v for k,v in decision.items() if k != 'step_id'}:
                continue
            original = next((v for v in admission.get('input_snapshot', {}).get('versions', [])
                             if v.get('version_id') == identity), None)
            if (not original or original.get('eligibility', {}).get('qualification') != 'stale'
                    or original['eligibility'].get('blocking_reasons') != issues):
                continue
            try:
                if original['content'] == self._version_content(research, identity):
                    return True
            except FrameworkError:
                continue
        return False

    @staticmethod
    def _version_content(research, version_id, seen=None):
        seen = set() if seen is None else set(seen)
        if version_id in seen:
            raise FrameworkError("dependency_cycle", "Scientific content contains a dependency cycle")
        seen.add(version_id)
        version = research.get_version(version_id)
        if not version:
            raise FrameworkError("version_not_found", version_id)
        unordered = {"evidence_ids", "required_evidence", "mechanism_ids", "rq_ids", "baseline", "scope", "limitations"}
        def _norm(value, references, key="", *, strip=()):
            if isinstance(value, dict):
                return {name: _norm(child, references, name) for name, child in value.items() if name not in strip}
            if isinstance(value, (tuple, list)):
                projected = [_norm(child, references, key) for child in value]
                distinct = {digest(item): item for item in projected}
                return [distinct[k] for k in sorted(distinct)] if key in unordered else projected
            if isinstance(value, str):
                return references.get(value, value.strip())
            return value
        refs = {item["evidence_id"]: digest(_norm(item, {}, strip={"evidence_id", "paper_id", "section_id", "content_hash"})) for item in version["evidence"]}
        refs.update({item["id"]: digest(_norm(item["payload"], refs)) for item in version["materials"]})
        deps = [{"kind": item["kind"], "content": RuntimeService._version_content(research, item["version_id"], seen)} for item in version["dependencies"]]
        from ..policy import research_rounds
        vround = research_rounds.version_round(version)
        return {**({"round_id": vround} if vround else {}), "kind": version["kind"],
                "payload": _norm(version["payload"], refs, strip={"title"}),
                "evidence": sorted({refs[item["evidence_id"]] for item in version["evidence"]}),
                "materials": sorted(refs[item["id"]] for item in version["materials"]),
                "dependencies": sorted(deps, key=digest),
                "requirements": [_norm(item, refs, strip={"requirement_id", "source_ref"}) for item in version["requirements"]]}

    def _check_job_dependencies(self, job_id):
        from .context import current_context
        context = current_context(self.conn)
        for check in (context or {}).get("effect_preconditions", ()):
            check()
        job = row(self.conn, "SELECT input_bindings_json,execution_id FROM jobs WHERE job_id=?", (job_id,))
        if not job:
            raise RuntimeControlError("execution_job_missing", job_id)
        if job["input_bindings_json"] is None:
            raise RuntimeControlError("execution_input_binding_missing", "Job scientific input binding was not frozen")
        root = row(self.conn, 'SELECT payload FROM jobs WHERE job_id=?', (job['execution_id'],)) if job['execution_id'] else None
        if root and json.loads(root['payload']).get('kind') == 'operation_reconciliation':
            raise RuntimeControlError('runtime_recovery_only', 'Saved-response reconciliation cannot dispatch a new model or external effect')
        bindings = json.loads(job["input_bindings_json"] or "{}")
        from ..policy import research_rounds
        if research_rounds.active_id(self.conn) and bindings.get("round_id") != research_rounds.active_id(self.conn):
            raise RuntimeControlError("research_round_inactive", "The job belongs to a historical research round")
        if not bindings:
            return
        from ..research.service import ResearchService
        research = ResearchService(self.conn)
        for evidence_id, fingerprint in bindings.get("evidence_bindings", {}).items():
            try:
                current = research._evidence(evidence_id)["content_hash"]
            except FrameworkError as error:
                raise RuntimeControlError("runtime_inputs_changed", "Bound evidence is no longer admissible: " + evidence_id) from error
            if current != fingerprint:
                raise RuntimeControlError("runtime_inputs_changed", "Bound evidence changed before dispatch: " + evidence_id)
        if bindings.get("mandate_version"):
            mandate = None
            if has_table(self.conn, "research_commands"):
                cmd = row(
                    self.conn,
                    "SELECT result_json FROM research_commands WHERE kind='research_mandate' "
                    "AND (idempotency_key=? OR json_extract(result_json,'$.version_id')=? OR json_extract(result_json,'$.mandate_version')=?) "
                    "ORDER BY rowid DESC LIMIT 1",
                    (f"mandate:{bindings['mandate_version']}", bindings["mandate_version"], bindings["mandate_version"]),
                )
                if cmd and cmd.get("result_json"):
                    mandate = json.loads(cmd["result_json"])
            if mandate is None and has_table(self.conn, "policy_science_mandates"):
                from ..experiments.responsibility import read_mandate
                mandate = read_mandate(self.conn)
            if not mandate or (mandate.get("version_id") or mandate.get("mandate_version")) != bindings["mandate_version"]:
                raise RuntimeControlError("runtime_inputs_changed", "Research authorization changed before dispatch")
        if ("topic_contract_version" in bindings and
                (research.current_contract() or {}).get("version_id") != bindings["topic_contract_version"]):
            # A prepared fresh startup may retain its frozen predecessor as an
            # intake guard; it is not scientific input to the new planner.
            scope = bindings.get('round_id')
            original = research_rounds.get(self.conn,scope) if scope else None
            config_row = row(self.conn,'SELECT config_json FROM execution_state WHERE execution_id=?',(job['execution_id'],))
            config = json.loads(config_row['config_json']) if config_row else {}
            published = research_rounds.contract_binding(self.conn,scope) if scope else None
            initialization_guard = (root and json.loads(root['payload']).get('kind')=='topic_bootstrap'
                and original and original.get('processing_policy')==research_rounds.FRESH_PROCESSING
                and scope==research_rounds.active_id(self.conn)==config.get('round_id')
                and config.get('processing_policy')==research_rounds.FRESH_PROCESSING
                and original['topic_contract_version']==bindings['topic_contract_version']
                and set(bindings)<={'round_id','topic_contract_version','active_path_revision'}
                and (published is None or published['execution_id']==job['execution_id']))
            if not initialization_guard:
                raise RuntimeControlError("runtime_inputs_changed", "Research contract changed before dispatch")
        if "selection_revision" in bindings and research.selection_revision() != bindings["selection_revision"]:
            raise RuntimeControlError("runtime_inputs_changed", "Research selection changed before dispatch")
        if "active_path_revision" in bindings:
            from ..policy import tree_store
            if (not tree_store.tree_enabled(self.conn) or
                    tree_store.current_cursor(self.conn)["revision"] != bindings["active_path_revision"]):
                raise RuntimeControlError("runtime_inputs_changed", "The active research path changed before dispatch")
        for identity in bindings.get("version_ids", []):
            version = research.get_version(identity)
            issues = research._version_issues(version) if version else []
            if not version or issues and not self._admitted_revision_input(job_id, version, issues, bindings):
                raise RuntimeControlError("runtime_inputs_changed", "Scientific input is no longer current: " + identity)
        for identity, expected in bindings.get('draft_parent_bindings', {}).items():
            from ..policy.tree_store import closing
            receipt = closing(self.conn, execution_id=job['execution_id'])
            parent = research.get_version(identity)
            if not receipt or receipt['execution_id'] != job['execution_id'] or not parent or parent['content_hash'] != expected:
                raise RuntimeControlError('runtime_inputs_changed', 'The closing draft dependency changed')
        for identity, expected in bindings.get("parent_review_bindings", {}).items():
            qualification = research.eligibility(identity)
            if (qualification["qualification"] != "eligible" or
                    any(qualification.get(key) != value for key, value in expected.items())):
                raise RuntimeControlError("runtime_inputs_changed", "An exact parent's independent Review changed: " + identity)
        if job.get("execution_id"):
            branch_id = self._resolve_job_branch_id(job["execution_id"], job_id)
            if branch_id:
                exec_state = self.get_execution(job["execution_id"])
                if exec_state and branch_id in exec_state.get("blocked_branch_ids", ()):
                    raise RuntimeControlError(
                        "outcome_unknown",
                        f"Branch {branch_id} is isolated due to an unresolved outcome_unknown operation",
                    )

    def check_budget(self, execution_id, action_scope_id, quote_microusd):
        self._amount(quote_microusd, zero=True)
        for scope in ("topic", "run:" + execution_id, action_scope_id):
            value = self.budget(scope)
            if not value["initialized"]:
                raise RuntimeControlError("budget_scope_missing", scope)
            if value["blocked"] or value["available_microusd"] < quote_microusd:
                raise RuntimeControlError("budget_exceeded", "Insufficient reservation in " + scope)

    def inflight(self, execution_id):
        if not has_table(self.conn, "execution_attempts"):
            return 0
        return row(self.conn, "SELECT COUNT(*) AS n FROM execution_attempts WHERE execution_id=? AND transport_status='dispatching'", (execution_id,))["n"]

    def control(self, execution_id, action, *, expected_control_revision, idempotency_key, reason=""):
        request = {"execution_id": execution_id, "action": action, "expected_control_revision": expected_control_revision, "reason": reason}
        with transaction(self.conn):
            old = self._command(idempotency_key, request)
            if old:
                return old
            current = self.get_execution(execution_id)
            if not current:
                raise FrameworkError("execution_missing", execution_id)
            if action == "resume":
                from ..policy.research_rounds import require_active_execution
                require_active_execution(self.conn, current)
            if action not in {"pause", "resume", "stop"}:
                raise FrameworkError("invalid_control", action)
            if current["control_revision"] != expected_control_revision:
                raise FrameworkError("conflict", "Execution control changed")
            if current["status"] in TERMINAL:
                raise FrameworkError("execution_terminal", "A completed or stopped execution cannot resume")
            if action == "resume" and "resume" not in current["available_actions"]:
                raise FrameworkError("invalid_control", "Only paused, queued or abandoned execution can resume")
            revision = current["control_revision"] + 1
            desired = "run" if action == "resume" else action
            self.conn.execute("UPDATE execution_state SET desired_control=?,control_revision=? WHERE execution_id=?", (desired, revision, execution_id))
            status = "queued" if action == "resume" else "draining"
            self.conn.execute("UPDATE jobs SET status=? WHERE job_id=?", (status, execution_id))
            self.conn.execute("INSERT INTO execution_control_events(execution_id,revision,action,reason,created_at) VALUES(?,?,?,?,?)",
                              (execution_id, revision, action, reason, now()))
            if action != "resume":
                self.acknowledge(execution_id)
            result = {"execution_id": execution_id, "command_id": idempotency_key, "requested_action": action,
                      "control_revision": revision, "status": "accepted", "effective_state": self.get_execution(execution_id)["status"]}
            return self._receipt(idempotency_key, request, "control", execution_id, result)

    def acknowledge(self, execution_id):
        with transaction(self.conn):
            value = self.get_execution(execution_id)
            if value and value["status"] not in TERMINAL and value["desired_control"] in {"pause", "stop"} and not self.inflight(execution_id):
                state = "paused" if value["desired_control"] == "pause" else "stopped"
                self.conn.execute("UPDATE jobs SET status=?,finished_at=? WHERE job_id=?", (state, now() if state == "stopped" else None, execution_id))
                self.conn.execute("UPDATE execution_state SET acknowledged_revision=control_revision WHERE execution_id=?", (execution_id,))
                self._suspend_jobs(execution_id, "execution_" + state)
                if state == "stopped":
                    self.conn.execute("UPDATE jobs SET status='cancelled',finished_at=? WHERE execution_id=? AND job_id<>? AND status='queued'",
                                      (now(), execution_id, execution_id))

    def _suspend_jobs(self, execution_id, reason, *, root_job_id=None):
        """Close only active execution projections; scientific and call facts stay intact."""
        if root_job_id:
            active = rows(self.conn, 'WITH RECURSIVE branch(job_id) AS (SELECT ? UNION '
                'SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) '
                "SELECT job_id,status FROM jobs WHERE execution_id=? AND job_id IN (SELECT job_id FROM branch) "
                "AND status IN ('running','reserved','queued')", (root_job_id, execution_id))
        else:
            active = rows(self.conn, "SELECT job_id,status FROM jobs WHERE execution_id=? AND job_id<>? "
                          "AND status IN ('running','reserved')", (execution_id, execution_id))
        for job in active:
            self._event("execution_job_interrupted", job["job_id"],
                        {"execution_id": execution_id, "previous_status": job["status"], "status": "blocked", "reason": reason})
            self.conn.execute("UPDATE jobs SET status='blocked',error=COALESCE(error,?),finished_at=? WHERE job_id=?",
                              (reason, now(), job["job_id"]))

    def claim_owner(self, owner_id, *, ttl_seconds=120):
        with transaction(self.conn):
            old = row(self.conn, "SELECT * FROM execution_owner WHERE singleton=1")
            stamp = self.clock()
            if old and old["owner_id"] and old["owner_id"] != owner_id and old["expires_at"] > stamp:
                raise RuntimeControlError("runtime_owned", "Another coordinator owns this topic")
            epoch = (old["epoch"] if old else 0) + 1
            self.conn.execute("INSERT INTO execution_owner VALUES(1,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET "
                              "owner_id=excluded.owner_id,epoch=excluded.epoch,expires_at=excluded.expires_at,heartbeat_at=excluded.heartbeat_at",
                              (owner_id, epoch, stamp + ttl_seconds, stamp))
            return {"owner_id": owner_id, "epoch": epoch}

    def heartbeat(self, owner_token, *, ttl_seconds=120):
        with transaction(self.conn):
            stamp = self.clock()
            count = self.conn.execute("UPDATE execution_owner SET expires_at=?,heartbeat_at=? WHERE singleton=1 AND owner_id=? AND epoch=? AND expires_at>?",
                                      (stamp + ttl_seconds, stamp, owner_token["owner_id"], owner_token["epoch"], stamp)).rowcount
            if count != 1:
                raise RuntimeControlError("runtime_lease_lost", "Coordinator lease expired or was replaced")

    def release(self, owner_token):
        with transaction(self.conn):
            self.conn.execute("UPDATE execution_owner SET owner_id=NULL,expires_at=NULL WHERE singleton=1 AND owner_id=? AND epoch=?",
                              (owner_token["owner_id"], owner_token["epoch"]))

    def assert_dispatch(self, execution_id, owner_token, expected_control_revision=None):
        from .context import current_context
        context = current_context(self.conn)
        if context and context.get("selection_maintenance"):
            raise RuntimeControlError("runtime_maintenance_only", "Selection maintenance cannot dispatch model or tool operations")
        return self._assert_execution_authority(execution_id, owner_token, expected_control_revision)

    def _assert_execution_authority(self, execution_id, owner_token, expected_control_revision=None):
        """Owner/control fence shared by dispatch and the narrow local maintenance lane."""
        value = self.get_execution(execution_id)
        if not value:
            raise RuntimeControlError("execution_missing", execution_id)
        from .batch import guard_execution
        guard_execution(self.conn, value)
        from ..policy.research_rounds import require_active_execution
        require_active_execution(self.conn, value)
        if value["config"].get("mode") == "local":
            raise RuntimeControlError("runtime_local_only", "Local research commands have no provider dispatch authority")
        if value["desired_control"] != "run" or value["status"] in TERMINAL | {"paused", "draining"}:
            raise RuntimeControlError("runtime_stopped" if value["desired_control"] == "stop" else "runtime_paused", "Execution does not permit dispatch or publication")
        if value.get("tree_status") == "draining_backtrack":
            raise RuntimeControlError("runtime_branch_draining", "Execution is draining in-flight tasks before switching branches")
        if expected_control_revision is not None and value["control_revision"] != expected_control_revision:
            raise RuntimeControlError("runtime_control_changed", "Execution control changed after this work was claimed")
        owner = row(self.conn, "SELECT * FROM execution_owner WHERE singleton=1")
        if not owner_token or not owner or owner["owner_id"] != owner_token["owner_id"] or owner["epoch"] != owner_token["epoch"] or (owner["expires_at"] or 0) <= self.clock():
            raise RuntimeControlError("runtime_lease_lost", "A current topic execution owner is required")
        return value

    def assert_local_publish(self, execution_id, control_revision):
        value = self.get_execution(execution_id)
        if (not value or value["source"] not in {"human", "cli"} or value["config"].get("mode") != "local"
                or value["command"].get("kind") not in LOCAL_KINDS or value["budget"]["limit_microusd"] != 0):
            raise RuntimeControlError("runtime_local_only", "This is not an authorized local research command")
        if value["command"].get("kind") != "research_round_start":
            from ..policy.research_rounds import require_active_execution
            require_active_execution(self.conn, value)
        if value["desired_control"] != "run" or value["status"] in TERMINAL | {"paused", "draining"}:
            raise RuntimeControlError("runtime_paused", "Local command was cancelled or completed")
        if value["control_revision"] != control_revision:
            raise RuntimeControlError("runtime_control_changed", "Local command control changed")
        return value

    def supersession(self, job_id):
        """Durable branch retirement, independent of mutable job status/leases."""
        saved = row(self.conn, "SELECT e.payload FROM events e, json_each(e.payload,'$.jobs') j "
                    "WHERE e.paper_id='execution' AND e.kind='scientific_work_superseded' "
                    "AND j.value=? ORDER BY e.rowid DESC LIMIT 1", (job_id,))
        if not saved:
            return None
        retired = json.loads(saved['payload'])
        # Native explicit technical recovery may reactivate this exact branch.
        # A mutable status, elapsed time or another run cannot revoke retirement.
        for item in rows(self.conn, "SELECT result_json FROM execution_commands WHERE execution_id=? "
                "AND kind='policy_technical_recovery' ORDER BY rowid DESC", (retired['execution_id'],)):
            recovery = json.loads(item['result_json'] or '{}')
            if (recovery.get('status') == 'recovered_paused'
                    and recovery.get('control_revision', -1) > retired['control_revision']
                    and any(j['job_id'] == job_id for j in recovery.get('prior_failure', {}).get('jobs', []))):
                return None
        return retired

    def assert_job_dispatchable(self, job_id):
        if self.supersession(job_id):
            raise RuntimeControlError('execution_job_superseded', 'Retired work cannot dispatch again; retain its original receipts')

    def supersede_scientific_work(self, job_id, owner_token, control_revision, *, reason=None):
        """Close obsolete work at a safe boundary; never publish science or release holds."""
        from .operations import OperationService
        with transaction(self.conn):
            job = row(self.conn, "SELECT execution_id FROM jobs WHERE job_id=?", (job_id,))
            if not job:
                raise RuntimeControlError("execution_job_missing", job_id)
            self.assert_dispatch(job["execution_id"], owner_token, control_revision)
            prior = self.supersession(job_id)
            if prior:
                return prior
            descendants = rows(self.conn, "WITH RECURSIVE branch(job_id) AS (SELECT job_id FROM jobs WHERE job_id=? "
                               "UNION ALL SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) "
                               "SELECT j.job_id,j.execution_id,j.status,j.error,j.finished_at FROM jobs j JOIN branch b ON b.job_id=j.job_id", (job_id,))
            if any(item["execution_id"] != job["execution_id"] for item in descendants):
                raise RuntimeControlError("execution_job_mismatch", "Superseded work crosses execution ownership")
            operations = OperationService(self.conn)
            for child in descendants:
                refs = rows(self.conn, "SELECT operation_id FROM execution_operations WHERE job_id=?", (child["job_id"],)) if has_table(self.conn, "execution_operations") else []
                for ref in refs:
                    operation = operations.get(ref["operation_id"])
                    if operation["transport_status"] in {"dispatching", "outcome_unknown"} and not operation.get("raw"):
                        if operation["transport_status"] == "outcome_unknown" and self._is_panel_resilience_superseded_unknown(operation):
                            continue
                        raise RuntimeControlError("outcome_unknown", "Resolve the original operation before superseding its dependent work")
            for child in descendants:
                if child["status"] not in {"done", "partial", "failed", "completed", "stopped"}:
                    self.conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE job_id=?",
                                      (reason or "runtime_inputs_changed: obsolete scientific inputs; reobserve", now(), child["job_id"]))
            receipt = {"job_id": job_id, "execution_id": job["execution_id"], "jobs": [item["job_id"] for item in descendants],
                       "prior_jobs": [{key: child[key] for key in ("job_id", "status", "error", "finished_at")}
                                      for child in descendants],
                       "control_revision": control_revision, "holds_released": False, "next_action": "reobserve",
                       **({"reason": reason} if reason else {})}
            self._event("scientific_work_superseded", job_id, receipt)
            return receipt

    def start_local(self, execution_id):
        with transaction(self.conn):
            value = self.get_execution(execution_id)
            self.assert_local_publish(execution_id, value["control_revision"] if value else None)
            self.conn.execute("UPDATE jobs SET status='running',started_at=COALESCE(started_at,?) WHERE job_id=?", (now(), execution_id))
            return self.get_execution(execution_id)

    def _unsuspend_waiting_jobs(self, execution_id):
        """Restore non-unknown child jobs suspended solely by finish(status='waiting')."""
        if not has_table(self.conn, "jobs"):
            return
        candidates = rows(
            self.conn,
            "SELECT job_id FROM jobs WHERE execution_id=? AND job_id<>? AND status='blocked' AND error='execution_waiting'",
            (execution_id, execution_id),
        )
        has_attempts = has_table(self.conn, "execution_attempts")
        has_calls = has_table(self.conn, "calls")
        for item in candidates:
            jid = item["job_id"]
            if has_attempts and row(
                self.conn,
                "SELECT 1 FROM execution_attempts WHERE job_id=? AND transport_status IN ('outcome_unknown','dispatching') LIMIT 1",
                (jid,),
            ):
                continue
            if has_calls and row(
                self.conn,
                "SELECT 1 FROM calls WHERE job_id=? AND phase IN ('unknown','dispatching','received_raw') LIMIT 1",
                (jid,),
            ):
                continue
            self.conn.execute(
                "UPDATE jobs SET status='queued', error=NULL, finished_at=NULL WHERE job_id=? AND status='blocked'",
                (jid,),
            )

    def update_tree_cursor(
        self,
        execution_id: str,
        *,
        active_branch_id: str | None = ...,
        active_checkpoint_id: str | None = ...,
        tree_status: str | None = None,
        branch_count: int | None = None,
        backtrack_depth: int | None = None,
        priority: dict | None = None,
        branch_states: dict | None = None,
        execution_profile: str | None = None,
        authorization_scope: str | None = None,
    ) -> dict:
        """Update execution_state tree cursor projection columns atomically."""
        with transaction(self.conn):
            current = self.get_execution(execution_id)
            if not current:
                raise RuntimeControlError("execution_missing", execution_id)
            exec_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(execution_state)")}
            if "tree_status" not in exec_cols:
                initialize(self.conn)
            updates = ["state_seq=COALESCE(state_seq,0)+1"]
            args = []
            if active_branch_id is not ...:
                updates.append("active_branch_id=?")
                args.append(active_branch_id)
            if active_checkpoint_id is not ...:
                updates.append("active_checkpoint_id=?")
                args.append(active_checkpoint_id)
            if tree_status is not None:
                updates.append("tree_status=?")
                args.append(tree_status)
            if branch_count is not None:
                updates.append("branch_count=?")
                args.append(int(branch_count))
            if backtrack_depth is not None:
                updates.append("backtrack_depth=?")
                args.append(int(backtrack_depth))
            if priority is not None:
                updates.append("priority_json=?")
                args.append(canonical(priority))
            if branch_states is not None:
                updates.append("branch_states_json=?")
                args.append(canonical(branch_states))
            if execution_profile is not None:
                updates.append("execution_profile=?")
                args.append(execution_profile)
            if authorization_scope is not None:
                updates.append("authorization_scope=?")
                args.append(authorization_scope)
            args.append(execution_id)
            self.conn.execute(f"UPDATE execution_state SET {', '.join(updates)} WHERE execution_id=?", tuple(args))
            return self.get_execution(execution_id)

    def begin_branch_drain(self, execution_id: str) -> dict:
        """Set tree_status='draining_backtrack' without setting jobs.status='draining'."""
        with transaction(self.conn):
            current = self.get_execution(execution_id)
            if not current:
                raise RuntimeControlError("execution_missing", execution_id)
            if current["status"] in TERMINAL:
                raise RuntimeControlError("execution_terminal", "Terminal execution cannot drain branches")
            if current["desired_control"] != "run":
                raise RuntimeControlError(
                    "runtime_stopped" if current["desired_control"] == "stop" else "runtime_paused",
                    "Branch drain requires desired_control='run'",
                )
            exec_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(execution_state)")}
            if "tree_status" not in exec_cols:
                initialize(self.conn)
            self.conn.execute(
                "UPDATE execution_state SET tree_status='draining_backtrack', state_seq=COALESCE(state_seq,0)+1 "
                "WHERE execution_id=?",
                (execution_id,),
            )
            return self.get_execution(execution_id)

    def finish_branch_drain(
        self,
        execution_id: str,
        *,
        branch_id: str | None = ...,
        checkpoint_id: str | None = ...,
        tree_status: str = "active",
        branch_count: int | None = None,
        backtrack_depth: int | None = None,
        priority: dict | None = None,
        branch_states: dict | None = None,
    ) -> dict:
        """Complete branch drain after inflight == 0 and update cursor projection."""
        with transaction(self.conn):
            current = self.get_execution(execution_id)
            if not current:
                raise RuntimeControlError("execution_missing", execution_id)
            if self.inflight(execution_id) != 0:
                raise RuntimeControlError("runtime_not_quiescent", "In-flight operations must drain before finishing branch switch")
            return self.update_tree_cursor(
                execution_id,
                active_branch_id=branch_id,
                active_checkpoint_id=checkpoint_id,
                tree_status=tree_status,
                branch_count=branch_count,
                backtrack_depth=backtrack_depth,
                priority=priority,
                branch_states=branch_states,
            )

    def start(self, execution_id, owner_token):
        with transaction(self.conn):
            value = self.assert_dispatch(execution_id, owner_token)
            queued = rows(self.conn, "SELECT s.execution_id,s.config_json FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id "
                          "WHERE j.status='queued' AND s.desired_control='run' ORDER BY j.rowid")
            first = next((item for item in queued if json.loads(item["config_json"]).get("mode") != "local"), None)
            if first and first["execution_id"] != execution_id:
                raise RuntimeControlError("runtime_owned", "Earlier queued execution must run or be stopped first: " + first["execution_id"])
            if value["status"] == "waiting":
                self._unsuspend_waiting_jobs(execution_id)
            self.conn.execute("UPDATE jobs SET status='running',started_at=COALESCE(started_at,?) WHERE job_id=?", (now(), execution_id))
            exec_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(execution_state)")}
            if "tree_status" in exec_cols:
                self.conn.execute(
                    "UPDATE execution_state SET owner_epoch=?,acknowledged_revision=control_revision,"
                    "tree_status=CASE WHEN tree_status IN ('waiting_design','waiting_downstream') THEN 'active' ELSE tree_status END,"
                    "state_seq=CASE WHEN tree_status IN ('waiting_design','waiting_downstream') THEN COALESCE(state_seq,0)+1 ELSE COALESCE(state_seq,0) END "
                    "WHERE execution_id=?",
                    (owner_token["epoch"], execution_id),
                )
            else:
                self.conn.execute("UPDATE execution_state SET owner_epoch=?,acknowledged_revision=control_revision WHERE execution_id=?", (owner_token["epoch"], execution_id))
            return self.get_execution(execution_id)

    def wakeup_execution(self, execution_id: str, *, owner_id: str, ttl_seconds: int = 120) -> dict:
        """Re-claim lease, reconcile abandoned sends (never resending outcome_unknown), and resume waiting execution."""
        from .context import current_context, database_path, inherited_execution_context
        current = self.get_execution(execution_id)
        if not current:
            raise RuntimeControlError("execution_missing", execution_id)
        if current["status"] in TERMINAL:
            raise RuntimeControlError("execution_terminal", "A terminal execution cannot be woken up")
        if current["desired_control"] != "run":
            raise RuntimeControlError(
                "runtime_stopped" if current["desired_control"] == "stop" else "runtime_paused",
                "Paused or stopped execution cannot wake up",
            )
        owner_token = self.claim_owner(owner_id, ttl_seconds=ttl_seconds)
        try:
            ctx = current_context(self.conn)
            if ctx is None:
                snap = {
                    "database": database_path(self.conn),
                    "execution_id": execution_id,
                    "owner_token": owner_token,
                    "control_revision": current["control_revision"],
                }
                with inherited_execution_context(snap):
                    self.reconcile(execution_id)
            else:
                self.reconcile(execution_id)
            with transaction(self.conn):
                self._unsuspend_waiting_jobs(execution_id)
                refreshed = self.start(execution_id, owner_token)
                if current["status"] == "waiting":
                    self.conn.execute(
                        "UPDATE execution_state SET error=CASE WHEN error='infra_circuit_open' THEN error ELSE NULL END "
                        "WHERE execution_id=?",
                        (execution_id,),
                    )
                    refreshed = self.get_execution(execution_id)
                self._event("execution_woken", execution_id, {"owner_id": owner_id, "epoch": owner_token["epoch"]})
            return {**refreshed, "owner_token": owner_token}
        except BaseException:
            self.release(owner_token)
            raise

    def finish(self, execution_id, status="completed", result=None, error=None):
        from .context import current_context
        with transaction(self.conn):
            value = self.get_execution(execution_id)
            if not value or value["status"] in TERMINAL:
                return value
            context = current_context(self.conn)
            if value["status"] in {"running", "draining"} and not (context and context["execution_id"] == execution_id):
                raise RuntimeControlError("runtime_lease_lost", "Only the active execution owner can finish running work")
            if context and context["execution_id"] == execution_id and not context.get("local"):
                token = context["owner_token"]
                owner = row(self.conn, "SELECT * FROM execution_owner WHERE singleton=1")
                if (not owner or owner["owner_id"] != token["owner_id"] or owner["epoch"] != token["epoch"]
                        or (owner["expires_at"] or 0) <= self.clock()):
                    self._event("late_execution_finish", execution_id, {"requested_status": status, "error": str(error) if error else None})
                    # An expired owner cannot publish success or renew itself.
                    # It may close its own operational projection if neither
                    # ownership nor control has changed. Preserve all attempts
                    # and receipts for the original execution's normal resume.
                    if (not owner or owner['owner_id'] != token['owner_id'] or owner['epoch'] != token['epoch']
                            or context['control_revision'] != value['control_revision'] or value['desired_control'] != 'run'):
                        return value
                    status = 'waiting'
                    error = RuntimeControlError('runtime_lease_lost', 'Coordinator lease expired; resume the original saved execution')
                    result = {'status': 'waiting', 'error_code': 'runtime_lease_lost',
                              'next_action': 'resume_original_execution', 'scientific_acceptance': False}
                if value["desired_control"] == "run" and context["control_revision"] != value["control_revision"]:
                    self._event("late_execution_finish", execution_id, {"requested_status": status, "reason": "control_revision_changed"})
                    return value
            if context and context.get("local") and value["desired_control"] == "run":
                self.assert_local_publish(execution_id, context["control_revision"])
            if value["desired_control"] != "run":
                self.acknowledge(execution_id)
                return self.get_execution(execution_id)
            self.conn.execute("UPDATE jobs SET status=?,result=?,error=?,finished_at=? WHERE job_id=?",
                              (status, canonical(result) if result is not None else None, str(error) if error else None,
                               now() if status in TERMINAL else None, execution_id))
            self.conn.execute("UPDATE execution_state SET error=? WHERE execution_id=?", (str(error) if error else None, execution_id))
            if status in {"waiting", "paused", "failed"}:
                self._suspend_jobs(execution_id, getattr(error, "code", None) or "execution_" + status)
            if error:
                self._event("execution_failure", execution_id, {"error": str(error), "code": getattr(error, "code", "execution_failed")})
            return self.get_execution(execution_id)

    def assert_publish(self, job_id, owner_token=None, expected_control_revision=None):
        from .context import current_context
        job = row(self.conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
        if not job:
            raise RuntimeControlError("execution_job_missing", job_id)
        context = current_context(self.conn)
        if context and context.get("selection_maintenance"):
            from .context import validate_selection_maintenance
            binding = validate_selection_maintenance(self.conn, context["selection_maintenance"]["job_id"])
            if job_id != binding["job_id"]:
                raise RuntimeControlError("runtime_maintenance_only", "Only the audited selection job may publish in this boundary")
            if owner_token is not None and owner_token != context["owner_token"]:
                raise RuntimeControlError("runtime_lease_lost", "Publication owner differs from the maintenance owner")
            if expected_control_revision is not None and expected_control_revision != context["control_revision"]:
                raise RuntimeControlError("runtime_control_changed", "Publication control differs from the maintenance revision")
            return binding
        if not job.get("execution_id"):
            return  # Unbound historical/local R1 facts do not acquire live authority.
        if context and context.get("local") and context["execution_id"] == job["execution_id"]:
            return self.assert_local_publish(job["execution_id"], context["control_revision"])
        token = owner_token or (context or {}).get("owner_token")
        revision = expected_control_revision if expected_control_revision is not None else (context or {}).get("control_revision")
        return self.assert_dispatch(job["execution_id"], token, revision)

    def assert_quiescent(self, version_ids=()):
        from .context import current_context, validate_selection_maintenance
        states = self.executions()
        context = current_context(self.conn)
        current = self.get_execution(context["execution_id"]) if context else None
        kind = (current or {}).get("command", {}).get("kind", "")
        own = context["execution_id"] if context and kind in {"rollback", "restore", "research_rollback", "research_restore", "research_contract", "research_policy_change", "experiment_authorize", "research_round_start"} else None
        maintenance = None
        if context and context.get("selection_maintenance"):
            maintenance = validate_selection_maintenance(self.conn, context["selection_maintenance"]["job_id"])
            own = context["execution_id"]
        relevant = []
        for value in states:
            if value["execution_id"] == own or value["status"] in TERMINAL:
                continue
            command = value["command"]
            review_target = (command.get("request") or {}).get("version_id")
            # An isolated review cannot publish heads or select another candidate.
            # General runners may dispatch downstream work, so remain conservative.
            if (version_ids and command.get("kind") == "research_review" and review_target
                    and review_target not in version_ids):
                continue
            relevant.append(value)
        active = [value for value in relevant if value["inflight"] or
                  (value["desired_control"] == "run" and value["status"] == "running")]
        if active:
            raise RuntimeControlError("runtime_not_quiescent", "Pause affected executions and drain in-flight operations before rollback")
        result = {"executions": [(v["execution_id"], v["control_revision"], v["status"])
                                  for v in relevant]}
        if maintenance:
            result["selection_maintenance"] = maintenance
        return result

    def reconcile(self, execution_id):
        """Do not infer remote delivery from a dead process or artifact counts."""
        if not self.get_execution(execution_id):
            raise FrameworkError("execution_missing", execution_id)
        if has_table(self.conn, "execution_attempts"):
            from .operations import OperationService
            service = OperationService(self.conn, clock=self.clock)
            abandoned = rows(self.conn, "SELECT DISTINCT operation_id,execution_id FROM execution_attempts WHERE transport_status='dispatching'")
            for item in abandoned:
                # OperationService verifies the current topic owner and only
                # diagnoses attempts from an older epoch. It never resends.
                service.reconcile(item["operation_id"])
                self.acknowledge(item["execution_id"])
        self.acknowledge(execution_id)
        return self.get_execution(execution_id)

    def infra_circuit_state(self, execution_id: str, *, branch_id: str = "default") -> dict:
        """Return deterministic 2-strike execution_infra circuit breaker state for an execution/branch."""
        ref = f"{execution_id}:{branch_id or 'default'}"
        strikes = 0
        if has_table(self.conn, "events"):
            history = rows(
                self.conn,
                "SELECT kind FROM events WHERE paper_id='execution' "
                "AND kind IN ('execution_infra_strike','execution_infra_reset') AND reference=? ORDER BY rowid ASC",
                (ref,),
            )
            for entry in history:
                if entry["kind"] == "execution_infra_strike":
                    strikes += 1
                else:
                    strikes = 0
        circuit_open = strikes >= 2
        return {
            "execution_id": execution_id,
            "branch_id": branch_id or "default",
            "consecutive_strikes": strikes,
            "strike_limit": 2,
            "circuit_open": circuit_open,
            "status": "blocked" if circuit_open else "ok",
            "breaker_state": "infra_circuit_open" if circuit_open else "closed",
            "scientific_backtrack_allowed": False,
        }

    def infra_circuit_open(self, execution_id: str, *, branch_id: str = "default") -> bool:
        return bool(self.infra_circuit_state(execution_id, branch_id=branch_id)["circuit_open"])

    def record_execution_infra_strike(
        self,
        execution_id: str,
        *,
        branch_id: str = "default",
        failure_attribution: str = "execution_infra",
        reason: str = "",
        job_id: str | None = None,
    ) -> dict:
        """Track consecutive execution_infra failures; 2 consecutive strikes trip circuit breaker to blocked/infra_circuit_open."""
        key_branch = branch_id or "default"
        ref = f"{execution_id}:{key_branch}"
        with transaction(self.conn):
            if not has_table(self.conn, "events"):
                initialize(self.conn)
            if failure_attribution != "execution_infra":
                self._event(
                    "execution_infra_reset",
                    ref,
                    {
                        "execution_id": execution_id,
                        "branch_id": key_branch,
                        "failure_attribution": failure_attribution,
                        "reason": reason,
                        **({"job_id": job_id} if job_id else {}),
                    },
                )
                return self.infra_circuit_state(execution_id, branch_id=key_branch)
            current = self.infra_circuit_state(execution_id, branch_id=key_branch)
            next_strikes = current["consecutive_strikes"] + 1
            self._event(
                "execution_infra_strike",
                ref,
                {
                    "execution_id": execution_id,
                    "branch_id": key_branch,
                    "strike": next_strikes,
                    "failure_attribution": "execution_infra",
                    "reason": reason,
                    "scientific_backtrack_allowed": False,
                    **({"job_id": job_id} if job_id else {}),
                },
            )
            if next_strikes >= 2:
                self._event(
                    "execution_infra_circuit_opened",
                    ref,
                    {
                        "execution_id": execution_id,
                        "branch_id": key_branch,
                        "consecutive_strikes": next_strikes,
                        "status": "blocked",
                        "breaker_state": "infra_circuit_open",
                        "scientific_backtrack_allowed": False,
                    },
                )
                if has_table(self.conn, "jobs") and row(self.conn, "SELECT 1 FROM jobs WHERE job_id=?", (execution_id,)):
                    self.conn.execute(
                        "UPDATE jobs SET status='blocked', error=COALESCE(error, ?) "
                        "WHERE job_id=? AND status NOT IN ('completed','failed','stopped','cancelled')",
                        ("infra_circuit_open", execution_id),
                    )
                if has_table(self.conn, "execution_state") and row(self.conn, "SELECT 1 FROM execution_state WHERE execution_id=?", (execution_id,)):
                    self.conn.execute(
                        "UPDATE execution_state SET error=? WHERE execution_id=?",
                        ("infra_circuit_open", execution_id),
                    )
            return self.infra_circuit_state(execution_id, branch_id=key_branch)

    def reset_execution_infra_circuit(self, execution_id: str, *, branch_id: str = "default", reason: str = "non_infra_success") -> dict:
        return self.record_execution_infra_strike(
            execution_id,
            branch_id=branch_id,
            failure_attribution="non_infra_success",
            reason=reason,
        )
