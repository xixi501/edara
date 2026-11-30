"""Local workspace views and explicit research commands."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .policy_worker import PolicyWorkerManager, merge_parser_defaults
from .profiles import TREE_PLAN_SCOPE
from .execution_api import (ControlCommand, register_execution_routes, resume_worker,
                            http_execution_view, require_http_resume)
from .research_api import (
    active_round_id_32t,
    get_round_32t,
    read_mandate_32t,
    require_writable_app_or_workspace,
)
from ..domain.contracts import FrameworkError
from ..storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from ..storage.readonly import is_readonly_workspace, open_readonly_sqlite
from ..topic import service as topic_service

STATIC = Path(__file__).with_name("static")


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
    execution_profile: Literal["linear_fast", "tree_research", "rsi_closed_loop"] | None = None
    round_id: str | None = None
    processing_policy: str | None = None


class ArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archived: bool = True


def _iso_to_epoch(value: Any) -> float:
    if not isinstance(value, str):
        return 0.0
    raw = value.strip()
    if not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


class _ArchiveStore:
    """Sidecar per-user archive list stored outside research.db (zero DB mutations)."""

    def __init__(self, data_root: Path | None):
        self._path: Path | None = (
            (Path(data_root).resolve() / ".workbench" / "archived_runs.json")
            if data_root is not None
            else None
        )
        self._lock = threading.RLock()
        self._mem: dict[str, set[str]] = {}
        self._load_locked()

    def _load_locked(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            by_user = raw.get("by_user") if isinstance(raw, dict) else None
            if isinstance(by_user, dict):
                self._mem = {
                    str(k): {str(rid) for rid in v if isinstance(rid, str) and rid}
                    for k, v in by_user.items()
                    if isinstance(v, list)
                }
        except Exception:
            pass

    def _save_locked(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "workbench-archives/v1",
            "by_user": {k: sorted(v) for k, v in sorted(self._mem.items()) if v},
        }
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self._path)

    def archived_set(self, user_id: str | None) -> set[str]:
        key = user_id or "__local__"
        with self._lock:
            self._load_locked()
            return set(self._mem.get(key, ()))

    def set_archived(self, user_id: str | None, run_id: str, archived: bool) -> bool:
        key = user_id or "__local__"
        with self._lock:
            self._load_locked()
            bucket = self._mem.setdefault(key, set())
            if archived:
                bucket.add(run_id)
            else:
                bucket.discard(run_id)
            self._save_locked()
            return bool(archived)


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
        owner_user_id: str | None = None,
        summary_cache_dir: Path | None = None,
    ):
        self.path = path.resolve()
        self.db_path = self.path / "research.db"
        self.translation_cache_root = (
            Path(translation_cache_root).resolve() if translation_cache_root is not None else None
        )
        self.summary_cache_dir = (
            Path(summary_cache_dir).resolve() if summary_cache_dir is not None else None
        )
        self._explicit_read_only = read_only
        self.read_only = bool(read_only) if read_only is not None else is_readonly_workspace(self.path)
        self.owner_user_id = owner_user_id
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

    def _read_actions(self, conn) -> list[dict]:
        by_id: dict[str, dict] = {}
        order: list[str] = []
        if self._has(conn, "ui_human_actions"):
            for item in self.query(conn, "SELECT * FROM ui_human_actions ORDER BY rowid DESC LIMIT 200"):
                aid = item.get("action_id")
                if aid and aid not in by_id:
                    order.append(aid)
                    by_id[aid] = item
        if self._has(conn, "research_commands"):
            for item in self.query(conn, "SELECT result_json, created_at FROM research_commands WHERE kind='ui_human_action' ORDER BY rowid DESC LIMIT 200"):
                parsed = _json(item.get("result_json"), {})
                aid = parsed.get("action_id")
                if aid and aid not in by_id:
                    order.append(aid)
                    by_id[aid] = parsed
        return [by_id[aid] for aid in order[:200]]

    def actions(self) -> list[dict]:
        conn = self.connect()
        try:
            return self._read_actions(conn)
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
        return LegacyReadOnlyAdapter(conn).latest_legacy_proposal()

    def costs(self, conn) -> dict:
        return LegacyReadOnlyAdapter(conn).costs_projection()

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

    @staticmethod
    def _serialize_summary_fp(cache_fp: tuple) -> list[Any]:
        db_fp, sidecar_mtime = cache_fp
        return [
            [item.hex() if isinstance(item, (bytes, bytearray)) else item for item in db_fp],
            sidecar_mtime,
        ]

    def _summary_cache_path(self) -> Path | None:
        if self.summary_cache_dir is None:
            return None
        return self.summary_cache_dir / f"{self.run_id}.json"

    def _read_disk_summary_cache(self, cache_fp: tuple | None) -> dict | None:
        if cache_fp is None:
            return None
        cpath = self._summary_cache_path()
        if cpath is None or not cpath.is_file():
            return None
        try:
            doc = json.loads(cpath.read_text(encoding="utf-8"))
            if (
                isinstance(doc, dict)
                and doc.get("schema") == "summary-cache/v1"
                and doc.get("fp") == self._serialize_summary_fp(cache_fp)
                and isinstance(doc.get("summary"), dict)
            ):
                cached = copy.deepcopy(doc["summary"])
                cached["read_only"] = self.is_readonly()
                cached["owner_user_id"] = self.owner_user_id
                cached["is_public_demo"] = bool(self.owner_user_id is None and self.is_readonly())
                return cached
        except (OSError, ValueError, TypeError):
            return None
        return None

    def _write_disk_summary_cache(self, cache_fp: tuple | None, summary: dict) -> None:
        if cache_fp is None:
            return
        cpath = self._summary_cache_path()
        if cpath is None:
            return
        try:
            cpath.parent.mkdir(parents=True, exist_ok=True)
            tmp = cpath.with_suffix(f".json.{threading.get_ident()}.tmp")
            payload = {
                "schema": "summary-cache/v1",
                "fp": self._serialize_summary_fp(cache_fp),
                "summary": summary,
            }
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, cpath)
        except OSError:
            return

    def summary(self) -> dict:
        with self._cache_lock:
            fp_fast = self.db_fingerprint()
            sidecar_mtime, sidecar_meta = self._sidecar_dossier_meta()
            cache_fp_fast = (fp_fast, sidecar_mtime)
            if self._summary_cache and self._summary_cache[0] == cache_fp_fast:
                return copy.deepcopy(self._summary_cache[1])
            disk_hit = self._read_disk_summary_cache(cache_fp_fast)
            if disk_hit is not None:
                self._summary_cache = (cache_fp_fast, copy.deepcopy(disk_hit))
                return disk_hit
            conn = self.connect()
            try:
                fp = self.db_fingerprint(conn) if not conn.in_transaction else None
                cache_fp = (fp, sidecar_mtime) if fp is not None else None
                if cache_fp is not None and self._summary_cache and self._summary_cache[0] == cache_fp:
                    return copy.deepcopy(self._summary_cache[1])
                run_tag = (
                    self.path.parents[1].name
                    if len(self.path.parents) >= 2 and self.path.parent.name == "topics" and self.path.parents[1].name not in ("wb_data", "workspaces")
                    else self.path.name
                )
                result = LegacyReadOnlyAdapter(conn).summary_projection(
                    self.run_id,
                    label=self.path.name,
                    workspace_path=str(self.path),
                    run_tag=run_tag,
                    sidecar_meta=sidecar_meta,
                )
                result["read_only"] = self.is_readonly()
                result["owner_user_id"] = self.owner_user_id
                result["is_public_demo"] = bool(self.owner_user_id is None and self.is_readonly())
                volatile_draining = bool(result.pop("_volatile_draining", False))
                if not volatile_draining:
                    self._summary_cache = (cache_fp, copy.deepcopy(result))
                    self._write_disk_summary_cache(cache_fp, result)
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
        ]
        result = [{"id": a, "label": b, "count": d, "detail": e,
                   "state": "done" if d > 0 else "missing"} for a, b, d, e in stages]
        for item in result:
            kind = {"ideas": "idea", "method": "method", "proposal": "proposal"}.get(item["id"])
            if kind and item["count"]:
                qualification = s["research_stage_states"][kind]
                item["state"] = "done" if qualification == "eligible" else qualification
        return result

    def evidence(self) -> dict:
        conn = self.connect()
        try:
            return LegacyReadOnlyAdapter(conn).evidence_projection()
        finally:
            conn.close()

    def rubrics(self) -> dict:
        conn = self.connect()
        try:
            return LegacyReadOnlyAdapter(conn).rubrics_projection()
        finally:
            conn.close()

    def proposal_detail(self) -> dict:
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            return LegacyReadOnlyAdapter(conn).proposal_detail_projection(actions=self._read_actions(conn))
        finally:
            conn.close()

    def ledger(self) -> dict:
        conn = self.connect()
        try:
            conn.execute("BEGIN")
            return LegacyReadOnlyAdapter(conn).ledger_projection()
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
            return LegacyReadOnlyAdapter(conn).versions_projection()
        finally:
            conn.close()

    def policy_runs(self) -> dict:
        conn = self.connect()
        try:
            return LegacyReadOnlyAdapter(conn).policy_runs_projection(http_execution_view_fn=http_execution_view)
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
            return LegacyReadOnlyAdapter(conn).review_inbox_projection()
        finally:
            conn.close()

    def policy_statepoints(self) -> dict:
        conn = self.connect()
        try:
            return LegacyReadOnlyAdapter(conn).policy_statepoints_projection()
        finally:
            conn.close()

    def policy_rollback(self, policy_run_id: str, request: RollbackRequest) -> dict:
        raise HTTPException(422, {"code": "rollback_preview_required", "message": "Use rollback preview/apply; historical status snapshots cannot restore science"})

    def policy(self) -> dict:
        return LegacyReadOnlyAdapter(self.db_path, readonly_static=self.is_readonly()).policy_plan_projection()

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
    """Two-phase warmup: warm lightweight summary caches for all workspaces first, then recent reader caches."""
    workspaces = [w for w in list(registry.values()) if w.db_path.is_file()]
    if not workspaces:
        return None

    def _safe_summary(w: Workspace) -> None:
        try:
            if w.db_path.is_file():
                w.summary()
        except Exception:
            pass

    def _warm() -> None:
        from .reader_and_quickstart import get_cached_human_dossier, get_cached_reader_bundle
        # Phase 1: Warm all summaries first (parallel, hits persistent disk cache in milliseconds on restart).
        with ThreadPoolExecutor(max_workers=min(4, max(1, len(workspaces)))) as pool:
            list(pool.map(_safe_summary, workspaces))
        # Phase 2: Warm reader bundle / human dossier only for the 4 most recently updated workspaces
        # so startup warmup never starves interactive HTTP requests across dozens of historical runs.
        def _mtime(w: Workspace) -> float:
            try:
                return w.db_path.stat().st_mtime
            except OSError:
                return 0.0

        recent = sorted(workspaces, key=_mtime, reverse=True)[:4]
        for w in recent:
            try:
                if not w.db_path.is_file():
                    continue
                get_cached_reader_bundle(w, w.run_id, selected_round=None)
                get_cached_human_dossier(w, w.run_id, selected_round=None)
                time.sleep(0.02)
            except Exception:
                continue

    thread = threading.Thread(target=_warm, name="edara-ui-warmup", daemon=True)
    thread.start()
    return thread


def create_app(workspaces: list[Path], policy_defaults: dict | None = None, *,
               research_review_factory=None, data_root: Path | None = None,
               experiment_clients_factory=None, experiment_backend=None, experiment_transport=None,
               warmup_workspaces: bool = False, read_only: bool | None = None,
               beta_auth: bool = False, invite_codes: list[str] | str | None = None,
               secret_master_key: str | None = None, max_global_runs: int | None = None,
               max_user_runs: int | None = None, max_upload_mb: int | None = None) -> FastAPI:
    if not workspaces and data_root is None:
        raise ValueError("Configure --data-root or mount at least one --workspace")
    import os
    from .human_dossier import translation_cache_root
    from .beta_auth import (
        BetaAuthStore,
        DEFAULT_MAX_UPLOAD_MB,
        SESSION_COOKIE_NAME,
        UserScopedProfileStore,
        current_beta_user,
        current_beta_user_id,
        parse_invite_specs,
        read_validated_pdf_uploads,
        register_beta_auth_routes,
        reset_current_beta_user,
        set_current_beta_user,
    )
    from ..providers.credentials import scoped_credentials

    data_root = Path(data_root).resolve() if data_root is not None else None
    if beta_auth and data_root is None:
        raise ValueError("--beta-auth requires --data-root for platform_auth.db and per-user workspaces")
    topic_root = data_root / "topics" if data_root is not None else None
    cache_root = translation_cache_root(data_root)
    if cache_root is None:
        cache_root = (Path(tempfile.gettempdir()) / "edara-workbench-cache" / "translation_cache").resolve()

    auth_store: BetaAuthStore | None = None
    if beta_auth:
        assert data_root is not None
        master_key = (secret_master_key if secret_master_key is not None else os.environ.get("EDARA_SECRET_MASTER_KEY", "")).strip()
        raw_invites = invite_codes if invite_codes is not None else os.environ.get("EDARA_INVITE_CODES", "")
        auth_store = BetaAuthStore(
            data_root / ".workbench" / "platform_auth.db",
            master_key=master_key,
            invite_specs=parse_invite_specs(raw_invites),
        )

    eff_upload_mb = int(max_upload_mb if max_upload_mb is not None else os.environ.get("EDARA_MAX_UPLOAD_MB", str(DEFAULT_MAX_UPLOAD_MB)) or DEFAULT_MAX_UPLOAD_MB)
    eff_upload_bytes = max(1, eff_upload_mb) * 1024 * 1024
    eff_global_runs = int(
        max_global_runs
        if max_global_runs is not None
        else (os.environ.get("EDARA_MAX_GLOBAL_RUNS") or ("8" if beta_auth else "0"))
    )
    eff_user_runs = int(
        max_user_runs
        if max_user_runs is not None
        else (os.environ.get("EDARA_MAX_USER_RUNS") or ("2" if beta_auth else "0"))
    )

    mounted = [Path(p).resolve() for p in workspaces]
    data_root_exists = data_root is not None and data_root.exists()
    summary_cache_dir = (
        (data_root / ".workbench" / "summary_cache").resolve()
        if (data_root is not None and read_only is not True)
        else None
    )

    def _build_workspace(ws_path: Path, *, owner_user_id: str | None = None, force_ro: bool | None = None) -> Workspace:
        if force_ro is not None:
            effective_ro: bool | None = force_ro
        else:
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
            owner_user_id=owner_user_id,
            summary_cache_dir=summary_cache_dir,
        )

    registry: dict[str, Workspace] = {}
    for p in dict.fromkeys(mounted):
        ws_obj = _build_workspace(p, owner_user_id=None, force_ro=True if beta_auth else None)
        registry[ws_obj.run_id] = ws_obj

    if not beta_auth:
        if topic_root is not None and topic_root.is_dir():
            for p in sorted(topic_root.iterdir()):
                if p.is_dir() and (p / "topic.json").is_file() and (p / "research.db").is_file():
                    ws_obj = _build_workspace(p)
                    registry.setdefault(ws_obj.run_id, ws_obj)
    elif data_root is not None:
        users_root = data_root / "users"
        if users_root.is_dir():
            for user_dir in sorted(users_root.iterdir()):
                u_topics = user_dir / "topics"
                if not user_dir.is_dir() or not u_topics.is_dir():
                    continue
                uid = user_dir.name
                for p in sorted(u_topics.iterdir()):
                    if p.is_dir() and (p / "topic.json").is_file() and (p / "research.db").is_file():
                        ws_obj = _build_workspace(p, owner_user_id=uid, force_ro=True if read_only is True else False)
                        registry.setdefault(ws_obj.run_id, ws_obj)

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

    if beta_auth and auth_store is not None:
        @app.middleware("http")
        async def beta_auth_context(request, call_next):
            path = request.url.path
            raw_tok = request.cookies.get(SESSION_COOKIE_NAME)
            user = auth_store.verify_session(raw_tok)
            user_tok = set_current_beta_user(user)
            try:
                is_api = path.startswith("/api/")
                is_public_api = path in {"/api/health", "/api/workbench"} or path.startswith("/api/auth/")
                if is_api and not is_public_api and user is None:
                    return JSONResponse(
                        status_code=401,
                        content={"detail": {"code": "authentication_required", "message": "请先登录内测账号"}},
                    )
                user_secrets = auth_store.decrypt_user_secrets(user["user_id"]) if user is not None else {}
                with scoped_credentials(user_secrets, allow_env_fallback=False):
                    return await call_next(request)
            finally:
                reset_current_beta_user(user_tok)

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
    app.state.beta_auth = bool(beta_auth)
    app.state.beta_auth_store = auth_store
    app.state.max_upload_mb = eff_upload_mb
    app.state.max_upload_bytes = eff_upload_bytes
    app.state.profile_store = UserScopedProfileStore(data_root) if (beta_auth and data_root is not None) else ProfileStore(data_root)
    app.state.data_root = data_root
    app.state.translation_cache_root = cache_root
    app.state.summary_cache_dir = summary_cache_dir
    app.state.read_only = read_only
    archive_store = _ArchiveStore(data_root)
    app.state.archive_store = archive_store
    if beta_auth and auth_store is not None:
        register_beta_auth_routes(app, auth_store)
    register_profile_routes(app, app.state.profile_store, read_only=read_only)

    def _worker_secret_resolver(owner_uid: str | None):
        if beta_auth and auth_store is not None:
            return (auth_store.decrypt_user_secrets(owner_uid) if owner_uid else {}), False
        return None, True

    app.state.policy_workers = PolicyWorkerManager(
        max_global_concurrent=eff_global_runs,
        max_per_user_concurrent=eff_user_runs,
        secret_resolver=_worker_secret_resolver if beta_auth else None,
    )
    app.state.policy_defaults = policy_defaults or {}
    app.state.research_review_factory = research_review_factory
    app.state.experiment_clients_factory = experiment_clients_factory
    app.state.experiment_backend = experiment_backend
    app.state.experiment_transport = experiment_transport
    app.state.execution_submitters = {}

    def _active_topic_root() -> Path | None:
        if beta_auth and data_root is not None:
            uid = current_beta_user_id()
            if not uid:
                raise HTTPException(401, {"code": "authentication_required", "message": "请先登录内测账号"})
            user_topics = (data_root / "users" / uid / "topics").resolve()
            user_topics.mkdir(parents=True, exist_ok=True)
            return user_topics
        return topic_root

    app.state.resolve_topic_root = _active_topic_root

    def _visible_to_current_user(ws: Workspace) -> bool:
        if not beta_auth:
            return True
        if ws.owner_user_id is None:
            return True
        uid = current_beta_user_id()
        return bool(uid and ws.owner_user_id == uid)

    def get(run_id: str) -> Workspace:
        if run_id not in registry:
            raise HTTPException(404, "unknown run")
        ws = registry[run_id]
        if not _visible_to_current_user(ws):
            raise HTTPException(403, {"code": "forbidden_workspace", "message": "无权访问其他用户的研究课题"})
        return ws

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "runs": len(registry), "beta_auth": bool(beta_auth)}

    @app.get("/api/workbench")
    def workbench_capabilities():
        from ..providers.credentials import credential_configured
        from .human_dossier import default_translation_profile

        cur_user = current_beta_user() if beta_auth else None
        is_authed = (cur_user is not None) if beta_auth else True
        can_write = (False if read_only is True else (data_root is not None)) and is_authed
        trans_ok = False
        role_cfg_ready = False
        if is_authed:
            trans_ok = default_translation_profile() is not None or credential_configured("EDARA_KEY_FAST_EXTRACT")
            store = getattr(app.state, "profile_store", None)
            if store is not None:
                try:
                    for ep in store.list_executions():
                        if isinstance(ep, dict) and (ep.get("payload") or {}).get("mode") == "live":
                            resolved = store.resolve_execution(ep["version_id"], purpose="policy")
                            req_roles = [
                                resolved.get("author_reasoning"),
                                resolved.get("fast_extract"),
                                resolved.get("arbiter"),
                                *(resolved.get("review_panel") or ())[:3],
                            ]
                            if len(req_roles) == 6 and all(
                                isinstance(m, dict) and m.get("credential_env") and credential_configured(m["credential_env"])
                                for m in req_roles
                            ):
                                role_cfg_ready = True
                                trans_ok = True
                                break
                except Exception:
                    pass
        return {
            "data_root_configured": data_root is not None,
            "can_create_topic": can_write,
            "profile_writable": can_write,
            "read_only": bool(read_only is True),
            "auth_required": bool(beta_auth),
            "authenticated": is_authed,
            "user": cur_user,
            "translation_configured": trans_ok,
            "role_config_ready": role_cfg_ready,
            "default_config_available": bool(app.state.policy_defaults),
            "schema_version": "research-workbench/v1",
            "default_evidence_search_policy": "idea-first-evidence/v3",
            "max_upload_mb": eff_upload_mb,
            "queue": app.state.policy_workers.queue_status(cur_user["user_id"] if cur_user else None) if is_authed else None,
        }

    @app.get("/api/policy-defaults")
    def policy_defaults():
        return {"available": bool(app.state.policy_defaults),
                "mode": "live" if app.state.policy_defaults else "fake"}

    @app.post("/api/topics")
    async def create_topic(topic: str = Form(...), mode: str = Form("scout"),
                           evidence_search_policy: Literal["topic-first-atom/v1", "topic-core-first-atom/v2", "idea-first-evidence/v3"] = Form("idea-first-evidence/v3"),
                           files: list[UploadFile] = File(default=[])):
        require_writable_app_or_workspace(app_readonly=read_only)
        eff_topic_root = _active_topic_root()
        if eff_topic_root is None:
            raise HTTPException(422, {"code": "data_root_required", "message": "Configure --data-root before creating a topic"})
        if mode not in {"scout", "upload"}:
            raise HTTPException(400, "mode must be scout or upload")
        if mode == "upload" and not files:
            raise HTTPException(400, "upload mode requires at least one PDF")
        with tempfile.TemporaryDirectory() as temporary:
            paths = await read_validated_pdf_uploads(
                files,
                Path(temporary),
                max_bytes=eff_upload_bytes,
                ignore_non_pdf=False,
            )
            try:
                result = topic_service.create(eff_topic_root, topic, mode=mode, files=paths,
                                              evidence_search_policy=evidence_search_policy)
            except Exception as error:
                raise HTTPException(400, str(error)) from error
        owner_uid = current_beta_user_id() if beta_auth else None
        workspace = Workspace(
            Path(result["workspace"]),
            translation_cache_root=cache_root,
            owner_user_id=owner_uid,
            summary_cache_dir=summary_cache_dir,
        )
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
        visible = [w for w in list(registry.values()) if _visible_to_current_user(w)]
        uid = current_beta_user_id() if beta_auth else None
        archived_ids = archive_store.archived_set(uid)

        def _load_one(w: Workspace) -> tuple[Workspace, dict[str, Any]]:
            try:
                summary = w.summary()
            except Exception as exc:
                summary = {
                    "run_id": w.run_id,
                    "label": w.path.name,
                    "display_title": w.path.name,
                    "display_status": "failed",
                    "error": f"summary_unavailable: {exc}",
                    "read_only": w.is_readonly(),
                    "owner_user_id": w.owner_user_id,
                    "is_public_demo": bool(w.owner_user_id is None and w.is_readonly()),
                }
            summary["archived"] = w.run_id in archived_ids
            return (w, summary)

        if len(visible) <= 1:
            items = [_load_one(w) for w in visible]
        else:
            with ThreadPoolExecutor(max_workers=min(8, len(visible))) as pool:
                items = list(pool.map(_load_one, visible))

        def _sort_key(pair: tuple[Workspace, dict[str, Any]]):
            ws_obj, s = pair
            demo_rank = (1 if ws_obj.owner_user_id is None else 0) if beta_auth else 0
            ts_updated = _iso_to_epoch(s.get("updated_at"))
            ts_created = _iso_to_epoch(s.get("created_at"))
            primary_ts = max(ts_updated, ts_created)
            return (demo_rank, -primary_ts, -ts_created, s.get("run_id") or "")

        items.sort(key=_sort_key)
        return {"runs": [s for _, s in items]}

    @app.get("/api/comparison")
    def comparison():
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy P4b comparison endpoint has been retired"})

    @app.get("/api/runs/{run_id}")
    def run_summary(run_id: str):
        ws = get(run_id)
        summary = ws.summary()
        uid = current_beta_user_id() if beta_auth else None
        summary["archived"] = ws.run_id in archive_store.archived_set(uid)
        return summary

    @app.post("/api/runs/{run_id}/archive")
    def set_run_archive(run_id: str, request: ArchiveRequest):
        if read_only is True:
            raise HTTPException(403, {"code": "readonly_app", "message": "只读工作台不支持修改归档状态"})
        ws = get(run_id)
        uid = current_beta_user_id() if beta_auth else None
        archived = archive_store.set_archived(uid, ws.run_id, bool(request.archived))
        return {"run_id": ws.run_id, "archived": archived}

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
        get(run_id)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy P4b baseline endpoint has been retired"})

    @app.get("/api/runs/{run_id}/actions")
    def run_actions(run_id: str):
        get(run_id)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy human actions endpoint has been retired"})

    @app.post("/api/runs/{run_id}/actions")
    def record_action(run_id: str, request: ActionRequest):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy human actions endpoint has been retired"})

    @app.get("/api/runs/{run_id}/policy-runs")
    def run_policy_runs(run_id: str):
        return get(run_id).policy_runs()

    def policy_start_inputs(run_id: str, request: PolicyStartRequest):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        try:
            from .research_api import _read_service
            with _read_service(workspace) as research:
                if request.mode == "fake" and research._workspace_live():
                    raise FrameworkError("live_workspace_requires_live_mode", "A research workspace cannot run an offline fixture profile")
            config = (app.state.profile_store.resolve_execution(request.execution_profile_version, purpose="policy")
                      if request.execution_profile_version else dict(app.state.policy_defaults))
            config = {key: value for key, value in config.items() if key not in {"max_steps", "auto_continue"}}
            config = merge_parser_defaults(config, getattr(app.state, "policy_defaults", None))
            if config.get("author_reasoning") and not config.get("author_model_config"):
                config["author_model_config"] = config["author_reasoning"]
            if config.get("fast_extract") and not config.get("fast_extract_model_config"):
                config["fast_extract_model_config"] = config["fast_extract"]
            if config.get("review_panel") and not config.get("review_model_configs"):
                config["review_model_configs"] = config["review_panel"]
            if config.get("arbiter") and not config.get("review_arbiter_model_config"):
                config["review_arbiter_model_config"] = config["arbiter"]
            if request.execution_profile_version and config.get("mode") != request.mode:
                raise FrameworkError("profile_mode_mismatch", "The execution mode must match its selected profile")
            from .policy_worker import validate_research_preparation
            validate_research_preparation({**config, 'mode': request.mode})
            resolved_profile = (
                request.execution_profile
                or config.get("execution_profile")
                or (config.get("research_tree") or {}).get("execution_profile")
                or "tree_research"
            )
            with _read_service(workspace) as research:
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
                mandate = read_mandate_32t(research.conn) or {}
                if config.get('authorization_scope') == TREE_PLAN_SCOPE:
                    config['policy_protocol'] = 'tree-pipeline/v2'
                    config['engine'] = 'tree'
                    config['execution_profile'] = resolved_profile
                elif mandate.get("preparation_plan_version_id") or config.get('research_tree'):
                    if config.get("preparation", {}).get("schema_version") != "experiment-preparation/v1":
                        raise FrameworkError("preparation_policy_missing", "Choose an explicit bounded preparation profile")
                    if not config.get('research_tree'):
                        config["authorization_scope"] = "preparation"
                    config["policy_protocol"] = "tree-pipeline/v2"
                    config["engine"] = "tree"
                    config["execution_profile"] = resolved_profile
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
                    prep_role_keys = {
                        "implementation": ("implementation_model_config", "author_reasoning", "author_model_config"),
                        "reference_analyst": ("reference_analyst_model_config", "fast_extract", "fast_extract_model_config"),
                        "implementation_verifier": ("implementation_verifier_model_config", "fast_extract", "fast_extract_model_config"),
                        "experiment_plan": ("experiment_plan_model_config", "author_reasoning", "author_model_config"),
                    }
                    for role, keys in prep_role_keys.items():
                        if request.mode == "live" and not any(config.get(k) for k in keys):
                            raise FrameworkError("preparation_role_missing", "Preparation requires the configured role: " + role)
                else:
                    config["policy_protocol"] = "tree-pipeline/v2"
                    config["engine"] = "tree"
                    config["execution_profile"] = resolved_profile
            if request.processing_policy is not None:
                config["processing_policy"] = request.processing_policy
            if request.round_id is not None:
                with _read_service(workspace) as selected_research:
                    if request.round_id != active_round_id_32t(selected_research.conn):
                        raise FrameworkError("research_round_inactive", "Select the actual active round before dispatch")
                    stored_round = get_round_32t(selected_research.conn, request.round_id)
                    config["retained_billing_liabilities"] = (stored_round or {}).get("retained_billing_liabilities")
                    if (
                        request.processing_policy is None
                        and config.get("processing_policy") is None
                        and stored_round
                        and stored_round.get("processing_policy") is not None
                    ):
                        config["processing_policy"] = stored_round["processing_policy"]
                config["round_id"] = request.round_id
            elif request.processing_policy is None and config.get("processing_policy") is None:
                with _read_service(workspace) as selected_research:
                    target_round_id = config.get("round_id") or active_round_id_32t(selected_research.conn)
                    stored_round = get_round_32t(selected_research.conn, target_round_id) if target_round_id else None
                    if stored_round and stored_round.get("processing_policy") is not None:
                        config["processing_policy"] = stored_round["processing_policy"]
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
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        workspace, config = policy_start_inputs(run_id, request)
        try:
            return app.state.policy_workers.start(workspace.path, config, idempotency_key=request.idempotency_key)
        except FrameworkError as error:
            from .research_api import _http_error
            raise _http_error(error) from error

    app.state.execution_submitters["policy"] = lambda run_id, params: start_policy_run(run_id, PolicyStartRequest.model_validate(params))

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/budget")
    def budget_policy_run(run_id: str, policy_run_id: str, request: BudgetRequest):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        return workspace.policy_budget(policy_run_id, request)

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/skip-optional")
    def skip_optional_policy_run(run_id: str, policy_run_id: str):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy skip-optional endpoint has been retired"})

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/switch-profile")
    def switch_profile_policy_run(run_id: str, policy_run_id: str, request: ProfileSwitchRequest):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy switch-profile endpoint has been retired"})

    @app.get("/api/runs/{run_id}/review-inbox")
    def review_inbox(run_id: str):
        get(run_id)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy review-inbox endpoint has been retired"})

    @app.get("/api/runs/{run_id}/statepoints")
    def policy_statepoints(run_id: str):
        get(run_id)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy statepoints endpoint has been retired"})

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/rollback")
    def rollback_policy_run(run_id: str, policy_run_id: str, request: RollbackRequest):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy policy-run rollback endpoint has been retired"})

    @app.post("/api/runs/{run_id}/policy-runs/{policy_run_id}/{action}", status_code=202)
    def control_policy_run(run_id: str, policy_run_id: str, action: str, request: ControlCommand):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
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
        get(run_id)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy rubrics endpoint has been retired"})

    @app.post("/api/runs/{run_id}/rubric-actions")
    def rubric_action(run_id: str, request: RubricActionRequest):
        workspace = get(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        raise HTTPException(410, {"code": "route_retired", "message": "Legacy rubric-actions endpoint has been retired"})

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
    register_resource_routes(
        app,
        get,
        profile_store=app.state.profile_store,
        resume_worker=resume_worker,
        read_only=read_only,
    )
    from .batch_api import register_batch_routes
    register_batch_routes(
        app,
        get,
        lambda run, params: policy_start_inputs(run, PolicyStartRequest.model_validate(params)),
        read_only=read_only,
        readonly_checker=_batch_readonly_checker,
    )
    from .reader_and_quickstart import register_reader_and_quickstart_routes
    register_reader_and_quickstart_routes(app, registry, get, read_only=read_only)

    if STATIC.exists():
        class _RevalidatingStaticFiles(StaticFiles):
            async def get_response(self, path: str, scope):  # type: ignore[override]
                response = await super().get_response(path, scope)
                qs = scope.get("query_string") or b""
                if b"v=" in qs and response.status_code == 200:
                    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
                else:
                    response.headers["Cache-Control"] = "no-cache"
                return response

        def _static_asset_version() -> str:
            digest = hashlib.sha256()
            for asset in sorted(STATIC.iterdir()):
                if asset.is_file() and asset.suffix in {".js", ".css"}:
                    st = asset.stat()
                    digest.update(f"{asset.name}:{st.st_mtime_ns}:{st.st_size}\n".encode("utf-8"))
            return digest.hexdigest()[:12]

        app.mount("/static", _RevalidatingStaticFiles(directory=STATIC), name="static")

        @app.get("/")
        def index():
            ver = _static_asset_version()
            js_files = sorted(p.name for p in STATIC.iterdir() if p.is_file() and p.suffix == ".js")
            import_map = {f"/static/{name}": f"/static/{name}?v={ver}" for name in js_files}
            preloads = "\n  ".join(
                f'<link rel="modulepreload" href="/static/{name}?v={ver}">'
                for name in js_files
            )
            head_inject = (
                f'  <script type="importmap">{json.dumps({"imports": import_map}, separators=(",", ":"))}</script>\n'
                f"  {preloads}\n"
                "</head>"
            )
            html = (STATIC / "index.html").read_text(encoding="utf-8")
            html = html.replace('href="/static/styles.css"', f'href="/static/styles.css?v={ver}"')
            html = html.replace('src="/static/app.js"', f'src="/static/app.js?v={ver}"')
            html = html.replace("</head>", head_inject, 1)
            return Response(
                content=html,
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-cache"},
            )

    app.state.start_warmup = lambda: start_workspace_warmup(registry)
    if warmup_workspaces:
        start_workspace_warmup(registry)

    return app
