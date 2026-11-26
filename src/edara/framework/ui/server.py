"""Local workspace views and explicit research commands."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .policy_worker import PolicyWorkerManager, merge_parser_defaults
from .execution_api import (ControlCommand, register_execution_routes, resume_worker,
                            http_execution_view, require_http_resume)
from ..domain.contracts import FrameworkError
from ..storage.readonly import is_readonly_workspace, open_readonly_sqlite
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
    amount_microusd: int = Field(gt=0, strict=True)
    actor: str = "user"
    reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = Field(min_length=1)


class ProfileSwitchRequest(BaseModel):
    policy_model_config: str | None = None
    audit_model_config: str | None = None


class RollbackRequest(BaseModel):
    statepoint: str = Field(min_length=1, max_length=120)


class PolicyStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["fake", "live"] = "fake"
    execute: bool = True
    budget_microusd: int = Field(default=50_000, ge=0, strict=True)
    allow_new_version: bool = False
    idempotency_key: str = Field(min_length=1, max_length=200)
    execution_profile_version: str | None = None
    round_id: str | None = None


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
    def __init__(
        self,
        path: Path,
        *,
        translation_cache_root: Path | None = None,
        read_only: bool | None = None,
    ):
        self.path = path.resolve()
        self.db_path = self.path / "research.db"
        self.translation_cache_root = (
            Path(translation_cache_root).resolve() if translation_cache_root is not None else None
        )
        self._explicit_read_only = read_only
        self.read_only = bool(read_only) if read_only is not None else is_readonly_workspace(self.path)
        self.run_id = _run_id(self.path)
        self._cache_lock = threading.RLock()
        self._summary_cache: tuple[tuple, dict] | None = None
        self._state_cache: dict[tuple, dict] = {}
        self._reader_cache: tuple[tuple, dict] | None = None
        self._dossier_cache: dict[tuple, dict] = {}
        self._last_active_running: bool = False

    def is_readonly(self) -> bool:
        if self._explicit_read_only is False:
            return is_readonly_workspace(self.path)
        return bool(self.read_only or is_readonly_workspace(self.path))

    def db_fingerprint(self, conn: sqlite3.Connection | None = None) -> tuple:
        if not self.db_path.exists():
            return (0, 0, b"", 0, 0, b"")
        st = self.db_path.stat()
        try:
            with open(self.db_path, "rb") as f:
                f.seek(24)
                db_hdr = f.read(20)
        except OSError:
            db_hdr = b""
        wal = self.db_path.with_name(self.db_path.name + "-wal")
        wst = wal.stat() if wal.exists() else None
        shm = self.db_path.with_name(self.db_path.name + "-shm")
        shm_hdr = b""
        if shm.exists():
            try:
                with open(shm, "rb") as sf:
                    shm_hdr = sf.read(48)
            except OSError:
                shm_hdr = b""
        return (
            st.st_mtime_ns,
            st.st_size,
            db_hdr,
            wst.st_mtime_ns if wst else 0,
            wst.st_size if wst else 0,
            shm_hdr,
        )

    def _cached_active_running(self) -> bool:
        return self._last_active_running

    def connect(self) -> sqlite3.Connection:
        if not self.db_path.exists():
            raise HTTPException(404, "workspace research.db missing")
        return open_readonly_sqlite(
            self.db_path,
            timeout=5.0,
            immutable=None,
            readonly_static=self.is_readonly(),
        )

    def write_connect(self) -> sqlite3.Connection:
        if self.is_readonly():
            raise FrameworkError("readonly_workspace", "Workspace is read-only")
        if not self.db_path.exists():
            raise HTTPException(404, "workspace research.db missing")
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA synchronous=NORMAL")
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
        try:
            conn = self.write_connect()
        except FrameworkError as error:
            if error.code == "readonly_workspace":
                raise HTTPException(409, detail="Workspace is read-only") from error
            raise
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

    def review(self, conn, proposal_id: str | None = None) -> dict | None:
        proposal_id = proposal_id or (self.proposal(conn) or {}).get("proposal_id")
        if proposal_id is None:
            return None
        row = self.one(conn, "SELECT * FROM reviews WHERE target_kind='p3_proposal' AND target_id=? "
                             "ORDER BY rowid DESC LIMIT 1", (proposal_id,))
        if row:
            row["findings"] = _json(row.get("findings"), [])
            row["scores"] = _json(row.get("scores"), {})
        return row

    def rubric_eval(self, conn, proposal_id: str | None = None) -> dict | None:
        proposal_id = proposal_id or (self.proposal(conn) or {}).get("proposal_id")
        if proposal_id is None:
            return None
        row = self.one(conn, "SELECT * FROM rubric_evaluations WHERE proposal_id=? "
                             "ORDER BY rowid DESC LIMIT 1", (proposal_id,))
        if row:
            row["ratings"] = _json(row.get("ratings_json"), [])
            row.pop("ratings_json", None)
        return row

    def research_qualification(self, conn, proposal_id: str | None) -> dict:
        """Legacy review labels remain history, never the current R1 admission."""
        from ..research.service import ResearchService
        proposal = self.one(conn, "SELECT content_json FROM p3_proposals WHERE proposal_id=?", (proposal_id,)) if proposal_id else None
        version_id = _json((proposal or {}).get("content_json"), {}).get("research_version_id")
        return ResearchService(conn).eligibility(version_id or proposal_id or "unbound")

    def costs(self, conn) -> dict:
        from ..execution.service import RuntimeService
        budget = RuntimeService(conn).budget()
        exclude = (" WHERE NOT EXISTS (SELECT 1 FROM execution_operations o WHERE o.operation_id=c.call_id)"
                   if self._has(conn, "execution_operations") else "")
        sources = []
        if self._has(conn, "calls"):
            sources.append("SELECT c.job_id,c.cost_microusd,c.held_microusd FROM calls c" + exclude)
        if self._has(conn, "execution_attempts"):
            sources.append("SELECT job_id,cost_microusd,held_microusd FROM execution_attempts")
        rows = self.query(conn, "SELECT COALESCE(j.phase,'legacy_unattributed') AS phase, "
                                "COALESCE(SUM(c.cost_microusd),0) + COALESCE(SUM(c.held_microusd),0) AS total "
                                "FROM (" + " UNION ALL ".join(sources) + ") c "
                                "LEFT JOIN jobs j ON j.job_id=c.job_id GROUP BY COALESCE(j.phase,'legacy_unattributed')") if sources else []
        return {"total": budget["settled_cost_microusd"] + budget["outstanding_hold_microusd"],
                "by_phase": {row["phase"]: int(row["total"]) for row in rows},
                "breakdown": {key: budget[key] for key in ("settled_cost_microusd", "outstanding_hold_microusd",
                              "unknown_hold_microusd", "inflight_hold_microusd", "legacy_unattributed_microusd")}}

    def _sidecar_dossier_meta(self) -> tuple[int, dict[str, Any]]:
        from .human_dossier import dossier_cache_dir

        dirs: list[Path] = []
        if self.translation_cache_root is not None:
            dirs.append(dossier_cache_dir(self.path, cache_root=self.translation_cache_root))
        if self.is_readonly():
            dirs.append(dossier_cache_dir(self.path, cache_root=None, read_only=True))
        dirs.append(self.path / "deliveries")
        raw_candidates: list[Path] = []
        for directory in dirs:
            if directory.is_dir():
                raw_candidates.extend(directory.glob("human-dossier-*.json"))
        if not raw_candidates:
            return 0, {}
        candidates = sorted(
            raw_candidates,
            key=lambda p: p.stat().st_mtime_ns if p.is_file() else 0,
            reverse=True,
        )
        for cand in candidates:
            try:
                mtime_ns = cand.stat().st_mtime_ns
                raw = json.loads(cand.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                trans_map = raw.get("translations") if isinstance(raw.get("translations"), dict) else {}
                trans_meta = raw.get("translation") if isinstance(raw.get("translation"), dict) else {}
                audit = raw.get("alignment_audit") or {}
                title_zh = raw.get("title_zh") or trans_map.get("doc_title") or None
                has_zh = bool(
                    title_zh
                    or trans_map
                    or (trans_meta.get("available") and any((b.get("zh_text") or "").strip() for b in raw.get("blocks") or []))
                )
                return mtime_ns, {
                    "title_zh": title_zh,
                    "title_en": raw.get("title_en") or None,
                    "has_zh_translation": has_zh,
                    "alignment_passed": bool(audit.get("passed")) if audit else False,
                }
            except Exception:
                continue
        return 0, {}

    @staticmethod
    def _friendly_status_note(policy_status: str | None, last_step: dict | None, highest_stage: str | None) -> str:
        stage_names = {"idea": "候选构想 (Idea)", "method": "方法设计 (Method)", "proposal": "研究提案 (Proposal)", "experiment_plan": "实验计划 (Experiment Plan)"}
        if policy_status in ("plan_delivered", "plan_reviewed"):
            return "已完成从文献核验到可执行实验计划的全链路闭环交付。"
        if policy_status in ("running", "queued", "draining"):
            act = (last_step or {}).get("action") or "推进研究"
            return f"智能体正在后台推进中（当前动作：{act}）。"
        err = str((last_step or {}).get("error") or "").strip()
        if "sleep length must be non-negative" in err:
            return "模型重试退避时遇到时钟竞态异常并安全停机，已保留此前全部入库文献与阶段成果。"
        if "delegated motivation" in err:
            return "方案修订时动机标识（gap_id）约束冲突导致暂停，已保留原候选版本与评审记录。"
        if "correction/replanning turns" in err:
            stage_txt = stage_names.get(highest_stage or "", "当前阶段")
            return f"已通过 {stage_txt}，下一阶段草稿结构校验达到纠错轮次上限而暂停，可先阅读当前已通过评审的成果。"
        if policy_status == "waiting_reconciliation":
            return "执行等待状态核对，已安全保留历史记录与阶段成果。"
        if policy_status == "paused":
            if not err and (last_step or {}).get("action") in ("compare_candidates", "seek_evidence", "admit_evidence"):
                return "文献检索与防停滞检查触发暂停，已保存全部已入库文献与候选构想。"
            return f"研究已暂停（{err[:80]}）" if err else "研究已暂停，已保存当前全部阶段成果。"
        if highest_stage:
            return f"当前已形成 {stage_names.get(highest_stage, highest_stage)}。"
        return "课题已初始化，等待启动研究。"

    def summary(self) -> dict:
        from ..execution.read_scope import read_scope
        with self._cache_lock:
            conn = self.connect()
            try:
                fp = self.db_fingerprint(conn) if not conn.in_transaction else None
                sidecar_mtime, sidecar_meta = self._sidecar_dossier_meta()
                cache_fp = (fp, sidecar_mtime) if fp is not None else None
                if cache_fp is not None and self._summary_cache and self._summary_cache[0] == cache_fp:
                    return copy.deepcopy(self._summary_cache[1])
                with read_scope(conn):
                    proposal = self.proposal(conn)
                    review = self.review(conn, (proposal or {}).get("proposal_id"))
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
                    total_papers_row = self.one(conn, "SELECT COUNT(*) n FROM papers") if self._has(conn, "papers") else None
                    total_papers = int(total_papers_row["n"]) if total_papers_row else counts.get("papers", 0)
                    total_admitted_row = self.one(conn, "SELECT COUNT(*) n FROM evidence WHERE status='admitted'") if self._has(conn, "evidence") else None
                    total_evidence = int(total_admitted_row["n"]) if total_admitted_row else counts.get("evidence", 0)
                    if proposal:
                        counts["claims"] = int(self.one(conn, "SELECT COUNT(*) n FROM p3_claims WHERE proposal_id=?",
                                                        (proposal["proposal_id"],))["n"])
                    costs = self.costs(conn)
                    p4b = self.one(conn, "SELECT COUNT(*) n FROM p4b_reports") if self._has(conn, "p4b_reports") else None
                    qualification = self.research_qualification(conn, (proposal or {}).get("proposal_id"))
                    from ..research.service import ResearchService
                    research = ResearchService(conn).snapshot()
                    stage_states = {}
                    for kind in ("idea", "method", "proposal"):
                        values = [a["eligibility"]["qualification"] for a in research["artifacts"] if a["kind"] == kind]
                        stage_states[kind] = ("eligible" if "eligible" in values else values[-1] if values else "legacy_unbound")
                    effective = qualification["qualification"]

                    # Rich human-readable metadata (strictly read-only & additive)
                    contract = research.get("topic_contract") or {}
                    contract_topic = ((contract.get("payload") or {}).get("topic") or "").strip()
                    artifacts_list = research.get("artifacts") or []
                    stages_present = [k for k in ("idea", "method", "proposal", "experiment_plan")
                                      if any(a.get("kind") == k for a in artifacts_list)]
                    highest_stage = stages_present[-1] if stages_present else None
                    latest_by_kind = {}
                    for a in artifacts_list:
                        latest_by_kind[a.get("kind")] = a
                    highest_art = (
                        latest_by_kind.get("proposal")
                        or latest_by_kind.get("experiment_plan")
                        or latest_by_kind.get("method")
                        or latest_by_kind.get("idea")
                    )
                    highest_title = ""
                    if highest_art and isinstance(highest_art.get("payload"), dict):
                        highest_title = str(highest_art["payload"].get("title") or highest_art["payload"].get("objective") or "").strip()
                    display_title = (
                        sidecar_meta.get("title_en")
                        or highest_title
                        or contract_topic
                        or (proposal or {}).get("title")
                        or self.path.name
                    )
                    run_tag = (
                        self.path.parents[1].name
                        if len(self.path.parents) >= 2 and self.path.parent.name == "topics" and self.path.parents[1].name not in ("wb_data", "workspaces")
                        else self.path.name
                    )
                    policy_run = self.one(conn, "SELECT * FROM policy_runs ORDER BY rowid DESC LIMIT 1") if self._has(conn, "policy_runs") else None
                    policy_status = (policy_run or {}).get("status")
                    last_step = self.one(conn, "SELECT step, action, status, error, created_at FROM policy_steps ORDER BY rowid DESC LIMIT 1") if self._has(conn, "policy_steps") else None
                    step_count_row = self.one(conn, "SELECT COUNT(*) n FROM policy_steps") if self._has(conn, "policy_steps") else None
                    step_count = int(step_count_row["n"]) if step_count_row else 0
                    exec_running = None
                    if self._has(conn, "jobs"):
                        exec_running = self.one(conn, "SELECT status FROM jobs WHERE kind='policy' AND status IN ('running','queued','draining') ORDER BY rowid DESC LIMIT 1")
                    if exec_running:
                        display_status = "running"
                    elif policy_status in ("plan_delivered", "plan_reviewed"):
                        display_status = "delivered"
                    elif policy_status in ("paused", "waiting_reconciliation", "stopped", "failed"):
                        display_status = "paused"
                    elif highest_stage == "experiment_plan":
                        display_status = "delivered"
                    elif highest_stage:
                        display_status = "in_progress"
                    else:
                        display_status = "draft"
                    primary_model_row = (
                        self.one(conn, "SELECT model FROM calls WHERE kind IN ('policy_selection','policy_author_idea','policy_author_proposal','policy_author_experiment_plan','policy') ORDER BY rowid DESC LIMIT 1")
                        if self._has(conn, "calls") else None
                    )
                    if not primary_model_row and self._has(conn, "calls"):
                        primary_model_row = self.one(conn, "SELECT model FROM calls ORDER BY rowid DESC LIMIT 1")
                    primary_model = (primary_model_row or {}).get("model")
                    status_note = self._friendly_status_note(
                        "running" if display_status == "running" else policy_status,
                        last_step,
                        highest_stage,
                    )

                    result = {"run_id": self.run_id, "label": self.path.name, "workspace": str(self.path),
                              "topic": (proposal or {}).get("title") or contract_topic or self.path.name,
                              "display_title": display_title,
                              "topic_statement": contract_topic or display_title,
                              "title_zh": sidecar_meta.get("title_zh"),
                              "has_zh_translation": bool(sidecar_meta.get("has_zh_translation")),
                              "alignment_passed": bool(sidecar_meta.get("alignment_passed")),
                              "run_tag": run_tag,
                              "policy_status": policy_status,
                              "display_status": display_status,
                              "status_note": status_note,
                              "highest_stage": highest_stage,
                              "stages_present": stages_present,
                              "primary_model": primary_model,
                              "step_count": step_count,
                              "total_papers": total_papers,
                              "total_evidence": total_evidence,
                              "last_error": (last_step or {}).get("error"),
                              "proposal_status": (proposal or {}).get("status") if effective == "eligible" else effective if proposal else None,
                              "proposal_id": (proposal or {}).get("proposal_id"),
                              "review_verdict": (review or {}).get("verdict") if effective == "eligible" else None,
                              "historical_review_verdict": (review or {}).get("verdict"),
                              "research_qualification": qualification, "research_stage_states": stage_states,
                              "counts": counts, "cost_microusd": costs["total"], "cost_by_phase": costs["by_phase"],
                              "cost_breakdown": costs["breakdown"],
                              "p4b_reports": int(p4b["n"]) if p4b else 0,
                              "hash": (proposal or {}).get("content_sha256")}
                    self._summary_cache = (cache_fp, copy.deepcopy(result))
                    return result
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
        result = [{"id": a, "label": b, "count": d, "detail": e,
                   "state": "done" if d > 0 else "missing"} for a, b, d, e in stages]
        for item in result:
            kind = {"ideas": "idea", "method": "method", "proposal": "proposal", "review": "proposal"}.get(item["id"])
            if kind and item["count"]:
                qualification = s["research_stage_states"][kind]
                item["state"] = "done" if qualification == "eligible" else qualification
            if item["id"] == "review":
                item["label"] = "Stage Review"
        return result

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
        try:
            conn = self.write_connect()
        except FrameworkError as error:
            if error.code == "readonly_workspace":
                raise HTTPException(409, detail="Workspace is read-only") from error
            raise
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
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            proposal = self.one(conn, "SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1") or {}
            payload = _json(proposal.get("content_json"), {})
            proposal_id = proposal.get("proposal_id")
            actions = (self.query(conn, "SELECT * FROM ui_human_actions ORDER BY rowid DESC LIMIT 200")
                       if self._has(conn, "ui_human_actions") else [])
            latest = next((item for item in actions if item.get("target_kind") == "proposal"
                           and item.get("target_sha") == proposal.get("content_sha256")
                           and item.get("target_id") in {None, proposal_id}), None)
            qualification = self.research_qualification(conn, proposal_id)
            return {"proposal_id": proposal_id, "markdown": proposal.get("content_md", ""),
                    "status": proposal.get("status") if qualification["qualification"] == "eligible" else qualification["qualification"],
                    "historical_status": proposal.get("status"), "research_qualification": qualification,
                    "title": proposal.get("title"),
                    "claims": payload.get("claims", []), "unknowns": payload.get("unknowns", []),
                    "review": self.review(conn, proposal_id), "rubric": self.rubric_eval(conn, proposal_id),
                    "hash": proposal.get("content_sha256"), "human_decision": latest,
                    "actions": actions}
        finally:
            conn.close()

    def ledger(self) -> dict:
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            calls = self.query(conn, "SELECT c.call_id,c.kind,c.phase,c.attempt,c.cost_microusd,"
                                     "c.held_microusd,c.error,c.created_at FROM calls c ORDER BY c.rowid DESC LIMIT 300")
            jobs = self.query(conn, "SELECT job_id,kind,phase,status,error,created_at,finished_at "
                                    "FROM jobs ORDER BY rowid DESC LIMIT 300")
            costs = self.costs(conn)
            return {"calls": calls, "jobs": jobs, "cost_microusd": costs["total"],
                    "cost_breakdown": costs["breakdown"]}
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
            conn.execute("BEGIN")
            if not self._has(conn, "p3_proposals"):
                return {"current": None, "versions": []}
            rows = self.query(conn, "SELECT proposal_id,status,title,content_sha256,created_at "
                                    "FROM p3_proposals ORDER BY rowid DESC")
            current = None
            for row in rows:
                qualification = self.research_qualification(conn, row["proposal_id"])
                row["qualification"] = qualification
                row["current"] = current is None and qualification["qualification"] not in {"stale", "legacy_unbound"}
                if row["current"]:
                    current = row["proposal_id"]
                row["readable"] = bool(row["title"])
            return {"current": current, "versions": rows}
        finally:
            conn.close()

    def policy_runs(self) -> dict:
        conn = self.connect()
        try:
            runs = self.query(conn, "SELECT policy_run_id,status,mode,policy_model,audit_model,"
                                    "max_steps,budget_microusd,error,started_at,ended_at,"
                                    "(config_json IS NOT NULL) AS resumable "
                                    "FROM policy_runs ORDER BY rowid DESC LIMIT 10") if self._has(conn, "policy_runs") else []
            from ..execution.service import RuntimeService
            execution_views = [http_execution_view(conn, value) for value in RuntimeService(conn).executions()
                               if value["command"].get("kind") == "policy"]
            executions = {(value.get("resume_target") or {}).get("policy_run_id"): value for value in execution_views
                          if (value.get("resume_target") or {}).get("policy_run_id")}
            known = {run["policy_run_id"] for run in runs}
            for policy_id, execution in executions.items():
                if policy_id not in known:
                    runs.insert(0, {"policy_run_id": policy_id, "status": execution["status"],
                                    "budget_microusd": execution["budget"]["limit_microusd"],
                                    "mode": execution["config"].get("mode"), "resumable": False})
            for run in runs:
                run["steps"] = self.query(conn, "SELECT step,action,role,status,error,cost_microusd "
                                                "FROM policy_steps WHERE policy_run_id=? ORDER BY step",
                                          (run["policy_run_id"],))
                execution = executions.get(run["policy_run_id"])
                run.pop("resumable", None)
                run["execution"] = execution
                run["can_pause"] = bool(execution and "pause" in execution["available_actions"])
                run["can_resume"] = bool(execution and "resume" in execution["available_actions"])
                if execution:
                    run["historical_policy_status"] = run["status"]
                    run["status"] = execution["status"]
            return {"runs": runs, "budget": RuntimeService(conn).budget()}
        finally:
            conn.close()

    def policy_execution(self, policy_run_id):
        from ..execution.service import RuntimeService
        conn = self.connect()
        try:
            value = next((value for value in (http_execution_view(conn, item) for item in RuntimeService(conn).executions())
                          if value["command"].get("kind") == "policy" and
                          (value.get("resume_target") or {}).get("policy_run_id") == policy_run_id), None)
            if value is None:
                raise HTTPException(422, {"code": "legacy_unbound", "message": "Historical Policy runs cannot acquire a new execution identity through controls"})
            return value
        finally:
            conn.close()

    def policy_control(self, policy_run_id: str, action: str, request) -> dict:
        from .execution_api import execution_connection
        if self.is_readonly():
            raise HTTPException(409, detail="Workspace is read-only")
        value = self.policy_execution(policy_run_id)
        if action != request.action:
            raise HTTPException(409, "Control path and action differ")
        if action == "resume":
            require_http_resume(value)
        with execution_connection(self, write=True) as runtime:
            return runtime.control(value["execution_id"], action, expected_control_revision=request.expected_control_revision,
                                   idempotency_key=request.idempotency_key, reason=request.reason)

    def policy_budget(self, policy_run_id: str, request: BudgetRequest) -> dict:
        from .execution_api import execution_connection
        if self.is_readonly():
            raise HTTPException(409, detail="Workspace is read-only")
        value = self.policy_execution(policy_run_id)
        with execution_connection(self, write=True) as runtime:
            return runtime.grant("run:" + value["execution_id"], request.amount_microusd,
                                 idempotency_key=request.idempotency_key, actor=request.actor, reason=request.reason)

    def policy_update_config(self, policy_run_id: str, updates: dict, *, status: str = "paused") -> dict:
        raise HTTPException(422, {"code": "new_execution_required", "message": "Frozen run configuration cannot change; start a new run"})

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
            points = self.query(conn, "SELECT statepoint_id,label,snapshot,created_at FROM p2_statepoints ORDER BY rowid DESC LIMIT 30")
            for point in points:
                snapshot = _json(point.pop("snapshot"), {})
                bound = snapshot.get("schema_version") == "research-statepoint/v2"
                point["historical_only"] = not bound
                point["selection"] = (snapshot.get("research_state") or {}).get("current_selection") if bound else None
            return {"statepoints": points, "usage": "Selection references require rollback preview/apply; status-only snapshots are historical"}
        finally:
            conn.close()

    def policy_rollback(self, policy_run_id: str, request: RollbackRequest) -> dict:
        raise HTTPException(422, {"code": "rollback_preview_required", "message": "Use rollback preview/apply; historical status snapshots cannot restore science"})

    def policy(self) -> dict:
        from ..policy.state import plan
        return plan(self.path, readonly_static=self.is_readonly())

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


def start_workspace_warmup(registry: dict[str, Workspace]) -> threading.Thread | None:
    """Sequentially warm summary, workbench snapshot, reader bundle, and human dossier caches."""
    workspaces = [w for w in registry.values() if w.db_path.is_file()]
    if not workspaces:
        return None

    def _warm() -> None:
        from .reader_and_quickstart import get_cached_human_dossier, get_cached_reader_bundle
        for w in workspaces:
            try:
                if not w.db_path.is_file():
                    continue
                w.summary()
                get_cached_reader_bundle(w, w.run_id, selected_round=None)
                get_cached_human_dossier(w, w.run_id, selected_round=None)
            except Exception:
                continue

    thread = threading.Thread(target=_warm, name="edara-ui-warmup", daemon=True)
    thread.start()
    return thread


def create_app(workspaces: list[Path], policy_defaults: dict | None = None, *,
               research_review_factory=None, data_root: Path | None = None,
               experiment_clients_factory=None, experiment_backend=None, experiment_transport=None,
               warmup_workspaces: bool = False, read_only: bool | None = None) -> FastAPI:
    if not workspaces and data_root is None:
        raise ValueError("Configure --data-root or mount at least one --workspace")
    from .human_dossier import translation_cache_root

    data_root = Path(data_root).resolve() if data_root is not None else None
    topic_root = data_root / "topics" if data_root is not None else None
    cache_root = translation_cache_root(data_root)
    if cache_root is None:
        cache_root = (Path(tempfile.gettempdir()) / "edara-workbench-cache" / "translation_cache").resolve()
    mounted = [Path(p).resolve() for p in workspaces]
    if topic_root is not None and topic_root.is_dir():
        mounted.extend(p for p in sorted(topic_root.iterdir()) if p.is_dir()
                       and (p / "topic.json").is_file() and (p / "research.db").is_file())
    data_root_exists = data_root is not None and data_root.exists()

    def _build_workspace(ws_path: Path) -> Workspace:
        external_ro = bool(
            data_root_exists
            and not ws_path.is_relative_to(data_root)
            and not (ws_path / ".writable").exists()
        )
        effective_ro = True if (read_only is True or external_ro) else read_only
        return Workspace(
            ws_path,
            translation_cache_root=cache_root,
            read_only=effective_ro,
        )

    registry = {w.run_id: w for w in (_build_workspace(p) for p in dict.fromkeys(mounted))}

    def _batch_readonly_checker(ws_path: Path | str) -> bool:
        if read_only is True:
            return True
        resolved = Path(ws_path).resolve()
        ws = registry.get(_run_id(resolved))
        if ws is not None and ws.is_readonly():
            return True
        if (
            data_root_exists
            and data_root is not None
            and not resolved.is_relative_to(data_root)
            and not (resolved / ".writable").exists()
        ):
            return True
        return False
    app = FastAPI(title="E-DARA Research Workbench", version="0.2.0")
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    @app.middleware("http")
    async def selected_read_round(request, call_next):
        from .research_api import read_round_selector
        selected = request.query_params.get("round_id") if request.method in {"GET", "HEAD"} else None
        token = read_round_selector.set(selected)
        try:
            return await call_next(request)
        finally:
            read_round_selector.reset(token)
    from .profiles import ProfileStore
    from .profile_api import register_profile_routes
    app.state.profile_store = ProfileStore(data_root)
    app.state.data_root = data_root
    app.state.translation_cache_root = cache_root
    register_profile_routes(app, app.state.profile_store)
    app.state.policy_workers = PolicyWorkerManager()
    app.state.policy_defaults = policy_defaults or {}
    app.state.research_review_factory = research_review_factory
    app.state.experiment_clients_factory = experiment_clients_factory
    app.state.experiment_backend = experiment_backend
    app.state.experiment_transport = experiment_transport
    app.state.execution_submitters = {}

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

    @app.get("/api/workbench")
    def workbench_capabilities():
        return {"data_root_configured": data_root is not None, "can_create_topic": topic_root is not None,
                "profile_writable": data_root is not None,
                "default_config_available": bool(app.state.policy_defaults),
                "schema_version": "research-workbench/v1",
                "default_evidence_search_policy": "idea-first-evidence/v3"}

    @app.get("/api/policy-defaults")
    def policy_defaults():
        return {"available": bool(app.state.policy_defaults),
                "mode": "live" if app.state.policy_defaults else "fake"}

    @app.post("/api/topics")
    async def create_topic(topic: str = Form(...), mode: str = Form("scout"),
                           evidence_search_policy: Literal["topic-first-atom/v1", "topic-core-first-atom/v2", "idea-first-evidence/v3"] = Form("idea-first-evidence/v3"),
                           files: list[UploadFile] = File(default=[])):
        if topic_root is None:
            raise HTTPException(422, {"code": "data_root_required", "message": "Configure --data-root before creating a topic"})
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
                result = topic_service.create(topic_root, topic, mode=mode, files=paths,
                                              evidence_search_policy=evidence_search_policy)
            except Exception as error:
                raise HTTPException(400, str(error)) from error
        workspace = Workspace(Path(result["workspace"]), translation_cache_root=cache_root)
        from ..p1a.db import Database
        db = Database(workspace.db_path)
        try:
            db.execute("INSERT INTO meta(key,value) VALUES('research_mode','live') ON CONFLICT(key) DO UPDATE SET value='live'")
            db.conn.commit()
        finally:
            db.close()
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

    def policy_start_inputs(run_id: str, request: PolicyStartRequest):
        workspace = get(run_id)
        if workspace.is_readonly():
            raise HTTPException(409, detail="Workspace is read-only")
        try:
            from .research_api import _read_service
            with _read_service(workspace) as research:
                if request.mode == "fake" and research._workspace_live():
                    raise FrameworkError("live_workspace_requires_live_mode", "A research workspace cannot run an offline fixture profile")
            config = (app.state.profile_store.resolve_execution(request.execution_profile_version, purpose="policy")
                      if request.execution_profile_version else dict(app.state.policy_defaults))
            config = {key: value for key, value in config.items() if key not in {"max_steps", "auto_continue"}}
            config = merge_parser_defaults(config, getattr(app.state, "policy_defaults", None))
            if request.execution_profile_version and config.get("mode") != request.mode:
                raise FrameworkError("profile_mode_mismatch", "The execution mode must match its selected profile")
            from .policy_worker import validate_research_preparation
            from ..policy.research_tree import PLAN_SCOPE
            validate_research_preparation({**config, 'mode': request.mode})
            with _read_service(workspace) as research:
                from ..policy.science import PolicyScienceService
                from ..execution.store import has_table
                topic_policy = topic_service.read(workspace.path).get("evidence_search_policy")
                if topic_policy and not config.get("evidence_search_policy"):
                    saved = (has_table(research.conn, "execution_commands") and research.conn.execute(
                        "SELECT e.config_json FROM execution_commands c JOIN execution_state e ON e.execution_id=c.execution_id "
                        "WHERE c.idempotency_key=?", (request.idempotency_key,)).fetchone())
                    original = json.loads(saved["config_json"]) if saved else None
                    policy = original.get("evidence_search_policy") if original is not None else topic_policy
                    if policy:
                        config.update(evidence_search_policy=policy, require_supplementary_search=True)
                mandate = PolicyScienceService(research.conn).mandate() or {}
                if config.get('authorization_scope') == PLAN_SCOPE:
                    config['policy_protocol'] = 'research/offers-v2'
                elif mandate.get("preparation_plan_version_id") or config.get('research_tree'):
                    if config.get("preparation", {}).get("schema_version") != "experiment-preparation/v1":
                        raise FrameworkError("preparation_policy_missing", "Choose an explicit bounded preparation profile")
                    if not config.get('research_tree'):
                        config["authorization_scope"] = "preparation"
                    config["policy_protocol"] = "research/offers-v2"
                    from ..execution.store import has_table
                    replay = (has_table(research.conn, 'execution_commands') and research.conn.execute(
                        'SELECT e.config_json FROM execution_commands c JOIN execution_state e ON e.execution_id=c.execution_id '
                        'WHERE c.idempotency_key=?', (request.idempotency_key,)).fetchone())
                    if not replay:
                        from ..experiments.responsibility import POLICY
                        config['preparation'] = {**config['preparation'], 'responsibility_policy': POLICY}
                    else:
                        original = json.loads(replay['config_json']).get('preparation', {})
                        config['preparation'] = dict(config['preparation'])
                        if original.get('responsibility_policy'):
                            config['preparation']['responsibility_policy'] = original['responsibility_policy']
                        else:
                            config['preparation'].pop('responsibility_policy', None)
                    for role in ("implementation", "reference_analyst", "implementation_verifier", "experiment_plan"):
                        if request.mode == "live" and not config.get(role + "_model_config"):
                            raise FrameworkError("preparation_role_missing", "Preparation requires the configured role: " + role)
            if request.round_id is not None:
                from ..policy import research_rounds
                with _read_service(workspace) as selected_research:
                    if request.round_id != research_rounds.active_id(selected_research.conn):
                        raise FrameworkError("research_round_inactive", "Select the actual active round before dispatch")
                    stored_round = research_rounds.get(selected_research.conn, request.round_id)
                    config["retained_billing_liabilities"] = stored_round.get("retained_billing_liabilities")
                config["round_id"] = request.round_id
            if config.get("evidence_search_policy") in {"topic-core-first-atom/v2", "idea-first-evidence/v3"} and not request.round_id:
                raise FrameworkError("research_round_required", "Preview and start a round before submitting Topic-core research")
            config.update({"mode": request.mode, "execute": request.execute,
                           "budget_microusd": request.budget_microusd,
                           "allow_new_version": request.allow_new_version})
            return workspace, config
        except FrameworkError as error:
            from .research_api import _http_error
            raise _http_error(error) from error

    @app.post("/api/runs/{run_id}/policy-runs/start", status_code=202)
    def start_policy_run(run_id: str, request: PolicyStartRequest):
        if get(run_id).is_readonly():
            raise HTTPException(409, detail="Workspace is read-only")
        workspace, config = policy_start_inputs(run_id, request)
        try:
            return app.state.policy_workers.start(workspace.path, config, idempotency_key=request.idempotency_key)
        except FrameworkError as error:
            from .research_api import _http_error
            raise _http_error(error) from error

    app.state.execution_submitters["policy"] = lambda run_id, params: start_policy_run(run_id, PolicyStartRequest.model_validate(params))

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

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/{action}", status_code=202)
    def control_policy_run(run_id: str, policy_run_id: str, action: str, request: ControlCommand):
        workspace = get(run_id)
        result = workspace.policy_control(policy_run_id, action, request)
        if action == "resume":
            resume_worker(app, workspace, workspace.policy_execution(policy_run_id))
        return result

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

    from .research_api import register_research_routes
    register_research_routes(app, get)
    register_execution_routes(app, get)
    from .policy_api import register_policy_routes
    register_policy_routes(app, get)
    from .workbench_api import register_workbench_routes
    register_workbench_routes(app, get)
    from .experiment_api import register_experiment_routes
    register_experiment_routes(app, get)
    from .resource_api import register_resource_routes
    register_resource_routes(app, get, profile_store=app.state.profile_store, resume_worker=resume_worker)
    from .batch_api import register_batch_routes
    register_batch_routes(
        app,
        get,
        lambda run, params: policy_start_inputs(run, PolicyStartRequest.model_validate(params)),
        read_only=read_only,
        readonly_checker=_batch_readonly_checker,
    )
    from .reader_and_quickstart import register_reader_and_quickstart_routes
    register_reader_and_quickstart_routes(app, registry, get)

    if STATIC.exists():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

        @app.get("/")
        def index():
            return FileResponse(STATIC / "index.html")

    app.state.start_warmup = lambda: start_workspace_warmup(registry)
    if warmup_workspaces:
        start_workspace_warmup(registry)

    return app
