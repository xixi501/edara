"""Small research repository. No execution queue or global pending task."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path

from edara.artifacts import atomic_write_bytes
from ..domain.contracts import (Artifact, CommitReceipt, Decision, DecisionDraft,
    DeliveryManifest, FrameworkError, Issue, MaterialRef, Observation, ResearchTask,
    WorkerResult)
from ..domain.kernel import Kernel
from ..profiles.synthetic import GOAL, materials
from .blobs import Blobs, canonical, check_root


SCHEMA = "edara.framework-run/v1"
SQL = """
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE materials (source_id TEXT, version INTEGER, data TEXT NOT NULL,
                        PRIMARY KEY(source_id, version));
CREATE TABLE tasks (task_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE reads (task_id TEXT, source_id TEXT, version INTEGER, data TEXT NOT NULL,
                    PRIMARY KEY(task_id, source_id, version));
CREATE TABLE decisions (decision_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE issues (issue_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE commits (commit_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                      result_ref TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE tool_uses (operation_id TEXT PRIMARY KEY, task_id TEXT NOT NULL,
                       capability TEXT NOT NULL, arguments TEXT NOT NULL);
CREATE TABLE calls (operation_id TEXT PRIMARY KEY, task_id TEXT NOT NULL,
                    request_ref TEXT NOT NULL, response_ref TEXT,
                    phase TEXT NOT NULL, send_count INTEGER NOT NULL DEFAULT 0);
CREATE TABLE consumption (operation_id TEXT, owner_id TEXT,
                          PRIMARY KEY(operation_id, owner_id));
"""


def encoded(value) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return canonical(value).decode()


class ResearchStore:
    def __init__(self, root: Path):
        self.root = check_root(root)
        marker_path = self.root / "framework-run.json"
        if not marker_path.is_file() or not (self.root / "application.sqlite").is_file():
            raise FrameworkError("invalid_run", "No framework run exists at this explicit path.")
        marker = json.loads(marker_path.read_bytes())
        if marker.get("schema_version") != SCHEMA or marker.get("provider_mode") != "fake":
            raise FrameworkError("invalid_run", "Only stage 1 fake framework runs are supported.")
        for child in (marker_path, self.root / "application.sqlite", self.root / "blobs"):
            check_root(child)
        self.run_id = marker["run_id"]
        self.lock = threading.RLock()
        self.db = sqlite3.connect((self.root / "application.sqlite").as_uri() + "?mode=rw",
                                  uri=True, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA synchronous=FULL")
        self.blobs = Blobs(self.root / "blobs")
        if self.meta("identity") != marker:
            self.close()
            raise FrameworkError("corrupt_state", "Run identity differs from application state.")

    @classmethod
    def create(cls, root: Path, profile: str, source_version: str | None = None):
        from ..version import source_version as current_source_version
        actual_version = current_source_version()
        if source_version is not None and source_version != actual_version:
            raise FrameworkError("source_version_mismatch", "Requested source identity differs from the running implementation.")
        source_version = actual_version
        inputs = materials(profile)
        root = check_root(root)
        if root.exists():
            raise FrameworkError("run_exists", "Creating a run never overwrites an existing directory.")
        root.mkdir(parents=True)
        (root / "blobs").mkdir()
        marker = {"schema_version": SCHEMA, "run_id": uuid.uuid4().hex,
                  "provider_mode": "fake", "source_version": source_version}
        with closing(sqlite3.connect(root / "application.sqlite")) as db, db:
            db.executescript(SQL)
            db.execute("INSERT INTO metadata VALUES (?,?)", ("identity", encoded(marker)))
            db.execute("INSERT INTO metadata VALUES (?,?)", ("no_progress", "0"))
            db.execute("INSERT INTO metadata VALUES (?,?)", ("terminal_reason", "null"))
        atomic_write_bytes(root / "framework-run.json", canonical(marker))
        store = cls(root)
        refs = tuple(store.put_material(**item) for item in inputs)
        root_task = ResearchTask(task_id=store.run_id + ":policy", run_id=store.run_id,
            parent_task_id=None, goal=GOAL, completion_condition="Save a draft or stop reason.",
            role="policy", allowed_capabilities=("supplement", "design", "stop"), materials=refs)
        with store.db:
            store.db.execute("INSERT INTO tasks VALUES (?,?)", (root_task.task_id, encoded(root_task)))
            store._record_read(root_task.task_id, refs[0])
            if inputs[0]["condition"] != "supported":
                issue = Issue(issue_id=store.run_id + ":applicability", description="Applicability needs review.",
                              affected_claim="Method M is applicable", responsible_task_id=root_task.task_id)
                store.db.execute("INSERT INTO issues VALUES (?,?)", (issue.issue_id, encoded(issue)))
        return store

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def meta(self, key):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        if row is None:
            raise FrameworkError("corrupt_state", "Required run metadata is missing.")
        return json.loads(row[0])

    def verify_source_version(self):
        from ..version import source_version
        if self.meta("identity")["source_version"] != source_version():
            raise FrameworkError("source_version_mismatch", "Resume requires the original framework implementation and dependency versions.")

    def _set_meta(self, key, value):
        self.db.execute("UPDATE metadata SET value=? WHERE key=?", (encoded(value), key))

    def put_material(self, source_id: str, condition: str, text: str) -> MaterialRef:
        if condition not in {"unknown", "supported", "contradicted"}:
            raise FrameworkError("invalid_material", "Unknown synthetic condition.")
        content = self.blobs.put({"condition": condition, "text": text})
        with self.lock, self.db:
            version = self.db.execute("SELECT COALESCE(MAX(version),0)+1 FROM materials WHERE source_id=?",
                                      (source_id,)).fetchone()[0]
            ref = MaterialRef(source_id=source_id, version=version, content=content)
            self.db.execute("INSERT INTO materials VALUES (?,?,?)", (source_id, version, encoded(ref)))
        return ref

    def current_material(self, source_id: str) -> MaterialRef:
        row = self.db.execute("SELECT data FROM materials WHERE source_id=? ORDER BY version DESC LIMIT 1",
                              (source_id,)).fetchone()
        if row is None:
            raise FrameworkError("unauthorized", "Unknown source ID.")
        return MaterialRef.model_validate_json(row[0])

    def root_task(self) -> ResearchTask:
        return self.task(self.run_id + ":policy")

    def task(self, task_id: str) -> ResearchTask:
        row = self.db.execute("SELECT data FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise FrameworkError("unauthorized", "Task was not admitted.")
        return ResearchTask.model_validate_json(row[0])

    def _check_task(self, task: ResearchTask):
        if self.task(task.task_id) != task:
            raise FrameworkError("unauthorized", "Task scope differs from its saved authorization.")

    def save_task(self, task: ResearchTask) -> ResearchTask:
        task = ResearchTask.model_validate(task.model_dump(mode="json"))
        root = self.root_task()
        decision_id = task.task_id.removesuffix(":worker")
        row = self.db.execute("SELECT data FROM decisions WHERE decision_id=?", (decision_id,)).fetchone()
        decision = Decision.model_validate_json(row[0]) if row else None
        role = {"supplement": "evidence", "design": "design"}.get(decision.action) if decision else None
        if (task.task_id != decision_id + ":worker" or role is None or task.role != role
            or task.run_id != self.run_id or task.parent_task_id != root.task_id or task.goal != root.goal
            or task.resources != root.resources or task.allowed_capabilities != Kernel.roles[role]
            or task.materials != decision.observation.materials):
            raise FrameworkError("unauthorized", "Child task does not match the admitted decision.")
        with self.lock, self.db:
            old = self.db.execute("SELECT data FROM tasks WHERE task_id=?", (task.task_id,)).fetchone()
            if old:
                if old[0] != encoded(task):
                    raise FrameworkError("identity_conflict", "Task identity was reused with a different scope.")
            else:
                self.db.execute("INSERT INTO tasks VALUES (?,?)", (task.task_id, encoded(task)))
        return task

    def _record_read(self, task_id: str, ref: MaterialRef):
        self.db.execute("INSERT OR IGNORE INTO reads VALUES (?,?,?,?)",
                        (task_id, ref.source_id, ref.version, encoded(ref)))

    def read_set(self, task_id: str) -> tuple[MaterialRef, ...]:
        return tuple(MaterialRef.model_validate_json(r[0]) for r in self.db.execute(
            "SELECT data FROM reads WHERE task_id=? ORDER BY source_id,version", (task_id,)))

    def list_materials(self, task: ResearchTask) -> list[dict]:
        self._check_task(task)
        Kernel().authorize_tool(task, "list_materials", {})
        return [{"source_id": r.source_id, "version": r.version, "title": "Synthetic " + r.source_id}
                for r in sorted(task.materials, key=lambda r: r.source_id)]

    def read_material(self, task: ResearchTask, source_id: str) -> dict:
        self._check_task(task)
        Kernel().authorize_tool(task, "read_material", {"source_id": source_id})
        ref = next(r for r in task.materials if r.source_id == source_id)
        value = self.blobs.get(ref.content)
        with self.lock, self.db:
            self._record_read(task.task_id, ref)
        return {"source_id": source_id, "version": ref.version, **value}

    def record_tool_use(self, task: ResearchTask, operation_id: str, capability: str, arguments: dict):
        self._check_task(task)
        Kernel().authorize_tool(task, capability, arguments)
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM tool_uses WHERE operation_id=?", (operation_id,)).fetchone()
            if row:
                if (row["task_id"], row["capability"], row["arguments"]) != (task.task_id, capability, encoded(arguments)):
                    raise FrameworkError("identity_conflict", "Tool identity was reused with different arguments.")
                return
            count = self.db.execute("SELECT COUNT(*) FROM tool_uses WHERE task_id=?", (task.task_id,)).fetchone()[0]
            if task.resources.max_tool_calls is not None and count >= task.resources.max_tool_calls:
                raise FrameworkError("resource_limit", "Task tool limit is exhausted.")
            self.db.execute("INSERT INTO tool_uses VALUES (?,?,?,?)", (operation_id, task.task_id, capability, encoded(arguments)))

    def _current(self, dependencies):
        return all(self.current_material(ref.source_id) == ref for ref in dependencies)

    def observe(self) -> Observation:
        refs = tuple(self.current_material(ref.source_id) for ref in self.root_task().materials)
        condition = self.blobs.get(next(r for r in refs if r.source_id == "primary").content)["condition"]
        design_ready = False
        for row in self.db.execute("SELECT data FROM commits ORDER BY rowid"):
            receipt = CommitReceipt.model_validate_json(row[0])
            artifact = receipt.artifact
            if receipt.status == "recorded" and artifact and self._current(artifact.dependencies):
                content = self.blobs.get(artifact.content)
                if artifact.kind == "evidence":
                    condition = content["condition"]
                else:
                    design_ready = True
        return Observation(condition=condition, design_ready=design_ready,
            no_progress=self.meta("no_progress"), materials=refs,
            available_sources=tuple(r.source_id for r in refs if r.source_id != "primary"),
            open_issue_ids=tuple(r[0] for r in self.db.execute("SELECT issue_id FROM issues ORDER BY rowid")),
            terminal_reason=self.meta("terminal_reason"))

    def _consume(self, task_id: str, call_ids: tuple[str, ...], owner_id: str):
        if not call_ids:
            raise FrameworkError("unbound_response", "Submission requires saved model responses.")
        for call_id in call_ids:
            row = self.db.execute("SELECT task_id,phase,response_ref FROM calls WHERE operation_id=?", (call_id,)).fetchone()
            if not row or row[0] != task_id or row[1] != "received" or row[2] is None:
                raise FrameworkError("unbound_response", "Response is missing or belongs to another task.")
            prior = self.db.execute("SELECT owner_id FROM consumption WHERE operation_id=?", (call_id,)).fetchall()
            if any(item[0] != owner_id for item in prior):
                raise FrameworkError("response_consumed", "A response cannot authorize a second decision or result.")
            self.db.execute("INSERT OR IGNORE INTO consumption VALUES (?,?)", (call_id, owner_id))

    def _bind_draft(self, task_id, call_ids, draft):
        """Consumption must bind the actual model content, not just any reply."""
        from ..domain.contracts import BlobRef
        for call_id in call_ids:
            row = self.db.execute("SELECT task_id,response_ref FROM calls WHERE operation_id=?", (call_id,)).fetchone()
            if not row or row[0] != task_id or row[1] is None:
                continue
            response = self.blobs.get(BlobRef.model_validate_json(row[1]))["data"]
            candidates = [call["args"] for call in response.get("tool_calls", ())
                          if call["name"] == type(draft).__name__]
            if isinstance(response.get("content"), str):
                try:
                    candidates.append(json.loads(response["content"]))
                except ValueError:
                    pass
            for candidate in candidates:
                try:
                    parsed = type(draft).model_validate(candidate)
                except ValueError:
                    continue
                if parsed == draft:
                    return call_id
        raise FrameworkError("unbound_response", "Submitted content does not match a saved response for this task.")

    def _bind_observation(self, call_id, round_index, observation, legal):
        from ..domain.contracts import BlobRef
        row = self.db.execute("SELECT request_ref FROM calls WHERE operation_id=?", (call_id,)).fetchone()
        request = self.blobs.get(BlobRef.model_validate_json(row[0]))
        expected = {"role": "policy", "goal": self.root_task().goal,
                    "observation": observation.model_dump(mode="json"),
                    "legal_actions": list(legal), "round_index": round_index}
        humans = [m["data"]["content"] for m in request["messages"] if m["type"] == "human"]
        try:
            actual = json.loads(humans[0]) if len(humans) == 1 else None
        except (TypeError, ValueError):
            actual = None
        if actual != expected:
            raise FrameworkError("unbound_observation", "Policy response belongs to a different observation or decision round.")

    def record_decision(self, round_index: int, draft: DecisionDraft,
                        observation: Observation, call_ids: tuple[str, ...]) -> Decision:
        draft = DecisionDraft.model_validate(draft.model_dump(mode="json"))
        root = self.root_task()
        legal = Kernel().legal_actions(observation)
        decision = Decision(decision_id=f"{self.run_id}:decision:{round_index}", task_id=root.task_id,
            round_index=round_index, action=draft.action, reason=draft.reason,
            observation=observation, legal_actions=legal)
        with self.lock, self.db:
            old = self.db.execute("SELECT data FROM decisions WHERE decision_id=?", (decision.decision_id,)).fetchone()
            if old:
                if old[0] != encoded(decision):
                    raise FrameworkError("identity_conflict", "Decision identity differs from recorded input.")
                return Decision.model_validate_json(old[0])
            if observation != self.observe():
                raise FrameworkError("stale_dependency", "Decision used an obsolete observation.")
            if draft.action not in legal or draft.action not in root.allowed_capabilities:
                raise FrameworkError("unauthorized", "Policy selected an illegal action.")
            response_id = self._bind_draft(root.task_id, call_ids, draft)
            self._bind_observation(response_id, round_index, observation, legal)
            self._consume(root.task_id, call_ids, decision.decision_id)
            self.db.execute("INSERT INTO decisions VALUES (?,?)", (decision.decision_id, encoded(decision)))
            if draft.action == "stop":
                self._set_meta("terminal_reason", draft.reason)
        return decision

    def submit(self, task: ResearchTask, result: WorkerResult) -> CommitReceipt:
        self._check_task(task)
        result = WorkerResult.model_validate(result.model_dump(mode="json"))
        commit_id = task.task_id + ":result"
        result_ref = self.blobs.put(result.model_dump(mode="json"))
        with self.lock, self.db:
            old = self.db.execute("SELECT fingerprint,data FROM commits WHERE commit_id=?", (commit_id,)).fetchone()
            if old:
                if old[0] != result_ref.sha256:
                    raise FrameworkError("identity_conflict", "Commit identity was reused with different output.")
                return CommitReceipt.model_validate_json(old[1])
            reads = self.read_set(task.task_id)
            draft = result.draft
            self._bind_draft(task.task_id, result.call_ids, draft)
            reason = None
            if task.role != draft.kind or result.read_set != reads or not reads:
                reason = "Result role or actual read set differs from runtime records."
            elif not draft.source_ids or not set(draft.source_ids) <= {r.source_id for r in reads}:
                reason = "Draft cites material that was not read."
            elif not self._current(reads):
                receipt = CommitReceipt(commit_id=commit_id, task_id=task.task_id, status="stale",
                                        reason="An actual dependency changed before submission.")
            if reason:
                receipt = CommitReceipt(commit_id=commit_id, task_id=task.task_id, status="rejected", reason=reason)
            elif self._current(reads):
                observed = {self.blobs.get(r.content)["condition"] for r in reads}
                expected = "contradicted" if "contradicted" in observed else "supported" if "supported" in observed else "unknown"
                if draft.condition != expected or (draft.kind == "design" and self.observe().condition != "supported"):
                    receipt = CommitReceipt(commit_id=commit_id, task_id=task.task_id, status="rejected",
                                            reason="Synthetic result contradicts its actual material observations.")
                else:
                    before = self.observe().condition
                    content = self.blobs.put(draft.model_dump(mode="json"))
                    artifact = Artifact(artifact_id=commit_id + ":artifact", kind=draft.kind,
                        content=content, task_id=task.task_id, sources=draft.source_ids, dependencies=reads, version=1)
                    receipt = CommitReceipt(commit_id=commit_id, task_id=task.task_id, status="recorded", artifact=artifact)
                    if draft.kind == "evidence":
                        self._set_meta("no_progress", 0 if draft.condition != before else self.meta("no_progress") + 1)
                    if draft.issue:
                        issue = Issue(issue_id=commit_id + ":issue", description=draft.issue,
                                      affected_claim="Method M is applicable", responsible_task_id=task.task_id,
                                      handling_evidence=(artifact.artifact_id,))
                        self.db.execute("INSERT INTO issues VALUES (?,?)", (issue.issue_id, encoded(issue)))
            self._consume(task.task_id, result.call_ids, commit_id)
            self.db.execute("INSERT INTO commits VALUES (?,?,?,?)",
                            (commit_id, result_ref.sha256, encoded(result_ref), encoded(receipt)))
        return receipt

    def delivery(self) -> DeliveryManifest:
        receipts = tuple(CommitReceipt.model_validate_json(r[0]) for r in self.db.execute("SELECT data FROM commits ORDER BY rowid"))
        return DeliveryManifest(run_id=self.run_id,
            artifacts=tuple(r.artifact for r in receipts if r.artifact is not None),
            decisions=tuple(Decision.model_validate_json(r[0]) for r in self.db.execute("SELECT data FROM decisions ORDER BY rowid")),
            issues=tuple(Issue.model_validate_json(r[0]) for r in self.db.execute("SELECT data FROM issues ORDER BY rowid")),
            receipts=receipts, terminal_reason=self.meta("terminal_reason"), source_version=self.meta("identity")["source_version"])
