"""Deterministic P3 fixture clients; no paid calls."""
from __future__ import annotations

import json


def _data(prompt: str) -> dict:
    return json.loads(prompt)


def heuristic_editor(prompt: str) -> dict:
    data = _data(prompt)
    idea = data.get("idea", {})
    gap = data.get("gap", {})
    method = data.get("method", {})
    evidence = data.get("evidence", [])
    ids = [item["evidence_id"] for item in evidence[:4]]
    contract = data.get("topic_contract") or {}
    rq_ids = contract.get("scope_rq_ids") or contract.get("rq_ids") or []
    return {
        "title": "跨论文证据驱动的方向提案（fixture）",
        "problem": "当前跨论文证据显示，不同 3D 语言场方法在条件、指标和查询粒度上不一致。",
        "gap": gap.get("claim") or "跨论文缺少共享条件和可比较的验证协议。",
        "idea": idea.get("mechanism") or "把跨论文机制组合成一个可反证的对照实验。",
        "method": list(method.get("steps") or ["在统一骨干上复现两个机制。", "对共享条件做对照。"]),
        "validation": list(method.get("validation") or ["比较统一指标下的差异。", "若差异消失则反证。"]),
        "risks": ["不同论文的指标不可直接比较。"],
        "unknowns": ["尚未运行实验；条件可比性未验证。"],
        "rq_coverage": {rq_id: "direct" for rq_id in rq_ids},
        "claims": [
            {"section": "problem", "text": "多个方法在同一开放词汇 3D 任务上使用了不同条件。",
             "evidence_ids": ids[:2]},
            {"section": "gap", "text": "现有证据没有给出共享条件上的直接比较。",
             "evidence_ids": ids[2:4] if len(ids) >= 4 else ids[:2]},
            {"section": "idea", "text": "组合机制并在统一骨干上做对照，可以区分两种解释。",
             "evidence_ids": ids[:1]},
        ],
    }


def heuristic_final_review(prompt: str) -> dict:
    from ..design.rubrics_data import SPEC
    ratings = [{"criterion_id": item["criterion_id"], "level": "stage_adequate",
                "note": "Deterministic fixture rubric rating.", "evidence_ids": []}
               for item in SPEC["criteria"]]
    return {
        "verdict": "accepted_with_limits",
        "scores": {"readability": 4, "traceability": 4, "grounding": 4, "falsifiability": 4},
        "rubric_version": "v1", "rubric_ratings": ratings,
        "findings": [{"code": "fixture_review", "message": "Deterministic fixture review; not a scientific judgment."}],
        "reason": "fixture only",
    }
