"""Shared v2 application database. Every write starts with BEGIN IMMEDIATE."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager, closing
from pathlib import Path

from edara.artifacts import atomic_write_bytes
from ..domain.contracts import FrameworkError, ResourceScope
from ..domain.workspace import AccountLimits, Task
from ..profiles.synthetic import materials, GOAL
from ..version import source_version
from .blobs import canonical, check_root

SCHEMA = "edara.framework-workspace/v6"


def dump(value):
    return canonical(value.model_dump(mode="json") if hasattr(value, "model_dump") else value).decode()


def account_row_limits(limits: AccountLimits) -> str:
    """Persisted account window fields only.

    The local cooldown policy is runtime admission policy, not part of an
    account row, so an existing row keeps its exact original limits.
    """
    return dump(limits.model_dump(mode="json", exclude={"cooldown_seconds"}))


SQL = """
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE campaigns(campaign_id TEXT PRIMARY KEY,limit_microusd INTEGER NOT NULL,blocked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE accounts(account_id TEXT,rate_group TEXT,limits TEXT NOT NULL,PRIMARY KEY(account_id,rate_group));
CREATE TABLE runs(run_id TEXT PRIMARY KEY,campaign_id TEXT NOT NULL REFERENCES campaigns,account_id TEXT NOT NULL,
 profile TEXT NOT NULL,source_version TEXT NOT NULL,goal TEXT NOT NULL,experiment_requested INTEGER NOT NULL,
 paused INTEGER NOT NULL DEFAULT 0,stopped INTEGER NOT NULL DEFAULT 0,stop_reason TEXT);
CREATE TABLE scopes(scope_id TEXT PRIMARY KEY,campaign_id TEXT NOT NULL REFERENCES campaigns,
 parent_id TEXT REFERENCES scopes,limit_microusd INTEGER NOT NULL,call_limit INTEGER NOT NULL);
CREATE TABLE tasks(run_id TEXT NOT NULL REFERENCES runs,task_id TEXT NOT NULL,data TEXT NOT NULL,
 cancelled INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(run_id,task_id));
CREATE TABLE targets(run_id TEXT NOT NULL REFERENCES runs,target_id TEXT NOT NULL,primary_source TEXT NOT NULL,
 no_progress INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(run_id,target_id));
CREATE TABLE materials(run_id TEXT NOT NULL,target_id TEXT NOT NULL,source_id TEXT NOT NULL,version INTEGER NOT NULL,data TEXT NOT NULL,
 PRIMARY KEY(run_id,source_id,version),FOREIGN KEY(run_id,target_id) REFERENCES targets);
CREATE TABLE reads(run_id TEXT,task_id TEXT,source_id TEXT,version INTEGER,data TEXT NOT NULL,
 PRIMARY KEY(run_id,task_id,source_id,version),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE tools(run_id TEXT,operation_id TEXT,task_id TEXT,name TEXT,args TEXT,
 PRIMARY KEY(run_id,operation_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE decisions(run_id TEXT,decision_id TEXT,round_index INTEGER,data TEXT NOT NULL,
 PRIMARY KEY(run_id,decision_id),UNIQUE(run_id,round_index));
CREATE TABLE commits(run_id TEXT,commit_id TEXT,task_id TEXT,target_id TEXT,fingerprint TEXT,data TEXT NOT NULL,
 PRIMARY KEY(run_id,commit_id),UNIQUE(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE failures(run_id TEXT,task_id TEXT,code TEXT,message TEXT,PRIMARY KEY(run_id,task_id),
 FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE issues(run_id TEXT,issue_id TEXT,data TEXT NOT NULL,PRIMARY KEY(run_id,issue_id));
CREATE TABLE events(run_id TEXT,event_id TEXT,task_id TEXT,kind TEXT,reference TEXT,consumed_by TEXT,
 PRIMARY KEY(run_id,event_id));
CREATE TABLE operations(operation_id TEXT PRIMARY KEY,run_id TEXT NOT NULL,task_id TEXT NOT NULL,
 campaign_id TEXT NOT NULL,account_id TEXT NOT NULL,rate_group TEXT NOT NULL,kind TEXT NOT NULL,
 request_ref TEXT NOT NULL,quote TEXT NOT NULL,response_ref TEXT,phase TEXT NOT NULL,
 send_count INTEGER NOT NULL DEFAULT 0,hold INTEGER NOT NULL DEFAULT 0,cost INTEGER,
 slot_active INTEGER NOT NULL DEFAULT 0,diagnostic TEXT,
 FOREIGN KEY(run_id,task_id) REFERENCES tasks);
CREATE TABLE operation_scopes(operation_id TEXT REFERENCES operations,scope_id TEXT REFERENCES scopes,
 PRIMARY KEY(operation_id,scope_id));
CREATE TABLE attempts(operation_id TEXT REFERENCES operations,number INTEGER,phase TEXT,diagnostic TEXT,
 PRIMARY KEY(operation_id,number));
CREATE TABLE rate_events(operation_id TEXT,number INTEGER,account_id TEXT,rate_group TEXT,tokens INTEGER,at REAL,
 PRIMARY KEY(operation_id,number));
CREATE TABLE consumption(run_id TEXT,operation_id TEXT,owner_id TEXT,
 PRIMARY KEY(operation_id),FOREIGN KEY(operation_id) REFERENCES operations);
CREATE TABLE jobs(run_id TEXT,task_id TEXT,spec TEXT,observation TEXT,operation_id TEXT,
 PRIMARY KEY(run_id,task_id),FOREIGN KEY(run_id,task_id) REFERENCES tasks);
"""


class Workspace:
    def __init__(self, root: Path, clock=None, *, readonly=False):
        self.root = check_root(root)
        self.clock = clock or time.time
        self.readonly = readonly
        marker = self.root / "workspace.json"
        if not marker.is_file() or not (self.root / "application.sqlite").is_file():
            raise FrameworkError("invalid_workspace", "Explicit v6 workspace is required; no run migration is performed.")
        self.identity = json.loads(marker.read_bytes())
        if self.identity.get("schema_version") != SCHEMA or self.identity.get("mode") not in {"simulation", "live"}:
            raise FrameworkError("invalid_workspace", "Only explicit v6 accounting workspaces are supported.")
        with self.connection() as db:
            row = db.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()
            if not row or json.loads(row[0]) != self.identity:
                raise FrameworkError("corrupt_state", "Workspace identity differs from its database.")

    @classmethod
    def create(cls, root: Path, clock=None, *, mode="simulation"):
        if mode not in {"simulation", "live"}:
            raise FrameworkError("invalid_accounting", "An explicit supported accounting mode is required")
        root = check_root(root)
        if root.exists():
            raise FrameworkError("workspace_exists", "Creating a workspace cannot overwrite an existing directory.")
        root.mkdir(parents=True)
        (root / "runs").mkdir()
        (root / "backends").mkdir()
        identity = {"schema_version": SCHEMA, "workspace_id": uuid.uuid4().hex, "mode": mode}
        with closing(sqlite3.connect(root / "application.sqlite")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SQL)
            from .science_schema import SQL as science_sql
            db.executescript(science_sql)
            from .proposal_schema import SQL as proposal_sql
            db.executescript(proposal_sql)
            from .study_schema import SQL as study_sql
            db.executescript(study_sql)
            from .stage6_schema import SQL as stage6_sql
            db.executescript(stage6_sql)
            from .fulltexts import SQL as fulltext_sql
            db.executescript(fulltext_sql)
            from .cooldowns import SQL as cooldown_sql
            db.executescript(cooldown_sql)
            from .public_get import SQL as public_get_sql
            db.executescript(public_get_sql)
            with db:
                db.execute("INSERT INTO metadata VALUES ('identity',?)", (dump(identity),))
        atomic_write_bytes(root / "workspace.json", canonical(identity))
        return cls(root, clock)

    def open_connection(self):
        check_root(self.root / "application.sqlite")
        if self.readonly:
            database = self.root / "application.sqlite"
            wal = database.with_name(database.name + "-wal")
            immutable = not wal.is_file() or wal.stat().st_size == 0
            uri = database.as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
            db = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            return db
        db = sqlite3.connect((self.root / "application.sqlite").as_uri() + "?mode=rw", uri=True,
                             timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    @contextmanager
    def connection(self):
        with closing(self.open_connection()) as db:
            yield db

    @contextmanager
    def transaction(self):
        if self.readonly:
            raise FrameworkError("read_only_workspace", "A read-only workspace cannot open a write transaction.")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def create_campaign(self, campaign_id: str, limit_microusd: int):
        if not campaign_id or type(limit_microusd) is not int or limit_microusd < 0:
            raise FrameworkError("invalid_budget", "Campaign identity and nonnegative integer limit are required.")
        with self.transaction() as db:
            row = db.execute("SELECT limit_microusd FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
            if row and row[0] != limit_microusd:
                raise FrameworkError("identity_conflict", "Existing campaign limits cannot be reset.")
            db.execute("INSERT OR IGNORE INTO campaigns(campaign_id,limit_microusd) VALUES (?,?)", (campaign_id,limit_microusd))
            db.execute("INSERT OR IGNORE INTO scopes VALUES (?,?,NULL,?,100000)",
                       ("campaign:"+campaign_id,campaign_id,limit_microusd))

    def configure_experiment_environment(self, receipt):
        import hashlib
        from importlib.metadata import version
        from ..resources.docker_environment import DockerConfig, local_client
        config = DockerConfig.model_validate(receipt["config"])
        identity = receipt["identity"]
        if (not receipt.get("ready") or receipt.get("purpose") != "environment_preparation" or
                receipt["environment_id"] != config.environment_id or config.image_id != identity["image_id"] or
                "environment-" + hashlib.sha256(canonical(identity)).hexdigest() != config.environment_id):
            raise FrameworkError("invalid_environment", "Preparation receipt is not bound to its frozen environment")
        runner = Path(__file__).parents[1] / "experiments" / "runner.py"
        if hashlib.sha256(runner.read_bytes()).hexdigest() != identity["runner_sha256"]:
            raise FrameworkError("environment_stale", "Trusted runner changed since environment preparation")
        if version("docker") != identity["sdk_version"]:
            raise FrameworkError("environment_stale", "Docker SDK differs from the prepared environment")
        client = local_client(config.endpoint, config.api_version, config.timeout_seconds)
        try:
            if client.inspect_image(config.image_id)["Id"] != config.image_id:
                raise FrameworkError("invalid_environment", "Frozen CPU image is unavailable")
        finally: client.close()
        with self.transaction() as db:
            row = db.execute("SELECT value FROM metadata WHERE key='experiment_environment'").fetchone()
            if row and row[0] != dump(receipt):
                raise FrameworkError("identity_conflict", "Existing workspace environment cannot be silently replaced")
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('experiment_environment',?)", (dump(receipt),))

    def configure_account(self, account_id: str, limits: AccountLimits | None = None, rate_group="default"):
        limits = limits or AccountLimits()
        if not account_id or not rate_group or rate_group == "*":
            raise FrameworkError("invalid_account", "Explicit account and rate group names are required.")
        row_limits = account_row_limits(limits)
        with self.transaction() as db:
            for group in ("*", rate_group):
                row = db.execute("SELECT limits FROM accounts WHERE account_id=? AND rate_group=?", (account_id,group)).fetchone()
                if row and row[0] != row_limits and not (group == "*" and rate_group != "default"):
                    raise FrameworkError("identity_conflict", "An existing account limit cannot be silently changed.")
                db.execute("INSERT OR IGNORE INTO accounts VALUES (?,?,?)", (account_id,group,row_limits))

    def create_run(self, profile: str, campaign_id: str, account_id="fake", scope_limit=None, rate_group="default"):
        if profile.startswith("report_"):
            from .report_repository import create_reporting_run
            return create_reporting_run(self, profile, campaign_id, account_id, scope_limit, rate_group)
        if profile.startswith("study_"):
            from .study_repository import create_study_run
            return create_study_run(self, profile, campaign_id, account_id, scope_limit, rate_group)
        if profile.startswith("proposal_"):
            from .proposal_repository import create_proposal_run
            return create_proposal_run(self, profile, campaign_id, account_id, scope_limit, rate_group)
        if profile.startswith("literature_"):
            from .science_repository import create_science_run
            return create_science_run(self, profile, campaign_id, account_id, scope_limit, rate_group)
        from .run_repository import RunRepository
        from ..domain.contracts import Issue
        if rate_group == "*":
            raise FrameworkError("invalid_account", "The aggregate account group cannot be selected as a model rate group.")
        if profile in {"concurrent_evidence", "concurrent_contradiction"}:
            inputs = {"a": materials("supplement_supported"),
                      "b": materials("supplement_contradicted" if profile == "concurrent_contradiction" else "supplement_supported")}
        elif profile == "long_job":
            inputs = {"method": materials("supported")}
        else:
            inputs = {"method": materials(profile)}
        run_id = uuid.uuid4().hex
        root = self.root / "runs" / run_id
        with self.transaction() as db:
            campaign = db.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
            if not campaign:
                raise FrameworkError("invalid_budget", "Run must explicitly bind an existing campaign.")
            if not db.execute("SELECT 1 FROM accounts WHERE account_id=? AND rate_group=?", (account_id,rate_group)).fetchone():
                raise FrameworkError("invalid_account", "Run requires a configured simulation account.")
            limit = campaign["limit_microusd"] if scope_limit is None else scope_limit
            if type(limit) is not int or not 0 <= limit <= campaign["limit_microusd"]:
                raise FrameworkError("invalid_budget", "Run sublimit must be within its campaign.")
            root.mkdir(); (root / "blobs").mkdir()
            goal = GOAL + (" Also collect a simulated experiment result." if profile == "long_job" else "")
            db.execute("INSERT INTO runs(run_id,campaign_id,account_id,profile,source_version,goal,experiment_requested) VALUES (?,?,?,?,?,?,?)",
                       (run_id,campaign_id,account_id,profile,source_version(),goal,int(profile=="long_job")))
            db.execute("INSERT INTO scopes VALUES (?,?,?,?,128)", (run_id,campaign_id,"campaign:"+campaign_id,limit))
            db.execute("INSERT INTO scopes VALUES (?,?,?,?,32)", (run_id+":policy",campaign_id,run_id,limit))
            repo = RunRepository(self,run_id,verify=False)
            refs = []
            for target_id, items in inputs.items():
                prefix = "" if target_id == "method" else target_id+"_"
                db.execute("INSERT INTO targets(run_id,target_id,primary_source) VALUES (?,?,?)", (run_id,target_id,prefix+"primary"))
                db.execute("INSERT INTO scopes VALUES (?,?,?,?,32)", (run_id+":target:"+target_id,campaign_id,run_id,limit))
                for item in items:
                    refs.append(repo._put_material(db, prefix+item["source_id"],item["condition"],item["text"],target_id))
            task=Task(task_id=run_id+":policy",run_id=run_id,parent_task_id=None,target_id="root",goal=goal,
                role="policy",allowed_capabilities=("dispatch","wait","cancel","stop"),materials=tuple(refs),
                budget_scope_id=run_id+":policy",account_id=account_id,rate_group=rate_group,
                resources=ResourceScope(max_model_calls=32))
            db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (run_id,task.task_id,dump(task)))
            for target_id, items in inputs.items():
                if items[0]["condition"] != "supported":
                    issue = Issue(issue_id=run_id+":issue:"+target_id,description="Applicability needs independent review.",
                                  affected_claim=target_id,responsible_task_id=task.task_id)
                    db.execute("INSERT INTO issues VALUES (?,?,?)",(run_id,issue.issue_id,dump(issue)))
        return RunRepository(self,run_id)

    def run(self, run_id):
        from .run_repository import RunRepository
        with self.connection() as db:
            reporting = db.execute("SELECT 1 FROM questions WHERE run_id=? AND json_extract(data,'$.report_enabled')=1", (run_id,)).fetchone()
            if db.execute("SELECT 1 FROM study_goals WHERE run_id=?", (run_id,)).fetchone():
                if reporting:
                    from .report_repository import ReportingStudyRepository
                    return ReportingStudyRepository(self, run_id)
                from .study_repository import StudyRepository
                return StudyRepository(self, run_id)
            if db.execute("SELECT 1 FROM proposal_goals WHERE run_id=?", (run_id,)).fetchone():
                if reporting:
                    from .report_repository import ReportingProposalRepository
                    return ReportingProposalRepository(self, run_id)
                from .proposal_repository import ProposalRepository
                return ProposalRepository(self, run_id)
            if db.execute("SELECT 1 FROM questions WHERE run_id=?", (run_id,)).fetchone():
                from .science_repository import ScienceRepository
                return ScienceRepository(self, run_id)
        return RunRepository(self,run_id)

    def close(self):
        pass  # Connections are always scoped to individual operations.

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


from .run_repository import RunRepository  # Public factory companion; no runtime loop import.
