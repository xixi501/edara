"""Durable local Docker operation intents; no scientific state or budget writes."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3

from edara.artifacts import atomic_write_bytes
from ..domain.contracts import FrameworkError
from ..domain.execution import BackendObservation, CollectedOutput, ExecutionRequest
from ..domain.workspace import AdmissionWait
from ..resources.checks import strict_json
from ..resources.docker_environment import DockerConfig, local_client
from ..resources.files import read_outputs, stage_request
from ..storage.blobs import canonical, check_root


TERMINAL = {"succeeded", "failed", "cancelled", "irrecoverable"}


class DockerBackend:
    def __init__(self, root: Path, config: DockerConfig | dict, fault=None):
        self.root = check_root(Path(root))
        self.root.mkdir(parents=True, exist_ok=True)
        self.config = DockerConfig.model_validate(config)
        self.path = self.root / "docker-jobs.sqlite"
        self.fault = fault or (lambda boundary, job_key: None)
        self.client = local_client(self.config.endpoint, self.config.api_version, self.config.timeout_seconds)
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            encoded = canonical(self.config.model_dump(mode="json")).decode()
            db.execute("INSERT OR IGNORE INTO settings VALUES ('config',?)", (encoded,))
            if db.execute("SELECT value FROM settings WHERE key='config'").fetchone()[0] != encoded:
                raise FrameworkError("identity_conflict", "A durable Docker backend cannot change configuration.")
            db.execute("INSERT OR IGNORE INTO settings VALUES ('paused','false')")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                job_key TEXT PRIMARY KEY, request TEXT NOT NULL, name TEXT UNIQUE NOT NULL,
                create_claimed INTEGER NOT NULL DEFAULT 0, start_claimed INTEGER NOT NULL DEFAULT 0,
                cancel_requested INTEGER NOT NULL DEFAULT 0, container_id TEXT,
                observation TEXT NOT NULL, collected_sha TEXT)""")

    def close(self):
        self.client.close()

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _row(self, job_key):
        with self._transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE job_key=?", (job_key,)).fetchone()
        if row is None:
            raise FrameworkError("unknown_job", "No Docker intent exists for this key.")
        return row

    @staticmethod
    def _observation(row):
        return BackendObservation.model_validate_json(row["observation"])

    def _directory(self, row):
        return self.root / "jobs" / row["name"]

    def pause(self, paused=True):
        with self._transaction() as db:
            db.execute("UPDATE settings SET value=? WHERE key='paused'", (json.dumps(bool(paused)),))

    @staticmethod
    def _guard_pause(db):
        if db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()[0] == "true":
            raise AdmissionWait("Docker backend is paused; no create/start was sent.")

    def _save(self, observation, *, container_id=None):
        with self._transaction() as db:
            db.execute("UPDATE jobs SET observation=?,container_id=COALESCE(?,container_id) WHERE job_key=?",
                       (canonical(observation.model_dump(mode="json")).decode(), container_id, observation.job_key))
        return observation

    def _change(self, row, status, diagnostic=None, **facts):
        old = self._observation(row)
        return self._save(old.model_copy(update={"status": status, "diagnostic": diagnostic,
                                                 "cancel_requested": bool(row["cancel_requested"]),
                                                 "facts": {**old.facts, **facts}}))

    def _inspect(self, name):
        from docker.errors import NotFound
        try:
            return self.client.inspect_container(name)
        except NotFound:
            return None

    def _configuration(self, row):
        from docker.types import Mount
        request = ExecutionRequest.model_validate_json(row["request"])
        root = self._directory(row)
        file_hashes = stage_request(root, request, verify_only=bool(row["create_claimed"]))
        command = ["python", "-I", "-B", "/runner/runner.py", request.implementation.entrypoint,
                   str(request.spec.limits.timeout_seconds)]
        labels = {"edara.job_key": request.job_key, "edara.run_id": request.run_id,
                  "edara.commitment_id": request.commitment_id,
                  "edara.request_sha256": hashlib.sha256(row["request"].encode()).hexdigest(),
                  "edara.files_sha256": hashlib.sha256(canonical(file_hashes)).hexdigest()}
        mounts = [Mount("/" + name, str(root / name), type="bind", read_only=name != "output")
                  for name in ("code", "input", "runner", "output")]
        limits = request.spec.limits
        host = self.client.create_host_config(
            mounts=mounts, network_mode="none", read_only=True,
            nano_cpus=int(limits.cpus * 1_000_000_000), mem_limit=limits.memory_bytes,
            memswap_limit=limits.memory_bytes, pids_limit=limits.pids,
            cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
            restart_policy={"Name": "no", "MaximumRetryCount": 0}, auto_remove=False,
            tmpfs={"/tmp": "rw,noexec,nosuid,size=16777216"},
            log_config={"Type": "none"})
        return request, {"image": self.config.image_id, "command": command, "entrypoint": [],
                         "name": row["name"], "labels": labels, "host_config": host,
                         "working_dir": "/code", "network_disabled": True,
                         "environment": {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"}}

    def _validate_container(self, row, actual):
        request, desired = self._configuration(row)
        conf, host = actual["Config"], actual["HostConfig"]
        if actual["Image"] != self.config.image_id or conf["Cmd"] != desired["command"]:
            raise FrameworkError("identity_conflict", "Recovered container image/command differs.")
        if conf.get("Entrypoint") not in ([], None) or conf.get("WorkingDir") != "/code":
            raise FrameworkError("identity_conflict", "Recovered container entrypoint differs.")
        if any(conf.get("Labels", {}).get(k) != v for k, v in desired["labels"].items()):
            raise FrameworkError("identity_conflict", "Recovered container binding differs.")
        expected = desired["host_config"]
        expected["AutoRemove"] = False
        # Engine omits false ReadOnly while the SDK emits it. Compare explicit
        # semantics without relaxing source, destination or mount type checks.
        expected["Mounts"] = [{**item, "ReadOnly": bool(item.get("ReadOnly"))} for item in expected["Mounts"]]
        host = {**host, "Mounts": [{**item, "ReadOnly": bool(item.get("ReadOnly"))} for item in host.get("Mounts", [])]}
        keys = ("NetworkMode", "ReadonlyRootfs", "NanoCpus", "Memory", "MemorySwap", "PidsLimit",
                "CapDrop", "SecurityOpt", "RestartPolicy", "AutoRemove", "Tmpfs", "Mounts")
        if any(host.get(key) != desired["host_config"].get(key) for key in keys):
            differing = [key for key in keys if host.get(key) != desired["host_config"].get(key)]
            raise FrameworkError("identity_conflict", "Recovered container settings differ: " + ",".join(differing))
        if (host.get("Privileged") or host.get("Binds") or host.get("Devices")
                or host.get("DeviceRequests") or host.get("PidMode") in {"host"}):
            raise FrameworkError("identity_conflict", "Recovered container has unapproved host access.")
        return request

    def prepare(self, request: ExecutionRequest) -> BackendObservation:
        if request.spec.backend != "docker" or request.environment_id != self.config.environment_id:
            raise FrameworkError("unauthorized_environment", "Execution does not bind this frozen Docker environment.")
        encoded = canonical(request.model_dump(mode="json")).decode()
        name = "edara-" + hashlib.sha256(request.job_key.encode()).hexdigest()[:40]
        with self._transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE job_key=?", (request.job_key,)).fetchone()
            if row is None:
                self._guard_pause(db)
                active = [item for item in db.execute("SELECT observation FROM jobs")
                          if BackendObservation.model_validate_json(item[0]).status not in TERMINAL]
                if active:
                    raise AdmissionWait("The Docker backend already has an active or unknown job.")
                observation = BackendObservation(run_id=request.run_id, job_key=request.job_key,
                    job_id=name, backend="docker", status="prepared")
                db.execute("INSERT INTO jobs(job_key,request,name,observation) VALUES (?,?,?,?)",
                           (request.job_key, encoded, name, canonical(observation.model_dump(mode="json")).decode()))
            elif row["request"] != encoded:
                raise FrameworkError("identity_conflict", "Job key was reused with a different request.")
        row = self._row(request.job_key)
        if row["create_claimed"]:
            return self.status(request.job_key)
        request, configuration = self._configuration(row)
        # Missing local image is a preparation failure, never a request to pull.
        image = self.client.inspect_image(self.config.image_id)
        if image["Id"] != self.config.image_id:
            raise FrameworkError("identity_conflict", "Frozen image does not match local image.")
        self.fault("before_create", request.job_key)
        with self._transaction() as db:
            self._guard_pause(db)
            claimed = db.execute("UPDATE jobs SET create_claimed=1 WHERE job_key=? AND create_claimed=0",
                                 (request.job_key,)).rowcount
        if not claimed:
            return self.status(request.job_key)
        self.fault("after_create_claim", request.job_key)
        try:
            self.client.create_container(**configuration, use_config_proxy=False)
        except Exception as exc:
            return self._change(self._row(request.job_key), "unknown", "Container create response unavailable: " + type(exc).__name__)
        self.fault("after_container_created", request.job_key)
        return self.status(request.job_key)

    def status(self, job_key: str) -> BackendObservation:
        row = self._row(job_key)
        old = self._observation(row)
        if not row["collected_sha"] and (self._directory(row) / "collected.json").exists():
            return self.collect(job_key).observation
        if row["collected_sha"] or old.status == "irrecoverable":
            return old
        try:
            actual = self._inspect(row["container_id"] or row["name"])
        except Exception as exc:
            return self._change(row, "unknown", "Docker observation unavailable: " + type(exc).__name__)
        if actual is None:
            if row["container_id"]:
                return self._change(row, "irrecoverable", "Original container disappeared before raw collection.")
            if row["create_claimed"]:
                return self._change(row, "unknown", "Creation was claimed but its outcome cannot be confirmed.")
            return old
        self._validate_container(row, actual)
        state = actual["State"]
        started = state.get("StartedAt", "").startswith("0001-") is False
        status = {"running": "running", "paused": "running", "created": "created"}.get(state["Status"])
        if status == "created" and row["cancel_requested"] and not row["start_claimed"]:
            status = "cancelled"
        if status == "created" and row["start_claimed"]:
            status = "unknown"
        if status is None:
            if state["Status"] in {"exited", "dead"} and started:
                status = "succeeded" if state.get("ExitCode") == 0 else "failed"
                if row["cancel_requested"] and state.get("ExitCode") in {137, 143}:
                    status = "cancelled"
            else:
                status = "unknown"
        observation = old.model_copy(update={"job_id": actual["Id"], "status": status,
            "exit_code": state.get("ExitCode") if status in TERMINAL and started else None,
            "cancel_requested": bool(row["cancel_requested"]), "diagnostic": None,
            "facts": {"name": row["name"], "image_id": actual["Image"], "state": state,
                      "host_config": actual["HostConfig"], "mounts": actual.get("Mounts", []),
                      "labels": actual["Config"].get("Labels", {}), "start_claimed": bool(row["start_claimed"])}})
        return self._save(observation, container_id=actual["Id"])

    def start(self, job_key: str) -> BackendObservation:
        observation = self.status(job_key)
        if observation.status != "created":
            return observation
        with self._transaction() as db:
            self._guard_pause(db)
            claimed = db.execute("UPDATE jobs SET start_claimed=1 WHERE job_key=? AND start_claimed=0 AND cancel_requested=0",
                                 (job_key,)).rowcount
        if not claimed:
            return self.status(job_key)
        self.fault("after_start_claim", job_key)
        try:
            self.client.start(observation.job_id)
        except Exception as exc:
            return self._change(self._row(job_key), "unknown", "Container start response unavailable: " + type(exc).__name__)
        self.fault("after_container_started", job_key)
        return self.status(job_key)

    def cancel(self, job_key: str) -> BackendObservation:
        with self._transaction() as db:
            db.execute("UPDATE jobs SET cancel_requested=1 WHERE job_key=?", (job_key,))
        observation = self.status(job_key)
        if observation.status in TERMINAL:
            return observation
        if observation.status == "created":
            return self._change(self._row(job_key), "cancelled", "Cancelled before start; container retained.")
        if observation.status != "running":
            return observation
        try:
            self.client.stop(observation.job_id, timeout=1)
        except Exception as exc:
            return self._change(self._row(job_key), "unknown", "Cancellation confirmation unavailable: " + type(exc).__name__)
        self.fault("after_container_stopped", job_key)
        return self.status(job_key)

    def collect(self, job_key: str) -> CollectedOutput:
        row = self._row(job_key)
        archive = self._directory(row) / "collected.json"
        if archive.exists():
            raw = archive.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            if row["collected_sha"] and sha != row["collected_sha"]:
                raise FrameworkError("corrupt_state", "Saved Docker output failed its hash check.")
            saved = CollectedOutput.model_validate_json(raw)
            if saved.observation.job_key != job_key or saved.observation.run_id != self._observation(row).run_id:
                raise FrameworkError("identity_conflict", "Saved Docker output belongs to another job.")
            if not row["collected_sha"]:
                with self._transaction() as db:
                    db.execute("UPDATE jobs SET collected_sha=?,observation=? WHERE job_key=?",
                               (sha, canonical(saved.observation.model_dump(mode="json")).decode(), job_key))
            return saved
        observation = self.status(job_key)
        if observation.status not in TERMINAL:
            raise AdmissionWait("Original Docker job has no confirmed terminal state.")
        request = ExecutionRequest.model_validate_json(row["request"])
        files = read_outputs(self._directory(row) / "output", request.spec.limits.output_bytes)
        output = None
        if "result.json" in files:
            try:
                output = strict_json(files["result.json"])
                if not isinstance(output, dict):
                    raise ValueError("JSON output must be an object")
            except (ValueError, FrameworkError) as exc:
                output = None
                observation = observation.model_copy(update={"diagnostic": "Invalid result JSON: " + str(exc)})
        usage = {"status": "unavailable"}
        if "runner.json" in files:
            try:
                usage = strict_json(files["runner.json"])
                if not isinstance(usage, dict):
                    raise ValueError("Runner facts must be an object")
            except (ValueError, FrameworkError) as exc:
                usage = {"status": "invalid", "diagnostic": str(exc)}
        result = CollectedOutput(observation=observation, output=output,
            stdout=files.get("stdout.txt", b"").decode("utf-8", errors="replace"),
            stderr=files.get("stderr.txt", b"").decode("utf-8", errors="replace"),
            files={name: base64.b64encode(raw).decode("ascii") for name, raw in files.items()}, resource_usage=usage)
        raw = canonical(result.model_dump(mode="json"))
        atomic_write_bytes(archive, raw)
        self.fault("after_output_saved", job_key)
        with self._transaction() as db:
            db.execute("UPDATE jobs SET collected_sha=?,observation=? WHERE job_key=?",
                       (hashlib.sha256(raw).hexdigest(), canonical(observation.model_dump(mode="json")).decode(), job_key))
        self.fault("after_collection_saved", job_key)
        return result

    def launch_count(self) -> int:
        with self._transaction() as db:
            return db.execute("SELECT COUNT(*) FROM jobs WHERE start_claimed=1").fetchone()[0]
