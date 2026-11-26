"""Append-only resource additions for a waiting preparation execution.

Jobs pin a resource revision once; existing requests and R2 budgets never change.
"""
from __future__ import annotations

import copy
import json

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..execution.context import current_context, require_job
from ..execution.service import RuntimeService, TERMINAL
from ..execution.store import canonical, digest, has_table, now, row, transaction
from .catalog import ResourceNeed, inventory, match_requirements


RESOURCE_FIELDS = frozenset({"experiment_model_profiles", "experiment_node_bindings", "resource_grants",
                             "experiment", "preparation_resources", "preparation_sources"})


def effective_config(conn, *, job_id=None, execution_id=None):
    """Read only. Unpinned jobs retain their original execution configuration."""
    if job_id:
        job = row(conn, "SELECT execution_id FROM jobs WHERE job_id=?", (job_id,))
        if not job or not job["execution_id"]:
            raise FrameworkError("execution_job_missing", "An existing bound job is required")
        if execution_id and execution_id != job["execution_id"]:
            raise FrameworkError("execution_job_conflict", "Job and execution differ")
        execution_id = job["execution_id"]
    if not execution_id:
        context = current_context(conn)
        execution_id = (context or {}).get("execution_id")
    execution = RuntimeService(conn).get_execution(execution_id) if execution_id else None
    if not execution:
        raise FrameworkError("execution_missing", "An execution is required for resource resolution")
    config = copy.deepcopy(execution["config"])
    if (config.get("preparation") or {}).get("schema_version") != "experiment-preparation/v1":
        return config
    config["resource_execution_id"] = execution_id
    service = ResourceBindingService(conn)
    selected = None
    if job_id and has_table(conn, "execution_commands"):
        cmd = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='job_resource_binding'",
                  (f"job-resource-binding:{job_id}",))
        if cmd:
            selected = json.loads(cmd["result_json"])
    if selected is None and job_id and has_table(conn, "execution_job_resource_bindings"):
        selected = row(conn, "SELECT revision FROM execution_job_resource_bindings WHERE job_id=?", (job_id,))
    binding = service.get(execution_id, selected["revision"]) if selected else (None if job_id else service.current(execution_id))
    if binding:
        config.update(copy.deepcopy(binding["resources"]))
        config["resource_binding_revision"] = binding["revision"]
        config["resource_binding_id"] = binding["binding_id"]
    return config


class ResourceBindingService:
    def __init__(self, conn):
        self.conn, self.runtime = conn, RuntimeService(conn)

    def initialize(self):
        self.runtime.initialize()

    def get(self, execution_id, revision):
        if has_table(self.conn, "execution_commands"):
            cmd = row(self.conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='resource_binding'",
                      (f"resource-binding:{execution_id}:{revision}",))
            if cmd:
                return json.loads(cmd["result_json"])
        if not has_table(self.conn, "execution_resource_bindings"):
            return None
        value = row(self.conn, "SELECT payload_json FROM execution_resource_bindings WHERE execution_id=? AND revision=?", (execution_id, revision))
        return json.loads(value["payload_json"]) if value else None

    def current(self, execution_id):
        if has_table(self.conn, "execution_commands"):
            cmd = row(
                self.conn,
                "SELECT result_json FROM execution_commands "
                "WHERE kind='resource_binding' AND execution_id=? AND idempotency_key LIKE 'resource-binding:%' "
                "ORDER BY CAST(json_extract(result_json,'$.revision') AS INTEGER) DESC, rowid DESC LIMIT 1",
                (execution_id,),
            )
            if cmd:
                return json.loads(cmd["result_json"])
        if not has_table(self.conn, "execution_resource_bindings"):
            return None
        value = row(self.conn, "SELECT payload_json FROM execution_resource_bindings WHERE execution_id=? ORDER BY revision DESC LIMIT 1", (execution_id,))
        return json.loads(value["payload_json"]) if value else None

    def pin(self, job_id):
        context = require_job(self.conn, job_id, publish=True)
        execution = self.runtime.get_execution(context["execution_id"])
        if (execution["config"].get("preparation") or {}).get("schema_version") != "experiment-preparation/v1":
            return None
        self.initialize()
        with transaction(self.conn):
            require_job(self.conn, job_id, publish=True)
            existing = None
            if has_table(self.conn, "execution_commands"):
                cmd = row(self.conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='job_resource_binding'",
                          (f"job-resource-binding:{job_id}",))
                if cmd:
                    existing = json.loads(cmd["result_json"])
            if existing is None and has_table(self.conn, "execution_job_resource_bindings"):
                existing = row(self.conn, "SELECT revision FROM execution_job_resource_bindings WHERE job_id=?", (job_id,))
            if existing:
                return self.get(context["execution_id"], existing["revision"])
            latest = self.current(context["execution_id"])
            # A pre-existing request cannot be retroactively rebound, even if it
            # predates this protocol's pin hook.
            prior_call = (
                (has_table(self.conn, "execution_operations") and row(self.conn, "SELECT 1 FROM execution_operations WHERE job_id=? LIMIT 1", (job_id,)))
                or (has_table(self.conn, "calls") and row(self.conn, "SELECT 1 FROM calls WHERE job_id=? LIMIT 1", (job_id,)))
            )
            revision = latest["revision"] if latest and not prior_call else 0
            pin_payload = {"job_id": job_id, "execution_id": context["execution_id"], "revision": revision}
            self.conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"job-resource-binding:{job_id}", digest(pin_payload), "job_resource_binding", context["execution_id"], canonical(pin_payload), now()),
            )
            return self.get(context["execution_id"], revision)

    @staticmethod
    def _resources(value):
        if not isinstance(value, dict) or set(value) - RESOURCE_FIELDS:
            raise FrameworkError("resource_binding_scope", "Resource additions cannot change roles, science, authority or money")
        result = copy.deepcopy(value)
        from ..ui.profiles import _secret_fields
        if _secret_fields(result):
            raise FrameworkError("credential_value_forbidden", "Use credential references only")
        if "experiment_model_profiles" in result:
            profiles = {}
            for version, item in result["experiment_model_profiles"].items():
                profile = ModelProfile.model_validate(item).model_dump(mode="json")
                if version != "mp-" + digest({"kind": "model", "profile_id": profile["profile_id"], "payload": profile}):
                    raise FrameworkError("profile_identity_mismatch", "Resource binding requires exact immutable model versions")
                profiles[version] = profile
            result["experiment_model_profiles"] = profiles
        if result.get("experiment") is not None:
            from .backend import validate_experiment_config
            result["experiment"] = validate_experiment_config(result["experiment"])
        if "resource_grants" in result:
            from .resources import validate_resource_grants
            result["resource_grants"] = validate_resource_grants(result["resource_grants"])
        if result.get("experiment_node_bindings") is not None:
            from .models import ExperimentNodeBindings
            result["experiment_node_bindings"] = ExperimentNodeBindings.model_validate(result["experiment_node_bindings"]).model_dump(mode="json")
        if "preparation_resources" in result:
            ids = result["preparation_resources"]
            if not isinstance(ids, (list, tuple)) or any(not isinstance(i, str) or not i for i in ids):
                raise FrameworkError("resource_binding_invalid", "Resource references must be explicit identities")
            result["preparation_resources"] = sorted(set(ids))
        if "preparation_sources" in result:
            from .catalog import SourceDeclaration
            result["preparation_sources"] = [SourceDeclaration.model_validate(item).model_dump(mode="json") for item in result["preparation_sources"]]
        return result

    def apply(self, execution_id, *, job_id, request_id, expected_revision, expected_control_revision,
              resources, idempotency_key, execution_profile_version=None, requirements=None):
        self.initialize()
        resources = self._resources(resources)
        command = {"action": "resource_binding_apply", "execution_id": execution_id, "request_id": request_id,
                   "expected_revision": expected_revision, "expected_control_revision": expected_control_revision,
                   "resources": resources, "execution_profile_version": execution_profile_version}
        with transaction(self.conn):
            replay = self.runtime._command(idempotency_key, command)
            if replay is not None:
                return replay
            context = require_job(self.conn, job_id, publish=True)
            caller = self.runtime.get_execution(context["execution_id"])
            if not context.get("local") or caller["source"] != "human" or caller["command"].get("kind") != "research_response":
                raise FrameworkError("resource_binding_authority", "Only an explicit human resource response may apply resources")
            target = self.runtime.get_execution(execution_id)
            if not target or target["status"] in TERMINAL:
                raise FrameworkError("execution_terminal", "A completed execution cannot receive resource additions")
            if target["control_revision"] != expected_control_revision or target["desired_control"] != "run":
                raise FrameworkError("runtime_control_changed", "Resource additions cannot override pause or stop")
            if target["status"] not in {"waiting", "queued"} or (target.get("worker") or {}).get("lease_valid"):
                raise FrameworkError("runtime_not_quiescent", "Apply resources only to the waiting owner-free execution")
            if target["inflight"] or target["budget"]["unknown_hold_microusd"]:
                raise FrameworkError("outcome_unknown", "Resource additions cannot bypass in-flight or unknown work")
            if (target["config"].get("preparation") or {}).get("schema_version") != "experiment-preparation/v1":
                raise FrameworkError("resource_binding_protocol", "Historical frozen executions do not opt into resource additions")
            from .responsibility import read_mandate, read_research_request, read_research_response
            need = read_research_request(self.conn, request_id)
            if not need:
                raise FrameworkError("request_not_pending", request_id)
            if need.get("status") != "needs_resources" or read_research_response(self.conn, request_id):
                raise FrameworkError("request_not_pending", request_id)
            mandate = read_mandate(self.conn)
            if need.get("expected_mandate_version") != (mandate or {}).get("mandate_version"):
                raise FrameworkError("stale_snapshot", "The resource request mandate changed")
            task = need.get("task_id") or need.get("job_id")
            bound = row(self.conn, "SELECT execution_id FROM jobs WHERE job_id=?", (task,))
            if not bound or bound["execution_id"] != execution_id:
                raise FrameworkError("resource_request_unbound", "The resource request belongs to another task")
            self.runtime.check_job_dependencies(task)
            if need.get("plan_version_id"):
                from ..research.service import ResearchService
                research = ResearchService(self.conn)
                plan = research.get_version(need["plan_version_id"])
                if not plan or research._version_issues(plan):
                    raise FrameworkError("runtime_inputs_changed", "The resource request Plan is no longer current")
            values = [ResourceNeed.model_validate(n).model_dump(mode="json") for n in need.get("requirements", [])]
            if not values or (requirements is not None and [ResourceNeed.model_validate(n).model_dump(mode="json") for n in requirements] != values):
                raise FrameworkError("resource_need_conflict", "Use the original task's exact nonempty needs")
            latest = self.current(execution_id)
            revision = latest["revision"] if latest else 0
            if revision != expected_revision:
                raise FrameworkError("stale_snapshot", "The resource binding changed")
            merged = {**(latest["resources"] if latest else {}), **resources}
            proposed = {**target["config"], **merged}
            from pathlib import Path
            from .resources import ResourceService
            from . import store
            root = Path(self.conn.execute("PRAGMA database_list").fetchone()[2]).parent / "experiment-assets"
            materials = ResourceService(self.conn, root)
            for identity in proposed.get("preparation_resources", []):
                material, environment = materials.get(identity), store.get(self.conn, identity)
                if material:
                    if material["status"] != "available":
                        raise FrameworkError("resource_unavailable", "A selected material was revoked or expired")
                    materials.read(identity, "evaluator")
                elif not environment or environment.get("fact_kind") != "environments":
                    raise FrameworkError("resource_missing", "Selected resources must be actual stored materials or environments")
            if proposed.get("experiment_node_bindings") and any(b["profile_version"] not in proposed.get("experiment_model_profiles", {}) for b in proposed["experiment_node_bindings"]["nodes"].values()):
                raise FrameworkError("resource_binding_invalid", "Node bindings require selected model profiles")
            catalog = inventory(self.conn, config=proposed, execution_id=execution_id)
            match = match_requirements(values, catalog)
            validation = []
            for missing in match["remaining"]:
                if missing["kind"] not in {"compute", "environment"}:
                    continue
                for item in catalog["entries"]:
                    if (item["kind"] != missing["kind"] or not item.get("authorized") or not item.get("available")
                            or item.get("verification") == "verified"
                            or (missing["candidate_ids"] and item["id"] not in missing["candidate_ids"])):
                        continue
                    known_shortfall = any(type(item.get("capabilities", {}).get(k)) in {int, float}
                                          and item["capabilities"][k] < v for k, v in missing["minimum"].items())
                    if not known_shortfall:
                        validation.append({"need_id": missing["need_id"], "resource_id": item["id"]})
            binding = {"schema_version": "experiment-resource-binding/v1", "execution_id": execution_id,
                       "revision": revision + 1, "resources": merged, "request_id": request_id,
                       "job_id": job_id, "execution_profile_version": execution_profile_version,
                       "requirements_sha256": digest(values), "match": match}
            binding["binding_id"] = "binding-" + digest(binding)
            self.conn.execute(
                "INSERT INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f"resource-binding:{execution_id}:{binding['revision']}", digest(binding), "resource_binding", execution_id, canonical(binding), now()),
            )
            result = {"status": "resources_satisfied" if match["satisfied"] else "needs_validation" if validation else "needs_resources",
                      "execution_id": execution_id, "request_id": request_id, "binding": binding,
                      "can_continue": match["satisfied"], "remaining": match["remaining"], "validation_required": validation,
                      "budget_granted": False}
            return self.runtime._receipt(idempotency_key, command, "resource_binding", execution_id, result)
