"""Read-only local UI API for E-DARA workspaces.

The API intentionally opens SQLite in read-only mode and never writes run
state. HITL actions will be a separate, audited write layer later.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

STATIC = Path(__file__).with_name("static")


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
            papers = self.query(conn, "SELECT paper_id,title,status FROM papers ORDER BY rowid")
            evidence = self.query(conn, "SELECT evidence_id,paper_id,kind,claim,payload,quote,status "
                                        "FROM evidence ORDER BY rowid LIMIT 300")
            claims = self.query(conn, "SELECT claim_id,proposal_id,section,text,evidence_ids "
                                      "FROM p3_claims ORDER BY rowid LIMIT 300")
            for item in claims:
                item["evidence_ids"] = _json(item.get("evidence_ids"), [])
            return {"papers": papers, "evidence": evidence, "claims": claims}
        finally:
            conn.close()

    def proposal_detail(self) -> dict:
        md = self.path / "proposal.md"
        js = self.path / "proposal.json"
        payload = _json(js.read_text(encoding="utf-8") if js.exists() else None, {})
        conn = self.connect()
        try:
            return {"markdown": md.read_text(encoding="utf-8") if md.exists() else "",
                    "status": payload.get("status"), "title": payload.get("title"),
                    "claims": payload.get("claims", []), "unknowns": payload.get("unknowns", []),
                    "review": self.review(conn), "rubric": self.rubric_eval(conn),
                    "hash": payload.get("proposal_sha256")}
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

    def all_summaries(self) -> dict:
        return {"runs": [self.summary()]}


def create_app(workspaces: list[Path]) -> FastAPI:
    if not workspaces:
        raise ValueError("At least one workspace is required")
    registry = {w.run_id: w for w in (Workspace(p) for p in workspaces)}
    app = FastAPI(title="E-DARA Flow Console", version="0.1.0")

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

    @app.get("/api/runs")
    def runs():
        return {"runs": [w.summary() for w in registry.values()]}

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

    if STATIC.exists():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

        @app.get("/")
        def index():
            return FileResponse(STATIC / "index.html")

    return app
