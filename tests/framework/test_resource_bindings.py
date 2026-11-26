from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical, digest
from edara.framework.experiments.bindings import ResourceBindingService, effective_config
from edara.framework.experiments.catalog import ResourceNeed, inventory, match_requirements
from edara.framework.experiments.responsibility import (
    read_research_response,
    requests as resp_requests,
    write_research_request,
)
from edara.framework.ui.profiles import ProfileStore
from tests.framework.test_experiment_effects import db, job
from tests.framework.test_p1a_live_ledger import _profile


def model(name, *, identity=None):
    value = _profile().model_dump(mode="json")
    value.update(profile_id=name, model=identity or name)
    return "mp-" + digest({"kind": "model", "profile_id": name, "payload": value}), value


POLICY = {"schema_version": "experiment-preparation/v1", "max_download_bytes": 1000,
          "max_storage_bytes": 1000, "max_item_bytes": 100, "timeout_seconds": 30}
NEED = {"need_id": "panel", "kind": "model", "reason": "Independent model identities are required",
        "count": 2, "distinct_models": True}


def waiting(db, *, needs=None, config=None):
    config = {"mode": "fake", "authorization_scope": "preparation", "preparation": POLICY, **(config or {})}
    with execution_scope(db, kind="policy", config=config, budget_microusd=1000) as execution:
        task = job(db, "waiting-task")
        with job_scope(db, task):
            ResourceBindingService(db.conn).pin(task)
        request = {"status": "needs_resources", "question": "Provide resources", "reason": "Need the declared resources",
                   "job_id": task, "task_id": task, "expected_mandate_version": None, "requirements": needs or [NEED],
                   "idempotency_key": "request"}
        with db.transaction() as conn:
            write_research_request(conn, request)
        RuntimeService(db.conn).finish(execution["execution_id"], "waiting")
    return execution["execution_id"], task


def apply(db, execution, resources, *, revision=0, control=0, key="apply"):
    req_id = resp_requests(db.conn)[-1]["request_id"]
    with execution_scope(db, kind="research_response", source="human", config={"mode": "local"}) as command:
        return ResourceBindingService(db.conn).apply(execution, job_id=command["execution_id"], request_id=req_id,
            expected_revision=revision, expected_control_revision=control, resources=resources, idempotency_key=key)


def test_catalog_reads_are_pure_hide_secrets_and_distinguish_aliases(db, tmp_path, monkeypatch):
    secret = "fixture-only-secret-value"
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)
    before = db.conn.total_changes
    models = dict([model("a", identity="shared"), model("alias", identity="shared")])
    view = inventory(db.conn, root=tmp_path / "absent", config={"experiment_model_profiles": models})
    assert not (tmp_path / "absent").exists() and db.conn.total_changes == before
    assert secret not in json.dumps(view)
    assert len(view["entries"]) == 2 and len({x["model_identity"] for x in view["entries"]}) == 1
    match = match_requirements([NEED], view)
    assert not match["satisfied"] and match["remaining"][0]["missing_count"] == 1
    assert all(item["verification"] == "unknown" for item in view["entries"])
    assert not match_requirements([{**NEED, "count": 1, "require_verified": True}], view)["satisfied"]


def test_partial_supply_adds_binding_without_answer_or_money_and_pins_new_jobs_only(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    first, second = model("first"), model("second")
    execution, old_task = waiting(db, config={"experiment_model_profiles": dict([first])})
    runtime = RuntimeService(db.conn)
    original = runtime.get_execution(execution)
    budget = runtime.budget("topic")
    partial = apply(db, execution, {"experiment_model_profiles": dict([first])})
    assert partial["status"] == "needs_resources" and partial["binding"]["revision"] == 1
    req_id = resp_requests(db.conn)[-1]["request_id"]
    assert read_research_response(db.conn, req_id) is None
    assert effective_config(db.conn, job_id=old_task)["experiment_model_profiles"] == dict([first])
    ready = apply(db, execution, {"experiment_model_profiles": dict([first, second])}, revision=1, key="complete")
    assert ready["can_continue"] and ready["binding"]["revision"] == 2
    assert runtime.get_execution(execution)["config"] == original["config"]
    assert runtime.budget("topic") == budget
    runtime.control(execution, "resume", expected_control_revision=0, idempotency_key="resume")
    with execution_scope(db, kind="policy", execution_id=execution):
        new = job(db, "new-action")
        with job_scope(db, new):
            ResourceBindingService(db.conn).pin(new)
        assert effective_config(db.conn, job_id=new)["experiment_model_profiles"] == dict([first, second])
        assert effective_config(db.conn, job_id=old_task)["experiment_model_profiles"] == dict([first])
    with pytest.raises(Exception, match="immutable execution fact"):
        db.conn.execute("UPDATE execution_commands SET result_json='{}' WHERE kind='resource_binding'")


@pytest.mark.parametrize("change,code", [("pause", "runtime_control_changed"), ("stale", "stale_snapshot"),
    ("money", "resource_binding_scope"), ("roles", "resource_binding_scope"), ("unknown", "outcome_unknown"),
    ("terminal", "execution_terminal"), ("foreign_task", "resource_request_unbound")])
def test_resource_supply_cannot_override_controls_scope_or_original_task(db, monkeypatch, change, code):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    execution, task = waiting(db)
    runtime = RuntimeService(db.conn)
    resources = {"experiment_model_profiles": dict([model("a"), model("b")])}
    revision = 0
    if change == "pause":
        runtime.control(execution, "pause", expected_control_revision=0, idempotency_key="pause")
    elif change == "stale":
        revision = 1
    elif change == "money":
        resources["budget_microusd"] = 1000000
    elif change == "roles":
        resources["policy_model_config"] = model("policy")[1]
    elif change == "unknown":
        monkeypatch.setattr(RuntimeService, "inflight", lambda self, value: 1 if value == execution else 0)
    elif change == "terminal":
        runtime.finish(execution, "completed")
    elif change == "foreign_task":
        db.conn.execute("UPDATE jobs SET execution_id='other' WHERE job_id=?", (task,))
        db.conn.commit()
    with pytest.raises(FrameworkError) as caught:
        apply(db, execution, resources, revision=revision)
    assert caught.value.code == code
    assert ResourceBindingService(db.conn).current(execution) is None


def test_prepared_legacy_job_without_pin_keeps_initial_resources(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    execution, old_task = waiting(db, config={"experiment_model_profiles": dict([model("old")])})
    apply(db, execution, {"experiment_model_profiles": dict([model("a"), model("b")])})
    runtime = RuntimeService(db.conn)
    runtime.control(execution, "resume", expected_control_revision=0, idempotency_key="resume")
    with execution_scope(db, kind="policy", execution_id=execution):
        original = job(db, "unhooked-job")
        with job_scope(db, original):
            from edara.framework.execution.operations import OperationService
            OperationService(db.conn).initialize()
            db.execute(
                "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,request_hash,"
                "request_json,prepared_json,profile_json,recovery_policy_json,created_at,kind,provider,model) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("original", original, execution, "action:" + original, "wk-orig", "a" * 64, '{"original":true}', "{}", "{}", "{}", "now", "fixture", "fake", "fixture"),
            )
            db.conn.commit()
            ResourceBindingService(db.conn).pin(original)
        assert effective_config(db.conn, job_id=original)["experiment_model_profiles"] == dict([model("old")])
        assert db.fetchone("SELECT request_json FROM execution_operations WHERE operation_id='original'")["request_json"] == '{"original":true}'


def test_acquired_material_is_available_to_same_preparation_but_not_another_execution(db, tmp_path):
    import hashlib
    from edara.framework.experiments.resources import ResourceService
    path = tmp_path / "input.json"
    path.write_text('{"synthetic":true}', encoding="utf8")
    content_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    config = {"mode": "fake", "preparation": POLICY, "authorization_scope": "preparation",
              "resource_grants": [{"kind": "local", "path": str(path), "sha256": content_hash,
                                   "visibility": ["worker"], "max_bytes": 100, "media_type": "application/json"}]}
    root = db.path.parent / "experiment-assets"
    resources = ResourceService(db.conn, root)
    resources.initialize()
    with execution_scope(db, kind="policy", config=config, budget_microusd=1000) as execution:
        task = job(db, "acquire")
        with job_scope(db, task):
            ResourceBindingService(db.conn).pin(task)
            material = resources.import_local(task, path=path, expected_sha256=content_hash,
                                             visibility=["worker"], max_bytes=100, media_type="application/json")
            view = inventory(db.conn, config=effective_config(db.conn, job_id=task))
            item = next(item for item in view["entries"] if item["id"] == material["resource_id"])
            assert item["authorized"] and item["available"]
    other = inventory(db.conn, config={}, execution_id="different-execution")
    assert next(item for item in other["entries"] if item["id"] == material["resource_id"])["authorized"] is False
