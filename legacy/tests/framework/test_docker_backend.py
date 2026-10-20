"""Real Docker tests. A frozen prepared image is required, never downloaded here."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.execution import ExecutionRequest
from edara.framework.domain.workspace import AdmissionWait
from edara.framework.experiments.docker_backend import DockerBackend
from edara.framework.resources.docker_environment import DockerConfig
from edara.framework.resources.files import safe_relative


def request(config, *, value=3, code=None, timeout=10):
    code = code or ("import json,sys\nfrom pathlib import Path\n"
                    "data=json.loads(Path(sys.argv[1]).read_text())\n"
                    "Path(sys.argv[2]).write_text(json.dumps({'value':data['value']*2}))\n")
    return ExecutionRequest.model_validate({
        "run_id": "run-a", "job_key": "docker-test-" + uuid.uuid4().hex,
        "commitment_id": "commitment", "fingerprint": "frozen-test",
        "environment_id": config.environment_id, "input_data": {"value": value},
        "implementation": {"method_id": "method", "plan_id": "plan", "entrypoint": "main.py",
            "files": [{"path": "main.py", "text": code}], "dependencies": [],
            "input_contract": {"value": "number"}, "output_contract": {"value": "number"}},
        "spec": {"method_id": "method", "plan_id": "plan", "backend": "docker", "purpose": "study",
            "groups": ["baseline", "candidate"], "independent_unit": "dataset", "parameters": {},
            "repetitions": 1, "random_streams": [11], "data_resource_ids": ["data"],
            "data_allocation": {"data": "validation"}, "stopping_rules": ["one execution"],
            "limits": {"cpus": 1, "memory_bytes": 536870912, "pids": 64,
                       "timeout_seconds": timeout, "output_bytes": 1048576}}})


@pytest.fixture
def config():
    path = os.environ.get("EDARA_DOCKER_ENVIRONMENT")
    if not path:
        pytest.skip("Real Docker acceptance requires EDARA_DOCKER_ENVIRONMENT")
    return DockerConfig.model_validate(json.loads(Path(path).read_text())["config"])


@pytest.fixture
def backend(tmp_path, config):
    value = DockerBackend(tmp_path / "backend", config)
    yield value
    # Keep raw outputs and SQLite facts. Remove only this test's stopped containers.
    with value._transaction() as db:
        ids = [row[0] for row in db.execute("SELECT COALESCE(container_id,name) FROM jobs")]
    for identity in ids:
        actual = value._inspect(identity)
        if actual is None:
            continue
        state = actual["State"]["Status"]
        if state in {"created", "exited", "dead"}:
            value.client.remove_container(identity)
    value.close()


def finish(backend, req):
    observation = backend.start(req.job_key)
    # API wait is tied to the original container, not a retry or timing assertion.
    if observation.status == "running":
        backend.client.wait(observation.job_id, timeout=req.spec.limits.timeout_seconds + 10)
    return backend.collect(req.job_key)


def test_input_changes_actual_result_and_mounts(backend, config):
    first = request(config, value=3)
    assert backend.prepare(first).status == "created"
    result = finish(backend, first)
    assert result.output == {"value": 6}
    assert result.observation.status == "succeeded"
    actual = backend.client.inspect_container(result.observation.job_id)
    assert actual["HostConfig"]["NetworkMode"] == "none"
    assert actual["HostConfig"]["NanoCpus"] == 1_000_000_000
    assert actual["HostConfig"]["Memory"] == 536870912
    assert actual["HostConfig"]["PidsLimit"] == 64
    assert {(item["Destination"], item["RW"]) for item in actual["Mounts"] if item["Type"] == "bind"} == {
        ("/code", False), ("/input", False), ("/runner", False), ("/output", True)}
    assert result.resource_usage["cgroup_limits"]["memory.max"] == "536870912"
    assert result.resource_usage["cgroup_limits"]["pids.max"] == "64"
    assert backend.collect(first.job_key) == result
    second = request(config, value=8)
    backend.prepare(second)
    assert finish(backend, second).output == {"value": 16}
    assert backend.launch_count() == 2


@pytest.mark.parametrize("boundary", ["before_create", "after_container_created", "after_container_started",
                                    "after_output_saved", "after_collection_saved"])
def test_real_process_exit_recovery(backend, config, tmp_path, boundary):
    req = request(config)
    payload = tmp_path / "request.json"
    payload.write_text(req.model_dump_json(), encoding="utf-8")
    script = tmp_path / "crash.py"
    script.write_text("""import json,os,sys
from pathlib import Path
from edara.framework.domain.execution import ExecutionRequest
from edara.framework.experiments.docker_backend import DockerBackend
def fault(point,key):
    if point == sys.argv[4]: os._exit(79)
b=DockerBackend(Path(sys.argv[1]),json.loads(sys.argv[2]),fault=fault)
r=ExecutionRequest.model_validate_json(Path(sys.argv[3]).read_text())
b.prepare(r)
o=b.start(r.job_key)
if o.status == 'running': b.client.wait(o.job_id,timeout=20)
b.collect(r.job_key)
""", encoding="utf-8")
    done = subprocess.run([sys.executable, str(script), str(backend.root), config.model_dump_json(),
                           str(payload), boundary], check=False, capture_output=True, text=True)
    assert done.returncode == 79, done.stdout + done.stderr
    restored = backend.prepare(req)
    if restored.status == "running":
        backend.client.wait(restored.job_id, timeout=20)
    result = finish(backend, req)
    assert result.output == {"value": 6}
    assert backend.launch_count() == 1
    assert backend.collect(req.job_key) == result
    assert len(backend.client.containers(all=True, filters={"label": "edara.job_key=" + req.job_key})) == 1


def test_unknown_start_is_not_reissued(backend, config):
    req = request(config)
    backend.prepare(req)
    def crash(point, key):
        if point == "after_start_claim":
            raise RuntimeError("simulated termination before send")
    backend.fault = crash
    with pytest.raises(RuntimeError):
        backend.start(req.job_key)
    backend.fault = lambda *args: None
    assert backend.start(req.job_key).status == "unknown"
    assert backend.client.inspect_container(backend._row(req.job_key)["container_id"])["State"]["Status"] == "created"
    with pytest.raises(AdmissionWait):
        backend.prepare(request(config))


def test_pause_cancel_and_runner_timeout(backend, config):
    req = request(config, code="while True: pass\n", timeout=1)
    backend.pause()
    with pytest.raises(AdmissionWait):
        backend.prepare(req)
    backend.pause(False)
    backend.prepare(req)
    backend.pause()
    with pytest.raises(AdmissionWait):
        backend.start(req.job_key)
    backend.pause(False)
    result = finish(backend, req)
    assert result.observation.status == "failed"
    assert result.resource_usage["timed_out"] is True
    req2 = request(config, code="while True: pass\n")
    backend.prepare(req2)
    backend.start(req2.job_key)
    assert backend.cancel(req2.job_key).status == "cancelled"
    assert backend.collect(req2.job_key).observation.cancel_requested


def test_disappeared_container_is_irrecoverable(backend, config):
    req = request(config)
    created = backend.prepare(req)
    backend.client.remove_container(created.job_id)
    assert backend.prepare(req).status == "irrecoverable"
    assert backend.launch_count() == 0
    # Prevent fixture cleanup from querying this deliberately removed container.
    with backend._transaction() as db:
        db.execute("UPDATE jobs SET container_id=NULL WHERE job_key=?", (req.job_key,))


def test_reject_unsafe_path_and_nonlocal_endpoint():
    for name in ("../main.py", "/main.py", "a\\main.py", "C:main.py", "a/../main.py"):
        with pytest.raises(FrameworkError):
            safe_relative(name)
    with pytest.raises(ValueError):
        DockerConfig(endpoint="tcp://localhost:2375", image_id="sha256:" + "a" * 64, environment_id="env")


def test_client_never_reads_user_configuration(monkeypatch):
    import docker.utils.config
    from edara.framework.resources.docker_environment import local_client
    def denied(*args, **kwargs):
        raise AssertionError("ambient Docker configuration read")
    monkeypatch.setattr(docker.utils.config, "load_general_config", denied)
    endpoint = "npipe:////./pipe/dockerDesktopLinuxEngine" if os.name == "nt" else "unix:///var/run/docker.sock"
    client = local_client(endpoint)
    assert not client.trust_env
    assert client._auth_configs == {"auths": {}}
    client.close()


def test_collection_limit_and_input_identity(backend, config):
    req = request(config, code="import sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_text('x'*2048)\n")
    req = req.model_copy(update={"spec": req.spec.model_copy(update={
        "limits": req.spec.limits.model_copy(update={"output_bytes": 1000})})})
    backend.prepare(req)
    with pytest.raises(FrameworkError, match="different request"):
        backend.prepare(req.model_copy(update={"input_data": {"value": 99}}))
    backend.start(req.job_key)
    backend.client.wait(backend._row(req.job_key)["container_id"], timeout=20)
    with pytest.raises(FrameworkError, match="byte limit"):
        backend.collect(req.job_key)


def test_saved_raw_survives_container_loss(backend, config):
    req = request(config)
    created = backend.prepare(req)
    backend.start(req.job_key)
    backend.client.wait(created.job_id, timeout=20)
    def crash(point, key):
        if point == "after_output_saved":
            raise RuntimeError("interrupted after durable output")
    backend.fault = crash
    with pytest.raises(RuntimeError):
        backend.collect(req.job_key)
    backend.client.remove_container(created.job_id)
    assert backend.status(req.job_key).status == "succeeded"
    assert backend.collect(req.job_key).output == {"value": 6}
    with backend._transaction() as db:
        db.execute("UPDATE jobs SET container_id=NULL WHERE job_key=?", (req.job_key,))


def test_daemon_failure_is_unknown_and_cancel_after_finish_keeps_success(backend, config, monkeypatch):
    req = request(config)
    created = backend.prepare(req)
    with monkeypatch.context() as patch:
        def unavailable(*args):
            raise PermissionError("daemon not accessible")
        patch.setattr(backend, "_inspect", unavailable)
        assert backend.status(req.job_key).status == "unknown"
    backend.start(req.job_key)
    backend.client.wait(created.job_id, timeout=20)
    assert backend.cancel(req.job_key).status == "succeeded"
    assert backend.collect(req.job_key).observation.cancel_requested


def test_unknown_start_after_real_process_exit(backend, config, tmp_path):
    req = request(config)
    backend.prepare(req)
    script = tmp_path / "unknown.py"
    script.write_text("""import json,os,sys
from pathlib import Path
from edara.framework.experiments.docker_backend import DockerBackend
def fault(point,key):
    if point == 'after_start_claim': os._exit(81)
b=DockerBackend(Path(sys.argv[1]),json.loads(sys.argv[2]),fault=fault)
b.start(sys.argv[3])
""", encoding="utf-8")
    done = subprocess.run([sys.executable, str(script), str(backend.root), config.model_dump_json(), req.job_key],
                          check=False, capture_output=True, text=True)
    assert done.returncode == 81, done.stderr
    assert backend.start(req.job_key).status == "unknown"
    assert backend.client.inspect_container(backend._row(req.job_key)["container_id"])["State"]["Status"] == "created"


@pytest.mark.parametrize("raw", ['{"value":1e999}', '{"value":1,"value":2}', '[1,2]', 'not-json'])
def test_invalid_result_keeps_original_bytes_and_execution_fact(backend, config, raw):
    code = "import sys\nfrom pathlib import Path\nPath(sys.argv[2]).write_text(" + repr(raw) + ")\n"
    req = request(config, code=code)
    backend.prepare(req)
    result = finish(backend, req)
    assert result.observation.status == "succeeded"
    assert result.output is None
    assert result.observation.diagnostic.startswith("Invalid result JSON")
    assert base64.b64decode(result.files["result.json"]) == raw.encode()
    assert backend.collect(req.job_key) == result


def test_corrupt_runner_facts_are_archived(backend, config):
    req = request(config)
    backend.prepare(req)
    started = backend.start(req.job_key)
    backend.client.wait(started.job_id, timeout=20)
    (backend._directory(backend._row(req.job_key)) / "output" / "runner.json").write_bytes(b"bad-facts")
    result = backend.collect(req.job_key)
    assert result.output == {"value": 6}
    assert result.resource_usage["status"] == "invalid"
    assert base64.b64decode(result.files["runner.json"]) == b"bad-facts"
