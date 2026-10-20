"""Durable, idempotent synthetic jobs with an injectable clock and no worker loop."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import sqlite3
import time

from ..domain.contracts import FrameworkError
from ..domain.workspace import AdmissionWait, ExperimentSpec, JobObservation
from ..storage.blobs import canonical, check_root


class BackendFull(AdmissionWait):
    """This submission certainly did not create a job; its hold may be released."""


class FakeBackend:
    def __init__(self, path: Path, clock=time.time, capacity: int = 1):
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("Backend capacity must be a positive integer")
        self.path = check_root(Path(path))
        self.clock = clock
        self.capacity = capacity
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
            db.execute("INSERT OR IGNORE INTO settings VALUES ('capacity',?)", (capacity,))
            if db.execute("SELECT value FROM settings WHERE key='capacity'").fetchone()[0] != capacity:
                raise FrameworkError("identity_conflict", "Persisted backend capacity cannot change on reopen.")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                job_key TEXT PRIMARY KEY, job_id TEXT UNIQUE NOT NULL,
                spec TEXT NOT NULL, started_at REAL NOT NULL, ready_at REAL NOT NULL,
                observation TEXT NOT NULL)""")

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.row_factory = sqlite3.Row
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

    @staticmethod
    def _observation(row) -> JobObservation:
        return JobObservation.model_validate_json(row["observation"])

    def _save(self, db, observation):
        db.execute("UPDATE jobs SET observation=? WHERE job_key=?",
                   (canonical(observation.model_dump(mode="json")).decode(), observation.job_key))

    def _finish_ready(self, db, row, now):
        observation = self._observation(row)
        if observation.status != "running" or row["ready_at"] > now:
            return observation
        spec = ExperimentSpec.model_validate_json(row["spec"])
        observation = observation.model_copy(update={
            "status": spec.outcome,
            "result": {"simulation": True, "payload": spec.payload,
                       "outcome": spec.outcome, "scientific_acceptance": False},
            "cost_microusd": spec.actual_cost_microusd,
        })
        self._save(db, observation)
        return observation

    def submit(self, job_key: str, spec: ExperimentSpec) -> JobObservation:
        if not job_key:
            raise ValueError("An explicit stable job key is required")
        encoded = canonical(spec.model_dump(mode="json")).decode()
        with self._transaction() as db:
            existing = db.execute("SELECT * FROM jobs WHERE job_key=?", (job_key,)).fetchone()
            now = self.clock()
            if existing is not None:
                if existing["spec"] != encoded:
                    raise FrameworkError("identity_conflict", "Job key was reused with different input.")
                return self._finish_ready(db, existing, now)
            pending = []
            for row in db.execute("SELECT * FROM jobs").fetchall():
                if self._finish_ready(db, row, now).status == "running":
                    pending.append(row)
            if len(pending) >= self.capacity:
                raise BackendFull("The fake backend is full; no job was started.",
                                  min(row["ready_at"] for row in pending))
            observation = JobObservation(
                job_id="fake-" + hashlib.sha256(job_key.encode()).hexdigest(),
                job_key=job_key, run_id=spec.run_id, status="running")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?)", (
                job_key, observation.job_id, encoded, now, now + spec.duration_seconds,
                canonical(observation.model_dump(mode="json")).decode()))
            return observation

    def lookup(self, job_key: str, spec: ExperimentSpec | None = None) -> JobObservation | None:
        """Recover an existing job without permitting any new launch while paused."""
        with self._transaction() as db:
            row = db.execute("SELECT * FROM jobs WHERE job_key=?", (job_key,)).fetchone()
            if row is not None and spec is not None and row["spec"] != canonical(spec.model_dump(mode="json")).decode():
                raise FrameworkError("identity_conflict", "Job key was reused with different input.")
            return None if row is None else self._finish_ready(db, row, self.clock())

    @staticmethod
    def _row(db, job_id):
        row = db.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise FrameworkError("unknown_job", "The fake backend has no such job.")
        return row

    def status(self, job_id: str) -> JobObservation:
        with self._transaction() as db:
            return self._finish_ready(db, self._row(db, job_id), self.clock())

    def collect(self, job_id: str) -> JobObservation:
        with self._transaction() as db:
            row = self._row(db, job_id)
            observation = self._finish_ready(db, row, self.clock())
            if observation.status == "running":
                raise AdmissionWait("The fake job is still running.", row["ready_at"])
            return observation

    def cancel(self, job_id: str) -> JobObservation:
        with self._transaction() as db:
            row = self._row(db, job_id)
            observation = self._finish_ready(db, row, self.clock())
            if observation.status != "running":
                return observation
            spec = ExperimentSpec.model_validate_json(row["spec"])
            # The fake pricing contract is flat per launched job, including
            # cancellation/failure. Elapsed time never guesses real usage.
            observation = observation.model_copy(update={
                "status": "cancelled", "cost_microusd": spec.actual_cost_microusd,
                "result": {"simulation": True, "outcome": "cancelled",
                           "scientific_acceptance": False},
            })
            self._save(db, observation)
            return observation

    def launch_count(self) -> int:
        with self._transaction() as db:
            return db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
