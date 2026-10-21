"""Read-only local UI API for E-DARA workspaces.

The API is read-only for research artifacts; Policy controls write only a
cooperative pause/cancel flag and append to the Policy ledger.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .policy_worker import PolicyWorkerManager
from ..topic import service as topic_service

STATIC = Path(__file__).with_name("static")
AUDIT_SQL = """
CREATE TABLE IF NOT EXISTS ui_human_actions (
    action_id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT,
    target_sha TEXT,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    prev_sha TEXT NOT NULL,
    payload_sha TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class ActionRequest(BaseModel):
    action: Literal["approve_proposal", "reject_proposal", "request_revision", "annotate"]
    actor: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=3, max_length=2000)
    target_kind: str = "proposal"
    target_id: str | None = None
    target_sha: str | None = None


class RubricActionRequest(BaseModel):
    action: Literal["approve_sandbox", "reject_candidate", "request_validation"]
    version: str = Field(min_length=1, max_length=80)
    actor: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=3, max_length=2000)


class BudgetRequest(BaseModel):
    amount_microusd: int = Field(gt=0)
    actor: str = "user"
    reason: str = Field(min_length=3, max_length=500)


class ProfileSwitchRequest(BaseModel):
    policy_model_config: str | None = None
    audit_model_config: str | None = None


class RollbackRequest(BaseModel):
    statepoint: str = Field(min_length=1, max_length=120)


class PolicyStartRequest(BaseModel):
    mode: Literal["fake", "live"] = "fake"
    execute: bool = True
    max_steps: int = Field(default=4, ge=1, le=12)
    budget_microusd: int = Field(default=50_000, ge=0)
    allow_new_version: bool = False
    configs: dict[str, Any] = Field(default_factory=dict)


def _run_id(path: Path) -> str:
    return "run-" + hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:10]


def _json(value, default):
    if value is None:
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


class Workspace:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.db_path = self.path / "research.db"
        self.run_id = _run_id(self.path)

    def connect(self) -> sqlite3.Connection:
        if not self.db_path.exists():
            raise HTTPException(404, "workspace research.db missing")
        conn = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def write_connect(self) -> sqlite3.Connection:
        if not self.db_path.exists():
            raise HTTPException(404, "workspace research.db missing")
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    def actions(self) -> list[dict]:
        conn = self.connect()
        try:
            if not self._has(conn, "ui_human_actions"):
                return []
            return self.query(conn, "SELECT * FROM ui_human_actions ORDER BY rowid DESC LIMIT 200")
        finally:
            conn.close()

    def record_action(self, request: ActionRequest) -> dict:
        conn = self.write_connect()
        try:
            conn.executescript(AUDIT_SQL)
            proposal = self.one(conn, "SELECT proposal_id,content_sha256 FROM p3_proposals "
                                      "ORDER BY rowid DESC LIMIT 1")
            if request.action != "annotate" and proposal is None:
                raise HTTPException(409, "no proposal to review")
            if request.action != "annotate":
                if request.target_sha and proposal and request.target_sha != proposal["content_sha256"]:
                    raise HTTPException(409, "stale proposal hash; refresh before acting")
                target_id = request.target_id or (proposal["proposal_id"] if proposal else None)
                target_sha = request.target_sha or (proposal["content_sha256"] if proposal else None)
            else:
                target_id = request.target_id
                target_sha = request.target_sha
            previous = self.one(conn, "SELECT payload_sha FROM ui_human_actions "
                                      "ORDER BY rowid DESC LIMIT 1")
            prev_sha = previous["payload_sha"] if previous else "genesis"
            from datetime import datetime, timezone
            created_at = datetime.now(timezone.utc).isoformat()
            body = {"action": request.action, "target_kind": request.target_kind,
                    "target_id": target_id, "target_sha": target_sha,
                    "actor": request.actor, "reason": request.reason, "created_at": created_at}
            payload_sha = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            action_id = "uiact-" + payload_sha[:20]
            conn.execute("INSERT INTO ui_human_actions(action_id,action,target_kind,target_id,target_sha,"
                         "actor,reason,prev_sha,payload_sha,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (action_id, request.action, request.target_kind, target_id, target_sha,
                          request.actor, request.reason, prev_sha, payload_sha, created_at))
            conn.commit()
            return self.one(conn, "SELECT * FROM ui_human_actions WHERE action_id=?", (action_id,)) or {}
        finally:
            conn.close()

    def query(self, conn, sql: str, params=()) -> list[dict]:
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        except sqlite3.OperationalError:
            return []

    def one(self, conn, sql: str, params=()) -> dict | None:
        rows = self.query(conn, sql, params)
        return rows[0] if rows else None

    def proposal(self, conn) -> dict | None:
        return self.one(conn, "SELECT proposal_id,status,title,content_sha256,created_at,updated_at "
                              "FROM p3_proposals ORDER BY rowid DESC LIMIT 1")

    def review(self, conn) -> dict | None:
        row = self.one(conn, "SELECT * FROM reviews WHERE target_kind='p3_proposal' ORDER BY rowid DESC LIMIT 1")
        if row:
            row["findings"] = _json(row.get("findings"), [])
            row["scores"] = _json(row.get("scores"), {})
        return row

    def rubric_eval(self, conn) -> dict | None:
        row = self.one(conn, "SELECT * FROM rubric_evaluations ORDER BY rowid DESC LIMIT 1")
        if row:
            row["ratings"] = _json(row.get("ratings_json"), [])
            row.pop("ratings_json", None)
        return row

    def costs(self, conn) -> dict:
        rows = self.query(conn, "SELECT j.phase AS phase, COALESCE(SUM(c.cost_microusd),0) AS settled, "
                                "COALESCE(SUM(c.held_microusd),0) AS held "
                                "FROM calls c JOIN jobs j ON j.job_id=c.job_id GROUP BY j.phase")
        phases = {row["phase"]: int(row["settled"] or 0) + int(row["held"] or 0) for row in rows}
        return {"total": sum(phases.values()), "by_phase": phases}

    def summary(self) -> dict:
        conn = self.connect()
        try:
            proposal = self.proposal(conn)
            review = self.review(conn)
            counts = {}
            for key, table in (("papers", "papers"), ("evidence", "evidence"), ("mechanisms", "p2_mechanisms"),
                               ("conditions", "p2_conditions"), ("cross_edges", "p2_cross_edges"),
                               ("gaps", "p2_gaps"), ("ideas", "p2_ideas"), ("methods", "p2_methods"),
                               ("claims", "p3_claims")):
                row = self.one(conn, f"SELECT COUNT(*) n FROM {table}") if self._has(conn, table) else None
                counts[key] = int(row["n"]) if row else 0
            if self._has(conn, "p2_corpus"):
                counts["papers"] = int(self.one(conn, "SELECT COUNT(*) n FROM p2_corpus")["n"])
                counts["evidence"] = int(self.one(
                    conn, "SELECT COUNT(*) n FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id "
                          "WHERE e.status='admitted'")["n"])
            if proposal:
                counts["claims"] = int(self.one(conn, "SELECT COUNT(*) n FROM p3_claims WHERE proposal_id=?",
                                                (proposal["proposal_id"],))["n"])
            costs = self.costs(conn)
            p4b = self.one(conn, "SELECT COUNT(*) n FROM p4b_reports") if self._has(conn, "p4b_reports") else None
            return {"run_id": self.run_id, "label": self.path.name, "workspace": str(self.path),
                    "topic": (proposal or {}).get("title") or self.path.name,
                    "proposal_status": (proposal or {}).get("status"),
                    "proposal_id": (proposal or {}).get("proposal_id"),
                    "review_verdict": (review or {}).get("verdict"),
                    "counts": counts, "cost_microusd": costs["total"], "cost_by_phase": costs["by_phase"],
                    "p4b_reports": int(p4b["n"]) if p4b else 0,
                    "hash": (proposal or {}).get("content_sha256")}
        finally:
            conn.close()

    def _has(self, conn, table: str) -> bool:
        return bool(self.one(conn, "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def pipeline(self) -> list[dict]:
        s = self.summary()
        c = s["counts"]
        stages = [
            ("ingest", "论文解析", c["papers"], "papers"),
            ("evidence", "Evidence Map", c["evidence"], "evidence"),
            ("graph", "跨论文机制", c["mechanisms"] + c["conditions"] + c["cross_edges"], "mechanisms/conditions/edges"),
            ("ideas", "Gap / Idea", c["gaps"] + c["ideas"], "gaps/ideas"),
            ("method", "Method / Plan", c["methods"], "methods"),
            ("proposal", "Proposal", c["claims"], "claims"),
            ("review", "14-Rubric Review", 1 if s["review_verdict"] else 0, s["review_verdict"] or "missing"),
            ("baseline", "P4b Baseline", s["p4b_reports"], "reports"),
        ]
        return [{"id": a, "label": b, "count": d, "detail": e,
                 "state": "done" if d > 0 else "missing"} for a, b, d, e in stages]

    def evidence(self) -> dict:
        conn = self.connect()
        try:
            hidden = self._has(conn, "p2_excluded_papers")
            papers = self.query(conn, "SELECT paper_id,title,status FROM papers "
                                      "WHERE NOT EXISTS (SELECT 1 FROM p2_excluded_papers x WHERE x.paper_id=papers.paper_id) "
                                      "ORDER BY rowid" if hidden else
                                      "SELECT paper_id,title,status FROM papers ORDER BY rowid")
            corpus = self._has(conn, "p2_corpus")
            if corpus:
                evidence = self.query(conn, "SELECT e.evidence_id,e.paper_id,e.kind,e.claim,e.payload,e.quote,e.status "
                                            "FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id "
                                            "WHERE NOT EXISTS (SELECT 1 FROM p2_excluded_papers x "
                                            "WHERE x.paper_id=e.paper_id) ORDER BY e.rowid LIMIT 300" if hidden else
                                            "SELECT e.evidence_id,e.paper_id,e.kind,e.claim,e.payload,e.quote,e.status "
                                            "FROM evidence e JOIN p2_corpus c ON c.paper_id=e.paper_id "
                                            "ORDER BY e.rowid LIMIT 300")
            else:
                evidence = self.query(conn, "SELECT evidence_id,paper_id,kind,claim,payload,quote,status "
                                            "FROM evidence WHERE NOT EXISTS (SELECT 1 FROM p2_excluded_papers x "
                                            "WHERE x.paper_id=evidence.paper_id) ORDER BY rowid LIMIT 300" if hidden else
                                            "SELECT evidence_id,paper_id,kind,claim,payload,quote,status "
                                            "FROM evidence ORDER BY rowid LIMIT 300")
            current = self.proposal(conn)
            claims = (self.query(conn, "SELECT claim_id,proposal_id,section,text,evidence_ids "
                                       "FROM p3_claims WHERE proposal_id=? ORDER BY rowid LIMIT 300",
                                 (current["proposal_id"],)) if current else [])
            for item in claims:
                item["evidence_ids"] = _json(item.get("evidence_ids"), [])
            return {"papers": papers, "evidence": evidence, "claims": claims}
        finally:
            conn.close()

    def rubrics(self) -> dict:
        conn = self.connect()
        try:
            if not self._has(conn, "rubric_versions"):
                return {"active": {"default": None, "sandbox": None}, "versions": [], "proposals": []}
            versions = self.query(conn, "SELECT * FROM rubric_versions ORDER BY rowid DESC")
            for item in versions:
                item["criteria_count"] = len(_json(item.pop("criteria_json", "[]"), []))
                item["validation"] = _json(item.get("validation"), None)
                item["supporting_runs"] = _json(item.get("supporting_runs"), [])
            assignments = {row["scope_key"]: row["version"] for row in self.query(
                conn, "SELECT scope_key,version FROM rubric_assignments")}
            proposals = self.query(conn, "SELECT * FROM rubric_proposals ORDER BY rowid DESC")
            return {"active": {"default": assignments.get("default"), "sandbox": assignments.get("sandbox")},
                    "versions": versions, "proposals": proposals}
        finally:
            conn.close()

    def rubric_action(self, request: RubricActionRequest) -> dict:
        conn = self.write_connect()
        try:
            conn.executescript(AUDIT_SQL)
            row = self.one(conn, "SELECT * FROM rubric_versions WHERE version=?", (request.version,))
            if row is None:
                raise HTTPException(404, "rubric version missing")
            if request.action in {"approve_sandbox", "reject_candidate"} and row["status"] != "draft":
                raise HTTPException(409, "only a draft candidate can be changed")
            if request.action == "reject_candidate":
                conn.execute("UPDATE rubric_versions SET status='rejected' WHERE version=?", (request.version,))
                conn.execute("UPDATE rubric_proposals SET status='rejected' WHERE parent_version=? "
                             "OR proposal_id LIKE ?", (request.version, "%" + request.version))
            if request.action == "approve_sandbox":
                from edara.framework.p1a.db import Database
                from edara.framework.p3.db import ensure_schema
                from edara.framework.p3.rubrics import RubricRegistry
                db = Database(self.db_path)
                try:
                    ensure_schema(db)
                    RubricRegistry(db).activate(version=request.version, scope_key="sandbox",
                                                validation=row["validation"] or {"approved_by_ui": True})
                finally:
                    db.close()
            previous = self.one(conn, "SELECT payload_sha FROM ui_human_actions ORDER BY rowid DESC LIMIT 1")
            prev_sha = previous["payload_sha"] if previous else "genesis"
            from datetime import datetime, timezone
            created_at = datetime.now(timezone.utc).isoformat()
            body = {"action": request.action, "target_kind": "rubric_version",
                    "target_id": request.version, "actor": request.actor,
                    "reason": request.reason, "created_at": created_at}
            payload_sha = hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            action_id = "uiact-" + payload_sha[:20]
            conn.execute("INSERT INTO ui_human_actions(action_id,action,target_kind,target_id,target_sha,"
                         "actor,reason,prev_sha,payload_sha,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (action_id, request.action, "rubric_version", request.version, None,
                          request.actor, request.reason, prev_sha, payload_sha, created_at))
            conn.commit()
            return self.one(conn, "SELECT * FROM ui_human_actions WHERE action_id=?", (action_id,)) or {}
        finally:
            conn.close()

    def proposal_detail(self) -> dict:
        md = self.path / "proposal.md"
        js = self.path / "proposal.json"
        payload = _json(js.read_text(encoding="utf-8") if js.exists() else None, {})
        conn = self.connect()
        try:
            actions = self.actions()
            latest = next((item for item in actions if item.get("target_kind") == "proposal"), None)
            return {"markdown": md.read_text(encoding="utf-8") if md.exists() else "",
                    "status": payload.get("status"), "title": payload.get("title"),
                    "claims": payload.get("claims", []), "unknowns": payload.get("unknowns", []),
                    "review": self.review(conn), "rubric": self.rubric_eval(conn),
                    "hash": payload.get("proposal_sha256"), "human_decision": latest,
                    "actions": actions}
        finally:
            conn.close()

    def ledger(self) -> dict:
        conn = self.connect()
        try:
            calls = self.query(conn, "SELECT c.call_id,c.kind,c.phase,c.attempt,c.cost_microusd,"
                                     "c.held_microusd,c.error,c.created_at FROM calls c ORDER BY c.rowid DESC LIMIT 300")
            jobs = self.query(conn, "SELECT job_id,kind,phase,status,error,created_at,finished_at "
                                    "FROM jobs ORDER BY rowid DESC LIMIT 300")
            return {"calls": calls, "jobs": jobs, "cost_microusd": self.costs(conn)["total"]}
        finally:
            conn.close()

    def baseline(self) -> dict:
        report = self.path / "p4b_baseline_report.json"
        if not report.exists():
            return {"available": False}
        data = _json(report.read_text(encoding="utf-8"), {})
        return {"available": True, "report": data}

    def comparison(self) -> dict:
        summary = self.summary()
        report = self.baseline().get("report") or {}
        pairwise = report.get("summary") or {}
        return {"run_id": self.run_id, "label": self.path.name, "topic": summary["topic"],
                "verdict": report.get("verdict") or "no_baseline",
                "evidence": summary["counts"]["evidence"], "claims": summary["counts"]["claims"],
                "cost_microusd": summary["cost_microusd"],
                "B1": pairwise.get("B1", {}), "B2": pairwise.get("B2", {}),
                "B3": pairwise.get("B3", {})}

    def versions(self) -> dict:
        conn = self.connect()
        try:
            if not self._has(conn, "p3_proposals"):
                return {"current": None, "versions": []}
            rows = self.query(conn, "SELECT proposal_id,status,title,content_sha256,created_at "
                                    "FROM p3_proposals ORDER BY rowid DESC")
            current = rows[0]["proposal_id"] if rows else None
            for row in rows:
                row["current"] = row["proposal_id"] == current
                row["readable"] = bool(row["title"])
            return {"current": current, "versions": rows}
        finally:
            conn.close()

    def policy_runs(self) -> dict:
        conn = self.connect()
        try:
            if not self._has(conn, "policy_runs"):
                return {"runs": []}
            runs = self.query(conn, "SELECT policy_run_id,status,mode,policy_model,audit_model,"
                                    "max_steps,budget_microusd,error,started_at,ended_at,"
                                    "(config_json IS NOT NULL) AS resumable "
                                    "FROM policy_runs ORDER BY rowid DESC LIMIT 10")
            for run in runs:
                run["steps"] = self.query(conn, "SELECT step,action,role,status,error,cost_microusd "
                                                "FROM policy_steps WHERE policy_run_id=? ORDER BY step",
                                          (run["policy_run_id"],))
                run["can_pause"] = run["status"] == "running"
                run["can_resume"] = bool(run.pop("resumable")) and run["status"] in {"paused", "cancelled", "paused_budget"}
            return {"runs": runs}
        finally:
            conn.close()

    def policy_control(self, policy_run_id: str, action: str) -> dict:
        from ..policy.control import set_status
        if action in {"pause", "cancel", "stop"}:
            return set_status(self.path, policy_run_id,
                              {"pause": "paused", "cancel": "cancelled", "stop": "stopped"}[action])
        if action != "resume":
            raise HTTPException(400, "unknown policy control")
        conn = self.connect()
        try:
            row = self.one(conn, "SELECT policy_run_id,status,config_json FROM policy_runs WHERE policy_run_id=?",
                           (policy_run_id,))
        finally:
            conn.close()
        if row is None:
            raise HTTPException(404, "unknown policy run")
        if row["status"] not in {"paused", "cancelled", "paused_budget"}:
            raise HTTPException(409, f"cannot resume from {row['status']}")
        if not row["config_json"]:
            raise HTTPException(409, "policy run has no stored config")
        return {"policy_run_id": policy_run_id, "status": "resume_ready",
                "config": json.loads(row["config_json"])}

    def policy_budget(self, policy_run_id: str, request: BudgetRequest) -> dict:
        from ..policy.budget import grant
        return grant(self.path, policy_run_id, request.amount_microusd,
                     actor=request.actor, reason=request.reason)

    def policy_update_config(self, policy_run_id: str, updates: dict, *, status: str = "paused") -> dict:
        conn = self.write_connect()
        try:
            row = conn.execute("SELECT config_json FROM policy_runs WHERE policy_run_id=?",
                               (policy_run_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "unknown policy run")
            config = json.loads(row["config_json"] or "{}")
            config.update(updates)
            conn.execute("UPDATE policy_runs SET config_json=?, status=? WHERE policy_run_id=?",
                         (json.dumps(config, ensure_ascii=False, sort_keys=True), status, policy_run_id))
            conn.commit()
            return {"policy_run_id": policy_run_id, "status": status}
        finally:
            conn.close()

    def policy_skip_optional(self, policy_run_id: str) -> dict:
        return self.policy_update_config(policy_run_id, {"skip_optional": True})

    def policy_switch_profile(self, policy_run_id: str, request: ProfileSwitchRequest) -> dict:
        updates = {key: value for key, value in request.model_dump().items() if value}
        return self.policy_update_config(policy_run_id, updates)

    def review_inbox(self) -> dict:
        conn = self.connect()
        try:
            if not self._has(conn, "review_panels"):
                return {"panels": []}
            rows = self.query(conn, "SELECT panel_id,target_kind,target_id,aggregate_verdict,created_at "
                                    "FROM review_panels WHERE aggregate_verdict!='aligned' "
                                    "AND NOT EXISTS (SELECT 1 FROM review_arbitrations a WHERE a.panel_id=review_panels.panel_id) "
                                    "ORDER BY rowid DESC LIMIT 30")
            for row in rows:
                row["votes"] = self.query(conn, "SELECT reviewer,model_family,verdict,confidence "
                                                "FROM review_votes WHERE panel_id=? ORDER BY rowid", (row["panel_id"],))
            return {"panels": rows}
        finally:
            conn.close()

    def policy_statepoints(self) -> dict:
        conn = self.connect()
        try:
            if not self._has(conn, "p2_statepoints"):
                return {"statepoints": []}
            return {"statepoints": self.query(conn, "SELECT statepoint_id,label,created_at FROM p2_statepoints "
                                                     "ORDER BY rowid DESC LIMIT 30")}
        finally:
            conn.close()

    def policy_rollback(self, policy_run_id: str, request: RollbackRequest) -> dict:
        from ..p2.agents import rollback
        from ..p2.db import ensure_schema as ensure_p2
        db = Database(self.db_path)
        try:
            ensure_p2(db)
            result = rollback(db, request.statepoint)
        finally:
            db.close()
        self.policy_update_config(policy_run_id, {}, status="paused")
        return result

    def policy(self) -> dict:
        from ..policy.state import plan
        return plan(self.path)

    def references(self) -> dict:
        conn = self.connect()
        try:
            if not self._has(conn, "scout_hits"):
                return {"reference_only": True, "queries": [], "hits": []}
            return {"reference_only": True,
                    "queries": self.query(conn, "SELECT * FROM scout_queries ORDER BY rowid DESC LIMIT 100"),
                    "hits": self.query(conn, "SELECT * FROM scout_hits ORDER BY rowid DESC LIMIT 200")}
        finally:
            conn.close()

    def all_summaries(self) -> dict:
        return {"runs": [self.summary()]}


def create_app(workspaces: list[Path], policy_defaults: dict | None = None) -> FastAPI:
    if not workspaces:
        raise ValueError("At least one workspace is required")
    registry = {w.run_id: w for w in (Workspace(p) for p in workspaces)}
    topic_root = Path(workspaces[0]).resolve().parent / "topics"
    topic_root.mkdir(parents=True, exist_ok=True)
    app = FastAPI(title="E-DARA Flow Console", version="0.1.0")
    app.state.policy_workers = PolicyWorkerManager()
    app.state.policy_defaults = policy_defaults or {}

    def get(run_id: str) -> Workspace:
        if run_id not in registry:
            raise HTTPException(404, "unknown run")
        return registry[run_id]

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "runs": len(registry)}

    @app.get("/api/policy-defaults")
    def policy_defaults():
        return {"available": bool(app.state.policy_defaults),
                "mode": "live" if app.state.policy_defaults else "fake"}

    @app.post("/api/topics")
    async def create_topic(topic: str = Form(...), mode: str = Form("scout"),
                           files: list[UploadFile] = File(default=[])):
        if mode not in {"scout", "upload"}:
            raise HTTPException(400, "mode must be scout or upload")
        if mode == "upload" and not files:
            raise HTTPException(400, "upload mode requires at least one PDF")
        with tempfile.TemporaryDirectory() as temporary:
            paths = []
            for upload in files:
                name = Path(upload.filename or "paper.pdf").name
                if not name.lower().endswith(".pdf"):
                    raise HTTPException(400, f"unsupported file: {name}")
                target = Path(temporary) / name
                target.write_bytes(await upload.read())
                paths.append(target)
            try:
                result = topic_service.create(topic_root, topic, mode=mode, files=paths)
            except Exception as error:
                raise HTTPException(400, str(error)) from error
        workspace = Workspace(Path(result["workspace"]))
        registry[workspace.run_id] = workspace
        return {"run_id": workspace.run_id, **result}

    @app.get("/api/runs")
    def runs():
        return {"runs": [w.summary() for w in registry.values()]}

    @app.get("/api/comparison")
    def comparison():
        rows = [w.comparison() for w in registry.values()]
        overall = {}
        for label in ("B1", "B2", "B3"):
            wins = sum(int((row[label] or {}).get("wins", 0)) for row in rows)
            losses = sum(int((row[label] or {}).get("losses", 0)) for row in rows)
            ties = sum(int((row[label] or {}).get("ties", 0)) for row in rows)
            n = wins + losses + ties
            overall[label] = {"wins": wins, "losses": losses, "ties": ties, "n": n,
                              "preference": round((wins + 0.5 * ties) / n, 3) if n else None}
        return {"topics": rows, "overall": {
            "topics": len(rows),
            "positive": sum(1 for row in rows if row["verdict"] == "provisional_positive"),
            "negative": sum(1 for row in rows if row["verdict"] == "provisional_negative"),
            "inconclusive": sum(1 for row in rows if row["verdict"] == "inconclusive"),
            "by_baseline": overall, "human_eval": "deferred"}}

    @app.get("/api/runs/{run_id}")
    def run_summary(run_id: str):
        return get(run_id).summary()

    @app.get("/api/runs/{run_id}/pipeline")
    def run_pipeline(run_id: str):
        return {"stages": get(run_id).pipeline()}

    @app.get("/api/runs/{run_id}/evidence")
    def run_evidence(run_id: str):
        return get(run_id).evidence()

    @app.get("/api/runs/{run_id}/proposal")
    def run_proposal(run_id: str):
        return get(run_id).proposal_detail()

    @app.get("/api/runs/{run_id}/ledger")
    def run_ledger(run_id: str):
        return get(run_id).ledger()

    @app.get("/api/runs/{run_id}/baseline")
    def run_baseline(run_id: str):
        return get(run_id).baseline()

    @app.get("/api/runs/{run_id}/actions")
    def run_actions(run_id: str):
        return {"actions": get(run_id).actions()}

    @app.post("/api/runs/{run_id}/actions")
    def record_action(run_id: str, request: ActionRequest):
        return {"action": get(run_id).record_action(request)}

    @app.get("/api/runs/{run_id}/policy-runs")
    def run_policy_runs(run_id: str):
        return get(run_id).policy_runs()

    @app.post("/api/runs/{run_id}/policy-runs/start")
    def start_policy_run(run_id: str, request: PolicyStartRequest):
        workspace = get(run_id)
        config = dict(app.state.policy_defaults)
        config.update(request.configs)
        config.update({"mode": request.mode, "execute": request.execute, "max_steps": request.max_steps,
                       "budget_microusd": request.budget_microusd,
                       "allow_new_version": request.allow_new_version})
        policy_run_id = app.state.policy_workers.start(workspace.path, config)
        return {"policy_run_id": policy_run_id, "status": "started"}

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/budget")
    def budget_policy_run(run_id: str, policy_run_id: str, request: BudgetRequest):
        return get(run_id).policy_budget(policy_run_id, request)

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/skip-optional")
    def skip_optional_policy_run(run_id: str, policy_run_id: str):
        return get(run_id).policy_skip_optional(policy_run_id)

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/switch-profile")
    def switch_profile_policy_run(run_id: str, policy_run_id: str, request: ProfileSwitchRequest):
        return get(run_id).policy_switch_profile(policy_run_id, request)

    @app.get("/api/runs/{run_id}/review-inbox")
    def review_inbox(run_id: str):
        return get(run_id).review_inbox()

    @app.get("/api/runs/{run_id}/statepoints")
    def policy_statepoints(run_id: str):
        return get(run_id).policy_statepoints()

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/rollback")
    def rollback_policy_run(run_id: str, policy_run_id: str, request: RollbackRequest):
        return get(run_id).policy_rollback(policy_run_id, request)

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/{action}")
    def control_policy_run(run_id: str, policy_run_id: str, action: str):
        workspace = get(run_id)
        if action == "resume":
            data = workspace.policy_control(policy_run_id, action)
            app.state.policy_workers.resume(workspace.path, policy_run_id, data["config"])
            return {"policy_run_id": policy_run_id, "status": "resumed"}
        return workspace.policy_control(policy_run_id, action)

    @app.get("/api/runs/{run_id}/versions")
    def run_versions(run_id: str):
        return get(run_id).versions()

    @app.get("/api/runs/{run_id}/policy")
    def run_policy(run_id: str):
        return get(run_id).policy()

    @app.get("/api/runs/{run_id}/references")
    def run_references(run_id: str):
        return get(run_id).references()

    @app.get("/api/runs/{run_id}/rubrics")
    def run_rubrics(run_id: str):
        return get(run_id).rubrics()

    @app.post("/api/runs/{run_id}/rubric-actions")
    def rubric_action(run_id: str, request: RubricActionRequest):
        return {"action": get(run_id).rubric_action(request)}

    if STATIC.exists():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

        @app.get("/")
        def index():
            return FileResponse(STATIC / "index.html")

    return app
