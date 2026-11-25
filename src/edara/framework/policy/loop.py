"""Durable Policy planning over the shared execution, control and operation authority."""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..p1a.client import ModelOutputError
from ..p1a.db import Database, now
from ..execution.context import current_context, execution_scope, job_scope, require_job
from ..execution.service import RuntimeService, RuntimeControlError
from ..execution.store import has_table
from .db import ensure_schema
from .entrypoints import start_job, finish_job, raise_if_control
from .intent import ActionIntent
from .models import PolicyDecision
from .offers import PROTOCOL, OfferSelection, offers_from_view, offer_to_decision
from .resolver import resolve as resolve_intent
from .observation import build
from .validator import require_valid, requires_audit


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class PolicyLoop:
    def __init__(self, workspace: str | Path, policy_model, dispatcher, *, mode="live",
                 budget_microusd=50_000, allow_new_version=False, execute=True, audit_model=None,
                 policy_model_name="policy", audit_model_name="audit", run_id=None, config=None,
                 owner_id=None, resume=None, retry_unknown=False, execution_id=None):
        if retry_unknown:
            raise FrameworkError("unknown_retry_forbidden", "Recover the original operation; unknown delivery cannot be resent")
        self.workspace = Path(workspace)
        self.policy_model, self.audit_model, self.dispatcher = policy_model, audit_model, dispatcher
        self.mode = mode
        self.budget_microusd = int(budget_microusd)
        self.allow_new_version, self.execute = bool(allow_new_version), bool(execute)
        self.policy_model_name, self.audit_model_name = policy_model_name, audit_model_name
        self.run_id = run_id or "policy-" + uuid.uuid4().hex[:16]
        self.resume = bool(run_id) if resume is None else bool(resume)
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)
        self.runtime = RuntimeService(self.db.conn)
        self.runtime.initialize()
        prior = self.db.fetchone("SELECT execution_id FROM policy_runs WHERE policy_run_id=?", (self.run_id,))
        self.execution_id = execution_id or (prior["execution_id"] if prior else None)
        if self.resume and not self.execution_id:
            self.db.close()
            raise FrameworkError("legacy_execution_unbound", "Historical Policy runs require a new explicitly authorized execution")
        from .runtime import freeze_runtime_config
        settings = {key: value for key, value in (config or {}).items() if key not in {"max_steps", "auto_continue"}}
        if not self.execution_id:
            from .search_obligations import mandate as search_mandate
            policy = search_mandate(self.db.conn).get('evidence_search_policy')
            if settings.get('evidence_search_policy') not in (None, policy):
                raise FrameworkError('evidence_search_policy_conflict', 'The execution must retain the Topic search policy')
            if policy:
                settings['evidence_search_policy'] = policy
            intake = self.workspace / 'bootstrap-request.json'
            if intake.is_file():
                preferences = json.loads(intake.read_text()).get('literature_preferences')
                if preferences and 'literature_preferences' not in settings:
                    settings['literature_preferences'] = preferences
        requested = {"policy_protocol": PROTOCOL, "author_review_routing": "author-review/v1", **settings, "mode": mode, "scheduling_policy": "continuous/v1",
                     "budget_microusd": self.budget_microusd, "allow_new_version": self.allow_new_version,
                     "execute": self.execute}
        self.config = (self.runtime.get_execution(self.execution_id)["config"] if self.execution_id else
                       freeze_runtime_config(requested))
        self.mode = self.config.get("mode", self.mode)
        self.allow_new_version = bool(self.config.get("allow_new_version", self.allow_new_version))
        self.execute = bool(self.config.get("execute", self.execute))
        self.offer_protocol = self.config.get("policy_protocol") == PROTOCOL
        self.research_protocol = self.config.get("policy_protocol") in {PROTOCOL, "research/v1"}
        if not self.offer_protocol and not prior:
            from ..research.service import ResearchService
            if self.mode != "fake" or ResearchService(self.db.conn)._workspace_live():
                raise FrameworkError("legacy_policy_frozen_only", "New live Policy executions use the research protocol")

    def _budget(self):
        return self.runtime.budget("run:" + self.execution_id)

    def _update_step(self, step_id, **values):
        columns = ",".join(key + "=?" for key in values)
        self.db.execute("UPDATE policy_steps SET " + columns + " WHERE step_id=?", (*values.values(), step_id))
        self.db.conn.commit()

    def _run_status(self, status, error=None):
        if status == 'waiting_engineering':
            from .supervision import pause_for_diagnosis
            pause_for_diagnosis(self, error or status, getattr(error, 'diagnostics', None))
        self.db.execute("UPDATE policy_runs SET status=?,error=?,ended_at=? WHERE policy_run_id=?",
                        (status, str(error) if error else None, now(), self.run_id))
        self.db.conn.commit()
        result = {"status": status, "run_id": self.run_id, "execution_id": self.execution_id,
                  **({"error": str(error), "error_code": getattr(error, "code", type(error).__name__)} if error else {})}
        if error is not None and getattr(error, 'diagnostics', None):
            result['diagnostics'] = error.diagnostics
        if self.research_protocol:
            from .science import PolicyScienceService
            from .run_requirements import completion
            result["run_requirements"] = completion(self.db.conn, PolicyScienceService(self.db.conn).mandate(), mode=self.mode)
            result["validation_complete"] = status in {"design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready", "inconclusive"} and result["run_requirements"]["completed"]
        return result

    def _record_run(self):
        if self.db.fetchone("SELECT 1 FROM policy_runs WHERE policy_run_id=?", (self.run_id,)):
            self.db.execute("UPDATE policy_runs SET status='running',error=NULL,ended_at=NULL WHERE policy_run_id=?",
                            (self.run_id,))
        else:
            self.db.execute("INSERT INTO policy_runs(policy_run_id,workspace,mode,policy_model,audit_model,max_steps,"
                "budget_microusd,config_sha256,config_json,execution_id,reserved_microusd,status,started_at) VALUES(?,?,?,?,?,?,?,?,?,?,0,'running',?)",
                (self.run_id, str(self.workspace), self.mode, self.policy_model_name, self.audit_model_name,
                 0, self._budget()["limit_microusd"], hashlib.sha256(_json(self.config).encode()).hexdigest(),
                 _json(self.config), self.execution_id, now()))
        self.db.conn.commit()

    def _project_control_interruption(self, execution, error):
        desired = execution["desired_control"]
        status = ("cancelled" if desired == "stop" or execution["status"] == "stopped" else
                  "paused" if desired == "pause" or execution["status"] == "paused" else None)
        if status is None:
            return
        steps = self.db.fetchall("SELECT step_id,status FROM policy_steps WHERE policy_run_id=? "
                                 "AND status IN ('deciding','decision_repair','validated','audited','running')",
                                 (self.run_id,))
        with self.db.transaction() as conn:
            for step in steps:
                conn.execute("UPDATE policy_steps SET interrupted_status=status,status=? WHERE step_id=?",
                             (status, step["step_id"]))
                conn.execute("INSERT INTO events(paper_id,kind,reference,payload,created_at) VALUES(?,?,?,?,?)",
                             ("policy", "policy_step_interrupted", step["step_id"],
                              _json({"execution_id": self.execution_id, "from_status": step["status"],
                                     "status": status, "control_revision": execution["control_revision"],
                                     "error_code": getattr(error, "code", None)}), now()))

    def _step(self, number):
        row = self.db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND step=? ORDER BY rowid DESC LIMIT 1",
                               (self.run_id, number))
        if row:
            if not row["observation_json"]:
                raise RuntimeControlError("legacy_execution_unbound", "This step has no frozen observation")
            step = dict(row)
            from .atom_evidence import pending_source_step
            if pending_source_step(self.db.conn, step):
                self.db.event('policy', 'source_task_reconsidered', step['step_id'],
                    {'protocol': 'source-task-continuation/v1', 'original_status': step['status'],
                     'original_error': step.get('error'), 'action_job_id': step['action_job_id'],
                     'requires': ['current_task_bindings', 'original_r2_scope', 'independent_scientific_review']})
                self._update_step(step['step_id'], status='output_waiting')
                step['status'] = 'output_waiting'
            from .review_output_recovery import pending_review_recovery
            if pending_review_recovery(self.db.conn, step):
                step["status"] = "audited"
                step["recovered_review_output"] = True
            if step["status"] == "paused" and step.get("interrupted_status"):
                self._update_step(step["step_id"], status=step["interrupted_status"], interrupted_status=None)
                step["status"], step["interrupted_status"] = step["interrupted_status"], None
            return step
        if number == 0 and self.config.get("recover_audit_step"):
            from .audit_recovery import adopt_step
            return adopt_step(self, number, self.config["recover_audit_step"])
        budget = self._budget()
        recent = [dict(item) for item in self.db.fetchall("SELECT action,role,status,result_json,error FROM policy_steps "
                                                         "WHERE policy_run_id=? ORDER BY step DESC LIMIT 5", (self.run_id,))]
        observation = build(self.workspace, budget_microusd=budget["limit_microusd"],
                            allow_new_version=self.allow_new_version, recent_steps=recent,
                            spent_microusd=budget["settled_cost_microusd"] + budget["outstanding_hold_microusd"],
                            skip_optional=bool(self.config.get("skip_optional", False)),
                            research_protocol=self.research_protocol, protocol=self.config.get("policy_protocol"),
                            search_limits=self.config.get("search_limits"), search_sources=self.config.get("supplement_source"),
                            research_scope=self.config.get("research_scope"),
                            offline_policy_unconfigured=(type(self.policy_model).__name__ == "StopPolicy"))
        step_id = "pstep-" + uuid.uuid4().hex[:16]
        self.db.execute("INSERT INTO policy_steps(step_id,policy_run_id,step,idempotency_key,attempt,observation_sha256,"
                        "observation_json,action,decision_json,status,cost_microusd,created_at) VALUES(?,?,?,?,0,?,?,'decide','{}','deciding',0,?)",
                        (step_id, self.run_id, number, f"step:{number}", observation["observation_sha256"], _json(observation), now()))
        self.db.conn.commit()
        return dict(self.db.fetchone("SELECT * FROM policy_steps WHERE step_id=?", (step_id,)))

    def _model_job(self, step, field, phase, payload, *, replace=False):
        job_id = step.get(field)
        if not job_id or replace:
            job_id = start_job(self.db, kind=phase, phase=phase,
                               payload={"policy_run_id": self.run_id, "step_id": step["step_id"], **payload})
            self._update_step(step["step_id"], **{field: job_id})
            step[field] = job_id
        require_job(self.db.conn, job_id)
        return job_id

    def _block_output(self, step, job_id, error, phase, *, raise_error=True):
        """Keep the original operation available without asking for another opinion."""
        current = self.db.fetchone("SELECT result_json,error FROM policy_steps WHERE step_id=?", (step["step_id"],))
        prior = json.loads(current["result_json"] or "{}")
        diagnostics = getattr(error, "diagnostics", None)
        original = prior.get("original_error") or current["error"] or str(error)
        result = {"status": "blocked", "code": "output_contract_blocked", "phase": phase,
                  "job_id": job_id, "original_error": original, "recovery_error": str(error),
                  "diagnostics": diagnostics, "next_action": "recover_original_output",
                  "execution_result": "technical_blocked", "scientific_admission": None}
        finish_job(self.db, job_id, status="blocked", result=result, error=original)
        self._update_step(step["step_id"], status=phase + "_blocked", error=original, result_json=_json(result),
                          cost_microusd=self._step_cost(step))
        blocked = FrameworkError("output_contract_blocked", str(error),
                                 classification='output_contract', diagnostics=result)
        if raise_error:
            raise blocked from error
        return blocked

    def _choose(self, step, observation):
        from .technical_recovery import revalidate_selection
        recovered = revalidate_selection(self, step, observation)
        if recovered is not None:
            return recovered
        saved = json.loads(step["decision_json"])
        if saved:
            from .author_review import verified_route
            if verified_route(self.db.conn, step, saved):
                return PolicyDecision.model_validate(saved)
            if self.offer_protocol:
                if not step.get("offer_json") or not step.get("selection_json"):
                    raise FrameworkError("stale_decision", "Saved decision lacks its Offer and scientific selection")
                compiled = offer_to_decision(json.loads(step["offer_json"]), json.loads(step["selection_json"]))
                if compiled.model_dump(mode="json") != PolicyDecision.model_validate(saved).model_dump(mode="json"):
                    raise FrameworkError("stale_decision", "Saved decision differs from its original compiled selection")
            return PolicyDecision.model_validate(saved)
        if not step.get("decision_job_id"):
            if observation.get('projection') != 'current-task/v1':
                from .current_state import enrich
                observation = enrich(self.db.conn, observation, execution_id=self.execution_id)
            from .author_review import choose_routed_escalation
            routed = choose_routed_escalation(self, step, observation)
            if routed is not None:
                return routed
            from .plan_completion import choose as choose_closing
            routed = choose_closing(self, step, observation)
            if routed is not None:
                return routed
            from .author_review import choose, choose_revision, choose_preparation
            routed = choose(self, step, observation)
            if routed is not None:
                return routed
            routed = choose_revision(self, step, observation)
            if routed is not None:
                return routed
            routed = choose_preparation(self, step, observation)
            if routed is not None:
                return routed
        while True:
            job_id = step.get("decision_job_id")
            job = self.db.fetchone("SELECT * FROM jobs WHERE job_id=?", (job_id,)) if job_id else None
            new_attempt = job is None
            if new_attempt:
                attempts = int(step.get("attempt") or 0)
                if self.offer_protocol and not any(offer.enabled for offer in offers_from_view(observation)):
                    raise FrameworkError("no_legal_offers", "No legal offer exists in the current state")
                payload = {"observation": observation, "repair_error": None}
                job_id = self._model_job(step, "decision_job_id", "policy", payload)
                step["attempt"] = attempts + 1
                step["status"] = "deciding"
                self._update_step(step["step_id"], attempt=step["attempt"], status="deciding")
                job = self.db.fetchone("SELECT * FROM jobs WHERE job_id=?", (job_id,))
            else:
                require_job(self.db.conn, job_id)
            frozen = json.loads(job["payload"])
            try:
                if job["status"] == "blocked" and job["result"]:
                    prior = json.loads(job["result"])
                    if prior.get("code") == "output_contract_blocked" and not (
                            has_table(self.db.conn, "execution_operations") and self.db.fetchone(
                                "SELECT 1 FROM execution_operations WHERE job_id=?", (job_id,))):
                        raise FrameworkError("output_contract_blocked", prior.get("original_error") or "No original output receipt is available")
                if job["status"] == "done" and job["result"]:
                    decision = PolicyDecision.model_validate(json.loads(job["result"]))
                else:
                    offers = offers_from_view(frozen["observation"])
                    if self.offer_protocol:
                        if not any(offer.enabled for offer in offers):
                            raise FrameworkError("no_legal_offers", "No legal offer exists in the current state")
                        selection = self.policy_model.select(
                            [offer.model_dump(mode="json") for offer in offers],
                            frozen["observation"], repair_error=frozen.get("repair_error"), job_id=job_id)
                        selection = OfferSelection.model_validate(selection)
                        self._update_step(step["step_id"], selection_json=_json(selection.model_dump(mode="json")))
                        chosen = next((offer for offer in offers if offer.offer_id == selection.offer_id), None)
                        if chosen is None:
                            raise FrameworkError("invalid_offer", "Selected offer is not in the current offer set")
                        self._update_step(step["step_id"], offer_json=_json(chosen.model_dump(mode="json")))
                        self._selection_explanations(step, job_id, chosen.catalog)
                        decision = offer_to_decision(chosen, selection)
                    else:
                        produced = self.policy_model.decide(frozen["observation"],
                            repair_error=frozen.get("repair_error"), job_id=job_id)
                        if isinstance(produced, ActionIntent):
                            forced = self._forced_initial_search()
                            if forced is not None:
                                produced = forced
                            decision, _ = resolve_intent(produced, frozen["observation"], self.db)
                            self._update_step(step["step_id"], intent_json=_json(produced.model_dump(mode="json")))
                        else:
                            decision = produced
                    require_valid(decision, frozen["observation"], allow_new_version=self.allow_new_version,
                                  remaining_microusd=max(0, self._budget()["available_microusd"]))
                    finish_job(self.db, job_id, result=decision.model_dump(mode="json"))
                step.update(
                    decision_json=_json(decision.model_dump(mode="json")),
                    action=decision.action,
                    role=decision.role,
                    target=decision.target,
                    status="validated",
                    error=None,
                )
                self._update_step(step["step_id"], decision_json=step["decision_json"],
                                  action=decision.action, role=decision.role, target=decision.target,
                                  status="validated", error=None)
                return decision
            except (ModelOutputError, ValidationError, FrameworkError) as exc:
                raise_if_control(exc)
                if (isinstance(exc, (ModelOutputError, ValidationError)) or
                        getattr(exc, "code", None) in {"output_contract_blocked", "invalid_policy_decision",
                                                       "invalid_offer", "invalid_policy_selection"}):
                    self._block_output(step, job_id, exc, "decision")
                if (isinstance(exc, FrameworkError) and not isinstance(exc, ModelOutputError)
                        and exc.code not in {"invalid_policy_decision", "invalid_offer", "invalid_policy_selection"}):
                    # A deterministic technical failure is not an active
                    # decision or a scientific rejection. Control/unknown
                    # outcomes already left through raise_if_control above.
                    finish_job(self.db, job_id, status="failed", error=exc)
                    step.update(error=str(exc), status="failed")
                    self._update_step(step["step_id"], status="failed", error=str(exc),
                        result_json=_json({"status": "failed", "code": exc.code,
                            "phase": "policy_decision", "error": str(exc),
                            "execution_result": "technical_failure", "scientific_admission": None}))
                    raise
                raise

    def _forced_initial_search(self):
        """A new contract always begins with one bounded literature search."""
        if self.db.fetchone("SELECT 1 FROM policy_steps WHERE policy_run_id=? AND action='seek_evidence' "
                            "AND status IN ('done','done_recovered')", (self.run_id,)):
            return None
        try:
            from ..topic.planner import TopicPlanner
            brief = TopicPlanner.latest(self.db)
        except Exception:
            brief = None
        queries = []
        if brief:
            for direction in brief.query_directions[:6]:
                if direction.queries:
                    queries.append(direction.queries[0])
        queries = list(dict.fromkeys(queries))[:6]
        if not queries:
            return None
        return ActionIntent(action="seek_evidence",
                            reason="Mandated initial literature search before any design.",
                            expected_information="Bounded search hits for the current research questions.",
                            parameters={"queries": queries, "max_results": 5})

    def _audit(self, step, decision, observation):
        if step.get("audit_json"):
            from .review_output_recovery import effective_audit
            return effective_audit(self.db.conn, step["step_id"], json.loads(step["audit_json"]))
        if not self.audit_model:
            raise FrameworkError("audit_missing", "High-risk dispatch requires its configured auditor")
        # Disposition audit sees actual query metadata, once, even when Policy
        # observed a compact overview. Author assertions cannot replace it.
        if decision.action == "conclude" and decision.parameters.get("search_dispositions"):
            import copy
            observation = copy.deepcopy(observation)
            from .search_dispositions import members
            selected = {identity for item in decision.parameters["search_dispositions"] for identity in members(item)}
            for search in observation.get("run_requirements", {}).get("searches", []):
                if search["job_id"] not in selected:
                    continue
                query = self.db.fetchone("SELECT result FROM jobs WHERE job_id=? AND kind='scout_query'", (search["job_id"],))
                if query and query["result"]:
                    search["works"] = json.loads(query["result"]).get("works", [])
                    search["audit_material"] = "complete_saved_query_metadata"
        from .audit import COMPILER, LEGACY_COMPILER
        job = self._model_job(step, "audit_job_id", "policy_audit",
                              {"decision": decision.model_dump(mode="json"), "observation": observation,
                               "audit_protocol": COMPILER})
        cached = self.db.fetchone("SELECT status,result,payload,error FROM jobs WHERE job_id=?", (job,))
        frozen = json.loads(cached["payload"])
        audit_observation = {**frozen["observation"], "audit_protocol": frozen.get("audit_protocol", LEGACY_COMPILER)}
        attempted = False
        try:
            if (cached["status"] == "blocked" and json.loads(cached["result"] or "{}").get("code") == "output_contract_blocked"
                    and not (has_table(self.db.conn, "execution_operations") and self.db.fetchone(
                        "SELECT 1 FROM execution_operations WHERE job_id=?", (job,)))):
                raise FrameworkError("output_contract_blocked", cached["error"] or "No original audit operation is available")
            if cached["status"] == "done" and cached["result"]:
                audit = json.loads(cached["result"])
            else:
                attempted = True
                audit = self.audit_model.audit(decision, audit_observation, job_id=job).model_dump(mode="json")
            if attempted and getattr(self.audit_model, "last_audit_raw", None) is not None:
                self._update_step(step["step_id"], audit_raw_json=_json(self.audit_model.last_audit_raw))
            finish_job(self.db, job, result=audit)
            self._update_step(step["step_id"], audit_json=_json(audit), status="audited")
            return audit
        except Exception as error:
            if attempted and getattr(self.audit_model, "last_audit_raw", None) is not None:
                self._update_step(step["step_id"], audit_raw_json=_json(self.audit_model.last_audit_raw))
            raise_if_control(error)
            if getattr(error, "code", None) == "output_contract_blocked":
                self._block_output(step, job, error, "audit")
            finish_job(self.db, job, status="failed", error=error)
            self._update_step(step["step_id"], status="audit_failed", error=str(error))
            raise FrameworkError("audit_failed", str(error)) from error

    def _step_cost(self, step):
        scopes = set()
        for field in ("decision_job_id", "audit_job_id", "action_job_id"):
            if step.get(field):
                job = self.db.fetchone("SELECT action_scope_id FROM jobs WHERE job_id=?", (step[field],))
                if job and job["action_scope_id"]:
                    scopes.add(job["action_scope_id"])
        return sum(self.runtime.budget(scope)["settled_cost_microusd"] for scope in scopes)

    def _step_numbers(self):
        """Continue only under R2 control and funded authorization, never a count.

Every send still requires OperationService.claim's atomic topic/run/action
reservation. These checks cannot authorize unknown retries or new spending.
"""
        seen_waiting = set()
        reconsidered = set()
        closed = {"done", "done_recovered", "audit_revise", "audit_reject", "stale", "dry_run", "isolated"}
        while True:
            context = current_context(self.db.conn)
            self.runtime.assert_dispatch(self.execution_id, context["owner_token"], context["control_revision"])
            from .failure_recovery import supersede_stale_work
            supersede_stale_work(self)
            from .technical_recovery import drain_batch_recovery
            drain_batch_recovery(self)
            from ..experiments.tasks import resume_resolved_design
            resume_resolved_design(self.db.conn,self.execution_id)
            saved = self.db.fetchall("SELECT step_id,step,status,result_json FROM policy_steps WHERE policy_run_id=? ORDER BY step", (self.run_id,))
            from .review_output_recovery import pending_review_recovery
            from .atom_evidence import pending_source_step
            pending = [item for item in saved if item["status"] not in closed or pending_review_recovery(self.db.conn, dict(item))
                       or item['step_id'] not in reconsidered and pending_source_step(self.db.conn, item)]
            ready = set()
            if any(item["status"] == "output_waiting" and item["step_id"] in seen_waiting for item in pending):
                from ..execution.output import pending_outputs
                ready = {item["step_id"] for item in pending_outputs(self.db.conn) if item["status"] in {"ready", "stale"}}
            chosen = next((item for item in pending if item["status"] != "output_waiting"
                           or item["step_id"] not in seen_waiting or item["step_id"] in ready), None)
            if chosen:
                if chosen['status'] == 'stale':
                    reconsidered.add(chosen['step_id'])
                if chosen["status"] == "output_waiting":
                    seen_waiting.add(chosen["step_id"])
                yield chosen["step"]
                continue
            if not saved and self.config.get("recover_audit_step"):
                # _step(0) verifies and adopts that exact paid predecessor;
                # it cannot fall through to buying a new Policy decision.
                yield 0
                continue
            # Saved raw may be consumed without buying another decision, but
            # new planning must have an existing, usable monetary authorization.
            for scope in ("topic", "run:" + self.execution_id):
                budget = self.runtime.budget(scope)
                if not budget["initialized"] or budget["blocked"] or budget["available_microusd"] is None or budget["available_microusd"] <= 0:
                    raise RuntimeControlError("budget_exceeded", "No funded Policy continuation in " + scope)
            yield saved[-1]["step"] + 1 if saved else 0

    def _run_legacy(self):
        self.runtime.reconcile(self.execution_id)
        self._record_run()
        for number in self._step_numbers():
            context = current_context(self.db.conn)
            self.runtime.assert_dispatch(self.execution_id, context["owner_token"], context["control_revision"])
            if self._budget()["available_microusd"] <= 0:
                raise RuntimeControlError("budget_exceeded", "Policy run budget is exhausted")
            step = self._step(number)
            if step["status"] in {"done", "done_recovered", "audit_revise", "dry_run"}:
                continue
            observation = json.loads(step["observation_json"])
            decision = self._choose(step, observation)
            audit = self._audit(step, decision, observation) if self.execute and requires_audit(decision) else None
            if audit and audit["verdict"] != "approve":
                self._update_step(step["step_id"], status="audit_" + audit["verdict"], error=audit.get("reason"))
                if audit["verdict"] == "revise":
                    continue
                return self._run_status("audit_" + audit["verdict"], audit.get("reason"))
            if decision.action == "stop":
                terminal = "blocked" if observation.get("research_blockers") else "done"
                self._update_step(step["step_id"], status="done", result_json=_json({"status": "stop", "research_status": terminal}))
                return self._run_status(terminal)
            if not self.execute:
                self._update_step(step["step_id"], status="dry_run")
                return self._run_status("dry_run")
            action_job = step.get("action_job_id")
            if not action_job:
                action_job = start_job(self.db, kind="policy_dispatch", phase="policy_dispatch",
                                       payload={"step_id": step["step_id"], "decision": decision.model_dump(mode="json")},
                                       action_budget_microusd=decision.budget_microusd)
                self._update_step(step["step_id"], action_job_id=action_job, status="running")
                step["action_job_id"] = action_job
            job = self.db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (action_job,))
            if job["status"] == "done" and job["result"]:
                result = json.loads(job["result"])
            else:
                with job_scope(self.db, action_job, budget_microusd=decision.budget_microusd):
                    if decision.action == "dispatch" and hasattr(self.dispatcher, "set_execution_context"):
                        self.dispatcher.set_execution_context({"source": "policy", "actor": "policy-commander",
                            "policy_run_id": self.run_id, "policy_step_id": step["step_id"],
                            "execution_id": self.execution_id}, decision, audit)
                    result = self.dispatcher.dispatch(decision)
                    finish_job(self.db, action_job, result=result)
            self._update_step(step["step_id"], status="done", result_json=_json(result), cost_microusd=self._step_cost(step), error=None)
            if decision.role == "p4b" and isinstance(result, dict) and result.get("verdict") == "provisional_negative":
                return self._run_status("p4b_negative", "A separate audited decision is required before replanning")

    def _research_snapshot(self):
        from .research_observation import snapshot
        return snapshot(self.db.conn, budget_microusd=self._budget()["limit_microusd"], protocol=self.config.get("policy_protocol"),
                        search_limits=self.config.get("search_limits"), search_sources=self.config.get("supplement_source"),
                        research_scope=self.config.get("research_scope"),
                        offline_policy_unconfigured=(type(self.policy_model).__name__ == "StopPolicy"))

    def _committed_action(self, step):
        """Recover a local commit receipt before testing the inputs it already changed."""
        job_id = step.get("action_job_id")
        if not job_id or not json.loads(step["decision_json"]):
            return None
        decision = PolicyDecision.model_validate_json(step["decision_json"])
        parent = self.db.fetchone("SELECT * FROM jobs WHERE job_id=?", (job_id,))
        if not parent or json.loads(parent["payload"]).get("decision") != decision.model_dump(mode="json"):
            raise FrameworkError("action_receipt_mismatch", "The saved action job does not belong to this decision")
        if decision.action=='implement_experiment':
            from ..experiments.tasks import get as preparation_task
            task=preparation_task(self.db.conn,self.execution_id,decision.target_version)
            if task and task['outcome'] and task.get('wait_reason')=='design' and step['status']!='resource_waiting':
                return decision,task['outcome']
        from ..experiments.responsibility import enabled
        if decision.action == 'implement_experiment' and step['status'] == 'resource_waiting' and enabled(self.db.conn):
            return None  # A saved resource wait is not a completed preparation.
        from .review_output_recovery import unfinished_review
        if parent["status"] == "done" and parent["result"]:
            prior = json.loads(parent['result'])
            if not unfinished_review(prior):
                return decision, prior
        withdrawing = decision.action == "select_candidate" and decision.parameters.get("operation") == "withdraw"
        child_kind = "policy_selection_maintenance" if withdrawing else "policy_author_" + decision.artifact_kind if decision.action == "author_artifact" else "policy_" + decision.action
        for child in self.db.fetchall("SELECT * FROM jobs WHERE parent_job_id=? AND kind=? ORDER BY rowid", (job_id, child_kind)):
            if json.loads(child["payload"]).get("decision") == decision.model_dump(mode="json"):
                result = json.loads(child["result"]) if child["status"] == "done" and child["result"] else self._scientific_receipt(child, decision)
                if unfinished_review(result):
                    result = self._scientific_receipt(child, decision)
                if result is None:
                    continue
                with job_scope(self.db, job_id, budget_microusd=decision.budget_microusd):
                    if child["status"] != "done" or unfinished_review(json.loads(child['result'] or '{}')):
                        finish_job(self.db, child["job_id"], result=result)
                    finish_job(self.db, job_id, result=result)
                return decision, result
        return None

    def _scientific_receipt(self, child, decision):
        """Read an atomic R1 command receipt even if its caller died before finishing its job."""
        from ..research.service import ResearchService
        service = ResearchService(self.db.conn)
        if decision.action == "review_portfolio":
            from ..research.idea_portfolio import latest_for_candidates

            candidates = list(decision.parameters.get("candidate_version_ids", []))
            saved = latest_for_candidates(self.db.conn, candidates)
            if saved and saved.get("job_id") == child["job_id"]:
                return {
                    "status": "done",
                    "review_status": "reused",
                    "portfolio_id": saved["portfolio_id"],
                    "receipt": saved["receipt"],
                    "reused": True,
                }
            return None
        if decision.action == "compare_candidates":
            from ..research.candidate_comparison import latest_for_candidates

            candidates = list(decision.parameters.get("candidate_version_ids", []))
            saved = latest_for_candidates(self.db.conn, candidates)
            if saved and saved["receipt"].get("job_id") == child["job_id"]:
                return {"status": "done", "comparison_status": "complete",
                        "comparison_id": saved["comparison_id"], "result": saved["result"],
                        "receipt": saved["receipt"], "reused": True}
            return None
        if decision.action=='author_artifact' and decision.artifact_kind=='experiment_plan':
            from ..experiments import store as experiment_store
            saved=[r for r in experiment_store.values(self.db.conn,'design_resolutions') if r['job_id']==child['job_id'] and r.get('result')]
            if saved:return saved[-1]['result']
        if decision.action == "admit_evidence":
            from ..scout.admission import source_receipt
            return source_receipt(self.db.conn, child["job_id"], decision)
        if decision.action == 'focus_candidate' and decision.parameters.get('tree_operation'):
            saved = self.db.fetchone('SELECT result_json FROM policy_research_tree_events WHERE event_key=?', (child['job_id'] + ':tree',))
            if saved:
                return {'status':'done', 'version_id':decision.target_version, 'research_tree':json.loads(saved['result_json'])}
        from .science_models import EXPERIMENT_ACTIONS
        if decision.action in set(EXPERIMENT_ACTIONS) - {"review_result", "synthesize_study"}:
            from ..experiments.service import ExperimentService
            saved = ExperimentService(self.db.conn).receipt(child["job_id"] + ":experiment")
            if saved and saved.get("job_id") == child["job_id"]:
                return {**saved, "status": saved.get("status", "done"), "scientific_acceptance": False}
            return None
        if decision.action in {"conclude", "request_user_input"}:
            suffix = ":conclusion" if decision.action == "conclude" else ":user-input"
            saved = self.db.fetchone("SELECT result_json FROM policy_science_commands WHERE idempotency_key=?",
                                     (child["job_id"] + suffix,))
            receipt = json.loads(saved["result_json"]) if saved else None
            return receipt if receipt and receipt.get("job_id") == child["job_id"] else None
        withdrawing = decision.action == "select_candidate" and decision.parameters.get("operation") == "withdraw"
        suffix = ":withdraw" if withdrawing else {"author_artifact": ":version", "synthesize_study": ":version",
            "select_candidate": ":selection", "review_version": ":review", "review_result": ":review"}.get(decision.action)
        if not suffix:
            return None
        command = self.db.fetchone("SELECT * FROM research_commands WHERE idempotency_key=?", (child["job_id"] + suffix,))
        if not command:
            return None
        receipt = json.loads(command["result_json"])
        if decision.action in {"author_artifact", "synthesize_study"} and command["job_id"] == child["job_id"]:
            from .author_review import author_result
            return {"status": "done", "version_id": receipt["version_id"], "artifact_id": receipt["artifact_id"],
                    "kind": receipt["kind"], "origin_version_id": decision.target_version,
                    **author_result(self.db.conn, child["job_id"], receipt["version_id"]),
                    "eligibility": service.eligibility(receipt["version_id"])}
        if withdrawing and command["job_id"] == child["job_id"]:
            preview = receipt["preview"]
            return {"status": "done", "operation": "withdraw", "rollback": receipt,
                    "withdrawn_version_id": (preview["current_selection"] or {}).get("version_id"),
                    "affected_version_ids": preview["affected_version_ids"]}
        if decision.action == "select_candidate" and command["job_id"] == child["job_id"]:
            result = {"status": "done", "version_id": receipt["version_id"], "promotion": receipt,
                      "comparison": decision.parameters.get("comparison", [])}
            portfolio_id = decision.parameters.get("portfolio_id")
            if portfolio_id:
                from ..research.idea_portfolio import get

                portfolio = get(self.db.conn, portfolio_id)
                if portfolio:
                    result["idea_portfolio"] = portfolio["receipt"]
            if decision.input_contract_version:
                result["selection_explanations"] = {key: decision.parameters[key] for key in
                    ("uncertainty", "limitations", "notes", "comparison_scope") if key in decision.parameters}
            return result
        if decision.action in {"review_version", "review_result"}:
            from ..research.reviews import evaluate_bundle, get_bundle
            bundle = get_bundle(self.db.conn, receipt["bundle_id"])
            assessed = evaluate_bundle(self.db.conn, receipt["bundle_id"])
            qualification = service.eligibility(decision.target_version)
            if (bundle["binding"]["version_id"] == decision.target_version
                    and qualification.get("review_completed") and qualification.get("policy_assessment_receipt")):
                return {"status": "done", "review_status": "reused", "bundle_id": bundle["bundle_id"],
                        "version_id": decision.target_version, "eligibility": qualification, "reused": True}
            if (bundle["binding"]["version_id"] == decision.target_version and assessed["status"] not in {"pending", "unavailable"}
                    and all(a["status"] == "complete" for a in bundle["attempts"])):
                return {"status": "done", "review_status": assessed["status"], "bundle_id": bundle["bundle_id"],
                        "version_id": decision.target_version, "eligibility": service.eligibility(decision.target_version)}
        return None

    def _continuing_review(self, step, decision):
        if decision.action == 'organize_evidence' and step.get('action_job_id'):
            # Publishing a sibling changes the portfolio observation, not this
            # already-paid, independently frozen ReviewPacket. The existing
            # pending-output proof rechecks exact current materials and raw.
            from ..execution.output import pending_outputs
            from . import topic_core
            kind = decision.parameters.get('core_operation')
            if kind not in topic_core.ROLES:
                return False
            matches = [item for item in pending_outputs(self.db.conn)
                       if item.get('action_job_id') == step['action_job_id']
                       and item.get('status') == 'ready'
                       and item.get('decision') == decision.model_dump(mode='json')]
            if len(matches) != 1:
                return False
            # Only Core Review's ready state can authorize a paid supplement;
            # all other Core ready proofs already require a saved valid output.
            if kind == 'core_review':
                packet = topic_core.action_packet(self.db.conn,kind,decision.parameters.get('core_target'))
                saved = topic_core.unpublished_output(self.db.conn,kind,packet)
                if not saved or saved['call_id'] != matches[0]['operation_id'] or saved.get('model_calls_required') != 0:
                    return False
            self.runtime.check_job_dependencies(step['action_job_id'])
            return True
        if decision.action not in {"review_version", "review_result"} or not step.get("action_job_id"):
            return False
        if step.get("recovered_review_output"):
            self.runtime.check_job_dependencies(step["action_job_id"])
            return True
        # The admission and exact original slot remain the authority; this grants no new review.
        return self.db.fetchone("SELECT 1 FROM policy_science_admissions WHERE job_id=?",
                                (step["action_job_id"],)) is not None

    def _continuing_source(self, step, decision, original, current):
        if decision.action == 'seek_evidence' and (decision.parameters.get('evidence_target') or decision.parameters.get('members')) and step.get('action_job_id'):
            from .atom_evidence import continuation
            return continuation(self.db.conn, step['action_job_id'], decision.model_dump(mode='json'), original, current)
        if decision.action != "admit_evidence" or not step.get("action_job_id"):
            return False
        from ..scout.admission import source_continuation
        return any(source_continuation(self.db.conn, child["job_id"], decision.model_dump(mode="json"), original, current)
                   for child in self.db.fetchall("SELECT job_id FROM jobs WHERE parent_job_id=? AND kind='policy_admit_evidence' "
                                                  "AND phase='policy_actions'", (step["action_job_id"],)))

    def _continuing_author(self, step, decision, current):
        """Resume only an existing author slot whose exact R2 inputs remain valid."""
        if (step.get("status") != "output_waiting" or decision.action != "author_artifact"
                or not step.get("action_job_id")):
            return False
        admission = self.db.fetchone("SELECT data_json FROM policy_science_admissions WHERE job_id=?", (step["action_job_id"],))
        if not admission:
            return False
        admitted = json.loads(admission["data_json"])["decision"]
        actual = decision.model_dump(mode="json")
        if {k:v for k,v in admitted.items() if k != "step_id"} != actual:
            return False
        pending = [item for item in current.get("output_pending", [])
                   if item.get("action_job_id") == step["action_job_id"]]
        if not pending or any(item.get("status") != "ready" for item in pending):
            return False
        for item in pending:
            child = self.db.fetchone("SELECT * FROM jobs WHERE job_id=?", (item["origin_job_id"],))
            if (not child or child["kind"] != "policy_author_" + str(decision.artifact_kind)
                    or child["execution_id"] != self.execution_id or child["parent_job_id"] != step["action_job_id"]
                    or json.loads(child["payload"]).get("decision") != actual):
                return False
            self.runtime.check_job_dependencies(child["job_id"])
        return True

    def _continuing_assessment(self, step, decision):
        """Unrelated publications cannot invalidate an exact frozen assessment."""
        if (decision.action != 'assess_evidence' or not step.get('action_job_id')
                or not has_table(self.db.conn, 'execution_operations')):
            return False
        from .actions import ResearchActions, ASSESS_SYSTEM
        from ..execution.operations import OperationService
        value = decision.model_dump(mode='json')
        admission = self.db.fetchone('SELECT data_json FROM policy_science_admissions WHERE job_id=?',
                                    (step['action_job_id'],))
        if not admission or json.loads(admission['data_json'])['decision'] != value:
            return False
        packet = ResearchActions(self.dispatcher, self.db)._packet(value)
        matched = []
        for child in self.db.fetchall("SELECT job_id,payload FROM jobs WHERE parent_job_id=? AND kind='policy_assess_evidence'",
                                     (step['action_job_id'],)):
            if json.loads(child['payload']).get('decision') != value:
                continue
            for saved in self.db.fetchall('SELECT operation_id FROM execution_operations WHERE job_id=?', (child['job_id'],)):
                operation = OperationService(self.db.conn).get(saved['operation_id'])
                request = operation['request']
                if (operation.get('raw') and request['system'] == ASSESS_SYSTEM
                        and json.loads(request['user']) == packet):
                    self.runtime.check_job_dependencies(child['job_id'])
                    matched.append(operation['operation_id'])
        return len(matched) == 1

    def _selection_explanations(self, step, job_id, catalog):
        """Retain non-operative notes beside the exact original selection receipt."""
        client = getattr(self.policy_model, "client", None)
        receipt = getattr(client, "last_output_receipt", None) or {}
        if not receipt.get("metadata", {}).get("explanatory_annotations"):
            return
        operation = receipt.get("origin_operation_id") or receipt.get("operation_id")
        if not operation:
            return
        from ..execution.correction import consumed_output_receipt
        verified = consumed_output_receipt(self.db.conn, operation, job_id=job_id)
        annotations = verified.get("metadata", {}).get("explanatory_annotations", [])
        if not annotations:
            return
        scoped = []
        for item in annotations:
            alias = item.get("scope", {}).get("candidate_ref")
            reference = catalog.get(alias, {})
            scope = ({"candidate_version_id": reference["id"]} if reference.get("kind") == "version"
                     else {"status": "unresolved_original_candidate"})
            scoped.append({**item, "resolved_scope": scope} if alias else item)
        annotations = scoped
        saved = self.db.fetchone("SELECT result_json FROM policy_steps WHERE step_id=?", (step["step_id"],))
        prior = json.loads(saved["result_json"] or "{}") if saved else {}
        self._update_step(step["step_id"], result_json=_json({**prior,
            "explanatory_annotations": annotations, "explanation_operation_id": operation,
            "explanation_processing_id": verified["processing_id"]}))

    def _complete_research_step(self, science, step, decision, result, observation, *, recovered=False):
        saved = self.db.fetchone("SELECT result_json FROM policy_steps WHERE step_id=?", (step["step_id"],))
        prior = json.loads(saved["result_json"] or "{}") if saved else {}
        if prior.get("explanatory_annotations"):
            result = {**result, **{key: prior[key] for key in (
                "explanatory_annotations", "explanation_operation_id", "explanation_processing_id") if key in prior}}
        science.sync_families()
        admission = self.db.fetchone("SELECT 1 FROM policy_science_admissions WHERE step_id=?", (step["step_id"],))
        intent=json.loads(step.get('intent_json') or '{}')
        if intent.get('kind')=='preparation_resume':
            from ..experiments import store as experiment_store
            resolution=experiment_store.get(self.db.conn,intent['resolution_id'])
            if not resolution or resolution.get('disposition')!='keep_plan' or resolution.get('task_id')!=intent['task_id']:
                raise FrameworkError('action_receipt_mismatch','Original Designer resolution is missing')
            outcome={'execution_result':result.get('status'),'research_progress':'none','scientific_admission':None,
                     'source_step_id':intent['source_step_id'],'program_continuation':True}
        elif admission:
            from .review_output_recovery import complete_review_recovery
            outcome = complete_review_recovery(self.db.conn, step, decision.model_dump(mode='json'), result)
            if outcome is None:
                outcome = science.record_outcome(step["step_id"], decision.model_dump(mode="json"), result)
        else:
            outcome = {"execution_result": "not_executed", "material_changes": {}, "research_progress": "none",
                       "stage_qualification": None, "scientific_admission": None,
                       "reason": result.get("code", result.get("error")), "job_id": step.get("action_job_id")}
        self._update_step(step["step_id"], status="done_recovered" if recovered else "done",
                          result_json=_json({**result, "outcome": outcome}),
                          cost_microusd=self._step_cost(step), error=None)
        from . import research_tree as tree
        if result.get('status') in tree.TERMINAL_TARGETS:
            if tree.in_execution(self.db.conn):
                saved = next((c for c in science._values('policy_science_conclusions') if c.get('conclusion_id') == result.get('conclusion_id')), None)
                if saved:
                    tree.complete(self.db.conn, saved)
        return outcome

    def _reobserve_human_edit(self, decision, action_job, error):
        """A human edit invalidates an action, while retaining its operation and fees."""
        if getattr(error, "code", None) not in {"runtime_inputs_changed", "stale_snapshot", "dependency_stale", "invalid_policy_decision"}:
            return None
        from ..research.service import ResearchService
        research = ResearchService(self.db.conn)
        changed = []
        for identity in set(decision.parent_versions) | ({decision.target_version} if decision.target_version else set()):
            previous = research.get_version(identity)
            current = research.head(previous["artifact_id"]) if previous else None
            if (current and current["version_id"] != identity and
                    current["provenance"].get("execution_context", {}).get("source") == "human"):
                changed.append(current["version_id"])
        contract = research.current_contract()
        if contract and contract["version_id"] != decision.contract_version:
            proof = self.db.fetchone("SELECT payload FROM events WHERE kind='workbench_contract_saved' AND reference=? ORDER BY rowid DESC LIMIT 1",
                                     (contract["version_id"],))
            if proof and json.loads(proof["payload"]).get("source") == "human":
                changed.append(contract["version_id"])
        if not changed:
            return None
        context = current_context(self.db.conn)
        receipt = self.runtime.supersede_scientific_work(action_job, context["owner_token"], context["control_revision"])
        return {"status": "not_executed", "code": "human_inputs_changed", "error": str(error),
                "changed_versions": sorted(changed), "superseded_work": receipt, "next_action": "observe_and_choose"}

    def _audit_prerequisites(self, audit):
        from ..research.service import ResearchService
        science = ResearchService(self.db.conn)
        for item in (audit or {}).get("prerequisites", []):
            condition, reference = item.get("condition"), item.get("reference")
            if condition == "eligible":
                met = science.eligibility(reference)["qualification"] == "eligible"
            elif condition == "current_version":
                version = science.get_version(reference)
                met = bool(version and not science._version_issues(version))
            elif condition == "admitted_evidence":
                row = self.db.fetchone("SELECT status FROM evidence WHERE evidence_id=?", (reference,))
                met = bool(row and row["status"] == "admitted")
            elif condition == "resolved_requirement":
                met = any(reference == req.get("requirement_id") and not
                          any(reference == opened.get("requirement_id") for opened in a["eligibility"]["open_requirements"])
                          and a["eligibility"]["qualification"] == "eligible"
                          for a in science.snapshot()["artifacts"] for req in a["requirements"])
            else:
                met = False
            if not met:
                raise FrameworkError("audit_prerequisite_open", "Unverified dispatch prerequisite: " + str(item))

    def _supersede_changed_scope(self, step, observation, *, current_observation=None):
        """Invalidate obsolete frozen work before buying any selection or audit."""
        from ..execution.read_scope import read_scope
        from ..execution.store import has_table, transaction
        from ..research.service import ResearchService
        from .science import PolicyScienceService

        prior_decision_pre = json.loads(step.get("decision_json") or "{}")
        selection_job_pre = step.get("decision_job_id")
        if (
            current_observation is None
            and selection_job_pre
            and not prior_decision_pre
            and not step.get("audit_job_id")
            and not step.get("action_job_id")
            and not any(
                has_table(self.db.conn, table)
                and self.db.fetchone("SELECT 1 FROM " + table + " WHERE job_id=? LIMIT 1", (selection_job_pre,))
                for table in ("execution_operations", "calls")
            )
        ):
            current_observation = self._research_snapshot()

        with transaction(self.db.conn):
            old_contract = (observation.get("research", {}).get("topic_contract") or {}).get("version_id")
            old_mandate = (observation.get("mandate") or {}).get("version_id")
            current_contract = (ResearchService(self.db.conn).current_contract() or {}).get("version_id")
            current_mandate = (PolicyScienceService(self.db.conn).mandate() or {}).get("version_id")
            changed = {field: {"original": original, "current": current}
                       for field, original, current in (("topic_contract_version", old_contract, current_contract),
                                                       ("mandate_version", old_mandate, current_mandate))
                       if original is not None and original != current}
            from ..research.policy import active_policy, is_light
            prior_decision = json.loads(step.get("decision_json") or "{}")
            selection_job = step.get('decision_job_id')
            unstarted = not prior_decision and not step.get('audit_job_id') and not step.get('action_job_id')
            if selection_job:
                unstarted = unstarted and not any(has_table(self.db.conn,table) and self.db.fetchone(
                    'SELECT 1 FROM '+table+' WHERE job_id=? LIMIT 1',(selection_job,))
                    for table in ('execution_operations','calls'))
            if unstarted and (current_observation is not None or selection_job):
                # A persisted empty job is not a purchased decision. Recovery
                # may have published new evidence while this slot was paused.
                if current_observation is None:
                    with read_scope(self.db.conn, stable_transaction=True):
                        current_observation = self._research_snapshot()
                original = observation.get("scientific_snapshot_token")
                current = current_observation.get("scientific_snapshot_token")
                if original is not None and current is not None and original != current:
                    changed["scientific_snapshot_token"] = {"original": original, "current": current}
            if (prior_decision.get("action") == "conclude" and is_light(active_policy(self.db.conn))
                    and prior_decision.get("review_policy_version") != active_policy(self.db.conn)):
                changed["review_policy_version"] = {"original": prior_decision.get("review_policy_version"),
                                                     "current": active_policy(self.db.conn)}
            if not changed:
                return False
            context = current_context(self.db.conn)
            receipts = []
            for job in dict.fromkeys(step.get(key) for key in ("decision_job_id", "audit_job_id", "action_job_id")):
                if job:
                    receipts.append(self.runtime.supersede_scientific_work(
                        job, context["owner_token"], context["control_revision"]))
            prior = json.loads(step.get("result_json") or "{}")
            result = {**(prior if isinstance(prior, dict) else {"original_result": prior}),
                      "continuation_status": "stale", "scope_change": changed,
                      "superseded_work": receipts, "next_action": "observe_and_choose"}
            self.db.execute("UPDATE policy_steps SET status='stale',result_json=? WHERE step_id=?",
                            (_json(result), step["step_id"]))
            return True

    def _continuing_preparation(self, step, decision, view):
        from .technical_recovery import continuing
        if continuing(self.db.conn, step, decision, view):
            return True
        if step.get("status") != "resource_waiting" or decision.action != "implement_experiment":
            return False
        from ..research.service import ResearchService
        plan = ResearchService(self.db.conn).get_version(decision.target_version)
        return bool(plan and not ResearchService(self.db.conn)._version_issues(plan)
                    and (view.get("mandate") or {}).get("mandate_version") == decision.mandate_version
                    and decision.parameters.get("preparation_protocol") == "experiment-preparation/v1")

    def _run_research(self):
        from .science import PolicyScienceService
        from ..research.service import ResearchService
        science = PolicyScienceService(self.db.conn)
        science.initialize()
        research = ResearchService(self.db.conn)
        research.initialize()
        if self.mode == "live":
            self.db.meta_set("research_mode", "live")
        contract = research.current_contract()
        if contract:
            science.ensure_mandate(contract["version_id"])
        science.configure_research_tree(self.config, self.execution_id)
        from .plan_completion import enabled as delivery_enabled, closing, begin
        if delivery_enabled(self.db.conn) and (not closing(self.db.conn)
                or closing(self.db.conn)['execution_id'] != self.execution_id):
            marker = self.config.get('research_route_continuation') or {}
            reserve_authority = (marker.get('scientific_revision') or {}).get('reserve_closeout_sha256')
            if reserve_authority and closing(self.db.conn):
                begin(self.db.conn, trigger='budget_reserve', reason='Continue the exact frozen reserve closeout after source repair',
                      basis={'reserve_closeout_sha256':reserve_authority}, execution_id=self.execution_id)
            from .user_wait import delivery_requests
            answered = delivery_requests(self.db.conn, self.execution_id)
            if answered and all(q['answered'] for q in answered):
                response = answered[-1]['response']
                if isinstance(response.get('answer'), dict) and response['answer'].get('resolution') == 'deliver_current':
                    begin(self.db.conn, trigger='user_request', reason='The user requested the current best complete design',
                        basis={'response_id':response['response_id']}, execution_id=self.execution_id)
        self.runtime.reconcile(self.execution_id)
        self._record_run()
        from .mainline_transition import consume_captured_sources
        consume_captured_sources(self.db, self.config)
        terminal = self.db.fetchone("SELECT result_json FROM policy_steps WHERE policy_run_id=? AND action IN ('conclude','handoff_writing') "
                                    "AND status IN ('done','done_recovered') ORDER BY step DESC LIMIT 1", (self.run_id,))
        if terminal and terminal["result_json"]:
            prior_result = json.loads(terminal["result_json"])
            if prior_result.get("status") in {"design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready", "inconclusive", "writing_ready"}:
                return self._run_status(prior_result["status"])
        for number in self._step_numbers():
            context = current_context(self.db.conn)
            self.runtime.assert_dispatch(self.execution_id, context["owner_token"], context["control_revision"])
            existing_decision = self.db.fetchone('SELECT decision_job_id FROM policy_steps WHERE policy_run_id=? AND step=?', (self.run_id,number))
            if not existing_decision or not existing_decision['decision_job_id']:
                from .core_review_completion import drain_pending
                drain_pending(self.db,self.execution_id)
            science.sync_families()
            unresolved_step = self.db.fetchone("SELECT 1 FROM policy_steps WHERE policy_run_id=? AND status NOT IN ('done','done_recovered','audit_revise','audit_reject','stale','dry_run','isolated') LIMIT 1", (self.run_id,))
            if not unresolved_step:
                from .plan_completion import maybe_begin_reserve
                maybe_begin_reserve(self)
            tree_state = None if unresolved_step else science.advance_research_tree()
            from .research_tree import TERMINAL_TARGETS
            if tree_state and tree_state['status'] in TERMINAL_TARGETS | {'inconclusive'}:
                from .validation_checkpoints import enforce as enforce_checkpoint
                enforce_checkpoint(self, self._research_snapshot())
                return self._run_status(tree_state['status'])
            existing = self.db.fetchone(
                "SELECT status, decision_job_id, decision_json FROM policy_steps WHERE policy_run_id=? AND step=?",
                (self.run_id, number),
            )
            fresh = None
            has_recovered_decision = bool(
                existing and existing["status"] == "technical_recovery_ready" and existing["decision_json"]
            )
            if not existing or (not existing["decision_job_id"] and not has_recovered_decision):
                from .offers import independent_output_work
                fresh = self._research_snapshot()
                from .validation_checkpoints import enforce as enforce_checkpoint
                enforce_checkpoint(self, fresh)
                from .supervision import execution_failure
                failure = execution_failure(self.db.conn, fresh)
                if failure:
                    from .supervision import pause_for_diagnosis
                    pause_for_diagnosis(self, failure['code'], failure)
                    result = self._run_status('waiting_engineering' if failure['code'] == 'mandatory_action_unavailable'
                                              else 'waiting', failure['code'])
                    result['diagnostics'] = failure
                    return result
                pending = [item for item in fresh.get("output_pending", []) if item.get("status") == "blocked"]
                from .source_reading import required_source_work_available, required_source_waits
                if ((fresh.get('topic_core') or {}).get('stage')=='source_reading'
                        and required_source_waits(fresh)
                        and not required_source_work_available(fresh)):
                    result=self._run_status('source_alternatives_exhausted','Required selected sources have no executable reading action')
                    result['source_access_waits']=fresh['source_access_waits']
                    recovery=(fresh.get('topic_core') or {}).get('source_recovery')
                    if recovery:
                        result['source_recovery']=recovery
                        result['resource_boundary']={'code':'source_recovery_'+recovery['status'],
                            'required_source_refs':[w['source_ref'] for w in required_source_waits(fresh)],
                            'user_material_required':False,
                            'reason':'No executable source alternative remains within the current candidate pool and bounded reviewed revisions.'}
                    return result
                from ..research.policy import is_light
                from .light import work_available
                if is_light(fresh.get("review_policy_version")) and not pending and not work_available(fresh):
                    return self._run_status("technical_blocked", "No actionable work remains under the current bindings; inspect the recorded blockers")
                if pending and not independent_output_work(fresh):
                    result = self._run_status("output_blocked", "Original outputs need recovery before further dependent work")
                    result["diagnostics"] = {"output_pending": pending}
                    return result
                if (any(f['next_action'] == 'isolate_and_replan' for f in fresh.get('task_failures', []))
                        and not independent_output_work(fresh)):
                    return self._run_status('waiting_engineering', 'Isolated tasks have no remaining concrete independent work')
            step = self._step(number)
            if step["status"] in {"done", "done_recovered", "audit_revise", "audit_reject", "stale", "dry_run", "isolated"}:
                continue
            deferred = (closing(self.db.conn) or {}).get('deferred_reviews', [])
            if any(d['root_job_id'] == step.get('action_job_id') for d in deferred):
                self._update_step(step['step_id'], status='isolated', result_json=_json({
                    'status':'review_deferred_for_delivery', 'prior_step_status':step['status'],
                    'prior_result':json.loads(step.get('result_json') or '{}'),
                    'delivery':closing(self.db.conn), 'scientific_acceptance':False}))
                continue
            observation = json.loads(step["observation_json"])
            committed = self._committed_action(step)
            if committed:
                decision, result = committed
                self._complete_research_step(science, step, decision, result, observation, recovered=True)
                if decision.action in {"conclude", "handoff_writing"} and result.get("status") not in {"direction_abandoned", "closing"}:
                    return self._run_status(result["status"])
                if decision.action == "request_user_input" and not decision.parameters.get("independent_work_remaining", False):
                    return self._run_status(result.get("status", "needs_user_decision"))
                continue
            from .author_review import supersede_unstarted
            if supersede_unstarted(self, step):
                continue
            if self._supersede_changed_scope(step, observation,
                    current_observation=fresh if fresh is not None and existing and not existing["decision_job_id"] else None):
                continue
            if step["status"] == "output_waiting":
                from .offers import independent_output_work
                fresh = self._research_snapshot()
                pending = [item for item in fresh.get("output_pending", [])
                           if item.get("action_job_id") == step.get("action_job_id")]
                if any(item.get("status") == "stale" for item in pending):
                    prior = json.loads(step.get("result_json") or "{}")
                    self._update_step(step["step_id"], status="stale", result_json=_json({
                        **prior, "continuation_status": "stale", "output_pending": pending}))
                    continue
                blocked = any(item.get("status") == "blocked" for item in pending)
                if blocked:
                    if independent_output_work(fresh):
                        continue
                    result = self._run_status("output_blocked", step.get("error"))
                    result["diagnostics"] = json.loads(step.get("result_json") or "{}")
                    return result
            if self._budget()["available_microusd"] <= 0 and not step.get("decision_job_id"):
                raise RuntimeControlError("budget_exceeded", "Research execution budget is exhausted")
            try:
                decision = self._choose(step, observation)
            except Exception as error:
                raise_if_control(error)
                if getattr(error, 'code', None) == "author_review_waiting":
                    return self._run_status("technical_blocked", error)
                from .failure_recovery import capture
                from .offers import independent_output_work
                saved = self.db.fetchone('SELECT * FROM policy_steps WHERE step_id=?', (step['step_id'],))
                chosen = json.loads(saved['offer_json'] or '{}')
                if not saved['decision_job_id']:
                    return self._run_status('waiting_engineering', error)
                task = {'action': chosen.get('action', 'policy_selection'),
                    'artifact_kind': chosen.get('artifact_kind'), 'target_version': chosen.get('target_version'),
                    'parameters': chosen.get('parameters', {})}
                failure = capture(self.db.conn, task, observation, error, job_id=saved['decision_job_id'],
                    step_id=step['step_id'], decision_job_id=saved['decision_job_id'], phase='decision')
                finish_job(self.db, saved['decision_job_id'], status='failed', error=error)
                self._update_step(step['step_id'], status='isolated', error=str(error), result_json=_json(failure))
                if failure['next_action'] == 'pause_for_reconciliation':
                    return self._run_status('waiting_reconciliation', error)
                if failure['next_action'] == 'bounded_replan' or chosen and independent_output_work(self._research_snapshot()):
                    continue
                return self._run_status('waiting_engineering', error)
            if self.research_protocol:
                current = self._research_snapshot()
                try:
                    continuing = (self._continuing_review(step, decision)
                                  or self._continuing_source(step, decision, observation, current)
                                  or self._continuing_author(step, decision, current)
                                  or self._continuing_assessment(step, decision)
                                  or self._continuing_preparation(step, decision, current))
                except RuntimeControlError as error:
                    if error.code != "runtime_inputs_changed":
                        raise
                    self._update_step(step["step_id"], status="stale", error=str(error))
                    continue
                if current["scientific_snapshot_token"] != observation["scientific_snapshot_token"] and not continuing:
                    self._update_step(step["step_id"], status="stale", error="Scientific inputs changed before action audit")
                    continue
            try:
                audit = self._audit(step, decision, observation) if self.execute and requires_audit(decision) else None
            except Exception as error:
                raise_if_control(error)
                from .failure_recovery import capture
                failure = capture(self.db.conn, decision, observation, error,
                    job_id=step.get('audit_job_id') or step['decision_job_id'],
                    step_id=step['step_id'], decision_job_id=step.get('decision_job_id'), phase='audit')
                self._update_step(step['step_id'], status='isolated', error=str(error), result_json=_json(failure))
                if failure['next_action'] == 'pause_for_reconciliation':
                    return self._run_status('waiting_reconciliation', error)
                from .offers import independent_output_work
                if independent_output_work(self._research_snapshot()):
                    continue
                return self._run_status('waiting_engineering', error)
            if audit and audit["verdict"] != "approve":
                feedback = {"status": "not_executed", "code": "audit_" + audit["verdict"],
                            "error": audit.get("reason"), "audit_job_id": step.get("audit_job_id"),
                            "next_action": "observe_and_choose",
                            "outcome": {"execution_result": "not_executed", "research_progress": "none",
                                        "scientific_admission": None}}
                self._update_step(step["step_id"], status="audit_" + audit["verdict"], error=audit.get("reason"),
                                  result_json=_json(feedback), cost_microusd=self._step_cost(step))
                from .light import remember_rejection
                remember_rejection(self.db.conn, decision, self._research_snapshot(), feedback["code"], step_id=step["step_id"])
                continue
            if not self.execute:
                self._update_step(step["step_id"], status="dry_run")
                return self._run_status("dry_run")
            fresh = self._research_snapshot()
            continuing_review = self._continuing_review(step, decision)
            continuing_source = self._continuing_source(step, decision, observation, fresh)
            try:
                continuing_author = self._continuing_author(step, decision, fresh)
            except RuntimeControlError as error:
                if error.code != "runtime_inputs_changed":
                    raise
                self._update_step(step["step_id"], status="stale", error=str(error))
                continue
            continuing_preparation = self._continuing_preparation(step, decision, fresh)
            continuing = (continuing_review or continuing_source or continuing_author or continuing_preparation
                          or self._continuing_assessment(step, decision))
            if fresh["scientific_snapshot_token"] != observation["scientific_snapshot_token"] and not continuing:
                self._update_step(step["step_id"], status="stale", error="Scientific inputs changed; observe again")
                continue
            require_valid(decision, observation if continuing else fresh, allow_new_version=True,
                          remaining_microusd=max(0, self._budget()["available_microusd"]))
            try:
                self._audit_prerequisites(audit)
            except FrameworkError as error:
                self._update_step(step["step_id"], status="audit_revise", error=str(error))
                from .light import remember_rejection
                remember_rejection(self.db.conn, decision, self._research_snapshot(), error.code, step_id=step["step_id"])
                continue
            action_job = step.get("action_job_id")
            if not action_job:
                action_job = start_job(self.db, kind="policy_" + decision.action, phase="policy_dispatch",
                    payload={"step_id": step["step_id"], "decision": decision.model_dump(mode="json"),
                             "target_version_id": decision.target_version,
                             "scientific_inputs": {"topic_contract_version": decision.contract_version,
                                "version_ids": sorted(set(decision.parent_versions) | ({decision.target_version} if decision.target_version else set())),
                                "selection_revision": decision.expected_selection_revision,
                                "active_path_revision": decision.expected_active_path_revision,
                                "evidence_bindings": {ref: observation["evidence_bindings"][ref] for ref in decision.evidence_refs
                                                      if ref in observation["evidence_bindings"]},
                                "mandate_version": decision.mandate_version}},
                    action_budget_microusd=decision.budget_microusd)
                self._update_step(step["step_id"], action_job_id=action_job, status="running")
                step["action_job_id"] = action_job
            job = self.db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (action_job,))
            from .review_output_recovery import unfinished_review
            if job["status"] == "done" and job["result"] and not unfinished_review(json.loads(job['result'])):
                result = json.loads(job["result"])
            else:
                with job_scope(self.db, action_job, budget_microusd=decision.budget_microusd):
                    if hasattr(science, "apply_audit") and audit:
                        from .audit import record_problem_conditions
                        record_problem_conditions(self.db.conn, audit, step_id=step["step_id"], job_id=step["audit_job_id"])
                        try:
                            progress = science.apply_audit(audit, step["step_id"])
                            if progress.get("rejected_annotations"):
                                self.db.event("policy", "progress_annotations_rejected", step["step_id"], progress)
                        except FrameworkError as error:
                            # Progress annotations are not a second scientific gate.
                            # The action audit still gated dispatch; invalid progress
                            # evidence must not be written or block the action.
                            if error.code not in {"progress_evidence_missing", "progress_evidence_unrelated",
                                                  "progress_outcome_missing", "progress_assessment_invalid",
                                                  "progress_assessment_conflict", "audit_not_independent"}:
                                raise
                            self.db.event("policy", "progress_assessment_rejected", step["step_id"],
                                          {"error_code": error.code, "error": str(error), "audit_job_id": step.get("audit_job_id")})
                    if hasattr(self.dispatcher, "set_execution_context"):
                        self.dispatcher.set_execution_context({"source": "policy", "actor": "policy-commander",
                            "policy_run_id": self.run_id, "policy_step_id": step["step_id"],
                            "execution_id": self.execution_id, "job_id": action_job}, decision, audit)
                    try:
                        result = self.dispatcher.dispatch(decision)
                        if decision.action == "implement_experiment" and result.get("status") == "needs_resources":
                            finish_job(self.db, action_job, status="waiting", result=result)
                            self._update_step(step["step_id"], status="resource_waiting", result_json=_json(result))
                            return self._run_status("needs_resources")
                        finish_job(self.db, action_job, result=result)
                    except Exception as error:
                        superseded = self._reobserve_human_edit(decision, action_job, error)
                        if superseded is not None:
                            result = superseded
                        else:
                            raise_if_control(error)
                            if getattr(error, "code", None) == "output_contract_blocked":
                                from .offers import independent_output_work
                                from .failure_recovery import capture
                                failure = capture(self.db.conn, decision, observation, error, job_id=action_job,
                                    step_id=step['step_id'], decision_job_id=step.get('decision_job_id'))
                                blocked = self._block_output(step, action_job, error, "action", raise_error=False)
                                if failure['next_action'] == 'isolate_and_replan':
                                    self._update_step(step['step_id'], status='isolated', result_json=_json(failure))
                                    if independent_output_work(self._research_snapshot()):
                                        continue
                                    return self._run_status('waiting_engineering', error)
                                if independent_output_work(self._research_snapshot()):
                                    self._update_step(step["step_id"], status="output_waiting")
                                    continue
                                raise blocked from error
                            finish_job(self.db, action_job, status="failed", error=error)
                            from .failure_recovery import capture
                            failure = capture(self.db.conn, decision, observation, error, job_id=action_job,
                                step_id=step['step_id'], decision_job_id=step.get('decision_job_id'))
                            result = {'status': 'not_executed', **failure, 'error': str(error)}
                            if failure['category'] == 'source_unavailable':
                                result.update(wait_scope='source',
                                    source_ref=decision.parameters.get('hit_id') or decision.target,
                                    public_source_receipt=getattr(error, 'public_source_receipt', None),
                                    source_wait=getattr(error, 'source_wait', None))
                            elif failure['category'] == 'authorization':
                                result = science.request_user_input({'status': 'needs_resources', 'question': str(error),
                                    'reason': 'Required configuration or authorization is unavailable for ' + decision.action,
                                    'expected_mandate_version': decision.mandate_version,
                                    'idempotency_key': action_job + ':resource-request', 'job_id': action_job})
                                self._update_step(step['step_id'], status='done', result_json=_json(result), error=str(error))
                                return self._run_status('needs_resources', error)
                            elif failure['next_action'] == 'pause_for_reconciliation':
                                self._update_step(step['step_id'], status='failed', error=str(error), result_json=_json(failure))
                                return self._run_status('waiting_reconciliation', error)
                            elif failure['next_action'] == 'isolate_and_replan':
                                self._update_step(step['step_id'], status='isolated', error=str(error), result_json=_json(failure))
                                from .offers import independent_output_work
                                if independent_output_work(self._research_snapshot()):
                                    continue
                                return self._run_status('waiting_engineering', error)
            self._complete_research_step(science, step, decision, result, observation)
            if step.get("recovered_review_output") and (result.get("status") == "not_executed" or unfinished_review(result)):
                detail = result.get("error") or result.get("review_status") or "review_recovery_unrecoverable"
                self._update_step(step["step_id"], status="isolated", error=str(detail), result_json=_json(result))
                return self._run_status("waiting_engineering", "Review recovery made no progress: " + str(detail))
            if result.get("status") == "not_executed":
                from .light import remember_rejection
                remember_rejection(self.db.conn, decision, self._research_snapshot(), result.get("code"), step_id=step["step_id"])
                continue
            if decision.action in {"conclude", "handoff_writing"}:
                status = result.get("status", decision.parameters.get("status"))
                if status not in {"direction_abandoned", "closing"}:
                    return self._run_status(status)
            if decision.action == "request_user_input":
                # Independent authorized work remains possible; a request alone never means science failed.
                if not decision.parameters.get("independent_work_remaining", False):
                    return self._run_status(result.get("status", "needs_user_decision"))
    def _run(self):
        return self._run_research() if self.research_protocol else self._run_legacy()

    def run(self):
        owns = current_context(self.db.conn) is None
        result = None
        try:
            if owns and self.execution_id is None:
                # Freeze the Policy identity before initialization can fail.
                execution = self.runtime.submit({"kind":"policy", "policy_run_id":self.run_id},
                    idempotency_key="policy-start:" + self.run_id, config=self.config,
                    budget_microusd=self.budget_microusd, source="system", actor="policy-commander")
                self.execution_id = execution["execution_id"]
            with execution_scope(self.db, kind="policy", config=self.config, budget_microusd=self.budget_microusd,
                                 source="system", actor="policy-commander", execution_id=self.execution_id) as execution:
                self.execution_id = execution["execution_id"]
                self.config = execution["config"]
                try:
                    result = self._run()
                except Exception as error:
                    raise_if_control(error)
                    status = {"invalid_policy_decision": "invalid_decision", "audit_failed": "audit_failed",
                              "audit_missing": "audit_missing", "output_contract_blocked": "output_blocked",
                              "no_legal_offers": "no_legal_action"}.get(getattr(error, "code", None), "dispatch_failed")
                    result = self._run_status(status, error)
                    if getattr(error, "diagnostics", None):
                        result["diagnostics"] = error.diagnostics
                from .plan_completion import maybe_close
                if maybe_close(self, result):
                    # This is the same owner/run, using its recorded closing
                    # transition. A failed closing author is not replayed here.
                    try:
                        result = self._run()
                    except Exception as error:
                        raise_if_control(error)
                        result = self._run_status('output_blocked', error)
                        result['diagnostics'] = getattr(error, 'diagnostics', {})
                if owns or self.runtime.get_execution(self.execution_id)["command"].get("kind") == "policy":
                    state = "completed" if result["status"] in {"done", "design_ready", "proposal_reviewed", "plan_reviewed", "plan_delivered", "preparation_ready", "inconclusive", "writing_ready"} else "waiting"
                    if result["status"] in {"dispatch_failed", "audit_failed", "invalid_decision"}:
                        state = "failed"
                        from ..experiments.responsibility import enabled
                        if result['status']=='dispatch_failed' and enabled(self.db.conn,self.execution_id):
                            state='waiting'
                    self.runtime.finish(self.execution_id, state, result=result, error=result.get("error") if state == "failed" else None)
                return result
        except FrameworkError as error:
            if self.execution_id:
                execution = self.runtime.get_execution(self.execution_id)
                self._project_control_interruption(execution, error)
                if not owns:
                    self._run_status("paused_budget" if error.code == "budget_exceeded" else "waiting", error)
                    raise
                status = execution["status"]
                result = self._run_status("paused_budget" if error.code == "budget_exceeded" else status, error)
                return result
            raise
        finally:
            self.db.close()
            if result is not None:
                try:
                    from .delivery import export
                    result['delivery'] = export(self.workspace, self.workspace / 'deliveries', policy_run_id=self.run_id)
                except Exception as error:
                    # A disk/projection failure must not replace the original
                    # research outcome or trigger another scientific attempt.
                    import logging
                    result['delivery_error'] = {'code': getattr(error, 'code', type(error).__name__),
                                                'message': str(error)}
                    logging.getLogger(__name__).warning('Saved progress export failed: %s', error)
