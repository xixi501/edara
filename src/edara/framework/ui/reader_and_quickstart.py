"""Human-first Reader Bundle, SSE live stream, 1-click Profile Setup, and 1-step Research Launcher."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote
import uuid

from fastapi import File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ..domain.contracts import FrameworkError
from ..execution.read_scope import scoped_read
from ..execution.store import digest, has_table, row, rows
from ..research.service import ResearchService
from ..storage.readonly import is_readonly_workspace
from .policy_worker import merge_parser_defaults
from .research_api import _http_error, _read_service, read_round_selector

STAGE_ORDER = ("idea", "method", "proposal", "experiment_plan")
STAGE_LABELS = {
    "evidence": "文献与核心证据",
    "idea": "候选想法 (Idea)",
    "method": "方法设计 (Method)",
    "proposal": "研究提案 (Proposal)",
    "experiment_plan": "可执行实验计划 (Plan)",
}

QUICK_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "preset_id": "hybrid_3family",
        "title": "阿里云百炼 + AutoDL 真·三异构跨家族（DeepSeek + GLM + Qwen + MiniMax）",
        "description": "使用 DASHSCOPE_API_KEY 与 AUTODL_API_KEY：DeepSeek-v4.1 作者/策略 + AutoDL GLM-5.3 审计/仲裁 + [GLM, Qwen3.8, MiniMax-M3.1-Flash] 百万上下文低成本三异构评审团。",
        "mode": "live",
        "credential_env": "DASHSCOPE_API_KEY",
        "models": [
            {
                "slug": "qs-hybrid-deepseek",
                "model": "deepseek-v4.1-flash-1017",
                "model_family": "deepseek",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "credential_env": "DASHSCOPE_API_KEY",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 1048576,
                "max_output_tokens": 32768,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "parameters": {
                    "max_tokens": 24576,
                    "reasoning_effort": "low",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "deep_parameters": {
                    "max_tokens": 32768,
                    "reasoning_effort": "medium",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "reviewer_parameters": {
                    "max_tokens": 32768,
                    "temperature": 0,
                    "thinking": {"type": "disabled"},
                },
                "fast_parameters": {
                    "max_tokens": 16384,
                    "temperature": 0,
                    "thinking": {"type": "disabled"},
                },
            },
            {
                "slug": "qs-hybrid-autodl-glm",
                "model": "GLM-5.3-flash",
                "model_family": "glm",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "account_id": "autodl-glm",
                "rate_group": "default",
                "context_window": 1000000,
                "max_output_tokens": 131072,
                "input_microusd": 118_961,
                "output_microusd": 416_364,
                "parameters": {
                    "max_tokens": 16384,
                    "reasoning_effort": "low",
                    "temperature": 1,
                    "thinking": {"clear_thinking": False, "type": "enabled"},
                },
                "deep_parameters": {
                    "max_tokens": 32768,
                    "reasoning_effort": "low",
                    "temperature": 1,
                    "thinking": {"clear_thinking": False, "type": "enabled"},
                },
                "fast_parameters": {
                    "max_tokens": 16384,
                    "temperature": 0.2,
                    "thinking": {"type": "disabled"},
                },
            },
            {
                "slug": "qs-hybrid-dashscope-qwen",
                "model": "qwen3.8-flash",
                "model_family": "qwen",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "credential_env": "DASHSCOPE_API_KEY",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 991808,
                "max_output_tokens": 32768,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "parameters": {
                    "max_tokens": 32768,
                    "reasoning_effort": "medium",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "primary_parameters": {
                    "max_tokens": 24576,
                    "reasoning_effort": "low",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "deep_parameters": {
                    "max_tokens": 32768,
                    "reasoning_effort": "medium",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "fast_parameters": {
                    "max_tokens": 16384,
                    "temperature": 0,
                    "thinking": {"type": "disabled"},
                },
            },
            {
                "slug": "qs-hybrid-autodl-minimax",
                "model": "MiniMax-M3.1-Flash",
                "model_family": "minimax",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "account_id": "autodl-minimax",
                "rate_group": "autodl",
                "context_window": 1000000,
                "max_output_tokens": 524288,
                "input_microusd": 150_000,
                "output_microusd": 600_000,
                "cached_input_microusd": 15_000,
                "parameters": {
                    "max_tokens": 32768,
                    "temperature": 0.1,
                    "reasoning_effort": "low",
                },
            },
        ],
    },
    {
        "preset_id": "dashscope_hybrid",
        "title": "阿里云百炼 DashScope 单 Key 组合（DeepSeek-v4.1 + Qwen3.8）",
        "description": "仅用单个 DASHSCOPE_API_KEY 一键装配作者与跨家族百万上下文三评委（兼顾速度、成本与独立评审要求）。",
        "mode": "live",
        "credential_env": "DASHSCOPE_API_KEY",
        "models": [
            {
                "slug": "qs-dashscope-deepseek",
                "model": "deepseek-v4.1-flash-1017",
                "model_family": "deepseek",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 1048576,
                "max_output_tokens": 32768,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "parameters": {
                    "max_tokens": 24576,
                    "reasoning_effort": "low",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "deep_parameters": {
                    "max_tokens": 32768,
                    "reasoning_effort": "medium",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "reviewer_parameters": {
                    "max_tokens": 32768,
                    "temperature": 0,
                    "thinking": {"type": "disabled"},
                },
                "fast_parameters": {
                    "max_tokens": 16384,
                    "temperature": 0,
                    "thinking": {"type": "disabled"},
                },
            },
            {
                "slug": "qs-dashscope-qwen",
                "model": "qwen3.8-flash",
                "model_family": "qwen",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 991808,
                "max_output_tokens": 32768,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "parameters": {
                    "max_tokens": 16384,
                    "reasoning_effort": "low",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
                "deep_parameters": {
                    "max_tokens": 32768,
                    "reasoning_effort": "medium",
                    "temperature": 0,
                    "thinking": {"type": "enabled"},
                },
            },
        ],
    },
    {
        "preset_id": "openai_compatible",
        "title": "通用 OpenAI 兼容接口（自定义 Base URL 与模型）",
        "description": "接入任意兼容 OpenAI Chat Completions 的网关或本地服务。",
        "mode": "live",
        "credential_env": "OPENAI_API_KEY",
        "models": [
            {
                "slug": "qs-openai-primary",
                "model": "gpt-4.1-mini",
                "model_family": "openai-primary",
                "base_url": "https://api.openai.com/v1",
                "account_id": "openai-main",
                "rate_group": "openai",
                "context_window": 128000,
                "max_output_tokens": 8192,
                "input_microusd": 400_000,
                "output_microusd": 1_600_000,
            },
            {
                "slug": "qs-openai-reviewer",
                "model": "gpt-4o-mini",
                "model_family": "openai-reviewer",
                "base_url": "https://api.openai.com/v1",
                "account_id": "openai-main",
                "rate_group": "openai",
                "context_window": 128000,
                "max_output_tokens": 8192,
                "input_microusd": 150_000,
                "output_microusd": 600_000,
            },
        ],
    },
    {
        "preset_id": "offline_demo",
        "title": "离线快速体验模式（Fake 确定性夹具 · 零费用）",
        "description": "不消耗任何 API 额度，秒级跑通完整五阶段研究闭环与工作台交互体验。",
        "mode": "fake",
        "credential_env": "",
        "models": [],
    },
)


class QuickSetupApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset_id: str = Field(default="dashscope_hybrid", min_length=1, max_length=80)
    profile_name: str = Field(default="workbench-autopilot", min_length=1, max_length=120)
    primary_model_choice: Literal["deepseek", "qwen", "glm"] | None = None
    custom_base_url: str | None = None
    custom_primary_model: str | None = None
    custom_reviewer_model: str | None = None
    credential_env: str | None = None
    session_api_key: str | None = None
    completion_target: Literal["plan_reviewed", "plan_delivered"] = "plan_delivered"
    idempotency_key: str = Field(default_factory=lambda: "qs-" + uuid.uuid4().hex[:16], min_length=1, max_length=200)


class HumanDossierTranslateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: bool = False


class DownstreamFeedbackHTTPRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feedback: dict[str, Any]
    idempotency_key: str = Field(min_length=1, max_length=200)
    actor: str = Field(default="downstream-experiment", min_length=1, max_length=120)


def _str_or_join(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (list, tuple)):
        parts = [_str_or_join(x) for x in val]
        return "\n".join(f"- {p}" if not p.startswith("-") else p for p in parts if p)
    if isinstance(val, dict):
        lines = []
        for k, v in val.items():
            s = _str_or_join(v)
            if s:
                lines.append(f"**{k}**: {s}")
        return "\n".join(lines)
    return str(val).strip()


def _extract_readable_sections(kind: str, payload: dict[str, Any]) -> list[dict[str, str]]:
    """Map heterogeneous stage payloads into clean human-readable sections."""
    sections: list[dict[str, str]] = []
    used: set[str] = {"title", "design_contract"}
    mapping = (
        ("研究问题与文献空白 (Gap & Problem)", ("literature_gap", "gap", "problem_statement", "motivation", "objective")),
        ("核心科学假说与机制 (Hypothesis & Mechanism)", ("hypothesis", "mechanism", "core_idea", "claim", "thesis")),
        ("预测与可证伪判据 (Prediction & Falsifier)", ("prediction", "supporting_result", "falsifier", "falsifying_result", "decision_rule")),
        ("方法与架构设计 (Methodology & Protocol)", ("approach", "method", "architecture", "protocol", "steps", "procedure", "design_summary")),
        ("最小实验与对照臂 (Minimal Experiment & Controls)", ("minimal_test", "experiments", "experimental_setup", "baselines", "controls", "ablations", "arms")),
        ("决定性指标与统计检验 (Metrics & Evaluation)", ("decisive_metric", "metrics", "primary_metric", "evaluation", "measurements", "datasets")),
        ("已知边界、风险与资源前置条件 (Limitations & Prerequisites)", ("limitations", "risks", "assumptions", "unknown_dependencies", "resource_requirements", "verification_prerequisites")),
    )
    for label, keys in mapping:
        chunks = []
        for k in keys:
            if k in payload and payload[k] not in (None, "", [], {}):
                used.add(k)
                txt = _str_or_join(payload[k])
                if txt:
                    chunks.append(txt)
        if chunks:
            sections.append({"heading": label, "body": "\n\n".join(chunks)})

    skip = used | {"rq_ids", "rq_coverage", "evidence_ids", "source_refs", "schema_version", "version_id", "artifact_id"}
    extra_lines = []
    for k, v in payload.items():
        if k in skip or k.endswith(("_sha256", "_hash", "_id")) or v in (None, "", [], {}):
            continue
        txt = _str_or_join(v)
        if txt:
            extra_lines.append(f"### {k}\n{txt}")
    if extra_lines:
        sections.append({"heading": "补充结构化规格 (Additional Specifications)", "body": "\n\n".join(extra_lines)})
    return sections


def _active_chain(research: dict[str, Any], state_snap: dict[str, Any]) -> dict[str, dict[str, Any] | None]:
    all_versions = research.get("artifacts") or []
    by_id = {v["version_id"]: v for v in all_versions}
    tree = (state_snap.get("policy") or {}).get("research_tree") or {}
    chain: dict[str, dict[str, Any] | None] = {k: None for k in STAGE_ORDER}
    if tree.get("enabled") and tree.get("active_version_ids"):
        for vid in tree["active_version_ids"]:
            v = by_id.get(vid)
            if v and v["kind"] in chain:
                chain[v["kind"]] = v
    if not any(chain.values()):
        selected_id = (research.get("current_selection") or {}).get("version_id")
        focus_id = ((state_snap.get("policy") or {}).get("focus") or {}).get("version_id")
        idea = by_id.get(selected_id) if selected_id in by_id else next((v for v in reversed(all_versions) if v["kind"] == "idea"), None)
        chain["idea"] = idea
        for kind, parent_kind in (("method", "idea"), ("proposal", "method"), ("experiment_plan", "proposal")):
            parent = chain[parent_kind]
            cands = [
                v for v in all_versions
                if v["kind"] == kind and (not parent or any(d["version_id"] == parent["version_id"] for d in v.get("dependencies", [])))
            ]
            focused = next((v for v in cands if v["version_id"] == focus_id), None)
            chain[kind] = focused or (cands[-1] if cands else None)
    return chain


@scoped_read
def build_reader_bundle(conn, *, run_id: str, state_snap: dict[str, Any]) -> dict[str, Any]:
    """Build a single-shot hydrated reader bundle with provenance quotes, Markdown report, and downstream contract."""
    service = ResearchService(conn)
    research = service.snapshot()
    contract = research.get("topic_contract")
    chain_map = _active_chain(research, state_snap)

    legacy_proposal = None
    if not any(chain_map.values()) and has_table(conn, "p3_proposals"):
        p_row = row(conn, "SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        if p_row:
            legacy_proposal = {
                "proposal_id": p_row["proposal_id"],
                "title": p_row["title"],
                "status": p_row["status"],
                "content": json.loads(p_row["content_json"]) if p_row.get("content_json") else {},
            }

    cited_eids: set[str] = set()
    hydrated_chain: dict[str, Any] = {}
    for kind in STAGE_ORDER:
        ver = chain_map.get(kind)
        if not ver:
            hydrated_chain[kind] = None
            continue
        eids = [e["evidence_id"] for e in ver.get("evidence", []) if isinstance(e, dict) and e.get("evidence_id")]
        cited_eids.update(eids)
        elig = ver.get("eligibility") or service.eligibility(ver["version_id"])
        hydrated_chain[kind] = {
            "version_id": ver["version_id"],
            "artifact_id": ver["artifact_id"],
            "kind": kind,
            "label": STAGE_LABELS[kind],
            "revision_number": ver.get("revision_number", 1),
            "created_at": ver.get("created_at"),
            "title": ver["payload"].get("title") or ver["payload"].get("objective") or STAGE_LABELS[kind],
            "qualification": elig.get("qualification", "pending"),
            "review_completed": bool(elig.get("review_completed")),
            "blocking_reasons": elig.get("blocking_reasons") or [],
            "carried_limits": elig.get("carried_limits") or [],
            **({"panel_degradation": elig["panel_degradation"]} if elig.get("panel_degradation") else {}),
            **({"panel_resilience": elig["panel_resilience"]} if elig.get("panel_resilience") else {}),
            "evidence_ids": eids,
            "sections": _extract_readable_sections(kind, ver["payload"]),
            "raw_payload": ver["payload"],
        }

    evidence_map: dict[str, dict[str, Any]] = {}
    if has_table(conn, "evidence") and has_table(conn, "papers"):
        ev_rows = rows(
            conn,
            "SELECT e.evidence_id,e.paper_id,e.section_id,e.kind,e.claim,e.quote,e.status,e.review_status,p.title AS paper_title "
            "FROM evidence e LEFT JOIN papers p ON p.paper_id=e.paper_id "
            "WHERE e.status='admitted' ORDER BY e.rowid DESC LIMIT 80",
        )
        prefix_url = "/api/runs/" + quote(run_id, safe="")
        for er in ev_rows:
            eid = er["evidence_id"]
            if eid in cited_eids or len(evidence_map) < 40:
                evidence_map[eid] = {
                    "evidence_id": eid,
                    "paper_id": er["paper_id"],
                    "paper_title": er["paper_title"] or er["paper_id"],
                    "section_id": er["section_id"],
                    "claim": er["claim"],
                    "quote": er["quote"],
                    "status": er["review_status"] or er["status"],
                    "content_url": f"{prefix_url}/sources/{quote(str(er['paper_id']), safe='')}/content" if er["paper_id"] else None,
                }

    paper_count = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0] if has_table(conn, "papers") else 0
    admitted_ev_count = conn.execute("SELECT COUNT(*) FROM evidence WHERE status='admitted'").fetchone()[0] if has_table(conn, "evidence") else 0
    policy_run_row = row(conn, "SELECT * FROM policy_runs ORDER BY rowid DESC LIMIT 1") if has_table(conn, "policy_runs") else None
    policy_status = (policy_run_row or {}).get("status")
    tree_status = ((state_snap.get("policy") or {}).get("research_tree") or {}).get("status")
    is_delivered = policy_status in ("plan_delivered", "plan_reviewed") or tree_status in ("plan_delivered", "plan_reviewed")

    stages_bar = [
        {
            "id": "evidence",
            "label": STAGE_LABELS["evidence"],
            "state": "done" if admitted_ev_count > 0 else ("active" if paper_count > 0 else "pending"),
            "qualification": f"{paper_count} 篇文献 · {admitted_ev_count} 条证据",
            "version_id": None,
        }
    ]
    has_review_complete: set[str] = set()
    if has_table(conn, "research_review_bundles") and has_table(conn, "research_review_attempts"):
        for rrow in rows(
            conn,
            "SELECT DISTINCT json_extract(b.binding_json,'$.target_version_id') AS vid "
            "FROM research_review_bundles b JOIN research_review_attempts a ON a.bundle_id=b.bundle_id "
            "WHERE a.status='complete'",
        ):
            if rrow.get("vid"):
                has_review_complete.add(str(rrow["vid"]))

    highest_idx = max((i for i, k in enumerate(STAGE_ORDER) if hydrated_chain.get(k)), default=-1)
    for idx, kind in enumerate(STAGE_ORDER):
        item = hydrated_chain.get(kind)
        if item:
            qual = item["qualification"]
            reviewed_or_advanced = (
                qual == "eligible"
                or item["review_completed"]
                or item["version_id"] in has_review_complete
                or idx < highest_idx
                or is_delivered
            )
            effective_done = qual == "eligible" or (is_delivered and qual in ("stale", "eligible", "undetermined")) or idx < highest_idx or (item["version_id"] in has_review_complete and not item.get("blocking_reasons"))
            display_qual = (
                "已交付" if (is_delivered and kind == "experiment_plan")
                else ("已通过" if effective_done else ("已评审" if reviewed_or_advanced else "待评审"))
            )
            st = "done" if effective_done else ("active" if reviewed_or_advanced else "reviewing")
            stages_bar.append({
                "id": kind,
                "label": STAGE_LABELS[kind],
                "state": st,
                "qualification": display_qual,
                "raw_qualification": qual,
                "title": item["title"],
                "version_id": item["version_id"],
            })
        elif kind == "proposal" and legacy_proposal:
            stages_bar.append({
                "id": kind,
                "label": STAGE_LABELS[kind],
                "state": "done",
                "qualification": legacy_proposal["status"],
                "title": legacy_proposal["title"],
                "version_id": None,
            })
        else:
            stages_bar.append({
                "id": kind,
                "label": STAGE_LABELS[kind],
                "state": "pending",
                "qualification": "待生成",
                "title": None,
                "version_id": None,
            })

    recent_activity: list[dict[str, Any]] = []
    if has_table(conn, "policy_steps"):
        for s_row in rows(conn, "SELECT step_id,action,role,status,error,created_at FROM policy_steps ORDER BY rowid DESC LIMIT 12"):
            recent_activity.append({
                "id": s_row["step_id"],
                "action": s_row["action"],
                "role": s_row["role"],
                "status": s_row["status"],
                "error": s_row["error"],
                "created_at": s_row["created_at"],
            })

    from .server import Workspace as _Workspace
    execs = (state_snap.get("runtime") or {}).get("executions") or []
    running_exec = next((e for e in execs if e.get("status") in ("running", "queued", "draining")), None)
    highest_kind = next((k for k in reversed(STAGE_ORDER) if hydrated_chain.get(k)), None)
    last_act = recent_activity[0] if recent_activity else None
    primary_model_row = (
        row(conn, "SELECT model FROM calls WHERE kind IN ('policy_selection','policy_author_idea','policy_author_proposal','policy_author_experiment_plan','policy') ORDER BY rowid DESC LIMIT 1")
        if has_table(conn, "calls") else None
    )
    if not primary_model_row and has_table(conn, "calls"):
        primary_model_row = row(conn, "SELECT model FROM calls ORDER BY rowid DESC LIMIT 1")
    step_count_row = row(conn, "SELECT COUNT(*) n FROM policy_steps") if has_table(conn, "policy_steps") else None
    step_count = int(step_count_row["n"]) if step_count_row else 0
    if running_exec:
        delivery_state = "running"
        delivery_label = "研究中"
    elif is_delivered:
        delivery_state = "delivered"
        delivery_label = "完整方案已交付"
    elif policy_status in ("paused", "waiting_reconciliation", "stopped", "failed"):
        delivery_state = "paused"
        delivery_label = "已暂停（保留阶段成果）"
    elif highest_kind:
        delivery_state = "in_progress"
        delivery_label = f"已生成 {STAGE_LABELS.get(highest_kind, highest_kind)}"
    else:
        delivery_state = "draft"
        delivery_label = "待启动研究"
    delivery_summary = {
        "status": delivery_state,
        "label": delivery_label,
        "note": _Workspace._friendly_status_note("running" if running_exec else policy_status, last_act, highest_kind),
        "policy_status": policy_status,
        "tree_status": tree_status,
        "highest_stage": highest_kind,
        "paper_count": int(paper_count),
        "evidence_count": int(admitted_ev_count),
        "step_count": step_count,
        "primary_model": (primary_model_row or {}).get("model"),
        "last_error": (last_act or {}).get("error"),
    }

    topic_title = (
        ((contract or {}).get("payload") or {}).get("topic")
        or (legacy_proposal or {}).get("title")
        or run_id
    )
    md_lines = [
        f"# {topic_title}",
        "",
        f"- **工作区 ID**: `{run_id}` | **研究轮次**: `{state_snap.get('round_id') or 'default'}`",
        f"- **入库文献与证据**: `{paper_count}` 篇论文 · `{admitted_ev_count}` 条核验原子证据",
        "",
    ]
    if contract and contract.get("payload"):
        cp = contract["payload"]
        rqs = cp.get("questions") or [
            {"rq_id": rid, "question": q}
            for rid, q in zip(cp.get("rq_ids", []), cp.get("research_questions", []))
        ]
        if rqs:
            md_lines.append("## 研究问题与范围契约 (Topic Contract)")
            for q in rqs:
                md_lines.append(f"- **`{q.get('rq_id', 'RQ')}`**: {q.get('question', '')}")
            md_lines.append("")
    for kind in reversed(STAGE_ORDER):
        item = hydrated_chain.get(kind)
        if not item:
            continue
        md_lines.append(f"## {item['label']}：{item['title']}")
        md_lines.append(f"> 版本 `{item['version_id'][:16]}` (Rev {item['revision_number']}) · 资格状态：`{item['qualification']}`")
        if item.get("panel_degradation"):
            pd = item["panel_degradation"]
            md_lines.append(
                f"> **评审面板降级披露 (`{pd.get('protocol', 'panel-resilience/v1')}`)**: "
                f"已完成 `{pd.get('completed_reviewers')}/{pd.get('required_reviewers')}` 席位，不可用席位已永久记录于 `carried_limits`。"
            )
        md_lines.append("")
        for sec in item["sections"]:
            md_lines.append(f"### {sec['heading']}")
            md_lines.append(sec["body"])
            md_lines.append("")
        if item["evidence_ids"]:
            md_lines.append("### 绑定溯源证据 (Provenance Citations)")
            for eid in item["evidence_ids"]:
                ev = evidence_map.get(eid)
                if ev:
                    md_lines.append(f"- **`[{eid[:12]}]`** *{ev['paper_title']}*: {ev['claim']}")
                else:
                    md_lines.append(f"- **`[{eid}]`**")
            md_lines.append("")
    if legacy_proposal and not any(hydrated_chain.values()):
        md_lines.append(f"## 历史研究提案：{legacy_proposal['title']}")
        md_lines.append(_str_or_join(legacy_proposal["content"]))
        md_lines.append("")

    highest = hydrated_chain.get("experiment_plan") or hydrated_chain.get("proposal") or hydrated_chain.get("method") or hydrated_chain.get("idea")
    if highest:
        from ..experiments.downstream_handoff import build_handoff
        downstream_contract = build_handoff(conn, run_id=run_id, target_version_id=highest["version_id"])
    else:
        downstream_contract = {
            "schema_version": "edara.downstream-experiment-handoff/v1",
            "run_id": run_id,
            "round_id": state_snap.get("round_id"),
            "topic": topic_title,
            "source_stage": None,
            "source_version_id": None,
            "qualification": None,
            "empirically_validated": False,
            "payload": legacy_proposal["content"] if legacy_proposal else {},
            "carried_limits": [],
            "cited_evidence": [],
        }

    return {
        "schema_version": "edara.reader-bundle/v1",
        "run_id": run_id,
        "round_id": state_snap.get("round_id"),
        "historical": bool(state_snap.get("historical")),
        "topic_title": topic_title,
        "topic_contract": contract,
        "delivery_summary": delivery_summary,
        "stages": stages_bar,
        "chain": hydrated_chain,
        "legacy_proposal": legacy_proposal,
        "evidence_map": evidence_map,
        "recent_activity": recent_activity,
        "markdown_report": "\n".join(md_lines).strip() + "\n",
        "downstream_contract": downstream_contract,
        "runtime": state_snap.get("runtime"),
        "budget": state_snap.get("budget"),
    }


def _workspace_is_readonly(workspace) -> bool:
    checker = getattr(workspace, "is_readonly", None)
    if callable(checker):
        return bool(checker())
    return bool(getattr(workspace, "read_only", False) or is_readonly_workspace(workspace.path))


def _sidecar_mtime_ns(
    workspace_path: Path,
    *,
    cache_root: Path | None = None,
    read_only: bool = False,
) -> int:
    from .human_dossier import dossier_cache_dir

    dirs: list[Path] = []
    if cache_root is not None:
        dirs.append(dossier_cache_dir(workspace_path, cache_root=cache_root))
    if read_only or is_readonly_workspace(workspace_path):
        dirs.append(dossier_cache_dir(workspace_path, cache_root=None, read_only=True))
    dirs.append(workspace_path / "deliveries")
    latest = 0
    for directory in dirs:
        if not directory.is_dir():
            continue
        for p in directory.glob("human-dossier-*.json"):
            try:
                st = p.stat().st_mtime_ns
                if st > latest:
                    latest = st
            except OSError:
                continue
    return latest


def get_cached_reader_bundle(workspace, run_id: str, selected_round: str | None = None) -> dict[str, Any]:
    """Thread-safe reader-bundle builder reusing Workspace's shared workbench snapshot cache."""
    from .workbench_api import get_cached_workbench_snapshot

    lock = getattr(workspace, "_cache_lock", None)
    if lock is not None:
        lock.acquire()
    try:
        fp = workspace.db_fingerprint()
        execs = workspace._cached_active_running()
        ttl_bucket = int(time.monotonic() / 0.8) if execs else 0
        cache_key = (fp, selected_round, ttl_bucket)
        cached_entry = getattr(workspace, "_reader_cache", None)
        if fp[1] > 0 and cached_entry and cached_entry[0] == cache_key:
            return copy.deepcopy(cached_entry[1])
        snap = get_cached_workbench_snapshot(
            workspace,
            view="current",
            review_configured=False,
            selected_round=selected_round,
        )
        with _read_service(workspace) as service:
            fp = workspace.db_fingerprint(service.conn)
            cache_key = (fp, selected_round, ttl_bucket)
            bundle = build_reader_bundle(service.conn, run_id=run_id, state_snap=snap)
            workspace._reader_cache = (cache_key, copy.deepcopy(bundle))
            return bundle
    finally:
        if lock is not None:
            lock.release()


def get_cached_human_dossier(
    workspace,
    run_id: str,
    selected_round: str | None = None,
    *,
    cache_root: Path | None = None,
) -> dict[str, Any]:
    """Thread-safe human-dossier assembler reusing shared snapshot cache + in-memory dossier cache."""
    from .human_dossier import assemble_canonical_dossier
    from .workbench_api import get_cached_workbench_snapshot

    effective_cache_root = cache_root if cache_root is not None else getattr(workspace, "translation_cache_root", None)
    read_only = _workspace_is_readonly(workspace)
    lock = getattr(workspace, "_cache_lock", None)
    if lock is not None:
        lock.acquire()
    try:
        fp = workspace.db_fingerprint()
        sidecar_mtime = _sidecar_mtime_ns(workspace.path, cache_root=effective_cache_root, read_only=read_only)
        execs = workspace._cached_active_running()
        ttl_bucket = int(time.monotonic() / 0.8) if execs else 0
        cache_key = (fp, selected_round, sidecar_mtime, ttl_bucket)
        dossier_cache = getattr(workspace, "_dossier_cache", None)
        if fp[1] > 0 and dossier_cache is not None and cache_key in dossier_cache:
            return copy.deepcopy(dossier_cache[cache_key])
        snap = get_cached_workbench_snapshot(
            workspace,
            view="current",
            review_configured=False,
            selected_round=selected_round,
        )
        with _read_service(workspace) as service:
            fp = workspace.db_fingerprint(service.conn)
            cache_key = (
                fp,
                selected_round,
                _sidecar_mtime_ns(workspace.path, cache_root=effective_cache_root, read_only=read_only),
                ttl_bucket,
            )
            dossier = assemble_canonical_dossier(
                service.conn,
                run_id=run_id,
                state_snap=snap,
                workspace_path=workspace.path,
                cache_root=effective_cache_root,
                read_only=read_only,
            )
            if dossier_cache is not None:
                if len(dossier_cache) > 8:
                    dossier_cache.clear()
                dossier_cache[cache_key] = copy.deepcopy(dossier)
            return dossier
    finally:
        if lock is not None:
            lock.release()


def register_reader_and_quickstart_routes(app, registry: dict[str, Any], get_workspace):
    from .human_dossier import translation_cache_root

    store = app.state.profile_store
    data_root: Path | None = app.state.data_root
    topic_root = data_root / "topics" if data_root is not None else None
    cache_root = getattr(app.state, "translation_cache_root", None) or translation_cache_root(data_root)

    @app.get("/api/runs/{run_id}/reader-bundle")
    def reader_bundle(run_id: str):
        workspace = get_workspace(run_id)
        selected_round = read_round_selector.get()
        return get_cached_reader_bundle(workspace, run_id, selected_round=selected_round)

    @app.get("/api/runs/{run_id}/human-dossier")
    def human_dossier_get(
        run_id: str,
        lang: Literal["bilingual", "zh", "en"] = Query(default="bilingual"),
        format: Literal["json", "markdown", "html"] = Query(default="json"),
    ):
        from .human_dossier import (
            render_dossier_html,
            render_dossier_markdown,
        )

        workspace = get_workspace(run_id)
        selected_round = read_round_selector.get()
        dossier = get_cached_human_dossier(workspace, run_id, selected_round=selected_round, cache_root=cache_root)
        if format == "markdown":
            return PlainTextResponse(
                render_dossier_markdown(dossier, lang=lang),
                media_type="text/markdown; charset=utf-8",
            )
        if format == "html":
            return HTMLResponse(render_dossier_html(dossier, lang=lang))
        return dossier

    @app.post("/api/runs/{run_id}/human-dossier/translate")
    def human_dossier_translate(run_id: str, req: HumanDossierTranslateRequest | None = None):
        from .human_dossier import (
            default_translation_profile,
            translate_dossier_blocks,
        )

        workspace = get_workspace(run_id)
        force = bool(req.force) if req else False
        selected_round = read_round_selector.get()
        dossier = get_cached_human_dossier(workspace, run_id, selected_round=selected_round, cache_root=cache_root)
        if not force and (dossier.get("translation") or {}).get("available") and (dossier.get("alignment_audit") or {}).get("passed"):
            return dossier
        profile = default_translation_profile()
        if profile is None and store.writable:
            for m in store.list_models():
                payload = m.get("payload") or {}
                cenv = str(payload.get("credential_env") or "")
                if payload.get("base_url") and payload.get("model") and (not cenv or os.environ.get(cenv, "").strip()):
                    profile = {
                        "model": payload["model"],
                        "base_url": payload["base_url"],
                        "credential_env": cenv,
                        "parameters": {"temperature": 0, "max_tokens": 16384, "thinking": {"type": "disabled"}},
                    }
                    break
        if profile is None:
            raise HTTPException(
                422,
                {
                    "code": "translation_model_unavailable",
                    "message": "未检测到可用翻译模型密钥（需 DASHSCOPE_API_KEY / AUTODL_API_KEY / OPENAI_API_KEY 之一）",
                },
            )
        try:
            translated = translate_dossier_blocks(
                dossier,
                profile=profile,
                workspace_path=workspace.path,
                cache_root=cache_root,
                read_only=_workspace_is_readonly(workspace),
            )
            lock = getattr(workspace, "_cache_lock", None)
            if lock is not None:
                with lock:
                    if hasattr(workspace, "_dossier_cache"):
                        workspace._dossier_cache.clear()
                    workspace._summary_cache = None
            return translated
        except Exception as error:
            raise HTTPException(
                502,
                {"code": "translation_failed", "message": f"中文 1:1 对照翻译失败: {error}"},
            ) from error

    @app.get("/api/events/{run_id}")
    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request, once: bool = Query(default=False)):
        workspace = get_workspace(run_id)

        async def event_generator():
            last_fp = None
            ticks = 0
            while ticks < 30:
                if await request.is_disconnected():
                    return
                try:
                    fp = workspace.db_fingerprint()
                except Exception:
                    break
                if fp != last_fp:
                    last_fp = fp
                    summary = workspace.summary()
                    payload = json.dumps(
                        {
                            "run_id": run_id,
                            "fingerprint": [str(x) for x in fp],
                            "proposal_status": summary.get("proposal_status"),
                            "cost_microusd": summary.get("cost_microusd"),
                            "counts": summary.get("counts"),
                            "ts": time.time(),
                        },
                        ensure_ascii=False,
                    )
                    yield f"event: state\ndata: {payload}\n\n"
                    if once:
                        return
                else:
                    ticks += 1
                    if ticks % 12 == 0:
                        yield ": heartbeat\n\n"
                await asyncio.sleep(0.4)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/runs/{run_id}/downstream-handoff")
    def downstream_handoff_get(run_id: str, target_version: str | None = Query(default=None)):
        workspace = get_workspace(run_id)
        from ..experiments.downstream_handoff import build_handoff
        with _read_service(workspace) as service:
            try:
                return build_handoff(service.conn, run_id=workspace.path.name, target_version_id=target_version)
            except FrameworkError as error:
                raise _http_error(error) from error

    @app.post("/api/runs/{run_id}/downstream-feedback")
    def downstream_feedback_post(run_id: str, req: DownstreamFeedbackHTTPRequest):
        workspace = get_workspace(run_id)
        if _workspace_is_readonly(workspace):
            raise HTTPException(409, detail="Workspace is read-only")
        from ..experiments.downstream_handoff import ingest_downstream_feedback
        from ..p1a.db import Database
        from ..execution.service import RuntimeService, TERMINAL
        from ..execution.context import execution_scope
        from ..policy import research_rounds

        db = Database(workspace.db_path)
        try:
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            round_id = research_rounds.active_id(db.conn)
            cmd = {
                "kind": "research_response",
                "subkind": "downstream_result_feedback",
                "target_version_id": req.feedback.get("target_version_id"),
                "handoff_sha256": req.feedback.get("handoff_sha256"),
            }
            exec_rec = runtime.submit(
                cmd,
                idempotency_key=f"http:{req.idempotency_key}",
                source="human",
                actor=req.actor,
                budget_microusd=0,
                config={"mode": "local", **({"round_id": round_id} if round_id else {})},
            )
            if exec_rec["status"] in TERMINAL and exec_rec.get("result"):
                return exec_rec["result"]
            with execution_scope(db, kind="research_response", execution_id=exec_rec["execution_id"]):
                res = ingest_downstream_feedback(db.conn, req.feedback, idempotency_key=req.idempotency_key, actor=req.actor)
                runtime.finish(exec_rec["execution_id"], result=res)
                return res
        except FrameworkError as error:
            raise _http_error(error) from error
        finally:
            db.close()

    @app.get("/api/quick-setup/presets")
    def quick_setup_presets():
        env_keys = ("DASHSCOPE_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "AUTODL_API_KEY")
        env_status = {k: bool(os.environ.get(k, "").strip()) for k in env_keys}
        exec_profiles = []
        if store.writable:
            try:
                exec_profiles = [
                    {
                        "profile_id": p["profile_id"],
                        "version_id": p["version_id"],
                        "mode": p["payload"].get("mode"),
                        "ready": bool((p.get("validation") or {}).get("ready")),
                    }
                    for p in store.list_executions()
                    if p.get("current") is not False
                ]
            except Exception:
                exec_profiles = []
        return {
            "writable": bool(store.writable),
            "can_create_topic": topic_root is not None,
            "env_configured": env_status,
            "presets": list(QUICK_PRESETS),
            "existing_execution_profiles": exec_profiles,
        }

    @app.post("/api/quick-setup/apply")
    def quick_setup_apply(req: QuickSetupApplyRequest):
        if not store.writable:
            raise HTTPException(422, {"code": "data_root_required", "message": "需要可写 --data-root 才能保存一键配置"})
        preset = next((p for p in QUICK_PRESETS if p["preset_id"] == req.preset_id), None)
        if not preset:
            raise HTTPException(404, {"code": "unknown_preset", "message": f"未知预设模板: {req.preset_id}"})

        cred_env = (req.credential_env or preset["credential_env"] or "").strip()
        if req.session_api_key and req.session_api_key.strip() and cred_env:
            # Session-only in-memory environment injection: NEVER persisted to disk or ProfileStore!
            os.environ[cred_env] = req.session_api_key.strip()

        existing_models = {m["profile_id"]: m for m in store.list_models() if m.get("current") is not False}
        existing_execs = {e["profile_id"]: e for e in store.list_executions() if e.get("current") is not False}

        if preset["mode"] == "fake":
            exec_payload = {
                "mode": "fake",
                "roles": {},
                "settings": {"supplement_source": "arxiv", "min_papers": 3, "max_papers": 10},
                "evidence_search_policy": "idea-first-evidence/v3",
                "authorization_scope": "research_plan",
                "research_tree": {"protocol": "priority-dfs/v1", "completion_target": req.completion_target},
                **(
                    {
                        "final_plan_review_required": True,
                        "plan_closeout_policy": "budget-reserve/v1",
                    }
                    if req.completion_target == "plan_delivered"
                    else {}
                ),
            }
            prev = existing_execs.get(req.profile_name)
            saved_exec = store.save_execution(
                req.profile_name,
                exec_payload,
                expected_version=(prev or {}).get("version_id"),
                idempotency_key=f"{req.idempotency_key}:exec",
            )
            return {"status": "ok", "mode": "fake", "execution_profile": saved_exec}

        def _build_model_payload(
            profile_id: str,
            spec: dict[str, Any],
            model_name: str,
            family: str,
            parameters: dict[str, Any],
        ) -> dict[str, Any]:
            base_url = (req.custom_base_url or spec["base_url"]).strip()
            model_cred_env = (req.credential_env.strip() if req.credential_env and req.credential_env.strip() else (spec.get("credential_env") or cred_env))
            thinking_enabled = (parameters.get("thinking") or {}).get("type") == "enabled" or bool(parameters.get("reasoning_effort"))
            payload: dict[str, Any] = {
                "profile_id": profile_id,
                "account_id": spec["account_id"],
                "rate_group": spec["rate_group"],
                "base_url": base_url,
                "model": model_name.strip(),
                "credential_env": model_cred_env,
                "model_family": family,
                "context_window": spec["context_window"],
                "max_output_tokens": spec["max_output_tokens"],
                "context_margin": 4096,
                "capability_source": "workbench-preset/v2",
                "capability_verified": True,
                "capability_basis": "endpoint",
                "pricing": {
                    "version": "preset-2026-11",
                    "input_microusd_per_million": spec["input_microusd"],
                    "output_microusd_per_million": spec["output_microusd"],
                    "cached_input_microusd_per_million": spec.get("cached_input_microusd", spec["input_microusd"] // 2),
                    "source_url": base_url,
                    "checked_on": "2026-11-23",
                    "verified": True,
                },
                "parameters": dict(parameters),
                "structured_output": {
                    "mode": "json_object",
                    "endpoint": base_url.rstrip("/") + "/chat/completions",
                    "evidence": "workbench-preset/v2",
                    "verified": True,
                },
            }
            if thinking_enabled:
                payload["reasoning_in_output"] = True
            return payload

        models_list = list(preset["models"])
        if req.primary_model_choice and models_list:
            chosen_idx = next(
                (i for i, m in enumerate(models_list) if m.get("model_family") == req.primary_model_choice),
                None,
            )
            if chosen_idx is not None:
                chosen_spec = models_list[chosen_idx]
                others = [m for i, m in enumerate(models_list) if i != chosen_idx]
                if req.primary_model_choice == "qwen":
                    others.sort(key=lambda m: (0 if m.get("model_family") == "glm" else (1 if m.get("model_family") == "deepseek" else 2)))
                elif req.primary_model_choice == "glm":
                    others.sort(key=lambda m: (0 if m.get("model_family") == "qwen" else (1 if m.get("model_family") == "deepseek" else 2)))
                models_list = [chosen_spec, *others]

        saved_model_versions: list[str] = []
        saved_deep_versions: list[str | None] = []
        policy_version: str | None = None
        fast_author_version: str | None = None
        for idx, m_spec in enumerate(models_list):
            p_id = f"{m_spec['slug']}-primary" if (idx == 0 and m_spec.get("primary_parameters")) else m_spec["slug"]
            model_name = (
                (req.custom_primary_model if idx == 0 else (req.custom_reviewer_model if idx == 1 else None))
                or m_spec["model"]
            )
            family = m_spec["model_family"] if idx > 0 or not req.custom_primary_model else f"primary-{idx}"
            params = dict((m_spec.get("primary_parameters") if idx == 0 and m_spec.get("primary_parameters") else m_spec.get("parameters")) or {})
            m_payload = _build_model_payload(p_id, m_spec, model_name, family, params)
            prev_m = existing_models.get(p_id)
            res_m = store.save_model(
                p_id,
                m_payload,
                expected_version=(prev_m or {}).get("version_id"),
                idempotency_key=f"{req.idempotency_key}:m:{idx}",
            )
            saved_model_versions.append(res_m["version_id"])

            deep_ver: str | None = None
            deep_params_src = (
                m_spec.get("reviewer_parameters")
                if (idx > 0 and m_spec.get("reviewer_parameters"))
                else m_spec.get("deep_parameters")
            )
            if deep_params_src:
                deep_id = f"{m_spec['slug']}-rev" if (idx > 0 and m_spec.get("reviewer_parameters")) else f"{m_spec['slug']}-deep"
                deep_payload = _build_model_payload(
                    deep_id, m_spec, model_name, family, dict(deep_params_src)
                )
                prev_deep = existing_models.get(deep_id)
                res_deep = store.save_model(
                    deep_id,
                    deep_payload,
                    expected_version=(prev_deep or {}).get("version_id"),
                    idempotency_key=f"{req.idempotency_key}:m:{idx}:deep",
                )
                deep_ver = res_deep["version_id"]
            saved_deep_versions.append(deep_ver)

            if idx == 0 and m_spec.get("policy_parameters"):
                pol_id = f"{m_spec['slug']}-policy"
                pol_payload = _build_model_payload(
                    pol_id, m_spec, model_name, family, dict(m_spec["policy_parameters"])
                )
                prev_pol = existing_models.get(pol_id)
                res_pol = store.save_model(
                    pol_id,
                    pol_payload,
                    expected_version=(prev_pol or {}).get("version_id"),
                    idempotency_key=f"{req.idempotency_key}:m:policy",
                )
                policy_version = res_pol["version_id"]
            if idx == 0 and m_spec.get("fast_parameters"):
                fast_id = f"{m_spec['slug']}-fast"
                fast_payload = _build_model_payload(
                    fast_id, m_spec, model_name, family, dict(m_spec["fast_parameters"])
                )
                prev_fast = existing_models.get(fast_id)
                res_fast = store.save_model(
                    fast_id,
                    fast_payload,
                    expected_version=(prev_fast or {}).get("version_id"),
                    idempotency_key=f"{req.idempotency_key}:m:fast",
                )
                fast_author_version = res_fast["version_id"]

        primary_v = saved_model_versions[0]
        primary_deep_v = saved_deep_versions[0] or primary_v
        primary_fast_v = fast_author_version or primary_v
        policy_v = policy_version or primary_v

        reviewer_base_versions = saved_model_versions[1:] or [primary_v]
        reviewer_deep_versions = [
            (saved_deep_versions[i + 1] or v) for i, v in enumerate(saved_model_versions[1:])
        ] or [primary_deep_v]
        rev_v = reviewer_base_versions[0]
        rev_deep_v = reviewer_deep_versions[0]

        if len(reviewer_deep_versions) >= 3:
            panel_versions = reviewer_deep_versions[:3]
        else:
            last_spec = models_list[-1]
            rev_panel_params = dict(last_spec.get("deep_parameters") or last_spec.get("parameters") or {})
            rev3_id = f"{last_spec['slug']}-slot3"
            prev_r3 = existing_models.get(rev3_id)
            slot3_params = dict(rev_panel_params)
            slot3_params["temperature"] = 0.1 if slot3_params.get("temperature", 0) == 0 else slot3_params["temperature"]
            r3_payload = _build_model_payload(
                rev3_id,
                last_spec,
                (req.custom_reviewer_model if len(reviewer_deep_versions) == 1 else None) or last_spec["model"],
                last_spec["model_family"] + "-ind",
                slot3_params,
            )
            res_r3 = store.save_model(
                rev3_id,
                r3_payload,
                expected_version=(prev_r3 or {}).get("version_id"),
                idempotency_key=f"{req.idempotency_key}:m:slot3",
            )
            if len(reviewer_deep_versions) == 2:
                panel_versions = [reviewer_deep_versions[0], reviewer_deep_versions[1], res_r3["version_id"]]
            else:
                rev2_id = f"{last_spec['slug']}-slot2"
                prev_r2 = existing_models.get(rev2_id)
                r2_payload = _build_model_payload(
                    rev2_id,
                    last_spec,
                    req.custom_reviewer_model or last_spec["model"],
                    last_spec["model_family"] + "-rev2",
                    dict(rev_panel_params),
                )
                res_r2 = store.save_model(
                    rev2_id,
                    r2_payload,
                    expected_version=(prev_r2 or {}).get("version_id"),
                    idempotency_key=f"{req.idempotency_key}:m:slot2",
                )
                panel_versions = [rev_deep_v, res_r2["version_id"], res_r3["version_id"]]

        routine_eval_roles = {
            "audit_model_config",
            "p2_critic_model_config",
            "p3_reviewer_model_config",
            "p4b_judge_model_config",
        }
        deep_eval_roles = {
            "coverage_model_config",
            "review_arbiter_model_config",
        }
        low_author_roles = {
            "topic_model_config",
            "p2_model_config",
        }
        deep_author_roles = {
            "p3_editor_model_config",
            "experiment_plan_model_config",
        }
        fast_author_roles = {
            "supplement_admission_model_config",
            "p4b_generator_model_config",
        }
        roles_map: dict[str, Any] = {"policy_model_config": policy_v}
        for r in low_author_roles:
            roles_map[r] = primary_v
        for r in deep_author_roles:
            roles_map[r] = primary_deep_v
        for r in fast_author_roles:
            roles_map[r] = primary_fast_v
        for r in routine_eval_roles:
            roles_map[r] = rev_v
        for r in deep_eval_roles:
            roles_map[r] = rev_deep_v
        has_independent_comparator = len(preset["models"]) >= 2
        if has_independent_comparator:
            roles_map["portfolio_review_model_config"] = rev_deep_v
        roles_map["review_model_configs"] = panel_versions

        exec_payload = {
            "mode": "live",
            "roles": roles_map,
            "settings": {"supplement_source": "arxiv,openalex,crossref", "min_papers": 3, "max_papers": 10},
            "evidence_search_policy": "idea-first-evidence/v3",
            "authorization_scope": "research_plan",
            "wire_fallback_policy": "wire-channel-downgrade/v1",
            "output_adaptation_policy": "prose-format-adaptation/v1",
            "review_panel_resilience": "panel-resilience/v1",
            "research_tree": {"protocol": "priority-dfs/v1", "completion_target": req.completion_target},
            **(
                {
                    "idea_portfolio": {
                        "protocol": "candidate-comparison/v2",
                        "initial_candidates": 2,
                        "max_candidates": 3,
                        "repair_limit_per_lineage": 2,
                        "oversight_protocol": "research-design/v4",
                        "supervision_protocol": "bounded-design/v2",
                        "max_supplementary_papers": 10,
                    }
                }
                if has_independent_comparator
                else {}
            ),
            **(
                {
                    "final_plan_review_required": True,
                    "plan_closeout_policy": "budget-reserve/v1",
                }
                if req.completion_target == "plan_delivered"
                else {}
            ),
        }
        prev_e = existing_execs.get(req.profile_name)
        saved_exec = store.save_execution(
            req.profile_name,
            exec_payload,
            expected_version=(prev_e or {}).get("version_id"),
            idempotency_key=f"{req.idempotency_key}:exec",
        )
        return {
            "status": "ok",
            "mode": "live",
            "credential_configured": bool(cred_env and os.environ.get(cred_env, "").strip()),
            "execution_profile": saved_exec,
        }

    @app.post("/api/quick-start-topic", status_code=202)
    async def quick_start_topic(
        topic: str = Form(...),
        execution_profile_version: str = Form(...),
        budget_usd: float = Form(1.5),
        constraints: str = Form(""),
        exclusions: str = Form(""),
        auto_start: bool = Form(True),
        idempotency_key: str = Form(default=""),
        files: list[UploadFile] = File(default=[]),
    ):
        if topic_root is None:
            raise HTTPException(422, {"code": "data_root_required", "message": "需要可写 --data-root 才能创建并启动课题"})
        clean_topic = " ".join(topic.split())
        if len(clean_topic) < 3:
            raise HTTPException(400, {"code": "invalid_topic", "message": "研究主题至少需要 3 个字符"})
        try:
            resolved_cfg = store.resolve_execution(execution_profile_version, purpose="policy")
        except FrameworkError as error:
            raise _http_error(error) from error

        mode: Literal["fake", "live"] = "live" if resolved_cfg.get("mode") == "live" else "fake"
        budget_microusd = max(100_000, int(round(float(budget_usd) * 1_000_000))) if mode == "live" else 500_000
        idem = idempotency_key.strip() or ("quickstart-" + hashlib.sha256(f"{clean_topic}:{time.time_ns()}".encode()).hexdigest()[:16])
        user_constraints = tuple(x.strip() for x in constraints.splitlines() if x.strip())
        out_of_scope = tuple(x.strip() for x in exclusions.splitlines() if x.strip())

        topic_root.mkdir(parents=True, exist_ok=True)
        staged_tmp = Path(tempfile.mkdtemp(prefix="edara-qs-"))
        upload_paths: list[Path] = []
        for upload in files:
            name = Path(upload.filename or "paper.pdf").name
            if not name.lower().endswith(".pdf"):
                continue
            dst = staged_tmp / name
            dst.write_bytes(await upload.read())
            upload_paths.append(dst)

        from ..topic.service import slug as topic_slug
        from .server import Workspace
        ws_path = (topic_root / topic_slug(clean_topic)).resolve()
        if ws_path.exists():
            raise HTTPException(409, {"code": "topic_exists", "message": "同名课题已存在，请直接在左侧课题列表中切换或微调标题"})

        from ..p1a.db import Database
        workspace = Workspace(ws_path)
        registry[workspace.run_id] = workspace
        boot_ready = threading.Event()

        def _background_launch():
            import shutil as _shutil
            from ..policy.bootstrap import bootstrap
            from ..policy import research_rounds
            from ..execution.service import RuntimeService
            from ..execution.context import execution_scope
            from ..policy.science import PolicyScienceService
            from ..policy.materials import staged_documents

            try:
                planner_prof = resolved_cfg.get("topic_model_config") or resolved_cfg.get("policy_model_config")
                audit_prof = resolved_cfg.get("audit_model_config") or planner_prof
                ev_policy = resolved_cfg.get("evidence_search_policy") or "idea-first-evidence/v3"

                boot_kwargs: dict[str, Any] = {
                    "files": upload_paths,
                    "user_constraints": user_constraints,
                    "out_of_scope": out_of_scope,
                    "budget_microusd": budget_microusd,
                    "mode": mode,
                    "evidence_search_policy": ev_policy,
                    "require_supplementary_search": True,
                    "idempotency_key": f"{idem}:bootstrap",
                    **({"idea_portfolio": resolved_cfg["idea_portfolio"]} if resolved_cfg.get("idea_portfolio") else {}),
                }
                if mode == "live":
                    boot_kwargs["planner_profile"] = planner_prof
                    boot_kwargs["audit_profile"] = audit_prof
                else:
                    class _DemoPlannerAuditor:
                        def __init__(self, db_obj):
                            self.db = db_obj

                        def complete_json(self, system: str, user: str, **_kw: Any) -> dict[str, Any]:
                            if "verdict" in system and "approve|revise|reject" in system:
                                return {
                                    "verdict": "approve",
                                    "coverage": "Complete mechanism-neutral research contract.",
                                    "issues": [],
                                    "required_changes": [],
                                    "reason": "Contract faithfully scopes the user's research question.",
                                }
                            return {
                                "topic": clean_topic,
                                "scope": f"Bounded empirical design and falsification protocol for {clean_topic}",
                                "research_questions": [
                                    f"在给定边界下，影响「{clean_topic}」有效性的核心机制与可证伪条件是什么？",
                                    "与匹配基线相比，最小受控实验如何排除主要替代解释？",
                                ],
                                "scope_question_indices": [1, 2],
                                "required_question_indices_by_stage": {
                                    "idea": [1],
                                    "method": [1, 2],
                                    "proposal": [1, 2],
                                },
                                "query_directions": [
                                    {"name": "Core mechanism and baselines", "queries": [clean_topic[:80]]}
                                ],
                                "inclusion": ["公开可复现基准与受控消融研究"],
                                "exclusion": ["未经核验的闭源商业宣传材料"],
                                "min_papers": 3,
                                "max_papers": 10,
                            }

                    boot_kwargs["planner_factory"] = lambda db_obj, _b: _DemoPlannerAuditor(db_obj)
                    boot_kwargs["audit_factory"] = lambda db_obj, _b: _DemoPlannerAuditor(db_obj)

                bootstrap(topic_root, clean_topic, **boot_kwargs)
                boot_ready.set()

                w_db = Database(ws_path / "research.db")
                round_id = None
                try:
                    if mode == "live":
                        w_db.meta_set("research_mode", "live")
                    r_svc = ResearchService(w_db.conn)
                    p_svc = PolicyScienceService(w_db.conn)
                    rt_svc = RuntimeService(w_db.conn)
                    contract = r_svc.current_contract()
                    mandate = p_svc.mandate()
                    target_goal = (resolved_cfg.get("research_tree") or {}).get("completion_target", "plan_delivered")
                    from ..policy import research_scope as _research_scope
                    effective_scope = resolved_cfg.get("research_scope")
                    if effective_scope is None and resolved_cfg.get("idea_portfolio"):
                        effective_scope = _research_scope.portfolio_default()
                    round_req = {
                        "expected_round_id": research_rounds.active_id(w_db.conn),
                        "expected_topic_contract_version": (contract or {}).get("version_id"),
                        "expected_mandate_version": (mandate or {}).get("mandate_version"),
                        "predecessor_execution_id": None,
                        "expected_control_revision": None,
                        "evidence_search_policy": ev_policy,
                        "material_carryover": {
                            "paper_ids": [],
                            "document_sha256s": [d["document_sha256"] for d in staged_documents(w_db.conn) if d.get("exists")],
                        },
                        "retained_billing_liabilities": None,
                        "completion_target": target_goal,
                        **({"research_scope": effective_scope} if effective_scope is not None else {}),
                        "reason": "由研究工作台向导初始化首轮研究范围",
                    }
                    proposed = research_rounds.preview(w_db.conn, round_req)
                    started_scope = None
                    if proposed.get("applicable"):
                        cmd = {"kind": "research_round_start", "request": {"preview": proposed}}
                        exec_rec = rt_svc.submit(
                            cmd,
                            idempotency_key=f"http:{idem}:round1",
                            source="human",
                            actor="user",
                            budget_microusd=0,
                            config={"mode": "local"},
                        )
                        with execution_scope(w_db, kind="research_round_start", execution_id=exec_rec["execution_id"]):
                            started_round = research_rounds.start(
                                w_db.conn,
                                proposed,
                                idempotency_key=f"{idem}:round1",
                                execution_context={"source": "human", "actor": "user", "execution_id": exec_rec["execution_id"]},
                            )
                            round_id = started_round["round_id"]
                            started_scope = (started_round.get("request") or {}).get("research_scope")
                finally:
                    w_db.close()

                if auto_start and round_id:
                    start_cfg = {k: v for k, v in resolved_cfg.items() if k not in {"max_steps", "auto_continue"}}
                    start_cfg = merge_parser_defaults(start_cfg, getattr(app.state, "policy_defaults", None))
                    start_cfg.update({
                        "mode": mode,
                        "execute": True,
                        "budget_microusd": budget_microusd,
                        "allow_new_version": False,
                        "round_id": round_id,
                        "policy_protocol": "research/offers-v2",
                        "policy_guidance_version": resolved_cfg.get("policy_guidance_version") or "goal-context/v8",
                        "author_review_routing": "author-review/v1",
                        "rubric_policy": resolved_cfg.get("rubric_policy") or ("stage-rubrics/v10" if mode == "live" else "stage-rubrics/v2"),
                        "supplement_admission_mode": "live" if mode == "live" else "fake",
                        "evidence_search_policy": ev_policy,
                        "require_supplementary_search": True,
                        **({"research_scope": started_scope} if started_scope is not None else {}),
                    })
                    app.state.policy_workers.start(ws_path, start_cfg, idempotency_key=f"{idem}:policy")
            except Exception as exc:
                boot_ready.set()
                if (ws_path / "research.db").exists():
                    err_db = Database(ws_path / "research.db")
                    try:
                        err_db.event("workbench", "quickstart_error", workspace.run_id, {"error": str(exc)})
                    finally:
                        err_db.close()
            finally:
                _shutil.rmtree(staged_tmp, ignore_errors=True)

        if mode == "fake":
            _background_launch()
        else:
            threading.Thread(target=_background_launch, name=f"edara-qs-{workspace.run_id}", daemon=True).start()
            boot_ready.wait(timeout=0.35)

        return {
            "status": "accepted",
            "run_id": workspace.run_id,
            "workspace": str(ws_path),
            "topic": clean_topic,
            "mode": mode,
            "auto_start": auto_start,
        }
