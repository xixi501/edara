from __future__ import annotations

import base64
import copy
import json
import os
from pathlib import Path

import pytest
from docker import APIClient
from docker.errors import NotFound

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.experiments.backend import Dependencies, DockerBackend, DockerConfig, RUNNER
from tests.framework.test_experiment_effects import db, job


CONFIG = {"endpoint": "npipe:////./pipe/docker_engine", "image_id": "sha256:" + "1" * 64, "environment_id": "test-env"}


def program(node="run"):
    return {"commitment_id": "commitment", "node_id": node, "task_kind": "experiment", "environment_id": "test-env",
            "entrypoint": "main.py", "files": {"main.py": "import json,sys\na=json.load(open(sys.argv[1]))\njson.dump({'actual':a['input']*2},open(sys.argv[2],'w'))"}, "input_data": {"input": 3}}


class DockerFixture:
    _version = "1.56"
    def __init__(self):
        self.containers = {}
        self.starts = self.creates = 0
    def version(self):
        return {"Version": "fixture"}
    def inspect_image(self, identity):
        return {"Id": identity, "Os": "linux"}
    def create_host_config(self, **values):
        return APIClient.create_host_config(self, **values)
    def create_container(self, **values):
        self.creates += 1
        self.containers[values["name"]] = {"Id": values["name"], "Image": values["image"],
            "Config": {"Cmd": values["command"], "Entrypoint": values["entrypoint"], "Labels": values["labels"]},
            "HostConfig": values["host_config"], "State": {"Status": "created", "StartedAt": "0001-01-01", "ExitCode": 0}}
    def inspect_container(self, identity):
        if identity not in self.containers:
            raise NotFound("absent")
        return copy.deepcopy(self.containers[identity])
    def start(self, identity):
        self.starts += 1
        self.containers[identity]["State"] = {"Status": "exited", "StartedAt": "2026-10-22", "ExitCode": 0}
    def logs(self, identity, **options):
        body = {"schema": "edara-output/v1", "exit_code": 0, "files": {"result.json": base64.b64encode(b'{"actual":6}').decode()}, "resource_usage": {"fixture": True}}
        return iter([b"EDARA_RESULT_V1:" + base64.b64encode(json.dumps(body).encode()) + b"\n"])
    def close(self):
        pass


def test_docker_frozen_identity_and_real_r2_attempt_recovery(db, tmp_path):
    client = DockerFixture()
    def crash(boundary, identity):
        if boundary == "after_container_started":
            raise RuntimeError("process boundary fixture")
    backend = DockerBackend(db.conn, tmp_path / "backend", CONFIG, client=client, fault=crash)
    backend.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0):
        identity = job(db)
        with pytest.raises(RuntimeError):
            backend.run(identity, program())
        backend.fault = lambda *args: None
        result = backend.run(identity, program())
        assert result["output"] == {"actual": 6}
        assert client.starts == client.creates == 1
        assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts")["n"] == 1
        host = next(iter(client.containers.values()))["HostConfig"]
        assert host["NetworkMode"] == "none" and host["ReadonlyRootfs"]
        assert all(item["ReadOnly"] for item in host["Mounts"])
        assert "size=4194304" in host["Tmpfs"]["/output"]
        assert "/output" not in {item["Target"] for item in host["Mounts"]}
        client.containers.clear()
        assert backend.collect(result["effect_id"]) == result


def test_unknown_create_is_not_reissued_and_holds_capacity(db, tmp_path):
    client = DockerFixture()
    backend = DockerBackend(db.conn, tmp_path / "backend", CONFIG, client=client,
        fault=lambda boundary, identity: (_ for _ in ()).throw(RuntimeError("crash")) if boundary == "after_create_claim" else None)
    backend.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0):
        identity = job(db)
        with pytest.raises(RuntimeError):
            backend.prepare(identity, program())
        backend.fault = lambda *args: None
        assert backend.prepare(identity, program())["status"] == "unknown"
        assert client.creates == client.starts == 0
        with pytest.raises(FrameworkError, match="Capacity"):
            backend.prepare(identity, program("another"))


def test_container_settings_and_code_changes_fail_closed(db, tmp_path):
    client = DockerFixture()
    backend = DockerBackend(db.conn, tmp_path / "backend", CONFIG, client=client)
    backend.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0):
        observation = backend.prepare(job(db), program())
        container = client.containers[observation["container_id"]]
        container["HostConfig"]["NetworkMode"] = "host"
        with pytest.raises(FrameworkError, match="settings changed"):
            backend.status(observation["effect_id"])
        assert client.starts == 0


def test_saved_output_before_receipt_survives_container_removal(db, tmp_path):
    client = DockerFixture()
    backend = DockerBackend(db.conn, tmp_path / "backend", CONFIG, client=client)
    backend.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0):
        identity = job(db)
        observation = backend.prepare(identity, program())
        backend.start(identity, observation["effect_id"])
        backend.fault = lambda boundary, effect: (_ for _ in ()).throw(RuntimeError("crash")) if boundary == "after_output_saved" else None
        with pytest.raises(RuntimeError):
            backend.collect(observation["effect_id"])
        client.containers.clear()
        assert backend.collect(observation["effect_id"])["output"] == {"actual": 6}


def test_atomic_precondition_blocks_start_after_create_before_another_send(db, tmp_path):
    client = DockerFixture()
    current = [True]
    def check():
        assert db.conn.in_transaction
        if not current[0]:
            raise FrameworkError("stale_snapshot", "Plan changed after container preparation")
    backend = DockerBackend(db.conn, tmp_path / "backend", CONFIG, client=client,
        fault=lambda boundary, identity: current.__setitem__(0, False) if boundary == "after_container_created" else None)
    backend.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0):
        with pytest.raises(FrameworkError, match="Plan changed"):
            backend.run(job(db), program(), precondition=check)
        assert client.creates == 1 and client.starts == 0


def test_dependencies_only_accept_hashed_wheels_and_no_host_install(db, tmp_path):
    import hashlib
    wheel = b"offline fixture wheel"
    locked = {"requirements": "example==1.0 --hash=sha256:" + hashlib.sha256(wheel).hexdigest(),
              "wheels": {"example-1.0-py3-none-any.whl": base64.b64encode(wheel).decode()}, "size_bytes": 1048576}
    assert Dependencies.model_validate(locked)
    with pytest.raises(ValueError):
        Dependencies.model_validate(locked | {"requirements": "--index-url https://unapproved.invalid"})
    client = DockerFixture()
    backend = DockerBackend(db.conn, tmp_path / "backend", CONFIG, client=client)
    backend.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0):
        result = backend.run(job(db), program() | {"dependencies": locked})
        actual = client.containers[result["container_id"]]
        assert actual["HostConfig"]["Tmpfs"]["/dependencies"].endswith("size=1048576")
        assert "--no-index" in RUNNER and "--require-hashes" in RUNNER and "--only-binary=:all:" in RUNNER


def test_real_local_docker_runs_bounded_program_when_explicit_environment_exists(db, tmp_path):
    path = os.environ.get("EDARA_DOCKER_ENVIRONMENT")
    if not path:
        pytest.skip("No explicitly prepared local Docker environment; no image download is allowed")
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    config = value.get("config", value)
    backend = DockerBackend(db.conn, tmp_path / "backend", config)
    backend.initialize()
    try:
        try:
            backend.probe()
        except FrameworkError as error:
            pytest.skip("Explicit local Docker environment unavailable: " + str(error))
        request = program() | {"environment_id": config["environment_id"]}
        with execution_scope(db, kind="experiment", budget_microusd=0):
            result = backend.run(job(db), request)
            assert result["status"] == "succeeded" and result["output"] == {"actual": 6}
            assert result["resource_usage"]["child_cpu_seconds"] >= 0
            # Only the test's exact retained container is removed after collecting.
            backend.client.remove_container(result["container_id"], force=False)
    finally:
        backend.close()
