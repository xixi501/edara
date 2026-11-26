"""R5 orchestration over R1 science, R2 effects and R3 research authority.

Archived study commitments and independently recomputed results are adapted here;
no historical ScienceRepository, resource ledger or fixture outcome is revived.
Construction and every view are side-effect free.
"""
from __future__ import annotations

from ..execution.read_scope import scoped_read

import ast
import json
import math
import uuid
from contextlib import nullcontext
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..execution.context import current_context, require_job, job_scope
from ..execution.service import RuntimeService
from ..research.service import ResearchService
from .models import ImplementationBundle, ReferenceImplementation, resolve_model_bindings
from . import store

MODEL_SYSTEM = ("Perform only the delegated experiment task using the supplied frozen packet. "
    "Return the exact JSON schema. Preserve scientific definitions, failures and uncertainty. "
    "Do not execute, grant authority, or approve your own work.")


def model_system(packet):
    if packet.get('responsibility_policy') == 'system-preparation/v1':
        from .responsibility import GUIDANCE
        return 'Return the declared preparation action schema. ' + GUIDANCE + ' Request typed tools for authorized preparation; never issue arbitrary host commands or approve your own work.'
    return MODEL_SYSTEM


class ExperimentService:
    def __init__(self, conn, root=None):
        self.conn = conn
        self.research = ResearchService(conn)
        path = conn.execute("PRAGMA database_list").fetchone()[2]
        self.root = Path(root) if root else Path(path).parent / "experiment-assets"

    def initialize(self):
        self.research.initialize()
        RuntimeService(self.conn).initialize()
        store.initialize(self.conn)
        from .resources import ResourceService
        ResourceService(self.conn, self.root).initialize()

    def get(self, identity):
        value = store.public(store.get(self.conn, identity))
        if value is None:
            raise FrameworkError("experiment_fact_missing", identity)
        return value

    def receipt(self, idempotency_key):
        saved = store.row(self.conn, "SELECT result_json,job_id FROM research_commands WHERE idempotency_key=?",
                          ("experiment:" + idempotency_key,)) if store.has_table(self.conn, "research_commands") else None
        return {**json.loads(saved["result_json"]), "job_id": saved["job_id"]} if saved else None

    def get_experiment(self, identity):
        value = self.get(identity)
        if value["fact_kind"] != "commitments":
            raise FrameworkError("experiment_not_found", identity)
        value["results"] = [store.public(v) for v in store.values(self.conn, "result_manifests") if v["commitment_id"] == identity]
        return value

    def get_result(self, identity):
        value = self.get(identity)
        if value["fact_kind"] != "result_manifests":
            raise FrameworkError("result_not_found", identity)
        value["analyses"] = [store.public(v) for v in store.values(self.conn, "analysis_results") if v["result_id"] == identity]
        return value

    def result_packet(self, identity):
        result = self.get_result(identity)
        return {"result": result, "commitment": self.get(result["commitment_id"]),
                "plan": self.research.get_version(result["plan_version_id"]),
                "purpose": "Assess the saved facts; do not invent missing observations or suppress failures."}

    @scoped_read
    def snapshot(self):
        from .responsibility import read_mandate
        from .resources import ResourceService
        artifacts = self.research.snapshot()["artifacts"]
        plans = [a for a in artifacts if a["kind"] == "experiment_plan"]
        value = {"plans": plans, "mandate": read_mandate(self.conn),
                 "environments": [store.public(v) for v in store.values(self.conn, "environments")],
                 "implementations": [store.public(v) for v in store.values(self.conn, "implementations")],
                 "validations": [store.public(v) for v in store.values(self.conn, "validations")],
                 "experiments": [store.public(v) for v in store.values(self.conn, "commitments")],
                 "results": [store.public(v) for v in store.values(self.conn, "result_manifests")],
                 "analyses": [store.public(v) for v in store.values(self.conn, "analysis_results")],
                 "handoffs": [store.public(v) for v in store.values(self.conn, "handoffs")],
                 "resources": ResourceService(self.conn, self.root).list(),
                 "preparations": [store.public(v) for v in store.values(self.conn, "preparations")], "ui_actions": []}
        from .tasks import active_view
        value['preparation_tasks']=active_view(self.conn)
        mandate = value["mandate"] or {}
        authorized = "execute_experiment" in mandate.get("allowed_actions", []) and mandate.get("active", False)
        plan_authorized = bool(mandate.get("plan_proposal_version_id")) and mandate.get("active", False)
        proposals = [v for v in artifacts if v["kind"] == "proposal" and v["eligibility"]["qualification"] == "eligible"]
        value["ui_actions"].extend([
            {"action": "authorize_experiments", "enabled": bool(mandate) and not authorized and not plan_authorized and len(proposals) == 1,
             "reason": "计划阶段已授权" if plan_authorized else "实验阶段已授权" if authorized else "" if len(proposals) == 1 else "需要一个确切合格的Proposal",
             "refs": {"expected_mandate_version": mandate.get("mandate_version"), "scope": "plan",
                      "expected_proposal_version": proposals[0]["version_id"] if len(proposals) == 1 else None}},
            {"action": "prepare_resources", "enabled": authorized, "reason": "" if authorized else "尚未授权实验阶段",
             "refs": {"mandate_version": mandate.get("mandate_version")}}])
        for plan in plans:
            if not authorized and not mandate.get("preparation_plan_version_id"):
                value["ui_actions"].append({"action": "authorize_preparation", "enabled": plan["eligibility"]["qualification"] == "eligible",
                    "reason": "", "refs": {"scope": "preparation", "expected_plan_version": plan["version_id"],
                        "expected_mandate_version": mandate.get("mandate_version")}})
            base = {"plan_version_id": plan["version_id"], "expected_plan_head": plan["version_id"],
                    "expected_topic_contract_version": plan["topic_contract_version"],
                    **({"scope": "preparation"} if mandate.get("preparation_plan_version_id") else {}),
                    "mandate_version": (value["mandate"] or {}).get("mandate_version")}
            eligible = plan["eligibility"]["qualification"] == "eligible"
            value["ui_actions"].append({"action": "implement_experiment", "enabled": eligible and (authorized or bool(mandate.get("preparation_plan_version_id"))),
                "reason": "尚未授权实现或执行" if not (authorized or mandate.get("preparation_plan_version_id")) else "" if eligible else "实验计划尚未取得设计资格", "refs": base})
            for bundle in value["implementations"]:
                if bundle["plan_version_id"] != plan["version_id"]:
                    continue
                refs = {**base, "implementation_id": bundle["id"]}
                ready = self.preview(refs)
                value["ui_actions"].extend([
                    {"action": "verify_implementation", "enabled": eligible and authorized, "reason": "尚未授权实现或执行" if not authorized else "" if eligible else "计划资格已失效", "refs": refs},
                    {"action": "execute_experiment", "enabled": ready["can_execute"], "reason": ", ".join(ready["blocking_reasons"]),
                     "refs": {**refs, "expected_preview_fingerprint": ready["binding_fingerprint"]}}])
        for result in value["results"]:
            value["ui_actions"].append({"action": "analyze_result", "enabled": result["execution_status"] == "succeeded",
                "reason": "" if result["execution_status"] == "succeeded" else "原实验结果尚不完整", "refs": {"result_id": result["id"], "plan_version_id": result["plan_version_id"]}})
        for version in self.research.snapshot()["artifacts"]:
            if version["kind"] == "study_synthesis":
                eligible = version["eligibility"]["qualification"] == "eligible"
                value["ui_actions"].append({"action": "handoff_writing", "enabled": eligible,
                    "reason": "" if eligible else "研究综合材料尚未取得写作资格", "refs": {"version_id": version["version_id"], "synthesis_version_id": version["version_id"]}})
        for action in value['ui_actions']:
            if action['action']=='implement_experiment' and any(t['plan_version_id']==action['refs'].get('plan_version_id') and t['effective_state'] not in {'completed','done','superseded'} for t in value['preparation_tasks']):
                action.update(enabled=False,reason='已有准备任务；请在运行页继续或处理原任务，不要重新委派')
        value["snapshot_token"] = store.digest(value)
        return value

    def _authority(self, job_id):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=job_id)
        context = require_job(self.conn, job_id)
        execution = RuntimeService(self.conn).get_execution(context["execution_id"])
        from .bindings import effective_config
        execution = {**execution, "config": effective_config(self.conn, job_id=job_id)}
        return context, execution

    @scoped_read
    def _check_plan(self, identity, mandate_version=None, *, action="execute_experiment", readiness_replay=False):
        from .responsibility import deny_plan_execution, require_mandate
        deny_plan_execution(self.conn)
        plan = self.research.get_version(identity)
        if not plan or plan["kind"] != "experiment_plan":
            raise FrameworkError("experiment_plan_missing", str(identity))
        if self.research._version_issues(plan):
            raise FrameworkError("stale_snapshot", "The exact experimental design is no longer current")
        mandate = require_mandate(self.conn, mandate_version or plan["payload"]["mandate_version"], research=self.research)
        if action not in mandate["allowed_actions"]:
            raise FrameworkError("experiment_not_authorized", "Research authority does not include " + action)
        if mandate.get("preparation_plan_version_id") and action != "execute_experiment":
            original = self.research.get_version(mandate["preparation_plan_version_id"])
            if not original or original["artifact_id"] != plan["artifact_id"] or original["payload"]["proposal_version_id"] != plan["payload"]["proposal_version_id"]:
                raise FrameworkError("preparation_plan_mismatch", "Preparation is bound to the authorized Plan lineage")
        context = current_context(self.conn)
        execution = RuntimeService(self.conn).get_execution(context["execution_id"]) if context else None
        if execution and execution["config"].get("authorization_scope") == "research_preparation":
            from .responsibility import preparation_authorized
            if action not in {"implement_experiment", "verify_implementation", "prepare_resources"}:
                raise FrameworkError("experiment_not_authorized", "Research preparation cannot authorize formal experiment execution")
            if not preparation_authorized(self.conn, execution["config"], plan_version_id=identity,
                                          mandate_version=mandate["mandate_version"], readiness_replay=readiness_replay):
                raise FrameworkError("preparation_plan_mismatch", "Research preparation requires the exact active reviewed Plan")
        qualification = self.research.eligibility(identity)
        if qualification["qualification"] != "eligible":
            raise FrameworkError("plan_ineligible", "Plan scientific eligibility or a due requirement is unresolved")
        from .resources import ResourceService
        resource_service = ResourceService(self.conn, self.root)
        for material in plan["payload"]["data"]:
            saved = resource_service.get(material["resource_id"])
            if not saved or saved["sha256"] != material["content_hash"]:
                raise FrameworkError("resource_changed", material["resource_id"])
            resource_service.read(material["resource_id"], material["consumer"])
        if execution and execution["config"].get("mode") == "live":
            pending, checked = [identity], set()
            while pending:
                next_id = pending.pop()
                if next_id in checked:
                    continue
                checked.add(next_id)
                target = self.research.get_version(next_id)
                if self.research.eligibility(target["version_id"]).get("mode") != "live":
                    raise FrameworkError("mode_mismatch", "Live experiments require a complete independently live-reviewed research chain")
                pending.extend(d["version_id"] for d in target["dependencies"])
        return plan

    def _command(self, kind, request, perform):
        from .responsibility import deny_plan_execution
        deny_plan_execution(self.conn, job_id=request.get('job_id'))
        if not request.get("idempotency_key"):
            raise FrameworkError("idempotency_required", "Experiment commands require a stable command key")
        # Actual execution/job identity is immutable provenance, not part of user request equivalence.
        command = {"kind": kind, "request": {k: v for k, v in request.items() if k not in {"job_id", "execution_context"}}}
        key = "experiment:" + request["idempotency_key"]
        replay = self.research._replay(key, command)
        if replay is not None:
            return replay
        self._authority(request["job_id"])
        from .bindings import ResourceBindingService
        ResourceBindingService(self.conn).pin(request["job_id"])
        result = perform()
        with store.transaction(self.conn):
            replay = self.research._replay(key, command)
            if replay is not None:
                return replay
            self.research._receipt(key, command, kind, request["job_id"], result)
            self.research._event(kind, result.get("id", request.get("plan_version_id", "experiment")), result)
        return result

    def authorize(self, request):
        from .responsibility import (
            EXPERIMENT_ACTIONS, EXPERIMENT_KINDS, MandatePolicy,
            deny_plan_execution, require_mandate, save_mandate,
        )
        deny_plan_execution(self.conn, job_id=request.get('job_id'))
        from ..research.policy import PLAN_POLICY
        expected_mandate_version = request["expected_mandate_version"]
        idempotency_key = request["idempotency_key"]
        reason = request["reason"]
        job_id = request["job_id"]
        scope = request.get("scope", "execution")
        expected_proposal_version = request.get("expected_proposal_version")
        expected_plan_version = request.get("expected_plan_version")
        cmd_req = {"expected_mandate_version": expected_mandate_version, "reason": reason, "job_id": job_id}
        if scope == "plan":
            cmd_req.update(scope=scope, expected_proposal_version=expected_proposal_version)
        elif scope == "preparation":
            cmd_req.update(scope=scope, expected_plan_version=expected_plan_version)
        elif scope != "execution":
            raise FrameworkError("authorization_scope_invalid", "Select plan or explicit experimental execution authority")
        cmd_key = "experiment-auth:" + idempotency_key
        with store.transaction(self.conn):
            replay = self.research._replay(cmd_key, cmd_req)
            if replay is not None:
                return replay
            context = current_context(self.conn)
            execution = RuntimeService(self.conn).get_execution(context["execution_id"]) if context else None
            if not context or not context.get("local") or not execution or execution["source"] != "human":
                raise FrameworkError("human_authorization_required", "Only a current human local command can authorize R5")
            require_job(self.conn, job_id, publish=True)
            if not isinstance(reason, str) or len(reason.strip()) < 3:
                raise FrameworkError("authorization_reason_required", "Record the reason for extending research to experiments")
            current = require_mandate(self.conn, expected_mandate_version, research=self.research, require_active=False)
            policy = MandatePolicy.model_validate({k: current[k] for k in MandatePolicy.model_fields if k in current}).model_dump(mode="json")
            if scope == "preparation":
                plan = self.research.get_version(expected_plan_version)
                if (not plan or plan["kind"] != "experiment_plan" or self.research._version_issues(plan)
                        or self.research.eligibility(expected_plan_version)["qualification"] != "eligible"):
                    raise FrameworkError("plan_ineligible", "Preparation requires the exact current reviewed Plan")
                if "execute_experiment" in current["allowed_actions"]:
                    raise FrameworkError("preparation_scope_conflict", "Narrow existing execution authority explicitly")
                RuntimeService(self.conn).assert_quiescent([expected_plan_version])
                policy.update(active=True, target_stage="experiment_plan", preparation_plan_version_id=expected_plan_version,
                    plan_proposal_version_id=plan["payload"]["proposal_version_id"],
                    allowed_actions=["inspect", "author_artifact", "review_version", "prepare_resources", "implement_experiment",
                                     "verify_implementation", "conclude", "request_user_input"],
                    allowed_artifact_kinds=["experiment_plan"])
                policy.pop("idea_portfolio", None)
                mandate = save_mandate(self.conn, {**policy, "topic_contract_version": current["topic_contract_version"],
                    "authorization": {"source": "human", "scope": scope, "actor": execution["actor"], "job_id": job_id,
                        "execution_id": execution["execution_id"], "reason": reason,
                        "command_idempotency_key": idempotency_key,
                        "search_requirement_reuse": {"mandate_version": expected_mandate_version,
                            "topic_contract_version": current["topic_contract_version"],
                            "proposal_version_id": policy["plan_proposal_version_id"]}}}, expected_mandate_version, job_id=job_id)
                res = {"status": "authorized", "scope": scope, "mandate": mandate, "mandate_version": mandate["mandate_version"],
                       "job_id": job_id, "budget_granted": False, "execution_authorized": False}
                self.research._receipt(cmd_key, cmd_req, "experiment_authorize", job_id, res)
                return res
            if scope == "plan":
                proposal = self.research.get_version(expected_proposal_version)
                if (not proposal or proposal["kind"] != "proposal" or self.research._version_issues(proposal)
                        or self.research.eligibility(expected_proposal_version)["qualification"] != "eligible"):
                    raise FrameworkError("proposal_not_ready", "Plan-only authorization requires the exact current eligible Proposal")
                if "execute_experiment" in current["allowed_actions"]:
                    raise FrameworkError("plan_scope_conflict", "Existing execution authority requires explicit scope revision, not implicit narrowing")
                transition_preview = self.research.review_policy_preview(PLAN_POLICY, author_review_routing="author-review/v1")
                if not transition_preview["applicable"]:
                    raise FrameworkError("plan_authorization_blocked", store.canonical(transition_preview["blocking_reasons"]))
                transition = self.research.apply_review_policy(transition_preview,
                    idempotency_key=idempotency_key + ":review-policy",
                    execution_context={"source": "human", "actor": execution["actor"]})
                policy.update(target_stage="experiment_plan", active=True,
                    allowed_actions=["inspect", "author_artifact", "review_version", "conclude", "request_user_input"],
                    allowed_artifact_kinds=["experiment_plan"], plan_proposal_version_id=expected_proposal_version)
                policy.pop("idea_portfolio", None)
                mandate = save_mandate(self.conn, {**policy, "topic_contract_version": current["topic_contract_version"],
                    "authorization": {"source": "human", "scope": "plan", "actor": execution["actor"],
                        "job_id": job_id, "execution_id": execution["execution_id"], "reason": reason,
                        "command_idempotency_key": idempotency_key,
                        "search_requirement_reuse": {"mandate_version": expected_mandate_version,
                            "topic_contract_version": current["topic_contract_version"],
                            "proposal_version_id": expected_proposal_version}}}, expected_mandate_version, job_id=job_id)
                res = {"status": "authorized", "scope": "plan", "mandate": mandate, "mandate_version": mandate["mandate_version"],
                       "job_id": job_id, "review_transition": transition, "budget_granted": False, "execution_authorized": False}
                self.research._receipt(cmd_key, cmd_req, "experiment_authorize", job_id, res)
                return res
            policy.update(target_stage="writing_ready",
                allowed_actions=list(dict.fromkeys([*current["allowed_actions"], *EXPERIMENT_ACTIONS])),
                allowed_artifact_kinds=list(dict.fromkeys([*current["allowed_artifact_kinds"], *EXPERIMENT_KINDS])))
            policy.pop("preparation_plan_version_id", None)
            policy.pop("plan_proposal_version_id", None)
            authorized = MandatePolicy.model_validate(policy).model_dump(mode="json")
            mandate = save_mandate(self.conn, {**authorized, "topic_contract_version": current["topic_contract_version"],
                "authorization": {"source": "human", "scope": "execution", "actor": execution["actor"], "job_id": job_id,
                    "execution_id": execution["execution_id"], "reason": reason,
                    "command_idempotency_key": idempotency_key,
                    "search_requirement_reuse": {"mandate_version": expected_mandate_version,
                        "topic_contract_version": current["topic_contract_version"],
                        "proposal_version_id": current.get("plan_proposal_version_id")}}}, expected_mandate_version, job_id=job_id)
            res = {"status": "authorized", "scope": "execution", "mandate": mandate, "mandate_version": mandate["mandate_version"],
                   "job_id": job_id, "budget_granted": False}
            self.research._receipt(cmd_key, cmd_req, "experiment_authorize", job_id, res)
            return res

    def prepare_resources(self, request, transport=None):
        from .resources import ResourceService
        from .responsibility import read_mandate, require_mandate
        def prepare():
            self._authority(request["job_id"])
            mandate = read_mandate(self.conn) or {}
            mandate = require_mandate(self.conn, request.get("mandate_version") or mandate.get("mandate_version"), research=self.research)
            if "prepare_resources" not in mandate.get("allowed_actions", []):
                raise FrameworkError("experiment_not_authorized", "Resource preparation needs explicit experimental authority")
            service = ResourceService(self.conn, self.root, transport=transport)
            results = []
            for item in request.get("resources", []):
                if "path" in item:
                    results.append(service.import_local(request["job_id"], path=item["path"],
                        expected_sha256=item["expected_sha256"], visibility=item["visibility"],
                        media_type=item.get("media_type", "application/json"), max_bytes=item.get("max_bytes", 64 * 1024 * 1024)))
                elif "url" in item:
                    kwargs = {"url": item["url"], "expected_sha256": item["expected_sha256"],
                              "max_bytes": item["max_bytes"], "visibility": item["visibility"]}
                    results.append(service.download(request["job_id"], **kwargs))
                else:
                    raise FrameworkError("resource_request_invalid", "Resources require an explicitly granted source")
            environment = None
            if request.get("environment"):
                from .environment import EnvironmentService
                environment = EnvironmentService(self.conn, self.root).prepare(request["job_id"], request["environment"])
            return {"resources": results, "environment": environment, "status": "prepared" if environment else "ready"}
        return self._command("prepare_resources", request, prepare)

    def _model(self, request, role, client, packet, *, call_kind=None):
        if client is None:
            raise FrameworkError("experiment_model_unavailable", role)
        context, execution = self._authority(request["job_id"])
        mode = execution["config"].get("mode", "fake")
        descriptor = {"mode": mode, "role": role}
        kind = call_kind or role
        if call_kind:
            descriptor["call_kind"] = call_kind
        from ..p1a.client import LiveModelClient
        if mode != "live" and (isinstance(client, LiveModelClient) or getattr(client, "provider_mode", None) == "live"):
            raise FrameworkError("mode_mismatch", "Fixture experiments cannot dispatch live model clients")
        if mode == "live":
            if not isinstance(client, LiveModelClient) or client.db.conn is not self.conn:
                raise FrameworkError("experiment_live_receipt_required", "Live experiment authors and verifiers require the bound R2 model client")
            expected = execution["config"].get(role + "_model_config")
            if not expected or store.digest(expected) != store.digest(client.profile.model_dump(mode="json")):
                raise FrameworkError("experiment_model_profile_mismatch", "Role profile must match the frozen execution configuration")
            descriptor["profile"] = expected
        system = model_system(packet)
        direct = kind == 'preparation_step' and packet.get('task_runtime') == 'preparation-task/v2'
        identity = request['job_id'] if direct else "job-" + store.digest([descriptor, system, packet])
        old = store.row(self.conn, "SELECT * FROM jobs WHERE job_id=?", (identity,))
        if old and old["result"] and not direct:
            if mode == "live":
                proof = self._model_proof(identity, packet, kind, descriptor["profile"], json.loads(old["result"]))
                client.last_call_id = proof["operation_id"]
            return json.loads(old["result"])
        if old and old.get("execution_id") != context["execution_id"]:
            raise FrameworkError("experiment_recovery_required", "Resume the original operation or explicitly continue it; a new run cannot repurchase it")
        if old is None:
            with store.transaction(self.conn):
                self.conn.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,input_sha256,attempt,created_at,started_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (identity, "research", role, "experiment", "running", store.canonical(packet), store.digest(packet), 1, store.now(), store.now()))
            RuntimeService(self.conn).bind_job(identity, context["execution_id"], parent_job_id=request["job_id"])
        with (nullcontext() if direct else job_scope(self.conn, identity)):
            from .bindings import ResourceBindingService
            ResourceBindingService(self.conn).pin(identity)
            try:
                if kind == "preparation_step":
                    from ..execution.correction import complete_validated, validate_preparation_output
                    value = complete_validated(client, system, store.canonical(packet), job_id=identity, kind=kind,
                        validator=lambda result: validate_preparation_output(result, packet))
                else:
                    value = client.complete_json(system, store.canonical(packet), job_id=identity, kind=kind)
                if mode == "live":
                    self._model_proof(identity, packet, kind, descriptor["profile"], value)
            except Exception as error:
                with store.transaction(self.conn):
                    self.conn.execute("UPDATE jobs SET status='blocked',error=? WHERE job_id=?", (str(error), identity))
                raise
            require_job(self.conn, identity, publish=True)
            if not direct:
                with store.transaction(self.conn):
                    self.conn.execute("UPDATE jobs SET status='done',result=?,finished_at=? WHERE job_id=?",
                                      (store.canonical(value), store.now(), identity))
            return value

    def _model_proof(self, job_id, packet, role, profile, value):
        from ..execution.operations import OperationService
        op_ids = []
        seen_ops = set()
        if store.has_table(self.conn, "execution_operations"):
            op_cols = {c[1] for c in self.conn.execute("PRAGMA table_info(execution_operations)")}
            if {"kind", "provider"} <= op_cols:
                op_rows = store.rows(
                    self.conn,
                    "SELECT operation_id FROM execution_operations WHERE job_id=? AND kind=? AND provider='live'",
                    (job_id, role),
                )
            else:
                op_rows = store.rows(
                    self.conn,
                    "SELECT operation_id FROM execution_operations WHERE job_id=?",
                    (job_id,),
                )
            for item in op_rows:
                seen_ops.add(item["operation_id"])
                op_ids.append(item["operation_id"])
        if store.has_table(self.conn, "calls"):
            for item in store.rows(self.conn, "SELECT call_id FROM calls WHERE job_id=? AND kind=? AND provider='live'", (job_id, role)):
                if item["call_id"] not in seen_ops:
                    seen_ops.add(item["call_id"])
                    op_ids.append(item["call_id"])
        operations = OperationService(self.conn)
        for op_id in op_ids:
            op = operations.get(op_id)
            if not op or store.digest(op["profile"]) != store.digest(profile) or op["request"].get("user") != store.canonical(packet):
                continue
            from ..execution.output import processed_receipt
            if role == "preparation_step":
                from ..execution.correction import consumed_output_receipt
                receipt = consumed_output_receipt(self.conn, op_id, job_id=job_id)
            else:
                receipt = processed_receipt(self.conn, op_id, request={"system": model_system(packet), "user": store.canonical(packet)})
            if receipt and receipt["result"] == value:
                return receipt
        raise FrameworkError("experiment_live_receipt_required", "No verifiable R2 response supports this model result")

    def _model_error(self, client, error, role):
        from ..execution.output_catalog import semantic_failure
        blocked = semantic_failure(self, client, error, role + "/v1")
        if blocked is not error:
            last_id = getattr(client, "last_call_id", None)
            call = None
            if last_id and store.has_table(self.conn, "execution_operations"):
                call = store.row(self.conn, "SELECT job_id FROM execution_operations WHERE operation_id=?", (last_id,))
            if call is None and last_id and store.has_table(self.conn, "calls"):
                call = store.row(self.conn, "SELECT job_id FROM calls WHERE call_id=?", (last_id,))
            if call:
                with store.transaction(self.conn):
                    self.conn.execute("UPDATE jobs SET status='blocked',error=? WHERE job_id=?", (str(blocked), call["job_id"]))
        return blocked

    def _typed_model(self, request, role, client, packet, model):
        value = self._model(request, role, client, packet)
        try:
            return model.model_validate(value)
        except ValueError as error:
            raise self._model_error(client, error, role) from error

    def implement(self, request, client, reference_client=None, *, verifier=None, backend=None, transport=None):
        _, execution = self._authority(request["job_id"])
        if execution["config"].get("preparation", {}).get("schema_version") == "experiment-preparation/v1":
            from .preparation import PreparationCoordinator
            return PreparationCoordinator(self).run(request, client, reference_client=reference_client,
                verifier=verifier, backend=backend, transport=transport)
        def create():
            plan = self._check_plan(request["plan_version_id"], request.get("mandate_version"), action="implement_experiment")
            override = None
            if request.get("analysis_spec"):
                from .models import AnalysisDefinition
                override = AnalysisDefinition.model_validate(request["analysis_spec"]).model_dump(mode="json")
                if not override["result_informed"] or not override["exposed_result_ids"]:
                    raise FrameworkError("analysis_exposure_missing", "A post-result implementation must disclose the affected results")
                for identity in override["exposed_result_ids"]:
                    if self.get_result(identity)["plan_version_id"] != plan["version_id"]:
                        raise FrameworkError("analysis_unbound", "Analysis amendment refers to another Plan")
            packet = {"plan": plan["payload"], "plan_version_id": plan["version_id"],
                      "analysis_amendment": override,
                      "output_schema": ImplementationBundle.model_json_schema(),
                      "io": "Read JSON from /input/data.json; write JSON to /output/result.json. No direct network or credentials."}
            implementation = self._typed_model(request, "implementation", client, packet, ImplementationBundle)
            return self._record_implementation(request, plan, implementation, client, reference_client, override)
        return self._command("implement_experiment", request, create)

    def _record_implementation(self, request, plan, implementation, client, reference_client, override=None):
        if implementation.plan_version_id != plan["version_id"]:
            raise self._model_error(client, FrameworkError("implementation_unbound", "Implementation names a different plan"), "implementation")
        actual_override = implementation.analysis_definition.model_dump(mode="json") if implementation.analysis_definition else None
        if actual_override != override:
            raise self._model_error(client, FrameworkError("analysis_unbound", "Implementation must preserve the exact separately declared analysis definition"), "implementation")
        if override and implementation.entrypoint != implementation.analysis_entrypoint:
            raise self._model_error(client, FrameworkError("analysis_only_implementation", "Amended analysis code cannot replace the experimental procedure"), "implementation")
        for name, text in implementation.files.items():
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
                raise self._model_error(client, FrameworkError("implementation_path_invalid", name), "implementation")
            if name.endswith(".py"):
                try:
                    ast.parse(text,filename=name)
                except SyntaxError as error:
                    raise self._model_error(client, error, "implementation") from error
        if implementation.entrypoint not in implementation.files or implementation.analysis_entrypoint not in implementation.files:
            raise self._model_error(client, FrameworkError("implementation_entrypoint_missing", "Entrypoints must name frozen files"), "implementation")
        if set(implementation.protocol_mapping) != {n["node_id"] for n in plan["payload"]["protocol"]}:
            raise self._model_error(client, FrameworkError("implementation_protocol_mismatch", "Every protocol node requires an implementation location"), "implementation")
        if any(path not in implementation.files for path in implementation.protocol_mapping.values()):
            raise FrameworkError("implementation_protocol_mismatch", "Each protocol mapping must identify a frozen code file")
        _, validation_execution = self._authority(request["job_id"])
        if validation_execution["config"].get("preparation"):
            compute_nodes = {n["node_id"] for n in plan["payload"]["protocol"] if n["kind"] == "compute"}
            if set(implementation.node_schemas) != compute_nodes or any(set(v) != {"input", "output"} for v in implementation.node_schemas.values()):
                raise FrameworkError("implementation_node_schema_missing", "Every declared compute node needs input and output schemas")
        from .preparation import validate_io
        validate_io(implementation.input_schema, implementation.smoke_input, "input")
        if implementation.execution_schedule:
            _, current_execution = self._authority(request["job_id"])
            resolve_model_bindings(plan["version_id"], plan["payload"], current_execution["config"],
                schedule=implementation.execution_schedule, require_preconditions=False)
        # The reference author never sees primary source, fitted numbers or author dialogue.
        reference_packet = {"analysis": override or plan["payload"]["analysis"], "independent_unit": plan["payload"]["independent_unit"],
            "input_schema": implementation.input_schema, "output_schema": implementation.output_schema,
            "output_schema_definition": ReferenceImplementation.model_json_schema(),
            "task": "Independently implement the mathematical definition from raw inputs. Read /input/data.json and write /output/result.json."}
        reference = self._typed_model(request, "reference_analyst", reference_client, reference_packet, ReferenceImplementation)
        if reference.entrypoint not in reference.files:
            raise self._model_error(reference_client, FrameworkError("implementation_entrypoint_missing", reference.entrypoint), "reference-analyst")
        if store.digest(reference.files) == store.digest(implementation.files):
            raise self._model_error(reference_client, FrameworkError("reference_not_independent", "One implementation cannot count twice"), "reference-analyst")
        require_job(self.conn, request["job_id"], publish=True)
        with store.transaction(self.conn):
            return store.public(store.put(self.conn, "implementations", plan["version_id"], request["job_id"],
                {"implementation": implementation.model_dump(mode="json"), "reference": reference.model_dump(mode="json"),
                 "implementation_hash": store.digest(implementation.model_dump(mode="json")),
                 "reference_hash": store.digest(reference.model_dump(mode="json")), "author_job_id": request["job_id"]}))

    def _backend(self, request, backend, *, configuration=None):
        _, execution = self._authority(request["job_id"])
        if backend is not None:
            if execution["config"].get("mode") != "fake":
                raise FrameworkError("mode_mismatch", "Injected experimental backends are fixture-only")
            return backend
        from .backend import backend_for
        config = configuration if configuration is not None else execution["config"].get("experiment", {})
        return backend_for(self.conn, self.root, config)

    def _run(self, request, bundle, *, task_kind, input_data, backend=None, reference=False, token=""):
        implementation = bundle["reference"] if reference else bundle["implementation"]
        context, execution = self._authority(request["job_id"])
        from .preparation import effective_schedule
        model_bindings = None
        if task_kind == "experiment":
            plan = self.research.get_version(bundle["plan_version_id"])["payload"]
            from .preparation import effective_schedule
            model_bindings = resolve_model_bindings(bundle["plan_version_id"], plan, execution["config"],
                schedule=effective_schedule(self.conn, bundle))
            if model_bindings["nodes"] and RuntimeService(self.conn).budget(context.get("action_scope_id") or "run:" + context["execution_id"])["available_microusd"] <= 0:
                raise FrameworkError("budget_exceeded", "Model execution has no available monetary authorization")
            if request.get("commitment_id"):
                committed = self.get(request["commitment_id"]).get("model_node_bindings")
                if committed is not None and committed != model_bindings:
                    raise FrameworkError("experiment_model_binding_changed", "Model bindings differ from the saved execution commitment")
        config = dict(execution["config"].get("experiment", {}))
        environment_id = implementation.get("environment", {}).get("environment_id")
        environment = store.get(self.conn, environment_id) if environment_id else None
        if environment and environment.get("installation_verified"):
            from .effects import EffectService
            for effect_id in environment.get("verification_effect_ids", []):
                EffectService(self.conn).receipt(effect_id)
            config.update(image_id=environment["image_id"], environment_id=environment["environment_id"])
            config.pop("dependency_environment_id", None)
        if config.get("dependency_environment_id"):
            from .environment import EnvironmentService
            dependencies = EnvironmentService(self.conn, self.root).materialize(config["dependency_environment_id"])
        else:
            dependencies = None
        entrypoint = (implementation["protocol_mapping"][token] if task_kind == "preflight" else
            implementation["entrypoint"] if reference or task_kind in {"experiment", "smoke"} else implementation["analysis_entrypoint"])
        from .preparation import validate_io
        io_schema = (implementation.get("node_schemas", {}).get(token) if task_kind == "preflight" else
                     {"input": implementation.get("input_schema"), "output": implementation.get("output_schema")}
                     if task_kind in {"experiment", "smoke"} else None)
        if io_schema:
            validate_io(io_schema["input"], input_data, "input")
        wire = {"commitment_id": request.get("commitment_id", "check-" + store.digest([bundle["id"], token])),
                "node_id": token or task_kind, "task_kind": task_kind, "environment_id": config.get("environment_id", ""),
                "image_id": config.get("image_id", ""), "files": implementation["files"], "entrypoint": entrypoint,
                "input_data": input_data, "limits": config.get("limits", {})}
        if dependencies:
            wire["dependencies"] = dependencies
            wire["dependency_environment_id"] = config["dependency_environment_id"]
        wire["plan_version_id"] = bundle["plan_version_id"]
        wire["implementation_id"] = bundle["id"]
        wire["mandate_version"] = self.research.get_version(bundle["plan_version_id"])["payload"]["mandate_version"]
        adapter = self._backend(request, backend, configuration=config)
        bridge = None
        if task_kind == "experiment":
            plan = self.research.get_version(bundle["plan_version_id"])["payload"]
            nodes = [n for n in plan["protocol"] if n["kind"] == "model"]
            if nodes:
                from .bridge import APIBridge
                from ..p1a.db import Database
                db = object.__new__(Database)
                db.conn = self.conn
                db.path = self.conn.execute("PRAGMA database_list").fetchone()[2]
                profiles = execution["config"].get("experiment_model_profiles", {})
                from .preparation import resource_inputs
                subject_inputs = resource_inputs(self, self.research.get_version(bundle["plan_version_id"]), bundle, "subject")
                if "schedule" in model_bindings:
                    from .schedule import verify_preconditions, bridge_protocol
                    verify_preconditions(self.conn, model_bindings, job_id=request["job_id"], implementation_id=bundle["id"])
                    protocol = bridge_protocol(model_bindings, profiles, wire["commitment_id"],
                        subject_inputs={slot["unit_id"]: subject_inputs for slot in model_bindings["schedule"]["slots"]})
                else:
                    protocol = {"commitment_id": wire["commitment_id"],
                    "nodes": [{"node_id": n["node_id"], "system": n["system"], "user": n["user"],
                               "profile": profiles[model_bindings["nodes"][n["node_id"]]["profile_version"]],
                               "dependencies": n["dependencies"], "max_calls": model_bindings["nodes"][n["node_id"]]["max_calls"]} for n in nodes],
                    "repetitions": max(1, len(plan["seeds"])), "unit_ids": plan["units"], "conditions": plan["conditions"],
                    "unit_inputs": {unit: subject_inputs for unit in plan["units"]}}
                bridge = APIBridge(db, protocol)
        def check():
            self._check_plan(bundle["plan_version_id"], request.get("mandate_version"),
                             action="execute_experiment" if task_kind == "experiment" else "verify_implementation")
            if model_bindings is not None and resolve_model_bindings(bundle["plan_version_id"], plan, execution["config"],
                    schedule=effective_schedule(self.conn, bundle)) != model_bindings:
                raise FrameworkError("experiment_model_binding_changed", "Model bindings changed before execution")
            if config.get("dependency_environment_id"):
                from .environment import EnvironmentService
                EnvironmentService(self.conn, self.root).materialize(config["dependency_environment_id"])
        if backend is not None:
            check()
            result = adapter.run(request["job_id"], wire, **({"bridge": bridge} if bridge else {}))
        else:
            result = adapter.run(request["job_id"], wire, precondition=check, **({"bridge": bridge} if bridge else {}))
        if result.get("status") == "succeeded" and io_schema:
            validate_io(io_schema["output"], result.get("output"), "output")
        return result

    @staticmethod
    def _equal(a, b, tolerance):
        if isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float)) and not isinstance(b, bool):
            return math.isfinite(a) and math.isfinite(b) and abs(a-b) <= tolerance
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(ExperimentService._equal(a[k], b[k], tolerance) for k in a)
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(ExperimentService._equal(x,y,tolerance) for x,y in zip(a,b))
        return type(a) is type(b) and a == b

    def verify_implementation(self, request, client, backend=None):
        def verify():
            bundle = self.get(request["implementation_id"])
            plan = self._check_plan(bundle["plan_version_id"], request.get("mandate_version"), action="verify_implementation")
            impl = bundle["implementation"]
            definition = impl.get("analysis_definition") or plan["payload"]["analysis"]
            smoke = self._run(request, bundle, task_kind="analysis" if impl.get("analysis_definition") else "smoke", input_data=impl["smoke_input"], backend=backend, token="smoke")
            checks = [{"kind": "smoke", "passed": smoke["status"] == "succeeded" and self._equal(smoke.get("output"), impl["smoke_expected"], 0)}]
            design = plan['payload'].get('design_contract') in {'plan-design/v1','plan-design/v2'}
            if design: checks[0].update(check_id='smoke', effect_id=smoke.get('effect_id'), output=smoke.get('output'))
            for i, case in enumerate(impl["known_answer_cases"]):
                for reference in (False, True):
                    run = self._run(request, bundle, task_kind="reference" if reference else "analysis", input_data=case["input"],
                                    backend=backend, reference=reference, token=f"known-{i}-{reference}")
                    checks.append({"kind": "reference" if reference else "primary", "case": i,
                                   "passed": run["status"] == "succeeded" and self._equal(run.get("output"), case["expected"], definition["tolerance"])})
                    if design: checks[-1].update(check_id=('reference:' if reference else 'primary:')+str(i),
                                                effect_id=run.get('effect_id'), output=run.get('output'))
            from .obligations import verifier_material, verified
            requirement_material = verifier_material(self, plan, bundle, checks)
            review = self._model(request, "implementation_verifier", client,
                {"plan": plan["payload"], "analysis_amendment": impl.get("analysis_definition"), "implementation": impl, "reference": bundle["reference"], "checks": checks,
                 **requirement_material,
                 "task": "Independently check code fidelity, sampling, analysis and isolation; technical checks do not grant scientific acceptance." + (
                     " For each preparation requirement, report satisfied or unsupported with actual evidence_refs and a reason; no stated promise proves completion." if requirement_material else ''),
                 "output_schema": {"verdict": "accepted|rejected|insufficient", "reason": "string", "findings": [],
                                   "coverage": ["protocol", "analysis", "isolation"],
                                   **({'requirement_results':[{'requirement_id':'exact supplied requirement ID',
                                       'verdict':'satisfied|unsupported','reason':'reason from actual facts',
                                       'evidence_refs':['exact supplied evidence reference']}]} if requirement_material else {})}})
            valid_review = (review.get("verdict") == "accepted" and not review.get("findings") and
                            set(review.get("coverage", [])) == {"protocol", "analysis", "isolation"} and bool(review.get("reason"))
                            and verified(review, requirement_material))
            require_job(self.conn, request["job_id"], publish=True)
            from .preparation import validation_binding
            with store.transaction(self.conn):
                return store.public(store.put(self.conn, "validations", plan["version_id"], request["job_id"],
                    {"implementation_id": bundle['id'], 'checks': checks, 'technical_review': review,
                     **({'requirement_material':requirement_material} if design else {}),
                     "input_binding": validation_binding(
                         self, bundle, self._authority(request["job_id"])[1]["config"]),
                     "status": "ready" if valid_review and all(c["passed"] for c in checks) else "blocked"}))
        return self._command("verify_implementation", request, verify)

    def preview(self, request, *, execution_config=None):
        from .resources import ResourceService
        reasons, qualification, plan, bundle, resources = [], None, None, None, []
        context = current_context(self.conn)
        if execution_config is None:
            from .bindings import effective_config
            execution_config = effective_config(self.conn) if context else {}
        model_bindings = None
        try:
            plan = self._check_plan(request["plan_version_id"], request.get("mandate_version"))
            if request.get("expected_plan_head", plan["version_id"]) != plan["version_id"] or request.get("expected_topic_contract_version", plan["topic_contract_version"]) != plan["topic_contract_version"]:
                raise FrameworkError("stale_snapshot", "Execution references changed research inputs")
            qualification = self.research.eligibility(plan["version_id"])
            if qualification["qualification"] != "eligible":
                reasons.append("plan_ineligible")
            bundle = self.get(request["implementation_id"])
            from .preparation import effective_schedule
            model_bindings = resolve_model_bindings(plan["version_id"], plan["payload"], execution_config,
                schedule=effective_schedule(self.conn, bundle))
            if "schedule" in model_bindings:
                from .schedule import verify_preconditions
                verify_preconditions(self.conn, model_bindings, job_id=request.get("job_id"), implementation_id=bundle["id"])
            if model_bindings["nodes"] and context and RuntimeService(self.conn).budget(context.get("action_scope_id") or "run:" + context["execution_id"])["available_microusd"] <= 0:
                reasons.append("budget_exceeded")
            bundle = self.get(request["implementation_id"])
            if bundle["fact_kind"] != "implementations":
                raise FrameworkError("implementation_unbound", "This identity is not an implementation bundle")
            if bundle["plan_version_id"] != plan["version_id"]:
                reasons.append("implementation_unbound")
            if bundle["implementation"].get("analysis_definition"):
                reasons.append("analysis_only_implementation")
            validations = [v for v in store.values(self.conn, "validations") if v["implementation_id"] == bundle["id"]]
            if not validations or validations[-1]["status"] != "ready":
                reasons.append("implementation_not_ready")
            resource_service = ResourceService(self.conn, self.root)
            for item in [*plan["payload"]["data"], *bundle["implementation"].get("resource_inputs", [])]:
                data = resource_service.get(item["resource_id"])
                if not data or data.get("content_hash", data.get("sha256")) != item["content_hash"]:
                    reasons.append("resource_changed")
                else:
                    resource_service.read(item["resource_id"], item["consumer"])
                    resources.append(data)
        except FrameworkError as error:
            reasons.append(error.code)
        except KeyError as error:
            reasons.append("missing_" + str(error.args[0]))
        value = {"can_execute": not reasons, "blocking_reasons": reasons, "plan_version_id": (plan or {}).get("version_id"),
                 "qualification": qualification, "implementation": bundle, "resources": resources}
        # Preserve the historical fingerprint shape for already-bound legacy
        # Plans. New separate bindings are explicitly part of readiness identity.
        if execution_config.get("experiment_node_bindings") is not None or (model_bindings or {}).get("schedule"):
            value["model_node_bindings"] = model_bindings
            profiles_used = (model_bindings or {}).get("calls_by_profile") or {v["profile_version"]: 1 for v in (model_bindings or {}).get("nodes", {}).values()}
            value["model_profile_hashes"] = {identity: store.digest(execution_config["experiment_model_profiles"][identity]) for identity in profiles_used}
        value["binding_fingerprint"] = store.digest(value)
        value["snapshot_token"] = value["binding_fingerprint"]
        return value

    def execute(self, request, backend=None):
        from .resources import ResourceService
        def execute():
            preview = self.preview(request)
            if not preview["can_execute"]:
                raise FrameworkError("experiment_not_ready", store.canonical(preview["blocking_reasons"]))
            expected = request.get("expected_preview_fingerprint", request.get("expected_snapshot_token"))
            if expected and expected != preview["binding_fingerprint"]:
                raise FrameworkError("stale_snapshot", "Experimental readiness changed after preview")
            plan = self._check_plan(request["plan_version_id"], request.get("mandate_version"))
            context, execution = self._authority(request["job_id"])
            binding = {"plan_version_id": plan["version_id"], "plan_hash": plan["content_hash"],
                "qualification": preview["qualification"], "implementation_id": preview["implementation"]["id"],
                "implementation_hash": preview["implementation"]["implementation_hash"], "resources": preview["resources"],
                "mandate_version": plan["payload"]["mandate_version"], "execution_id": context["execution_id"],
                "runtime_config": execution["config"].get("experiment", {}), "binding_fingerprint": preview["binding_fingerprint"]}
            binding["model_profiles"] = execution["config"].get("experiment_model_profiles", {})
            if "model_node_bindings" in preview:
                binding["model_node_bindings"] = preview["model_node_bindings"]
            with store.transaction(self.conn):
                # Commit no effect until exact research prerequisites have been checked atomically.
                if self.preview(request)["binding_fingerprint"] != preview["binding_fingerprint"]:
                    raise FrameworkError("stale_snapshot", "Experimental input changed while committing")
                prior = [v for v in store.values(self.conn, "commitments") if v["plan_version_id"] == plan["version_id"]]
                same = [v for v in prior if v.get("command_key") == request["idempotency_key"]]
                if prior and not same:
                    raise FrameworkError("duplicate_experiment", "This Plan already has an execution; disclose and authorize a new scientific Plan or recover the original")
                commitment = same[0] if same else store.put(self.conn, "commitments", plan["version_id"], request["job_id"],
                    {**binding, "command_key": request["idempotency_key"]})
            completed = [v for v in store.values(self.conn, "result_manifests") if v["commitment_id"] == commitment["id"] and v["execution_status"] not in {"unknown"}]
            if completed:
                result = completed[-1]
                return {**store.public(result), "result_id": result["id"], "experiment_id": commitment["id"]}
            if commitment["execution_id"] != context["execution_id"]:
                raise FrameworkError("experiment_recovery_required", "Continue the original execution before collecting an unresolved experiment")
            from .preparation import resource_inputs
            inputs = resource_inputs(self, plan, preview["implementation"], "executor")
            output = self._run({**request, "commitment_id": commitment["id"]}, preview["implementation"], task_kind="experiment",
                               input_data={"plan": plan["payload"], "resources": inputs}, backend=backend, token="experiment")
            # Raw/late execution facts remain recordable after pause, stop or an edit. They grant no qualification.
            status = output["status"]
            if status not in {"succeeded", "failed", "cancelled", "unknown", "irrecoverable"}:
                status = "unknown"
            raw_output = output.get("output")
            units = raw_output.get("unit_ids", []) if isinstance(raw_output, dict) else []
            deviations = []
            if not isinstance(units, list) or any(not isinstance(u, str) for u in units) or len(set(units)) != len(units) or not set(units) <= set(plan["payload"]["units"]):
                units, status = [], "failed"
                deviations.append("invalid_independent_unit_manifest")
            model_observations = []
            unavailable_units = set()
            from ..execution.operations import OperationService
            operations = OperationService(self.conn)
            for node in plan["payload"]["protocol"]:
                if node["kind"] != "model":
                    continue
                node_binding = commitment.get("model_node_bindings", {}).get("nodes", {}).get(node["node_id"], node)
                profile = commitment["model_profiles"].get(node_binding.get("profile_version"))
                for unit in plan["payload"]["units"]:
                    for condition in plan["payload"]["conditions"]:
                        for repetition in range(max(1, len(plan["payload"]["seeds"]))):
                            identity = "experiment-model-" + store.digest([commitment["id"], node["node_id"], unit, condition, repetition])[:40]
                            observation = {"operation_id": identity, "unit_id": unit, "condition": condition,
                                           "repetition": repetition, "node_id": node["node_id"], "status": "missing"}
                            try:
                                op = operations.get(identity)
                                if op is not None and profile is not None and store.digest(op["profile"]) == store.digest(profile):
                                    observation["receipt"] = operations.saved_result(identity)
                                    observation["status"] = "valid"
                            except FrameworkError as error:
                                observation["status"] = error.code
                            if observation["status"] != "valid":
                                unavailable_units.add(unit)
                            model_observations.append(observation)
            if unavailable_units:
                units = [u for u in units if u not in unavailable_units]
                deviations.append("model_schedule_not_verified")
            with store.transaction(self.conn):
                result = store.put(self.conn, "result_manifests", plan["version_id"], request["job_id"],
                    {"commitment_id": commitment["id"], "execution_status": status, "raw": output,
                     "raw_hash": store.digest(output), "observed_units": units,
                     "missing_units": sorted(set(plan["payload"]["units"]) - set(units)),
                     "deviations": deviations, "model_observations": model_observations,
                     "data_status": "complete" if not deviations and set(units) == set(plan["payload"]["units"]) else "incomplete",
                     "empirical_acceptance": "not_reviewed"})
            if status == "unknown":
                raise FrameworkError("outcome_unknown", "Original experiment remains unresolved; its raw observations and holds are retained")
            return {**store.public(result), "result_id": result["id"], "experiment_id": commitment["id"]}
        return self._command("execute_experiment", request, execute)

    def analyze(self, request, backend=None):
        def analyze():
            result = self.get(request["result_id"])
            commitment = self.get(result["commitment_id"])
            bundle = self.get(request.get("analysis_implementation_id", commitment["implementation_id"]))
            if bundle["fact_kind"] != "implementations" or bundle["plan_version_id"] != result["plan_version_id"]:
                raise FrameworkError("analysis_unbound", "Analysis implementation does not belong to the result's Plan")
            plan = self.research.get_version(result["plan_version_id"])
            spec = request.get("analysis_spec", plan["payload"]["analysis"])
            from .models import AnalysisDefinition
            spec = AnalysisDefinition.model_validate(spec).model_dump(mode="json")
            if spec != plan["payload"]["analysis"] and (not spec["result_informed"] or result["id"] not in spec["exposed_result_ids"]):
                raise FrameworkError("analysis_exposure_missing", "Changed post-result analysis must disclose its result exposure")
            if spec != (bundle["implementation"].get("analysis_definition") or plan["payload"]["analysis"]):
                raise FrameworkError("analysis_implementation_required", "Changed analysis requires a separately generated and verified implementation")
            validations = [v for v in store.values(self.conn, "validations") if v["implementation_id"] == bundle["id"]]
            if not validations or validations[-1]["status"] != "ready":
                raise FrameworkError("implementation_not_ready", "Analysis implementation has not passed independent technical verification")
            inputs = {"raw": result["raw"].get("output"), "analysis": spec, "observed_units": result["observed_units"],
                      "model_observations": result.get("model_observations", []), "deviations": result["deviations"]}
            from .resources import ResourceService
            resources = ResourceService(self.conn, self.root)
            inputs["evaluator_resources"] = {item["resource_id"]: resources.read(item["resource_id"], "evaluator").decode("utf-8")
                for item in plan["payload"]["data"] if item["consumer"] == "evaluator"}
            runs = [self._run(request, bundle, task_kind="reference" if reference else "analysis", input_data=inputs,
                              backend=backend, reference=reference, token="analysis-" + store.digest([result["id"], spec, reference]))
                    for reference in (False, True)]
            verified = all(r["status"] == "succeeded" and r.get("output") is not None for r in runs) and self._equal(runs[0].get("output"), runs[1].get("output"), spec["tolerance"])
            for run in runs:
                value = run.get("output") or {}
                selected = value.get("included_units", []) if isinstance(value, dict) else []
                excluded = value.get("excluded_units", {}) if isinstance(value, dict) else {}
                if (not selected or not isinstance(selected, list) or len(set(selected)) != len(selected) or
                    set(selected) & set(excluded) or set(selected) | set(excluded) != set(result["observed_units"]) or
                    not isinstance(value.get("metrics"), dict) or not set(spec["metrics"]) <= set(value["metrics"])):
                    verified = False
            missing = result.get("missing_units")
            if result["execution_status"] != "succeeded" or (missing and spec["missing_rule"] == "error"):
                verified = False
            require_job(self.conn, request["job_id"], publish=True)
            with store.transaction(self.conn):
                analysis = store.put(self.conn, "analysis_results", plan["version_id"], request["job_id"],
                    {"result_id": result["id"], "implementation_id": bundle["id"], "analysis_spec": spec, "analysis_spec_version": store.digest(spec),
                     "primary": runs[0], "reference": runs[1], "verification": {"status": "verified" if verified else "mismatch",
                     "coverage": ["raw_input", "sample_selection", "all_reported_quantities"], "tolerance": spec["tolerance"],
                     "shared_assumptions": bundle["reference"].get("shared_assumptions", [])}, "result_informed": spec["result_informed"]})
            return {**store.public(analysis), "analysis_id": analysis["id"]}
        return self._command("analyze_result", request, analyze)

    def handoff(self, request):
        def handoff():
            identity = request.get("version_id", request.get("synthesis_version_id"))
            version = self.research.get_version(identity)
            if not version or version["kind"] != "study_synthesis":
                raise FrameworkError("synthesis_missing", str(identity))
            qualification = self.research.eligibility(identity, "study_to_writing")
            if qualification["qualification"] != "eligible":
                raise FrameworkError("writing_ineligible", store.canonical(qualification))
            require_job(self.conn, request["job_id"], publish=True)
            with store.transaction(self.conn):
                if self.research.eligibility(identity) != qualification:
                    raise FrameworkError("stale_snapshot", "Writing qualification changed")
                return store.public(store.put(self.conn, "handoffs", version["payload"]["proposal_version_id"], request["job_id"],
                    {"synthesis_version_id": identity, "synthesis_hash": version["content_hash"], "qualification": qualification,
                     "materials": version["payload"], "status": "writing_ready", "paper_generated": False}))
        return self._command("handoff_writing", request, handoff)
