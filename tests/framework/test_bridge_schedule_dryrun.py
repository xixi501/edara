"""A manually frozen schedule fixture, not a compiler for a research Plan."""
import json

from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.bridge import APIBridge
from tests.framework.test_execution_operations import _raw
from tests.framework.test_experiment_effects import db, job
from tests.framework.test_p1a_live_ledger import _profile


def test_frozen_three_subject_rounds_keep_individual_records_and_replay(db, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-no-network")
    profiles = {}
    for subject in "abc":
        profile = _profile().model_dump(mode="json")
        profile.update(profile_id="fixture-" + subject, model="fixture-" + subject)
        profiles[subject] = profile
    nodes, history = [], []

    def add(identity, subject, dependencies=()):
        nodes.append({"node_id": identity, "system": "Fixed fixture subject",
                      "user": "Return the fixture record", "profile": profiles[subject],
                      "dependencies": list(dependencies), "max_calls": 1})

    for subject in profiles:
        add("reference_" + subject, subject)
    for turn in range(3):
        for subject in profiles:
            identity = f"round_{turn}_{subject}"
            add(identity, subject, history)
            history.append(identity)
    for subject in profiles:
        add("final_" + subject, subject, history)
    protocol = {"commitment_id": "fixture-manual-schedule", "unit_ids": ["u"],
                "conditions": ["fixture"], "unit_inputs": {"u": {"visible_input": 5}},
                "nodes": nodes}
    sent = []

    async def send(prepared, profile):
        identity = db.fetchone("SELECT operation_id FROM execution_operations WHERE json_extract(prepared_json,'$.request_fingerprint')=?",
                               (prepared.request_fingerprint,))["operation_id"]
        operation = OperationService(db.conn).get(identity)
        prompt = json.loads(operation["request"]["user"])
        node = next(n for n in nodes if n["node_id"] == prompt["slot"]["node_id"])
        assert list(prompt["dependencies"]) == sorted(node["dependencies"])
        assert not any(key.startswith("reference_") for key in prompt["dependencies"])
        assert prompt["unit_material"] == {"visible_input": 5}
        sent.append((node["node_id"], profile.model))
        return _raw(prepared, content=json.dumps({"subject": profile.model,
                    "record": node["node_id"]}), model=profile.model)

    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    with execution_scope(db, kind="experiment", config={"mode": "live"}, budget_microusd=100000):
        parent = job(db)
        bridge = APIBridge(db, protocol)
        results = {n["node_id"]: bridge.invoke(n["node_id"], job_id=parent,
                    unit_id="u", condition="fixture") for n in nodes}
        original_cost = RuntimeService(db.conn).budget("topic")["settled_cost_microusd"]
        for node in nodes:
            assert APIBridge(db, protocol).invoke(node["node_id"], job_id=parent,
                       unit_id="u", condition="fixture") == results[node["node_id"]]
        assert len(sent) == 15
        assert all(sum(model == p["model"] for _, model in sent) == 5 for p in profiles.values())
        assert {results["final_" + s]["result"]["subject"] for s in profiles} == {
            p["model"] for p in profiles.values()}
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 15
        budget = RuntimeService(db.conn).budget("topic")
        assert budget["settled_cost_microusd"] == original_cost > 0
        assert budget["outstanding_hold_microusd"] == 0
