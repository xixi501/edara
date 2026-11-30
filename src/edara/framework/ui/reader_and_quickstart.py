"""Human-first Reader Bundle, SSE live stream, 1-click Profile Setup, and 1-step Research Launcher."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote
import uuid

from fastapi import HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..execution.read_scope import scoped_read
from ..execution.store import digest, has_table, row, rows
from ..research.policy import normalize_model_family
from ..research.service import ResearchService
from ..scout.sources import DEFAULT_SEARCH_SOURCES
from ..storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from ..storage.readonly import is_readonly_workspace
from .policy_worker import merge_parser_defaults
from .profiles import ExecutionProfile
from .research_api import (
    _FRESH_PROCESSING,
    _http_error,
    _read_service,
    active_round_id_32t,
    ensure_mandate_32t,
    read_mandate_32t,
    read_round_selector,
    require_writable_app_or_workspace,
    round_preview_32t,
    round_start_32t,
)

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
        "preset_id": "autodl_single_key",
        "title": "AutoDL 聚合网关（单 Key · DeepSeek + Qwen + Kimi + MiniMax + GLM 替补）",
        "description": "推荐（已实测零超时稳定阵容）：仅需 1 个 AUTODL_API_KEY 一键配齐 DeepSeek 主笔 + [Qwen3.5, Kimi, MiniMax] 三独立家族盲审 + Qwen3.5 仲裁 + GLM 第四家族替补与 panel-resilience/v1。",
        "mode": "live",
        "credential_env": "AUTODL_API_KEY",
        "models": [
            {
                "slug": "qs-autodl-deepseek",
                "model": "DeepSeek-V4.1-Flash-1017",
                "model_family": "deepseek",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "account_id": "autodl-deepseek",
                "rate_group": "autodl",
                "context_window": 1000000,
                "max_output_tokens": 32768,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "cached_input_microusd": 150_000,
                "structured_mode": "json_object",
                "fast_structured_mode": "json_schema",
                "parameters": {"max_tokens": 24576, "reasoning_effort": "low", "temperature": 0, "thinking": {"type": "enabled"}},
                "deep_parameters": {"max_tokens": 32768, "reasoning_effort": "medium", "temperature": 0, "thinking": {"type": "enabled"}},
                "fast_parameters": {"max_tokens": 12288, "temperature": 0, "thinking": {"type": "disabled"}},
            },
            {
                "slug": "qs-autodl-qwen",
                "model": "Qwen3.5-397B-A17B",
                "model_family": "qwen",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "account_id": "autodl-qwen",
                "rate_group": "autodl",
                "context_window": 262144,
                "max_output_tokens": 32768,
                "input_microusd": 250_000,
                "output_microusd": 1_000_000,
                "cached_input_microusd": 60_000,
                "structured_mode": "json_object",
                "reasoning_in_output": True,
                "parameters": {"max_tokens": 32768, "reasoning_effort": "low", "temperature": 0.6, "thinking": {"type": "enabled"}},
                "fast_parameters": {"max_tokens": 16384, "temperature": 0, "thinking": {"type": "disabled"}},
            },
            {
                "slug": "qs-autodl-kimi",
                "model": "Kimi-K2.6",
                "model_family": "moonshot",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "account_id": "autodl-kimi",
                "rate_group": "autodl",
                "context_window": 262144,
                "max_output_tokens": 32768,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "cached_input_microusd": 75_000,
                "structured_mode": "json_schema",
                "parameters": {"max_tokens": 16384, "temperature": 0.6, "thinking": {"type": "disabled"}},
                "fast_parameters": {"max_tokens": 16384, "temperature": 0.6, "thinking": {"type": "disabled"}},
            },
            {
                "slug": "qs-autodl-minimax-standby",
                "model": "MiniMax-M3.1-Flash",
                "model_family": "minimax",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "account_id": "autodl-minimax",
                "rate_group": "autodl",
                "context_window": 1000000,
                "max_output_tokens": 131072,
                "input_microusd": 150_000,
                "output_microusd": 600_000,
                "cached_input_microusd": 15_000,
                "structured_mode": "json_object",
                "reasoning_in_output": True,
                "parameters": {"max_tokens": 32768, "temperature": 0.1, "reasoning_effort": "low"},
            },
            {
                "slug": "qs-autodl-glm",
                "model": "GLM-5.3-flash",
                "model_family": "glm",
                "base_url": "https://www.autodl.art/api/v1",
                "credential_env": "AUTODL_API_KEY",
                "account_id": "autodl-glm",
                "rate_group": "autodl",
                "context_window": 1000000,
                "max_output_tokens": 131072,
                "input_microusd": 118_961,
                "output_microusd": 416_364,
                "cached_input_microusd": 34_202,
                "structured_mode": "json_schema",
                "parameters": {"max_tokens": 16384, "reasoning_effort": "none", "temperature": 0.1, "thinking": {"type": "disabled"}},
                "fast_parameters": {"max_tokens": 16384, "reasoning_effort": "none", "temperature": 0.1, "thinking": {"type": "disabled"}},
            },
        ],
    },
    {
        "preset_id": "dashscope_single_key",
        "title": "阿里云百炼 DashScope（单 Key · DeepSeek + Qwen + GLM + Kimi 跨家族）",
        "description": "国内高校最常用：仅需 1 个 DASHSCOPE_API_KEY，一键配齐百炼托管的 DeepSeek 作者 + [Qwen, GLM, Kimi] 三独立家族盲审（支持自定义替换模型名）。",
        "mode": "live",
        "credential_env": "DASHSCOPE_API_KEY",
        "models": [
            {
                "slug": "qs-ds-deepseek",
                "model": "deepseek-v3",
                "model_family": "deepseek",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "credential_env": "DASHSCOPE_API_KEY",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 280_000,
                "output_microusd": 1_100_000,
                "parameters": {"max_tokens": 16384, "temperature": 0},
            },
            {
                "slug": "qs-ds-qwen",
                "model": "qwen-plus",
                "model_family": "qwen",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "credential_env": "DASHSCOPE_API_KEY",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 200_000,
                "output_microusd": 800_000,
                "parameters": {"max_tokens": 16384, "temperature": 0},
            },
            {
                "slug": "qs-ds-glm",
                "model": "glm-4.5",
                "model_family": "glm",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "credential_env": "DASHSCOPE_API_KEY",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 200_000,
                "output_microusd": 800_000,
                "reasoning_in_output": True,
                "parameters": {"max_tokens": 16384, "temperature": 0.1},
            },
            {
                "slug": "qs-ds-kimi",
                "model": "Moonshot-Kimi-K2-Instruct",
                "model_family": "moonshot",
                "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "credential_env": "DASHSCOPE_API_KEY",
                "account_id": "dashscope-main",
                "rate_group": "dashscope",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "parameters": {"max_tokens": 16384, "temperature": 0.3},
            },
        ],
    },
    {
        "preset_id": "siliconflow_single_key",
        "title": "硅基流动 SiliconFlow（单 Key · DeepSeek + Qwen + GLM + Kimi + MiniMax 替补）",
        "description": "国内科研圈高普及率：仅需 1 个 SILICONFLOW_API_KEY 一键配齐 DeepSeek 作者 + 三独立家族盲审 + 第四家族替补席。",
        "mode": "live",
        "credential_env": "SILICONFLOW_API_KEY",
        "models": [
            {
                "slug": "qs-sf-deepseek",
                "model": "deepseek-ai/DeepSeek-V3",
                "model_family": "deepseek",
                "base_url": "https://api.siliconflow.cn/v1",
                "credential_env": "SILICONFLOW_API_KEY",
                "account_id": "siliconflow-main",
                "rate_group": "siliconflow",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 280_000,
                "output_microusd": 1_100_000,
                "parameters": {"max_tokens": 16384, "temperature": 0},
            },
            {
                "slug": "qs-sf-qwen",
                "model": "Qwen/Qwen2.5-72B-Instruct",
                "model_family": "qwen",
                "base_url": "https://api.siliconflow.cn/v1",
                "credential_env": "SILICONFLOW_API_KEY",
                "account_id": "siliconflow-main",
                "rate_group": "siliconflow",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 250_000,
                "output_microusd": 1_000_000,
                "parameters": {"max_tokens": 16384, "temperature": 0},
            },
            {
                "slug": "qs-sf-glm",
                "model": "THUDM/GLM-4-32B-0414",
                "model_family": "glm",
                "base_url": "https://api.siliconflow.cn/v1",
                "credential_env": "SILICONFLOW_API_KEY",
                "account_id": "siliconflow-main",
                "rate_group": "siliconflow",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 180_000,
                "output_microusd": 700_000,
                "reasoning_in_output": True,
                "parameters": {"max_tokens": 16384, "temperature": 0.1},
            },
            {
                "slug": "qs-sf-kimi",
                "model": "moonshotai/Kimi-K2-Instruct",
                "model_family": "moonshot",
                "base_url": "https://api.siliconflow.cn/v1",
                "credential_env": "SILICONFLOW_API_KEY",
                "account_id": "siliconflow-main",
                "rate_group": "siliconflow",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 300_000,
                "output_microusd": 1_200_000,
                "parameters": {"max_tokens": 16384, "temperature": 0.3},
            },
            {
                "slug": "qs-sf-minimax-standby",
                "model": "MiniMaxAI/MiniMax-M1-80k",
                "model_family": "minimax",
                "base_url": "https://api.siliconflow.cn/v1",
                "credential_env": "SILICONFLOW_API_KEY",
                "account_id": "siliconflow-main",
                "rate_group": "siliconflow",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 200_000,
                "output_microusd": 800_000,
                "reasoning_in_output": True,
                "parameters": {"max_tokens": 16384, "temperature": 0.1},
            },
        ],
    },
    {
        "preset_id": "openrouter_single_key",
        "title": "OpenRouter 国际聚合网关（单 Key · DeepSeek + Gemini + Claude + OpenAI + Qwen 替补）",
        "description": "海外或国际模型用户：仅需 1 个 OPENROUTER_API_KEY 一键配齐四大家族盲审与替补席。",
        "mode": "live",
        "credential_env": "OPENROUTER_API_KEY",
        "models": [
            {
                "slug": "qs-or-deepseek",
                "model": "deepseek/deepseek-chat",
                "model_family": "deepseek",
                "base_url": "https://openrouter.ai/api/v1",
                "credential_env": "OPENROUTER_API_KEY",
                "account_id": "openrouter-main",
                "rate_group": "openrouter",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 280_000,
                "output_microusd": 1_100_000,
                "parameters": {"max_tokens": 16384, "temperature": 0},
            },
            {
                "slug": "qs-or-gemini",
                "model": "google/gemini-2.5-flash",
                "model_family": "gemini",
                "base_url": "https://openrouter.ai/api/v1",
                "credential_env": "OPENROUTER_API_KEY",
                "account_id": "openrouter-main",
                "rate_group": "openrouter",
                "context_window": 1000000,
                "max_output_tokens": 32768,
                "input_microusd": 150_000,
                "output_microusd": 600_000,
                "parameters": {"max_tokens": 16384, "temperature": 0.1},
            },
            {
                "slug": "qs-or-claude",
                "model": "anthropic/claude-3.5-haiku",
                "model_family": "anthropic",
                "base_url": "https://openrouter.ai/api/v1",
                "credential_env": "OPENROUTER_API_KEY",
                "account_id": "openrouter-main",
                "rate_group": "openrouter",
                "context_window": 200000,
                "max_output_tokens": 8192,
                "input_microusd": 800_000,
                "output_microusd": 4_000_000,
                "parameters": {"max_tokens": 8192, "temperature": 0.1},
            },
            {
                "slug": "qs-or-openai",
                "model": "openai/gpt-4o-mini",
                "model_family": "openai",
                "base_url": "https://openrouter.ai/api/v1",
                "credential_env": "OPENROUTER_API_KEY",
                "account_id": "openrouter-main",
                "rate_group": "openrouter",
                "context_window": 128000,
                "max_output_tokens": 16384,
                "input_microusd": 150_000,
                "output_microusd": 600_000,
                "parameters": {"max_tokens": 16384, "temperature": 0.1},
            },
            {
                "slug": "qs-or-qwen-standby",
                "model": "qwen/qwen-2.5-72b-instruct",
                "model_family": "qwen",
                "base_url": "https://openrouter.ai/api/v1",
                "credential_env": "OPENROUTER_API_KEY",
                "account_id": "openrouter-main",
                "rate_group": "openrouter",
                "context_window": 131072,
                "max_output_tokens": 16384,
                "input_microusd": 250_000,
                "output_microusd": 1_000_000,
                "parameters": {"max_tokens": 16384, "temperature": 0},
            },
        ],
    },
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
        "title": "阿里云百炼 DashScope 双家族基础组合（DeepSeek-v4.1 + Qwen3.8，需补齐第 3 家族）",
        "description": "仅包含 DeepSeek 与 Qwen 两个模型家族（不伪造 -ind/-rev2 后缀）。实时独立评审至少需要 3 个真实独立模型家族；需通过 additional_reviewers 补充独立评审家族与凭据，或改选 hybrid_3family。",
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
        "title": "通用 OpenAI 兼容接口（自定义 Base URL 与模型，需补齐三独立家族）",
        "description": "接入任意兼容 OpenAI Chat Completions 的网关或本地服务。预设中两个模型均属 openai 家族（不伪造 -ind/-rev2 或拆分家族后缀），实时运行需通过 additional_reviewers 补充至少 3 个与作者不同源的真实独立模型家族。",
        "mode": "live",
        "credential_env": "OPENAI_API_KEY",
        "models": [
            {
                "slug": "qs-openai-primary",
                "model": "gpt-4.1-mini",
                "model_family": "openai",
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
                "model_family": "openai",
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

_SYNTHETIC_FAMILY_SUFFIX_RE = re.compile(
    r"(?:^|[-_./\s])(?:ind|independent|rev\d*|reviewer\d*|primary\d*|author\d*|slot\d+|seat\d+|copy\d*|dup\d*|clone\d*)(?:$|[-_./\s])"
)
_HOSTING_PREFIXES = frozenset({
    "dashscope", "bailian", "autodl", "openrouter", "together", "fireworks",
    "bedrock", "azure", "vertex", "siliconflow", "volcengine", "ark",
    "huggingface", "hf", "ollama", "vllm", "litellm", "modelscope",
})
_KNOWN_FAMILY_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?:qwen\d*(?:\.\d+)*|qwq|qvq)(?:$|\b|[-_.])"), "qwen"),
    (re.compile(r"^deepseek(?:$|\b|[-_.\d])"), "deepseek"),
    (re.compile(r"^(?:chat)?glm(?:\d+(?:\.\d+)*)?(?:$|\b|[-_.])|^zhipu(?:ai)?(?:$|\b|[-_.])"), "glm"),
    (re.compile(r"^(?:minimax|abab\d*(?:\.\d+)*)(?:$|\b|[-_.])"), "minimax"),
    (re.compile(r"^(?:openai|gpt-?\d+(?:\.\d+)*[a-z]?|chatgpt|o[134](?:$|\b|[-_.]))(?:$|\b|[-_.])"), "openai"),
    (re.compile(r"^(?:anthropic|claude)(?:$|\b|[-_.\d])"), "anthropic"),
    (re.compile(r"^(?:gemini|google|gemma)(?:$|\b|[-_.\d])"), "gemini"),
    (re.compile(r"^(?:meta-)?llama(?:\d+(?:\.\d+)*)?(?:$|\b|[-_.])"), "llama"),
    (re.compile(r"^(?:mistral|mixtral|codestral)(?:$|\b|[-_.\d])"), "mistral"),
    (re.compile(r"^(?:moonshot|kimi)(?:$|\b|[-_.\d])"), "moonshot"),
    (re.compile(r"^(?:xai|grok)(?:$|\b|[-_.\d])"), "xai"),
    (re.compile(r"^(?:cohere|command-[ar])(?:$|\b|[-_.])"), "cohere"),
    (re.compile(r"^(?:yi|01-ai)(?:$|\b|[-_.\d])"), "yi"),
    (re.compile(r"^(?:doubao|bytedance)(?:$|\b|[-_.\d])"), "doubao"),
    (re.compile(r"^(?:ernie|baidu)(?:$|\b|[-_.\d])"), "ernie"),
    (re.compile(r"^(?:hunyuan|tencent)(?:$|\b|[-_.\d])"), "hunyuan"),
    (re.compile(r"^baichuan(?:$|\b|[-_.\d])"), "baichuan"),
    (re.compile(r"^step(?:fun)?(?:\d+(?:\.\d+)*)?(?:$|\b|[-_.])"), "stepfun"),
    (re.compile(r"^internlm(?:$|\b|[-_.\d])"), "internlm"),
)
_VARIANT_TOKENS = frozenset({
    "chat", "instruct", "flash", "mini", "max", "pro", "lite", "turbo",
    "plus", "ultra", "nano", "micro", "reasoner", "thinking", "preview",
    "latest", "beta", "alpha", "base", "coder", "code", "vl", "math",
})
_TAIL_VERSION_RE = re.compile(r"^(?:v?\d+(?:\.\d+)*|m\d+(?:\.\d+)*|\d+b|\d{4,8})$")


def _has_synthetic_family_suffix(value: str | None) -> bool:
    if not isinstance(value, str):
        return False
    norm = normalize_model_family(value)
    if not norm:
        return False
    return bool(_SYNTHETIC_FAMILY_SUFFIX_RE.search(norm))


def _infer_known_model_family(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    raw = normalize_model_family(value)
    if not raw:
        return ""
    parts = [p.strip() for p in re.split(r"[:/]+", raw) if p.strip()]
    for part in reversed(parts):
        if part in _HOSTING_PREFIXES:
            continue
        dot_parts = [d.strip() for d in re.split(r"(?<=[a-z])\.(?=[a-z])", part) if d.strip()]
        candidates = [part, *reversed(dot_parts)] if len(dot_parts) > 1 else [part]
        for candidate in candidates:
            if candidate in _HOSTING_PREFIXES:
                continue
            for pattern, canonical in _KNOWN_FAMILY_RULES:
                if pattern.search(candidate):
                    return canonical
    return ""


def _canonical_family(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    known = _infer_known_model_family(value)
    if known:
        return known
    raw = normalize_model_family(value)
    if not raw:
        return ""
    parts = [p.strip() for p in raw.split("/") if p.strip()]
    if not parts:
        return ""
    seg = next((part for part in reversed(parts) if part not in _HOSTING_PREFIXES), parts[-1])
    tokens = [t for t in re.split(r"[-_]+", seg) if t]
    while len(tokens) > 1 and (tokens[-1] in _VARIANT_TOKENS or _TAIL_VERSION_RE.fullmatch(tokens[-1])):
        tokens.pop()
    base = "-".join(tokens) if tokens else seg
    stripped = re.sub(r"\d+(?:\.\d+)*$", "", base)
    return stripped or base


class QuickSetupReviewerSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=200)
    model_family: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=500)
    credential_env: str = Field(min_length=1, max_length=120)
    session_api_key: str | None = None
    slug: str | None = None
    account_id: str | None = None
    rate_group: str = "default"
    context_window: int = Field(default=128000, ge=1)
    max_output_tokens: int = Field(default=16384, ge=1)
    input_microusd: int = Field(default=300_000, ge=0)
    output_microusd: int = Field(default=1_200_000, ge=0)
    cached_input_microusd: int | None = Field(default=None, ge=0)
    parameters: dict[str, Any] = Field(default_factory=dict)


class QuickSetupApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset_id: str = Field(default="hybrid_3family", min_length=1, max_length=80)
    profile_name: str = Field(default="workbench-autopilot", min_length=1, max_length=120)
    primary_model_choice: Literal["deepseek", "qwen", "glm"] | None = None
    custom_base_url: str | None = None
    custom_primary_model: str | None = None
    custom_primary_model_family: str | None = None
    custom_reviewer_model: str | None = None
    credential_env: str | None = None
    session_api_key: str | None = None
    additional_reviewers: list[QuickSetupReviewerSpec] = Field(default_factory=list)
    execution_profile: Literal["linear_fast", "tree_research", "rsi_closed_loop"] = "tree_research"
    completion_target: Literal["plan_reviewed", "plan_delivered"] = "plan_delivered"
    idempotency_key: str = Field(default_factory=lambda: "qs-" + uuid.uuid4().hex[:16], min_length=1, max_length=200)


class QuickStartTopicRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    topic: str = Field(min_length=1)
    execution_profile_version: str = Field(min_length=1)
    execution_profile: Literal["linear_fast", "tree_research", "rsi_closed_loop"] | None = None
    budget_usd: float = 1.5
    constraints: str = ""
    exclusions: str = ""
    auto_start: bool = True
    idempotency_key: str = ""
    reuse_inputs_from_run_id: str = ""


class HumanDossierTranslateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: bool = False


class DownstreamFeedbackHTTPRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feedback: dict[str, Any]
    idempotency_key: str = Field(min_length=1, max_length=200)
    actor: str = Field(default="downstream-experiment", min_length=1, max_length=120)


SYSTEM_ROLE_SLOTS: tuple[dict[str, Any], ...] = (
    {
        "role_id": "author_reasoning",
        "order": 1,
        "title": "主笔 / 核心推理",
        "subtitle": "负责开题拆解、Idea 构思、Method 设计、Proposal 撰写与 Experiment Plan 规划",
        "credential_env": "EDARA_KEY_AUTHOR",
        "profile_id": "rc-author-reasoning",
        "required": True,
        "cross_family_note": "主笔模型家族基准",
    },
    {
        "role_id": "fast_extract",
        "order": 2,
        "title": "快速抽取与翻译",
        "subtitle": "负责文献摘要相关性初筛、原文证据提取、跨论文对齐与中文报告翻译",
        "credential_env": "EDARA_KEY_FAST_EXTRACT",
        "profile_id": "rc-fast-extract",
        "required": True,
        "cross_family_note": "可用高性价比快模型（可与主笔同家族）",
    },
    {
        "role_id": "reviewer_1",
        "order": 3,
        "title": "独立盲审 · 席位 1（创新性）",
        "subtitle": "评估研究新颖性与文献差异边界（Novelty Advocate）",
        "credential_env": "EDARA_KEY_REVIEWER_1",
        "profile_id": "rc-reviewer-1",
        "required": True,
        "cross_family_note": "必须与主笔及其他两席盲审不同家族",
    },
    {
        "role_id": "reviewer_2",
        "order": 4,
        "title": "独立盲审 · 席位 2（严谨性）",
        "subtitle": "审计因果归因、定量阈值与可证伪性（Rigor & Falsifiability）",
        "credential_env": "EDARA_KEY_REVIEWER_2",
        "profile_id": "rc-reviewer-2",
        "required": True,
        "cross_family_note": "必须与主笔及其他两席盲审不同家族",
    },
    {
        "role_id": "reviewer_3",
        "order": 5,
        "title": "独立盲审 · 席位 3（可行性）",
        "subtitle": "审计算力预算分层、基线公平性与预实验设计（Feasibility Auditor）",
        "credential_env": "EDARA_KEY_REVIEWER_3",
        "profile_id": "rc-reviewer-3",
        "required": True,
        "cross_family_note": "必须与主笔及其他两席盲审不同家族",
    },
    {
        "role_id": "arbiter",
        "order": 6,
        "title": "裁决仲裁与蕴含核验",
        "subtitle": "盲审出现分歧时终裁，并执行 Stage 2/3 原文语义蕴含核验",
        "credential_env": "EDARA_KEY_ARBITER",
        "profile_id": "rc-arbiter",
        "required": True,
        "cross_family_note": "必须与主笔不同家族（可与某席盲审同模型）",
    },
    {
        "role_id": "standby",
        "order": 7,
        "title": "替补评审席（推荐开启）",
        "subtitle": "任一盲审席位限流或接口超时时自动顶替，防止流程中途中断",
        "credential_env": "EDARA_KEY_STANDBY",
        "profile_id": "rc-standby",
        "required": False,
        "cross_family_note": "必须与主笔不同家族（建议第四家族）",
    },
)


class RoleSlotInput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role_id: Literal[
        "author_reasoning",
        "fast_extract",
        "reviewer_1",
        "reviewer_2",
        "reviewer_3",
        "arbiter",
        "standby",
    ]
    enabled: bool = True
    base_url: str = ""
    model: str = ""
    model_family: str = ""
    api_key: str | None = None


class RoleConfigApplyRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    execution_profile: Literal["linear_fast", "tree_research", "rsi_closed_loop"] = "linear_fast"
    roles: list[RoleSlotInput] = Field(min_length=6, max_length=7)
    idempotency_key: str = Field(default_factory=lambda: "rc-" + uuid.uuid4().hex[:16], min_length=1, max_length=200)


class RoleConfigTestRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    roles: list[RoleSlotInput] = Field(min_length=1, max_length=7)
    probe_capabilities: bool = False


def _infer_custom_model_defaults(
    model: str,
    base_url: str,
    model_family: str,
    role_id: str,
) -> dict[str, Any]:
    """Infer safe wire parameters and output ceilings for custom user-entered models.

    Avoids HTTP 400 errors on popular official endpoints (e.g. OpenAI GPT-5/o-series
    requiring ``max_completion_tokens`` and rejecting custom ``temperature``, GPT-4o
    capping output at 16384, DeepSeek ``deepseek-chat`` capping output at 8192,
    classic GLM-4 capping at 4095, and Qwen-Max/Plus/Turbo capping at 8192).
    """
    from ..providers.live import omits_custom_temperature, output_token_param_name

    is_fast = role_id == "fast_extract"
    is_author = role_id == "author_reasoning"
    leaf = model.strip().casefold().split("/")[-1]
    token_param = output_token_param_name(model)
    no_temp = omits_custom_temperature(model)

    ctx_win = 128000
    max_out = 32768
    role_cap = 8192 if is_fast else (16384 if is_author else 12288)
    smode = "json_object"
    reasoning_out = model_family in {"glm", "minimax"} or any(
        tok in leaf for tok in ("r1", "reasoner", "thinking", "qwen3", "o1", "o3", "o4", "gpt-5")
    )

    if token_param == "max_completion_tokens":
        # OpenAI GPT-5 / o1 / o3 / o4 series
        ctx_win = 200000
        max_out = 32768
        role_cap = 12288 if is_fast else (24576 if is_author else 16384)
        smode = "json_schema"
        reasoning_out = True
    elif leaf.startswith("gpt-4o"):
        ctx_win = 128000
        max_out = 16384
        role_cap = 8192 if is_fast else (16384 if is_author else 12288)
        smode = "json_schema"
    elif leaf.startswith("gpt-4.1"):
        ctx_win = 1047576
        max_out = 32768
        role_cap = 12288 if is_fast else (24576 if is_author else 16384)
        smode = "json_schema"
    elif leaf == "deepseek-chat" or leaf.startswith("deepseek-chat-") or (
        leaf.startswith("deepseek-v3") and "api.deepseek.com" in base_url.casefold()
    ):
        ctx_win = 131072
        max_out = 8192
        role_cap = 8192
    elif leaf.startswith("deepseek-reasoner") or "deepseek-r1" in leaf:
        ctx_win = 131072
        max_out = 65536
        role_cap = 8192 if is_fast else (24576 if is_author else 16384)
        reasoning_out = True
        no_temp = True
    elif re.match(r"^glm-(?:4\.[5-9]|5)", leaf):
        ctx_win = 131072
        max_out = 65536
        role_cap = 8192 if is_fast else (24576 if is_author else 16384)
        reasoning_out = True
    elif leaf.startswith("glm-4"):
        ctx_win = 128000
        max_out = 4095
        role_cap = 4095
    elif leaf.startswith("kimi-k2"):
        ctx_win = 262144
        max_out = 32768
        role_cap = 8192 if is_fast else (24576 if is_author else 16384)
    elif leaf.startswith("moonshot-v1-"):
        if "8k" in leaf:
            ctx_win, max_out, role_cap = 8192, 4096, 4096
        elif "32k" in leaf:
            ctx_win, max_out, role_cap = 32768, 8192, 8192
        else:
            ctx_win, max_out, role_cap = 128000, 8192, 8192
    elif leaf.startswith(("qwen-turbo", "qwen-plus", "qwen-max")):
        ctx_win = 131072
        max_out = 8192
        role_cap = 8192
    elif leaf.startswith(("qwen3", "qwen2.5")):
        ctx_win = 131072
        max_out = 32768
        role_cap = 8192 if is_fast else (24576 if is_author else 16384)
    elif leaf.startswith("gemini-2.0"):
        ctx_win = 1048576
        max_out = 8192
        role_cap = 8192
    elif leaf.startswith(("gemini-2.5", "gemini-3")):
        ctx_win = 1048576
        max_out = 65536
        role_cap = 8192 if is_fast else (24576 if is_author else 16384)
        reasoning_out = True
    elif leaf.startswith(("claude-3-5", "claude-3.5")):
        ctx_win = 200000
        max_out = 8192
        role_cap = 8192
    elif leaf.startswith(("claude-3-7", "claude-3.7", "claude-4", "claude-sonnet-4", "claude-opus-4")):
        ctx_win = 200000
        max_out = 32768
        role_cap = 8192 if is_fast else 16384
    elif leaf.startswith("minimax"):
        ctx_win = 1000000 if "m3" in leaf else 200000
        max_out = 131072 if "m3" in leaf else 32768
        role_cap = 16384 if is_fast else 32768
        reasoning_out = True

    params: dict[str, Any] = {token_param: min(role_cap, max_out)}
    if not no_temp:
        params["temperature"] = 0 if (is_fast or is_author) else 0.1
    if leaf.startswith("minimax"):
        params["reasoning_effort"] = "low"
    return {
        "parameters": params,
        "context_window": ctx_win,
        "max_output_tokens": max_out,
        "structured_mode": smode,
        "reasoning_in_output": reasoning_out,
    }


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
            if parent is None and any(chain[prev] is not None for prev in STAGE_ORDER if prev != kind):
                # Do not stitch downstream artifacts from an unrelated older branch when
                # the active branch's immediate upstream stage has not been authored yet.
                chain[kind] = None
                continue
            cands = [
                v for v in all_versions
                if v["kind"] == kind and (not parent or any(d["version_id"] == parent["version_id"] for d in v.get("dependencies", [])))
            ]
            focused = next((v for v in cands if v["version_id"] == focus_id), None)
            chain[kind] = focused or (cands[-1] if cands else None)
    return chain


def _safe_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _build_stage_reviews(conn, chain: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Project per-stage peer review summaries from existing read-only connection without extra snapshot scans."""
    result: dict[str, dict[str, Any]] = {}
    version_to_stage: dict[str, str] = {}
    for stage in STAGE_ORDER:
        item = chain.get(stage)
        if isinstance(item, dict) and item.get("version_id"):
            version_to_stage[str(item["version_id"])] = stage
    if not version_to_stage:
        return result

    bundles_by_version: dict[str, dict[str, Any]] = {}
    if has_table(conn, "research_review_bundles"):
        for b_row in rows(
            conn,
            "SELECT bundle_id, stage, binding_json, policy_json, created_at "
            "FROM research_review_bundles ORDER BY rowid ASC",
        ):
            binding = _safe_json_obj(b_row.get("binding_json"))
            vid = binding.get("version_id") or binding.get("target_version_id")
            if vid and str(vid) in version_to_stage:
                bundles_by_version[str(vid)] = {
                    "bundle_id": str(b_row["bundle_id"]),
                    "stage": str(b_row.get("stage") or version_to_stage[str(vid)]),
                    "policy": _safe_json_obj(b_row.get("policy_json")),
                    "created_at": b_row.get("created_at"),
                }

    attempts_by_bundle: dict[str, list[dict[str, Any]]] = {}
    if bundles_by_version and has_table(conn, "research_review_attempts"):
        bundle_ids = [b["bundle_id"] for b in bundles_by_version.values()]
        placeholders = ",".join("?" for _ in bundle_ids)
        for a_row in rows(
            conn,
            "SELECT bundle_id, role, reviewer_id, model_family, status, result_json, error_code, error "
            f"FROM research_review_attempts WHERE bundle_id IN ({placeholders}) ORDER BY rowid ASC",
            tuple(bundle_ids),
        ):
            attempts_by_bundle.setdefault(str(a_row["bundle_id"]), []).append(dict(a_row))

    priority_criteria = (
        "alignment",
        "falsifiability",
        "identifiability",
        "fidelity",
        "experimental_design",
        "grounding",
        "consistency",
        "constraints",
    )

    for stage in STAGE_ORDER:
        item = chain.get(stage)
        if not isinstance(item, dict) or not item.get("version_id"):
            continue
        vid = str(item["version_id"])
        bundle_info = bundles_by_version.get(vid)
        revision_count = int(item.get("revision_number") or 1)
        qualification = str(item.get("qualification") or "pending")
        blocking = list(item.get("blocking_reasons") or [])
        if not bundle_info:
            result[stage] = {
                "bundle_id": None,
                "version_id": vid,
                "stage": stage,
                "qualification": qualification,
                "status": "pass" if qualification == "eligible" else ("needs_revision" if blocking else "pending"),
                "completed_reviewers": 0,
                "required_reviewers": 3,
                "revision_count": revision_count,
                "arbiter_used": False,
                "panel_resilience_mode": None,
                "reviewers": [],
                "arbiter": None,
            }
            continue

        bid = bundle_info["bundle_id"]
        policy = bundle_info.get("policy") or {}
        policy_reviewers = policy.get("reviewers") or []
        required_reviewers = len(policy_reviewers) if isinstance(policy_reviewers, list) and policy_reviewers else 3
        attempts = attempts_by_bundle.get(bid, [])

        reviewer_entries: list[dict[str, Any]] = []
        arbiter_entry: dict[str, Any] | None = None
        completed_reviewers = 0
        standby_completed = False

        for att in attempts:
            role = str(att.get("role") or "reviewer")
            status = str(att.get("status") or "unknown")
            parsed = _safe_json_obj(att.get("result_json"))
            raw_items = parsed.get("items") if isinstance(parsed.get("items"), dict) else {}
            if role == "arbiter":
                arb_items = []
                for crit, detail in raw_items.items():
                    if not isinstance(detail, dict):
                        continue
                    arb_items.append(
                        {
                            "criterion": str(crit),
                            "decision": str(detail.get("decision") or ""),
                            "reason": str(detail.get("reason") or ""),
                        }
                    )
                arbiter_entry = {
                    "reviewer_id": str(att.get("reviewer_id") or "arbiter"),
                    "model_family": str(att.get("model_family") or ""),
                    "status": status,
                    "items": arb_items,
                }
                continue

            rev_id = str(att.get("reviewer_id") or "")
            is_standby = "standby" in rev_id.lower()
            pass_count = 0
            non_pass_items: list[dict[str, Any]] = []
            all_items: list[dict[str, Any]] = []
            summary_text = ""

            for crit, detail in raw_items.items():
                if not isinstance(detail, dict):
                    continue
                verdict = str(detail.get("verdict") or "")
                reason = str(detail.get("reason") or "")
                req_changes = [str(x) for x in (detail.get("required_changes") or []) if x]
                entry = {
                    "criterion": str(crit),
                    "verdict": verdict,
                    "reason": reason,
                    "required_changes": req_changes,
                }
                all_items.append(entry)
                if verdict == "pass":
                    pass_count += 1
                else:
                    non_pass_items.append(entry)

            for p_crit in priority_criteria:
                found = next((x for x in all_items if x["criterion"] == p_crit and x["reason"]), None)
                if found:
                    summary_text = found["reason"]
                    break
            if not summary_text and all_items:
                summary_text = next((x["reason"] for x in all_items if x["reason"]), "")

            if status == "complete":
                completed_reviewers += 1
                if is_standby:
                    standby_completed = True

            reviewer_entries.append(
                {
                    "reviewer_id": rev_id,
                    "model_family": str(att.get("model_family") or ""),
                    "status": status,
                    "is_standby": is_standby,
                    "pass_count": pass_count,
                    "total_criteria": len(all_items),
                    "non_pass_items": non_pass_items,
                    "items": non_pass_items + [x for x in all_items if x["verdict"] == "pass"][:8],
                    "summary": summary_text,
                    "error_code": att.get("error_code"),
                }
            )

        panel_resilience_mode: str | None = None
        if item.get("panel_degradation"):
            panel_resilience_mode = "degraded_quorum"
        elif standby_completed or item.get("panel_resilience"):
            panel_resilience_mode = "standby_failover"

        if qualification == "eligible" or (
            completed_reviewers > 0 and not blocking and bool(item.get("review_completed"))
        ):
            stage_status = "pass"
        elif blocking or (
            completed_reviewers > 0
            and any(r["non_pass_items"] for r in reviewer_entries if r["status"] == "complete")
            and not (arbiter_entry and arbiter_entry["status"] == "complete" and all(i["decision"] == "dismissed" for i in arbiter_entry["items"]))
        ):
            stage_status = "needs_revision"
        elif completed_reviewers > 0:
            stage_status = "pass"
        else:
            stage_status = "pending"

        result[stage] = {
            "bundle_id": bid,
            "version_id": vid,
            "stage": stage,
            "qualification": qualification,
            "status": stage_status,
            "completed_reviewers": completed_reviewers,
            "required_reviewers": required_reviewers,
            "revision_count": revision_count,
            "arbiter_used": bool(arbiter_entry and arbiter_entry.get("status") == "complete"),
            "panel_resilience_mode": panel_resilience_mode,
            "reviewers": reviewer_entries,
            "arbiter": arbiter_entry,
        }
    return result


@scoped_read
def build_reader_bundle(conn, *, run_id: str, state_snap: dict[str, Any]) -> dict[str, Any]:
    """Build a single-shot hydrated reader bundle with provenance quotes, Markdown report, and downstream contract."""
    bundle = LegacyReadOnlyAdapter(conn).reader_bundle_projection(run_id, state_snap=state_snap)
    return {
        **bundle,
        "stage_reviews": _build_stage_reviews(conn, bundle.get("chain") or {}),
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
            inputs_dir = workspace.path / "inputs"
            bundle["uploaded_input_count"] = (
                sum(1 for p in inputs_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
                if inputs_dir.is_dir()
                else 0
            )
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


def register_reader_and_quickstart_routes(app, registry: dict[str, Any], get_workspace, *, read_only: bool | None = None):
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
        from . import human_dossier as hd_mod
        from .human_dossier import translate_dossier_blocks

        workspace = get_workspace(run_id)
        force = bool(req.force) if req else False
        selected_round = read_round_selector.get()
        dossier = get_cached_human_dossier(workspace, run_id, selected_round=selected_round, cache_root=cache_root)
        if not force and (dossier.get("translation") or {}).get("available") and (dossier.get("alignment_audit") or {}).get("passed"):
            return dossier

        def _store_translation_candidates() -> list[dict[str, Any]]:
            if not store.writable:
                return []
            models_by_ver = {m.get("version_id"): m for m in store.list_models()}
            ordered_models: list[dict[str, Any]] = []
            seen_vers: set[str] = set()
            for ex in store.list_executions():
                roles = (ex.get("payload") or {}).get("roles") or {}
                for role_key in ("arbiter", "fast_extract"):
                    vid = roles.get(role_key)
                    if isinstance(vid, str) and vid in models_by_ver and vid not in seen_vers:
                        seen_vers.add(vid)
                        ordered_models.append(models_by_ver[vid])
            for m in store.list_models():
                vid = m.get("version_id")
                if isinstance(vid, str) and vid not in seen_vers:
                    seen_vers.add(vid)
                    ordered_models.append(m)
            from ..providers.credentials import credential_configured
            out: list[dict[str, Any]] = []
            for m in ordered_models:
                payload = m.get("payload") or {}
                cenv = str(payload.get("credential_env") or "")
                if payload.get("base_url") and payload.get("model") and (not cenv or credential_configured(cenv)):
                    src_params = payload.get("parameters") if isinstance(payload.get("parameters"), dict) else {}
                    t_params: dict[str, Any] = {
                        "temperature": src_params.get("temperature", 0),
                        "max_tokens": min(int(src_params.get("max_tokens") or 16384), 16384),
                    }
                    if "reasoning_effort" in src_params:
                        t_params["reasoning_effort"] = src_params["reasoning_effort"]
                    if "thinking" in src_params:
                        t_params["thinking"] = {"type": "disabled"}
                    out.append(
                        {
                            "model": payload["model"],
                            "base_url": payload["base_url"],
                            "credential_env": cenv,
                            "parameters": t_params,
                        }
                    )
            return out

        env_profiles = hd_mod.default_translation_profiles()
        primary_env = hd_mod.default_translation_profile()
        store_profiles = _store_translation_candidates()
        raw_candidates: list[dict[str, Any]] = []
        if primary_env is not None and primary_env not in env_profiles:
            raw_candidates.append(primary_env)
        raw_candidates.extend(store_profiles)
        if primary_env is not None:
            raw_candidates.append(primary_env)
        raw_candidates.extend(env_profiles)

        candidates: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str]] = set()
        for cand in raw_candidates:
            key = (
                str(cand.get("base_url") or "").rstrip("/"),
                str(cand.get("model") or ""),
                str(cand.get("credential_env") or ""),
            )
            if key not in seen_keys:
                seen_keys.add(key)
                candidates.append(cand)

        if not candidates:
            is_beta = bool(getattr(app.state, "beta_auth", False))
            raise HTTPException(
                422,
                {
                    "code": "translation_model_unavailable",
                    "message": (
                        "请先在左侧「我的 API 密钥」中配置您自己的模型 Key 后再执行中文翻译（内测模式不共享平台额度）。"
                        if is_beta
                        else "未检测到可用翻译模型密钥（需 AUTODL_API_KEY / DASHSCOPE_API_KEY / OPENROUTER_API_KEY / DEEPSEEK_API_KEY / OPENAI_API_KEY 之一）"
                    ),
                },
            )
        errors: list[str] = []
        for cand in candidates:
            try:
                translated = translate_dossier_blocks(
                    dossier,
                    profile=cand,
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
                errors.append(f"{cand.get('model')} ({error})")
        raise HTTPException(
            502,
            {"code": "translation_failed", "message": "中文 1:1 对照翻译失败: " + "; ".join(errors)},
        )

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
        with _read_service(workspace) as service:
            try:
                return LegacyReadOnlyAdapter(service.conn).handoff_fallback(
                    workspace.path.name,
                    target_version_id=target_version,
                    allow_legacy_fallback=True,
                )
            except FrameworkError as error:
                raise _http_error(error) from error

    @app.post("/api/runs/{run_id}/downstream-feedback")
    def downstream_feedback_post(run_id: str, req: DownstreamFeedbackHTTPRequest):
        workspace = get_workspace(run_id)
        require_writable_app_or_workspace(app_readonly=read_only, workspace=workspace)
        from ..experiments.downstream_handoff import ingest_downstream_feedback
        from ..p1a.db import Database
        from ..execution.service import RuntimeService, TERMINAL
        from ..execution.context import execution_scope

        db = Database(workspace.db_path)
        try:
            runtime = RuntimeService(db.conn)
            runtime.initialize()
            round_id = active_round_id_32t(db.conn)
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
        from ..providers.credentials import credential_configured
        from .beta_auth import current_beta_user_id

        env_keys = (
            "AUTODL_API_KEY",
            "DASHSCOPE_API_KEY",
            "SILICONFLOW_API_KEY",
            "OPENROUTER_API_KEY",
            "OPENAI_API_KEY",
            "DEEPSEEK_API_KEY",
        )
        env_status = {k: credential_configured(k) for k in env_keys}
        secret_hints: dict[str, str] = {}
        auth_store = getattr(app.state, "beta_auth_store", None)
        uid = current_beta_user_id()
        if auth_store is not None and uid:
            for item in auth_store.list_secrets(uid):
                env_status[item["env_name"]] = True
                secret_hints[item["env_name"]] = item["key_hint"]
        exec_profiles = []
        if store.writable:
            try:
                exec_profiles = [
                    {
                        "profile_id": p["profile_id"],
                        "version_id": p["version_id"],
                        "mode": p["payload"].get("mode"),
                        "execution_profile": (
                            p["payload"].get("execution_profile")
                            or (p["payload"].get("research_tree") or {}).get("execution_profile")
                            or "tree_research"
                        ),
                        "ready": bool((p.get("validation") or {}).get("ready")),
                    }
                    for p in store.list_executions()
                    if p.get("current") is not False
                ]
            except Exception:
                exec_profiles = []
        return {
            "writable": False if read_only is True else bool(store.writable),
            "can_create_topic": False if read_only is True else (data_root is not None),
            "beta_auth": bool(getattr(app.state, "beta_auth", False)),
            "env_configured": env_status,
            "secret_hints": secret_hints,
            "presets": list(QUICK_PRESETS),
            "existing_execution_profiles": exec_profiles,
        }

    @app.post("/api/quick-setup/apply")
    def quick_setup_apply(req: QuickSetupApplyRequest):
        require_writable_app_or_workspace(app_readonly=read_only)
        if not store.writable:
            raise HTTPException(422, {"code": "data_root_required", "message": "需要可写 --data-root 才能保存一键配置"})
        preset = next((p for p in QUICK_PRESETS if p["preset_id"] == req.preset_id), None)
        if not preset:
            raise HTTPException(404, {"code": "unknown_preset", "message": f"未知预设模板: {req.preset_id}"})

        cred_env = (req.credential_env or preset["credential_env"] or "").strip()
        exec_idem = f"{req.idempotency_key}:exec"

        try:
            store_index = store._index()
            existing_models = {m["profile_id"]: m for m in store.list_models() if m.get("current") is not False}
            existing_execs = {e["profile_id"]: e for e in store.list_executions() if e.get("current") is not False}
        except FrameworkError as error:
            raise _http_error(error) from error

        if preset["mode"] == "fake":
            exec_payload = {
                "mode": "fake",
                "roles": {},
                "execution_profile": req.execution_profile,
                "settings": {"supplement_source": "arxiv", "min_papers": 3, "max_papers": 10},
                "evidence_search_policy": "idea-first-evidence/v3",
                "authorization_scope": "research_plan",
                "research_tree": {
                    "protocol": "tree-pipeline/v2",
                    "execution_profile": req.execution_profile,
                    "completion_target": req.completion_target,
                },
                **(
                    {
                        "final_plan_review_required": True,
                        "plan_closeout_policy": "budget-reserve/v1",
                    }
                    if req.completion_target == "plan_delivered"
                    else {}
                ),
            }
            normalized_exec = ExecutionProfile.model_validate(exec_payload).model_dump(mode="json")
            m_prefix = f"{req.idempotency_key}:m:"
            extra_prefix = f"{req.idempotency_key}:extra:"
            if any(k.startswith(m_prefix) or k.startswith(extra_prefix) for k in store_index["commands"]):
                raise _http_error(FrameworkError("idempotency_conflict", "The command key already belongs to another profile write"))
            prev_exec_cmd = store_index["commands"].get(exec_idem)
            if prev_exec_cmd is not None:
                prev_vid = prev_exec_cmd.get("version_id", "")
                if not isinstance(prev_vid, str) or not prev_vid.startswith("ep-"):
                    raise _http_error(FrameworkError("idempotency_conflict", "The command key already belongs to another profile write"))
                try:
                    prev_exec = store._view(store._read(prev_vid, "execution", store_index), store_index)
                except FrameworkError as error:
                    raise _http_error(error) from error
                if prev_exec["profile_id"] == req.profile_name and prev_exec["payload"] == normalized_exec:
                    return {"status": "ok", "mode": "fake", "execution_profile": prev_exec}
                raise _http_error(FrameworkError("idempotency_conflict", "The command key already belongs to another profile write"))

            prev = existing_execs.get(req.profile_name)
            try:
                saved_exec = store.save_execution(
                    req.profile_name,
                    exec_payload,
                    expected_version=(prev or {}).get("version_id"),
                    idempotency_key=exec_idem,
                )
            except FrameworkError as error:
                raise _http_error(error) from error
            return {"status": "ok", "mode": "fake", "execution_profile": saved_exec}

        preset_cred_env = str(preset.get("credential_env") or "").strip()

        def _build_model_payload(
            profile_id: str,
            spec: dict[str, Any],
            model_name: str,
            family: str,
            parameters: dict[str, Any],
            *,
            base_url_override: str | None = None,
            cred_env_override: str | None = None,
        ) -> dict[str, Any]:
            base_url = (base_url_override or req.custom_base_url or spec["base_url"]).strip()
            spec_cred_env = str(spec.get("credential_env") or "").strip()
            if cred_env_override and cred_env_override.strip():
                model_cred_env = cred_env_override.strip()
            elif spec_cred_env and spec_cred_env != preset_cred_env:
                model_cred_env = spec_cred_env
            elif req.credential_env and req.credential_env.strip():
                model_cred_env = req.credential_env.strip()
            else:
                model_cred_env = spec_cred_env or cred_env
            thinking_enabled = (parameters.get("thinking") or {}).get("type") == "enabled" or (
                bool(parameters.get("reasoning_effort")) and str(parameters.get("reasoning_effort")).strip().lower() != "none"
            )
            structured_mode = (
                str(spec.get("fast_structured_mode") or "json_schema")
                if not thinking_enabled and spec.get("fast_structured_mode")
                else str(spec.get("structured_mode") or "json_schema")
            )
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
                    "mode": structured_mode,
                    "endpoint": base_url.rstrip("/") + "/chat/completions",
                    "evidence": "workbench-preset/v2",
                    "verified": True,
                },
            }
            if thinking_enabled or spec.get("reasoning_in_output") is True:
                payload["reasoning_in_output"] = True
            return payload

        models_list = list(preset["models"])
        if req.primary_model_choice and models_list:
            chosen_idx = next(
                (i for i, m in enumerate(models_list) if _canonical_family(m.get("model_family")) == req.primary_model_choice),
                None,
            )
            if chosen_idx is not None:
                chosen_spec = models_list[chosen_idx]
                others = [m for i, m in enumerate(models_list) if i != chosen_idx]
                if req.primary_model_choice == "qwen":
                    others.sort(key=lambda m: (0 if _canonical_family(m.get("model_family")) == "glm" else (1 if _canonical_family(m.get("model_family")) == "deepseek" else 2)))
                elif req.primary_model_choice == "glm":
                    others.sort(key=lambda m: (0 if _canonical_family(m.get("model_family")) == "qwen" else (1 if _canonical_family(m.get("model_family")) == "deepseek" else 2)))
                models_list = [chosen_spec, *others]

        if not models_list:
            raise HTTPException(
                422,
                {
                    "code": "cross_family_panel_incomplete",
                    "message": "所选预设未定义作者与独立评审模型列表，无法装配实时三异构评审团。",
                    "required_reviewer_families": 3,
                    "configured_reviewer_families": [],
                    "recommended_preset": "hybrid_3family",
                },
            )

        author_spec = models_list[0]
        author_model_name = (
            req.custom_primary_model.strip()
            if req.custom_primary_model and req.custom_primary_model.strip()
            else str(author_spec.get("model") or "").strip()
        )
        inferred_primary_fam = _infer_known_model_family(author_model_name)
        raw_custom_primary_fam = (
            req.custom_primary_model_family.strip()
            if req.custom_primary_model_family and req.custom_primary_model_family.strip()
            else ""
        )
        bad_author = False
        if raw_custom_primary_fam:
            if _has_synthetic_family_suffix(raw_custom_primary_fam):
                bad_author = True
            canon_author = _canonical_family(raw_custom_primary_fam)
            if inferred_primary_fam and inferred_primary_fam != canon_author:
                bad_author = True
            author_family = canon_author or raw_custom_primary_fam
        elif req.custom_primary_model and req.custom_primary_model.strip():
            if inferred_primary_fam:
                canon_author = inferred_primary_fam
                author_family = inferred_primary_fam
            else:
                raw_spec_fam = str(author_spec.get("model_family") or "").strip()
                if _has_synthetic_family_suffix(raw_spec_fam):
                    bad_author = True
                canon_author = _canonical_family(raw_spec_fam)
                author_family = canon_author or raw_spec_fam
        else:
            raw_spec_fam = str(author_spec.get("model_family") or "").strip()
            if _has_synthetic_family_suffix(raw_spec_fam):
                bad_author = True
            canon_author = _canonical_family(raw_spec_fam)
            author_family = canon_author or raw_spec_fam

        if not canon_author or _has_synthetic_family_suffix(author_family):
            bad_author = True

        bad_reviewer = False
        preset_reviewer_families: list[str] = []
        distinct_reviewer_families: list[str] = []
        preset_other_specs_fams = [
            _canonical_family(str(m.get("model_family") or "").strip())
            for m in models_list[2:]
        ]
        for rev_offset, m_spec in enumerate(models_list[1:], start=1):
            raw_m_fam = str(m_spec.get("model_family") or "").strip()
            if _has_synthetic_family_suffix(raw_m_fam):
                bad_reviewer = True
            spec_canon_fam = _canonical_family(raw_m_fam)
            is_custom_rev = rev_offset == 1 and bool(req.custom_reviewer_model and req.custom_reviewer_model.strip())
            rev_model_name = req.custom_reviewer_model.strip() if is_custom_rev else str(m_spec.get("model") or "").strip()
            if is_custom_rev:
                inferred_rev_fam = _infer_known_model_family(rev_model_name)
                eff_fam = inferred_rev_fam or spec_canon_fam
                if (
                    not eff_fam
                    or eff_fam == canon_author
                    or eff_fam in preset_other_specs_fams
                    or rev_model_name.casefold() == author_model_name.casefold()
                ):
                    bad_reviewer = True
            else:
                eff_fam = spec_canon_fam
                if rev_model_name.casefold() == author_model_name.casefold():
                    bad_reviewer = True
            preset_reviewer_families.append(eff_fam)
            if eff_fam and not _has_synthetic_family_suffix(eff_fam) and eff_fam != canon_author and eff_fam not in distinct_reviewer_families:
                distinct_reviewer_families.append(eff_fam)

        extra_reviewer_canon_families: list[str] = []
        seen_extra_families: set[str] = set()
        for extra in req.additional_reviewers:
            raw_extra_fam = extra.model_family.strip()
            if _has_synthetic_family_suffix(raw_extra_fam):
                bad_reviewer = True
            canon_extra = _canonical_family(raw_extra_fam)
            inferred_extra = _infer_known_model_family(extra.model)
            if not canon_extra:
                bad_reviewer = True
            if inferred_extra and inferred_extra != canon_extra:
                bad_reviewer = True
            if canon_extra == canon_author or extra.model.strip().casefold() == author_model_name.casefold():
                bad_reviewer = True
            if canon_extra in seen_extra_families:
                bad_reviewer = True
            seen_extra_families.add(canon_extra)
            extra_reviewer_canon_families.append(canon_extra)
            if canon_extra and not _has_synthetic_family_suffix(raw_extra_fam) and canon_extra != canon_author and canon_extra not in distinct_reviewer_families:
                distinct_reviewer_families.append(canon_extra)

        # Pre-write atomic cross-family independence validation BEFORE mutating os.environ or ProfileStore
        if bad_author or bad_reviewer or len(distinct_reviewer_families) < 3:
            raise HTTPException(
                422,
                {
                    "code": "cross_family_panel_incomplete",
                    "message": (
                        f"实时独立评审至少需要 3 个与作者 ({canon_author or '未指定'}) 不同且互不相同的真实模型家族，"
                        f"当前仅配置了 {len(distinct_reviewer_families)} 个有效独立评审家族: "
                        f"{distinct_reviewer_families or ['无']}。"
                        "请通过 additional_reviewers 补充独立模型家族与凭据，或改用 hybrid_3family 预设。"
                    ),
                    "required_reviewer_families": 3,
                    "configured_reviewer_families": distinct_reviewer_families,
                    "recommended_preset": "hybrid_3family",
                },
            )

        # Build and pre-validate all planned model payloads atomically before any os.environ or disk write
        planned_preset_writes: list[dict[str, Any]] = []
        planned_profile_ids: set[str] = set()
        for idx, m_spec in enumerate(models_list):
            p_id = f"{m_spec['slug']}-primary" if (idx == 0 and m_spec.get("primary_parameters")) else m_spec["slug"]
            model_name = (
                author_model_name
                if idx == 0
                else (
                    req.custom_reviewer_model.strip()
                    if (idx == 1 and req.custom_reviewer_model and req.custom_reviewer_model.strip())
                    else m_spec["model"]
                )
            )
            family = author_family if idx == 0 else preset_reviewer_families[idx - 1]
            params = dict((m_spec.get("primary_parameters") if idx == 0 and m_spec.get("primary_parameters") else m_spec.get("parameters")) or {})
            m_payload = _build_model_payload(p_id, m_spec, model_name, family, params)

            deep_entry: tuple[str, dict[str, Any], str] | None = None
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
                deep_entry = (deep_id, deep_payload, f"{req.idempotency_key}:m:{idx}:deep")

            pol_entry: tuple[str, dict[str, Any], str] | None = None
            if idx == 0 and m_spec.get("policy_parameters"):
                pol_id = f"{m_spec['slug']}-policy"
                pol_payload = _build_model_payload(
                    pol_id, m_spec, model_name, family, dict(m_spec["policy_parameters"])
                )
                pol_entry = (pol_id, pol_payload, f"{req.idempotency_key}:m:policy")

            fast_entry: tuple[str, dict[str, Any], str] | None = None
            if idx == 0 and m_spec.get("fast_parameters"):
                fast_id = f"{m_spec['slug']}-fast"
                fast_payload = _build_model_payload(
                    fast_id, m_spec, model_name, family, dict(m_spec["fast_parameters"])
                )
                fast_entry = (fast_id, fast_payload, f"{req.idempotency_key}:m:fast")

            planned_preset_writes.append(
                {
                    "family": family,
                    "base": (p_id, m_payload, f"{req.idempotency_key}:m:{idx}"),
                    "deep": deep_entry,
                    "policy": pol_entry,
                    "fast": fast_entry,
                }
            )
            for entry in (planned_preset_writes[-1]["base"], deep_entry, pol_entry, fast_entry):
                if entry is not None:
                    planned_profile_ids.add(entry[0])

        planned_extra_writes: list[tuple[str, str, dict[str, Any], str]] = []
        for extra_idx, extra in enumerate(req.additional_reviewers):
            extra_slug = (
                extra.slug.strip()
                if extra.slug and extra.slug.strip()
                else f"qs-{preset['preset_id'].replace('_', '-')}-extra-{extra_idx + 1}"
            )
            if extra_slug in planned_profile_ids:
                raise HTTPException(
                    422,
                    {
                        "code": "duplicate_reviewer_profile_id",
                        "message": f"额外评审模型 profile_id 冲突: {extra_slug}",
                    },
                )
            planned_profile_ids.add(extra_slug)
            extra_spec = {
                "account_id": (extra.account_id.strip() if extra.account_id and extra.account_id.strip() else extra_slug),
                "rate_group": extra.rate_group.strip() or "default",
                "base_url": extra.base_url.strip(),
                "credential_env": extra.credential_env.strip(),
                "context_window": extra.context_window,
                "max_output_tokens": extra.max_output_tokens,
                "input_microusd": extra.input_microusd,
                "output_microusd": extra.output_microusd,
                **(
                    {"cached_input_microusd": extra.cached_input_microusd}
                    if extra.cached_input_microusd is not None
                    else {}
                ),
            }
            extra_fam = extra_reviewer_canon_families[extra_idx]
            extra_payload = _build_model_payload(
                extra_slug,
                extra_spec,
                extra.model.strip(),
                extra_fam,
                dict(extra.parameters),
                base_url_override=extra.base_url.strip(),
                cred_env_override=extra.credential_env.strip(),
            )
            planned_extra_writes.append(
                (
                    extra_fam,
                    extra_slug,
                    extra_payload,
                    f"{req.idempotency_key}:extra:{extra_idx}",
                )
            )

        all_planned_payloads: list[tuple[str, dict[str, Any], str]] = []
        for item in planned_preset_writes:
            all_planned_payloads.append(item["base"])
            for k in ("deep", "policy", "fast"):
                if item[k] is not None:
                    all_planned_payloads.append(item[k])
        for _, pid, payload, m_idem in planned_extra_writes:
            all_planned_payloads.append((pid, payload, m_idem))

        planned_model_versions: dict[str, str] = {}
        for pid, payload, m_idem in all_planned_payloads:
            val_res = store.validate_model(payload)
            if not val_res["valid"]:
                err_codes = ", ".join(e["code"] for e in val_res["errors"])
                raise HTTPException(
                    422,
                    {
                        "code": "invalid_profile",
                        "message": f"模型配置 {pid} 校验失败: {err_codes}",
                    },
                )
            normalized_mp = ModelProfile.model_validate(payload).model_dump(mode="json")
            planned_model_versions[m_idem] = "mp-" + digest({"kind": "model", "profile_id": pid, "payload": normalized_mp})

        planned_primary_v = planned_model_versions[planned_preset_writes[0]["base"][2]]
        planned_primary_deep_v = (
            planned_model_versions[planned_preset_writes[0]["deep"][2]]
            if planned_preset_writes[0]["deep"] is not None
            else planned_primary_v
        )
        planned_primary_fast_v = (
            planned_model_versions[planned_preset_writes[0]["fast"][2]]
            if planned_preset_writes[0]["fast"] is not None
            else planned_primary_v
        )
        planned_reviewer_entries: list[tuple[str, str]] = [
            (
                item["family"],
                planned_model_versions[item["deep"][2]] if item["deep"] is not None else planned_model_versions[item["base"][2]],
            )
            for item in planned_preset_writes[1:]
            if item["family"] != canon_author
        ]
        planned_reviewer_entries.extend(
            (norm_fam, planned_model_versions[m_idem])
            for norm_fam, _, _, m_idem in planned_extra_writes
        )
        panel_versions: list[str] = []
        standby_versions: list[str] = []
        seen_panel_families: set[str] = set()
        for norm_fam, ver_id in planned_reviewer_entries:
            if norm_fam and norm_fam != canon_author and norm_fam not in seen_panel_families:
                seen_panel_families.add(norm_fam)
                if len(panel_versions) < 3:
                    panel_versions.append(ver_id)
                else:
                    standby_versions.append(ver_id)

        rev_deep_v = panel_versions[0]
        has_independent_comparator = len(panel_versions) >= 1
        roles_map: dict[str, Any] = {
            "fast_extract": planned_primary_fast_v,
            "author_reasoning": planned_primary_deep_v,
            "review_panel": panel_versions,
            **({"standby_review_panel": standby_versions} if standby_versions else {}),
            "arbiter": rev_deep_v,
        }

        exec_payload = {
            "mode": "live",
            "roles": roles_map,
            "execution_profile": req.execution_profile,
            "settings": {"supplement_source": ",".join(DEFAULT_SEARCH_SOURCES), "min_papers": 3, "max_papers": 10},
            "evidence_search_policy": "idea-first-evidence/v3",
            "authorization_scope": "research_plan",
            "wire_fallback_policy": "wire-channel-downgrade/v1",
            "output_adaptation_policy": "prose-format-adaptation/v1",
            "review_panel_resilience": "panel-resilience/v1",
            "research_tree": {
                "protocol": "tree-pipeline/v2",
                "execution_profile": req.execution_profile,
                "completion_target": req.completion_target,
            },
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
        normalized_exec = ExecutionProfile.model_validate(exec_payload).model_dump(mode="json")

        # Pre-write atomic idempotency check BEFORE any ProfileStore write or os.environ mutation
        m_prefix = f"{req.idempotency_key}:m:"
        extra_prefix = f"{req.idempotency_key}:extra:"
        existing_model_cmds = {
            k: v.get("version_id")
            for k, v in store_index["commands"].items()
            if k.startswith(m_prefix) or k.startswith(extra_prefix)
        }
        prev_exec_cmd = store_index["commands"].get(exec_idem)
        if prev_exec_cmd is not None:
            prev_vid = prev_exec_cmd.get("version_id", "")
            if not isinstance(prev_vid, str) or not prev_vid.startswith("ep-"):
                raise _http_error(FrameworkError("idempotency_conflict", "The command key already belongs to another profile write"))
            try:
                prev_exec = store._view(store._read(prev_vid, "execution", store_index), store_index)
            except FrameworkError as error:
                raise _http_error(error) from error
            from ..providers.credentials import credential_configured, scoped_credentials
            from .beta_auth import current_beta_user_id

            is_beta = bool(getattr(app.state, "beta_auth", False))
            auth_store = getattr(app.state, "beta_auth_store", None)
            uid = current_beta_user_id()

            if (
                prev_exec["profile_id"] == req.profile_name
                and prev_exec["payload"] == normalized_exec
                and existing_model_cmds == planned_model_versions
            ):
                if is_beta and auth_store is not None and uid:
                    if req.session_api_key and req.session_api_key.strip() and cred_env:
                        auth_store.put_secret(uid, cred_env, req.session_api_key.strip())
                    for extra in req.additional_reviewers:
                        extra_cenv = extra.credential_env.strip()
                        if extra.session_api_key and extra.session_api_key.strip() and extra_cenv:
                            auth_store.put_secret(uid, extra_cenv, extra.session_api_key.strip())
                    with scoped_credentials(auth_store.decrypt_user_secrets(uid), allow_env_fallback=False):
                        try:
                            fresh_idx = store._index()
                            refreshed_exec = store._view(store._read(prev_vid, "execution", fresh_idx), fresh_idx)
                        except FrameworkError as error:
                            raise _http_error(error) from error
                        cred_ok = bool(cred_env and credential_configured(cred_env))
                else:
                    if req.session_api_key and req.session_api_key.strip() and cred_env:
                        os.environ[cred_env] = req.session_api_key.strip()
                    for extra in req.additional_reviewers:
                        extra_cenv = extra.credential_env.strip()
                        if extra.session_api_key and extra.session_api_key.strip() and extra_cenv:
                            os.environ[extra_cenv] = extra.session_api_key.strip()
                    try:
                        fresh_idx = store._index()
                        refreshed_exec = store._view(store._read(prev_vid, "execution", fresh_idx), fresh_idx)
                    except FrameworkError as error:
                        raise _http_error(error) from error
                    cred_ok = bool(cred_env and credential_configured(cred_env))
                return {
                    "status": "ok",
                    "mode": "live",
                    "credential_configured": cred_ok,
                    "execution_profile": refreshed_exec,
                }
            raise _http_error(FrameworkError("idempotency_conflict", "The command key already belongs to another profile write"))

        if any(
            k not in planned_model_versions or planned_model_versions[k] != v
            for k, v in existing_model_cmds.items()
        ):
            raise _http_error(FrameworkError("idempotency_conflict", "The command key already belongs to another profile write"))

        try:
            for pid, m_payload, m_idem in all_planned_payloads:
                expected_mp_ver = planned_model_versions[m_idem]
                prev_m_cmd = store_index["commands"].get(m_idem)
                if prev_m_cmd is not None and prev_m_cmd.get("version_id") == expected_mp_ver and expected_mp_ver in store_index["versions"]:
                    continue
                prev_m = existing_models.get(pid)
                store.save_model(
                    pid,
                    m_payload,
                    expected_version=(prev_m or {}).get("version_id"),
                    idempotency_key=m_idem,
                )
        except FrameworkError as error:
            raise _http_error(error) from error

        # All models persisted cleanly; store per-user encrypted secrets in beta mode, or session env in single-user mode
        from ..providers.credentials import credential_configured, scoped_credentials
        from .beta_auth import current_beta_user_id

        is_beta = bool(getattr(app.state, "beta_auth", False))
        auth_store = getattr(app.state, "beta_auth_store", None)
        uid = current_beta_user_id()

        if is_beta and auth_store is not None and uid:
            prev_secrets = auth_store.decrypt_user_secrets(uid)
            touched_envs: set[str] = set()
            try:
                if req.session_api_key and req.session_api_key.strip() and cred_env:
                    auth_store.put_secret(uid, cred_env, req.session_api_key.strip())
                    touched_envs.add(cred_env)
                for extra in req.additional_reviewers:
                    extra_cenv = extra.credential_env.strip()
                    if extra.session_api_key and extra.session_api_key.strip() and extra_cenv:
                        auth_store.put_secret(uid, extra_cenv, extra.session_api_key.strip())
                        touched_envs.add(extra_cenv)
                with scoped_credentials(auth_store.decrypt_user_secrets(uid), allow_env_fallback=False):
                    prev_e = existing_execs.get(req.profile_name)
                    saved_exec = store.save_execution(
                        req.profile_name,
                        exec_payload,
                        expected_version=(prev_e or {}).get("version_id"),
                        idempotency_key=exec_idem,
                    )
                    cred_ok = bool(cred_env and credential_configured(cred_env))
            except FrameworkError as error:
                for k in touched_envs:
                    if k in prev_secrets:
                        auth_store.put_secret(uid, k, prev_secrets[k])
                    else:
                        auth_store.delete_secret(uid, k)
                raise _http_error(error) from error
            except Exception:
                for k in touched_envs:
                    if k in prev_secrets:
                        auth_store.put_secret(uid, k, prev_secrets[k])
                    else:
                        auth_store.delete_secret(uid, k)
                raise
            return {
                "status": "ok",
                "mode": "live",
                "credential_configured": cred_ok,
                "execution_profile": saved_exec,
            }

        env_backup: dict[str, str | None] = {}
        try:
            if req.session_api_key and req.session_api_key.strip() and cred_env:
                env_backup.setdefault(cred_env, os.environ.get(cred_env))
                os.environ[cred_env] = req.session_api_key.strip()
            for extra in req.additional_reviewers:
                extra_cenv = extra.credential_env.strip()
                if extra.session_api_key and extra.session_api_key.strip() and extra_cenv:
                    env_backup.setdefault(extra_cenv, os.environ.get(extra_cenv))
                    os.environ[extra_cenv] = extra.session_api_key.strip()

            prev_e = existing_execs.get(req.profile_name)
            saved_exec = store.save_execution(
                req.profile_name,
                exec_payload,
                expected_version=(prev_e or {}).get("version_id"),
                idempotency_key=exec_idem,
            )
        except FrameworkError as error:
            for k, old_val in env_backup.items():
                if old_val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old_val
            raise _http_error(error) from error
        except Exception:
            for k, old_val in env_backup.items():
                if old_val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old_val
            raise

        return {
            "status": "ok",
            "mode": "live",
            "credential_configured": bool(cred_env and credential_configured(cred_env)),
            "execution_profile": saved_exec,
        }

    @app.post("/api/quick-start-topic", status_code=202)
    async def quick_start_topic(request: Request):
        from contextvars import copy_context
        from .beta_auth import current_beta_user_id, read_validated_pdf_uploads

        require_writable_app_or_workspace(app_readonly=read_only)
        resolver = getattr(app.state, "resolve_topic_root", None)
        eff_topic_root = resolver() if callable(resolver) else topic_root
        if eff_topic_root is None:
            raise HTTPException(422, {"code": "data_root_required", "message": "需要可写 --data-root 才能创建并启动课题"})
        owner_uid = current_beta_user_id() if getattr(app.state, "beta_auth", False) else None
        max_upload_bytes = int(getattr(app.state, "max_upload_bytes", 30 * 1024 * 1024))
        content_type = (request.headers.get("content-type") or "").lower()
        upload_items: list[Any] = []
        if "application/json" in content_type:
            try:
                raw_body = await request.json()
            except (ValueError, TypeError) as error:
                raise HTTPException(422, {"code": "invalid_request", "message": "Invalid JSON body"}) from error
            if not isinstance(raw_body, dict):
                raise HTTPException(422, {"code": "invalid_request", "message": "JSON body must be an object"})
        else:
            form = await request.form()
            raw_body = {k: v for k, v in form.items() if k != "files" and not hasattr(v, "read")}
            upload_items = [v for k, v in form.multi_items() if k == "files" and hasattr(v, "read")]
        try:
            parsed = QuickStartTopicRequest.model_validate(raw_body)
        except Exception as error:
            raise HTTPException(422, {"code": "invalid_request", "message": f"Invalid quick-start parameters: {error}"}) from error

        clean_topic = " ".join(parsed.topic.split())
        if len(clean_topic) < 3:
            raise HTTPException(400, {"code": "invalid_topic", "message": "研究主题至少需要 3 个字符"})
        try:
            resolved_cfg = store.resolve_execution(parsed.execution_profile_version, purpose="policy")
        except FrameworkError as error:
            raise _http_error(error) from error

        chosen_execution_profile: Literal["linear_fast", "tree_research", "rsi_closed_loop"] = (
            parsed.execution_profile
            or resolved_cfg.get("execution_profile")
            or (resolved_cfg.get("research_tree") or {}).get("execution_profile")
            or "tree_research"
        )
        mode: Literal["fake", "live"] = "live" if resolved_cfg.get("mode") == "live" else "fake"
        budget_microusd = max(100_000, int(round(float(parsed.budget_usd) * 1_000_000))) if mode == "live" else 500_000
        idem = parsed.idempotency_key.strip() or ("quickstart-" + hashlib.sha256(f"{clean_topic}:{time.time_ns()}".encode()).hexdigest()[:16])
        user_constraints = tuple(x.strip() for x in parsed.constraints.splitlines() if x.strip())
        out_of_scope = tuple(x.strip() for x in parsed.exclusions.splitlines() if x.strip())

        from .server import Workspace

        eff_topic_root.mkdir(parents=True, exist_ok=True)
        staged_tmp = Path(tempfile.mkdtemp(prefix="edara-qs-"))
        try:
            upload_paths = await read_validated_pdf_uploads(
                upload_items,
                staged_tmp,
                max_bytes=max_upload_bytes,
                ignore_non_pdf=True,
            )
            reuse_run_id = (parsed.reuse_inputs_from_run_id or "").strip()
            if reuse_run_id and not upload_paths:
                import shutil as _shutil_reuse
                src_ws = get_workspace(reuse_run_id)
                src_owner = getattr(src_ws, "owner_user_id", None)
                if owner_uid is not None and src_owner is not None and src_owner != owner_uid:
                    raise HTTPException(403, {"code": "forbidden", "message": "无权复用其他用户的课题附件"})
                src_inputs = src_ws.path / "inputs"
                title_by_name: dict[str, str] = {}
                src_topic_json = src_ws.path / "topic.json"
                if src_topic_json.is_file():
                    try:
                        src_meta = json.loads(src_topic_json.read_text(encoding="utf-8"))
                        for doc in (src_meta.get("documents") or ()) if isinstance(src_meta, dict) else ():
                            if isinstance(doc, dict) and doc.get("path") and doc.get("title"):
                                title_by_name[Path(str(doc["path"])).name] = str(doc["title"]).strip()
                    except Exception:
                        pass
                if src_inputs.is_dir():
                    for pdf_file in sorted(src_inputs.iterdir()):
                        if pdf_file.is_file() and pdf_file.suffix.lower() == ".pdf":
                            orig_title = title_by_name.get(pdf_file.name)
                            safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", orig_title).strip("._-")[:80] if orig_title else ""
                            dst_name = f"{safe_stem}.pdf" if safe_stem else pdf_file.name
                            dst = staged_tmp / dst_name
                            if dst.exists():
                                dst = staged_tmp / pdf_file.name
                            _shutil_reuse.copy2(pdf_file, dst)
                            upload_paths.append(dst)
        except Exception:
            import shutil as _shutil_err
            _shutil_err.rmtree(staged_tmp, ignore_errors=True)
            raise

        from ..p1a.db import Database
        from ..topic import service as topic_svc

        ev_policy = resolved_cfg.get("evidence_search_policy") or "idea-first-evidence/v3"
        try:
            created = topic_svc.create(
                eff_topic_root,
                clean_topic,
                mode="upload" if upload_paths else "scout",
                files=upload_paths,
                evidence_search_policy=ev_policy,
                allow_duplicate=True,
            )
        finally:
            import shutil as _shutil_init
            _shutil_init.rmtree(staged_tmp, ignore_errors=True)

        ws_path = Path(created["workspace"]).resolve()

        doc_list = [
            {"document_sha256": d["sha256"], "title": d.get("title"), "exists": True}
            for d in (created.get("documents") or [])
            if d.get("sha256")
        ]

        workspace = Workspace(
            ws_path,
            translation_cache_root=cache_root,
            owner_user_id=owner_uid,
            summary_cache_dir=getattr(app.state, "summary_cache_dir", None),
        )
        registry[workspace.run_id] = workspace
        boot_ready = threading.Event()

        def _background_launch():
            from ..execution.service import RuntimeService
            from ..execution.context import execution_scope

            try:
                planner_prof = (
                    resolved_cfg.get("author_reasoning")
                    or resolved_cfg.get("author_model_config")
                    or resolved_cfg.get("topic_model_config")
                    or resolved_cfg.get("policy_model_config")
                )

                w_db = Database(ws_path / "research.db")
                round_id = None
                started_scope = None
                started_round = None
                proposed: dict[str, Any] = {}
                try:
                    if mode == "live":
                        w_db.meta_set("research_mode", "live")
                    r_svc = ResearchService(w_db.conn)
                    r_svc.initialize()
                    rt_svc = RuntimeService(w_db.conn)
                    rt_svc.initialize()

                    if mode == "live" and planner_prof:
                        from ..p1a.client import LiveModelClient
                        from ..topic.planner import TopicPlanner

                        client = LiveModelClient(w_db, planner_prof, budget_microusd=budget_microusd, phase="topic")
                        planner_api = TopicPlanner(client, min_papers=3, max_papers=10)
                        plan_obj = planner_api.plan(
                            clean_topic,
                            context={
                                "user_constraints": list(user_constraints),
                                "out_of_scope": list(out_of_scope),
                                "seed_documents": [{"title": d.get("title"), "sha256": d["document_sha256"]} for d in doc_list],
                            },
                        )
                        all_rq_ids = [f"rq-{i}" for i in range(1, len(plan_obj.research_questions) + 1)]
                        scope_ids = (
                            [f"rq-{i}" for i in plan_obj.scope_question_indices]
                            if plan_obj.scope_question_indices
                            else all_rq_ids
                        )
                        req_by_stage = (
                            {
                                stg: [f"rq-{i}" for i in plan_obj.required_question_indices_by_stage[stg]]
                                for stg in ("idea", "method", "proposal")
                            }
                            if plan_obj.required_question_indices_by_stage
                            else {
                                "idea": ["rq-1"],
                                "method": scope_ids,
                                "proposal": scope_ids,
                            }
                        )
                        contract_in = {
                            "topic": clean_topic,
                            "rq_ids": all_rq_ids,
                            "research_questions": list(plan_obj.research_questions),
                            "scope_rq_ids": scope_ids,
                            "required_rq_ids_by_stage": req_by_stage,
                            "user_constraints": list(user_constraints),
                            "out_of_scope": list(out_of_scope),
                        }
                    else:
                        contract_in = {
                            "topic": clean_topic,
                            "rq_ids": ["rq-1", "rq-2"],
                            "research_questions": [
                                f"在给定边界下，影响「{clean_topic}」有效性的核心机制与可证伪条件是什么？",
                                "与匹配基线相比，最小受控实验如何排除主要替代解释？",
                            ],
                            "scope_rq_ids": ["rq-1", "rq-2"],
                            "required_rq_ids_by_stage": {
                                "idea": ["rq-1"],
                                "method": ["rq-1", "rq-2"],
                                "proposal": ["rq-1", "rq-2"],
                            },
                            "user_constraints": list(user_constraints),
                            "out_of_scope": list(out_of_scope),
                        }

                    boot_exec = rt_svc.submit(
                        {"kind": "topic_bootstrap", "request": {"topic": clean_topic, "mode": mode}},
                        idempotency_key=f"http:{idem}:bootstrap",
                        source="human",
                        actor="user",
                        budget_microusd=0,
                        config={"mode": mode},
                    )
                    with execution_scope(w_db, kind="topic_bootstrap", execution_id=boot_exec["execution_id"]):
                        contract = r_svc.register_contract(contract_in)
                        # TreePipelineEngine (tree-pipeline/v2) natively performs ContraCrow + Pairwise Elo +
                        # targeted novelty search + 3-seat blind review without legacy candidate-comparison/v2 locks.
                        mandate = ensure_mandate_32t(
                            w_db.conn,
                            contract["version_id"],
                            require_supplementary_search=True,
                            evidence_search_policy=ev_policy,
                            idea_portfolio=None,
                            job_id=boot_exec["execution_id"],
                        )
                        rt_svc.finish(
                            boot_exec["execution_id"],
                            result={"contract_version": contract["version_id"], "mandate_version": mandate["mandate_version"]},
                        )
                    boot_ready.set()

                    effective_scope = resolved_cfg.get("research_scope")
                    target_goal = (resolved_cfg.get("research_tree") or {}).get("completion_target", "plan_delivered")
                    round_req = {
                        "expected_round_id": active_round_id_32t(w_db.conn),
                        "expected_topic_contract_version": contract["version_id"],
                        "expected_mandate_version": mandate["mandate_version"],
                        "evidence_search_policy": ev_policy,
                        "materials": {"papers": [], "documents": doc_list},
                        "original_inputs": doc_list,
                        "completion_target": target_goal,
                        **({"research_scope": effective_scope} if effective_scope is not None else {}),
                        "reason": "由研究工作台向导初始化首轮研究范围",
                    }
                    proposed = round_preview_32t(w_db.conn, round_req)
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
                            started_round = round_start_32t(
                                w_db.conn,
                                proposed,
                                idempotency_key=f"{idem}:round1",
                                execution_context={"source": "human", "actor": "user", "execution_id": exec_rec["execution_id"]},
                            )
                            round_id = started_round["round_id"]
                            started_scope = effective_scope
                            if has_table(w_db.conn, "research_commands"):
                                from ..execution.store import canonical, now as _now, transaction as _tx
                                rc_payload = {
                                    "round_id": round_id,
                                    "contract_version": contract["version_id"],
                                    "execution_id": exec_rec["execution_id"],
                                }
                                with _tx(w_db.conn):
                                    w_db.conn.execute(
                                        "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) "
                                        "VALUES(?,?,?,?,?,?)",
                                        (
                                            f"round-contract:{round_id}",
                                            digest(rc_payload),
                                            "research_round_contract",
                                            exec_rec["execution_id"],
                                            canonical(rc_payload),
                                            _now(),
                                        ),
                                    )
                            rt_svc.finish(exec_rec["execution_id"], result=started_round)
                finally:
                    w_db.close()

                if parsed.auto_start and round_id:
                    round_processing_policy = (
                        started_round["processing_policy"]
                        if isinstance(started_round, dict) and "processing_policy" in started_round
                        else (proposed.get("processing_policy") or _FRESH_PROCESSING)
                    )
                    start_cfg = {k: v for k, v in resolved_cfg.items() if k not in {"max_steps", "auto_continue"}}
                    start_cfg = merge_parser_defaults(start_cfg, getattr(app.state, "policy_defaults", None))
                    start_cfg.update({
                        "mode": mode,
                        "execute": True,
                        "budget_microusd": budget_microusd,
                        "allow_new_version": False,
                        "round_id": round_id,
                        "processing_policy": round_processing_policy,
                        "policy_protocol": "tree-pipeline/v2",
                        "engine": "tree",
                        "execution_profile": chosen_execution_profile,
                        "research_tree": {
                            **(resolved_cfg.get("research_tree") or {}),
                            "protocol": "tree-pipeline/v2",
                            "execution_profile": chosen_execution_profile,
                            "completion_target": target_goal,
                        },
                        "policy_guidance_version": resolved_cfg.get("policy_guidance_version") or "goal-context/v8",
                        "rubric_policy": resolved_cfg.get("rubric_policy") or ("stage-rubrics/v11" if mode == "live" else "stage-rubrics/v2"),
                        "supplement_admission_mode": "live" if mode == "live" else "fake",
                        "evidence_search_policy": ev_policy,
                        "require_supplementary_search": True,
                        **({"research_scope": started_scope} if started_scope is not None else {}),
                    })
                    start_cfg.pop("author_review_routing", None)
                    start_kwargs = {"idempotency_key": f"{idem}:policy"}
                    if owner_uid is not None:
                        start_kwargs["owner_user_id"] = owner_uid
                    app.state.policy_workers.start(ws_path, start_cfg, **start_kwargs)
            except Exception as exc:
                boot_ready.set()
                if (ws_path / "research.db").exists():
                    err_db = Database(ws_path / "research.db")
                    try:
                        err_db.event("workbench", "quickstart_error", workspace.run_id, {"error": str(exc)})
                    finally:
                        err_db.close()

        if mode == "fake":
            _background_launch()
        else:
            launch_ctx = copy_context()
            threading.Thread(
                target=launch_ctx.run,
                args=(_background_launch,),
                name=f"edara-qs-{workspace.run_id}",
                daemon=True,
            ).start()
            boot_ready.wait(timeout=0.35)

        return {
            "status": "accepted",
            "run_id": workspace.run_id,
            "workspace": str(ws_path),
            "topic": clean_topic,
            "mode": mode,
            "execution_profile": chosen_execution_profile,
            "policy_protocol": "tree-pipeline/v2",
            "auto_start": parsed.auto_start,
        }

    def _preset_role_templates() -> list[dict[str, Any]]:
        """Project single-key live QUICK_PRESETS into per-role quick-fill templates."""
        templates: list[dict[str, Any]] = []
        for preset in QUICK_PRESETS:
            if preset.get("mode") != "live":
                continue
            pid = str(preset.get("preset_id") or "")
            if pid not in ("autodl_single_key", "dashscope_single_key", "siliconflow_single_key", "openrouter_single_key"):
                continue
            models = list(preset.get("models") or ())
            if len(models) < 4:
                continue
            author_m = models[0]
            rev_ms = models[1:4]
            standby_m = models[4] if len(models) > 4 else rev_ms[0]
            arbiter_m = rev_ms[0]
            role_map = {
                "author_reasoning": {
                    "base_url": author_m["base_url"],
                    "model": author_m["model"],
                    "model_family": author_m["model_family"],
                },
                "fast_extract": {
                    "base_url": author_m["base_url"],
                    "model": author_m["model"],
                    "model_family": author_m["model_family"],
                },
                "reviewer_1": {
                    "base_url": rev_ms[0]["base_url"],
                    "model": rev_ms[0]["model"],
                    "model_family": rev_ms[0]["model_family"],
                },
                "reviewer_2": {
                    "base_url": rev_ms[1]["base_url"],
                    "model": rev_ms[1]["model"],
                    "model_family": rev_ms[1]["model_family"],
                },
                "reviewer_3": {
                    "base_url": rev_ms[2]["base_url"],
                    "model": rev_ms[2]["model"],
                    "model_family": rev_ms[2]["model_family"],
                },
                "arbiter": {
                    "base_url": arbiter_m["base_url"],
                    "model": arbiter_m["model"],
                    "model_family": arbiter_m["model_family"],
                },
                "standby": {
                    "base_url": standby_m["base_url"],
                    "model": standby_m["model"],
                    "model_family": standby_m["model_family"],
                },
            }
            templates.append(
                {
                    "template_id": pid,
                    "title": preset["title"],
                    "description": preset["description"],
                    "roles": role_map,
                }
            )
        return templates

    def _find_preset_model_spec(base_url: str, model_name: str) -> dict[str, Any] | None:
        norm_url = base_url.strip().rstrip("/").casefold()
        norm_model = model_name.strip().casefold()
        for preset in QUICK_PRESETS:
            for spec in preset.get("models") or ():
                if (
                    str(spec.get("base_url") or "").strip().rstrip("/").casefold() == norm_url
                    and str(spec.get("model") or "").strip().casefold() == norm_model
                ):
                    return spec
        return None

    def _current_role_config_snapshot() -> dict[str, Any]:
        from ..providers.credentials import credential_configured
        from .beta_auth import current_beta_user_id

        beta_store = getattr(app.state, "beta_auth_store", None)
        uid = current_beta_user_id() if beta_store is not None else None
        secret_hints: dict[str, str] = {}
        if beta_store is not None and uid:
            for item in beta_store.list_secrets(uid):
                secret_hints[item["env_name"]] = item["key_hint"]

        store = getattr(app.state, "profile_store", None)
        active_ep_ver: str | None = None
        active_ep_id: str | None = None
        active_exec_profile = "linear_fast"
        resolved_roles: dict[str, dict[str, Any]] = {}
        if store is not None:
            try:
                execs = store.list_executions()
                live_execs = [
                    ep for ep in execs
                    if isinstance(ep, dict)
                    and ep.get("current") is not False
                    and (ep.get("payload") or {}).get("mode") == "live"
                ]
                chosen_ep = (
                    next((ep for ep in live_execs if ep.get("profile_id") == "role-config-active"), None)
                    or (live_execs[0] if live_execs else None)
                )
                if chosen_ep:
                    active_ep_ver = chosen_ep.get("version_id")
                    active_ep_id = chosen_ep.get("profile_id")
                    active_exec_profile = str((chosen_ep.get("payload") or {}).get("execution_profile") or "linear_fast")
                    resolved = store.resolve_execution(active_ep_ver, purpose="policy")
                    if isinstance(resolved.get("author_reasoning"), dict):
                        resolved_roles["author_reasoning"] = resolved["author_reasoning"]
                    if isinstance(resolved.get("fast_extract"), dict):
                        resolved_roles["fast_extract"] = resolved["fast_extract"]
                    panel = resolved.get("review_panel") or []
                    for idx in range(min(3, len(panel))):
                        if isinstance(panel[idx], dict):
                            resolved_roles[f"reviewer_{idx + 1}"] = panel[idx]
                    if isinstance(resolved.get("arbiter"), dict):
                        resolved_roles["arbiter"] = resolved["arbiter"]
                    standby_list = resolved.get("standby_review_panel") or []
                    if standby_list and isinstance(standby_list[0], dict):
                        resolved_roles["standby"] = standby_list[0]
            except Exception:
                pass

        default_tpl = (_preset_role_templates() or [{}])[0].get("roles") or {}
        role_rows: list[dict[str, Any]] = []
        all_required_ready = bool(active_ep_ver)
        for slot in SYSTEM_ROLE_SLOTS:
            rid = slot["role_id"]
            cur = resolved_roles.get(rid) or {}
            fallback = default_tpl.get(rid) or {}
            bound_env = str(cur.get("credential_env") or slot["credential_env"]).strip()
            key_ok = bool(credential_configured(bound_env) or credential_configured(slot["credential_env"]))
            hint = secret_hints.get(bound_env) or secret_hints.get(slot["credential_env"]) or ""
            enabled = True if slot["required"] else (bool(cur) if active_ep_ver else True)
            if slot["required"] and (not cur.get("model") or not cur.get("base_url") or not key_ok):
                all_required_ready = False
            role_rows.append(
                {
                    **slot,
                    "enabled": enabled,
                    "credential_env": bound_env,
                    "base_url": str(cur.get("base_url") or fallback.get("base_url") or ""),
                    "model": str(cur.get("model") or fallback.get("model") or ""),
                    "model_family": str(cur.get("model_family") or fallback.get("model_family") or ""),
                    "key_configured": key_ok,
                    "key_hint": hint,
                }
            )
        return {
            "beta_auth": beta_store is not None,
            "ready": all_required_ready,
            "active_profile_id": active_ep_id,
            "active_profile_version_id": active_ep_ver,
            "execution_profile": active_exec_profile,
            "roles": role_rows,
            "templates": _preset_role_templates(),
        }

    @app.get("/api/role-config")
    def get_role_config():
        return _current_role_config_snapshot()

    @app.post("/api/role-config/apply")
    def apply_role_config(req: RoleConfigApplyRequest):
        require_writable_app_or_workspace(app_readonly=read_only)
        from ..providers.credentials import credential_configured
        from .beta_auth import current_beta_user_id

        store = getattr(app.state, "profile_store", None)
        if store is None:
            raise HTTPException(500, {"code": "profile_store_missing", "message": "Workbench profile store 未初始化。"})

        beta_store = getattr(app.state, "beta_auth_store", None)
        uid = current_beta_user_id() if beta_store is not None else None
        if beta_store is not None and not uid:
            raise HTTPException(401, {"code": "auth_required", "message": "请先登录内测账号。"})

        prev_snap = _current_role_config_snapshot()
        prev_by_role = {r["role_id"]: r for r in prev_snap["roles"]}
        slot_meta = {s["role_id"]: s for s in SYSTEM_ROLE_SLOTS}
        input_by_role = {item.role_id: item for item in req.roles}

        normalized: dict[str, dict[str, Any]] = {}
        for slot in SYSTEM_ROLE_SLOTS:
            rid = slot["role_id"]
            item = input_by_role.get(rid)
            if item is None:
                if slot["required"]:
                    raise HTTPException(422, {"code": "role_missing", "message": f"缺少必填角色配置：{slot['title']}"})
                continue
            if not slot["required"] and not item.enabled:
                continue
            base_url = item.base_url.strip().rstrip("/")
            model_name = item.model.strip()
            if not (base_url.startswith("http://") or base_url.startswith("https://")):
                raise HTTPException(
                    422,
                    {"code": "invalid_base_url", "message": f"角色「{slot['title']}」的接口地址必须以 http:// 或 https:// 开头。"},
                )
            if not model_name:
                raise HTTPException(
                    422,
                    {"code": "invalid_model", "message": f"请为角色「{slot['title']}」填写模型名称。"},
                )
            inferred_fam = _infer_known_model_family(model_name)
            raw_fam = item.model_family.strip()
            if raw_fam and _has_synthetic_family_suffix(raw_fam):
                raise HTTPException(
                    422,
                    {"code": "synthetic_family_forbidden", "message": f"角色「{slot['title']}」不允许使用伪造家族后缀（{raw_fam}）。"},
                )
            family = _canonical_family(raw_fam) if raw_fam else inferred_fam
            if not family:
                family = re.sub(r"[^a-z0-9]+", "-", model_name.lower()).strip("-")[:24] or "custom"
            new_key = (item.api_key or "").strip()
            prev_env = str((prev_by_role.get(rid) or {}).get("credential_env") or slot["credential_env"]).strip()
            target_env = slot["credential_env"]
            if new_key:
                effective_env = target_env
            elif credential_configured(target_env):
                effective_env = target_env
            elif credential_configured(prev_env):
                effective_env = prev_env
            else:
                raise HTTPException(
                    422,
                    {"code": "credential_missing", "message": f"角色「{slot['title']}」尚未配置 API Key，请填入密钥后保存。"},
                )
            normalized[rid] = {
                "slot": slot,
                "base_url": base_url,
                "model": model_name,
                "model_family": family,
                "credential_env": effective_env,
                "new_key": new_key,
            }

        author_fam = normalized["author_reasoning"]["model_family"]
        rev_fams = [normalized[f"reviewer_{i}"]["model_family"] for i in (1, 2, 3)]
        for idx, rfam in enumerate(rev_fams, 1):
            if rfam == author_fam:
                raise HTTPException(
                    422,
                    {
                        "code": "cross_family_violation",
                        "message": f"独立盲审席位 {idx} 的模型家族（{rfam}）不能与主笔（{author_fam}）相同，请更换不同家族模型。",
                    },
                )
        if len(set(rev_fams)) < 3:
            raise HTTPException(
                422,
                {
                    "code": "cross_family_panel_incomplete",
                    "message": f"三个盲审席位必须是 3 个互不相同的模型家族（当前为：{', '.join(rev_fams)}）。",
                },
            )
        arb_fam = normalized["arbiter"]["model_family"]
        if arb_fam == author_fam:
            raise HTTPException(
                422,
                {
                    "code": "cross_family_violation",
                    "message": f"裁决仲裁官的模型家族（{arb_fam}）不能与主笔（{author_fam}）相同，请更换其他家族模型。",
                },
            )
        if "standby" in normalized and normalized["standby"]["model_family"] == author_fam:
            raise HTTPException(
                422,
                {
                    "code": "cross_family_violation",
                    "message": f"替补评审席的模型家族（{normalized['standby']['model_family']}）不能与主笔（{author_fam}）相同。",
                },
            )

        # Persist newly entered API keys (Fernet-encrypted in beta mode, session env otherwise)
        for rid, cfg in normalized.items():
            if cfg["new_key"]:
                if beta_store is not None and uid:
                    beta_store.put_secret(uid, cfg["credential_env"], cfg["new_key"])
                else:
                    os.environ[cfg["credential_env"]] = cfg["new_key"]

        # Re-bind scoped credentials for this request if beta_store was updated so ProfileStore validation sees them!
        from ..providers.credentials import scoped_credentials

        fresh_secrets = beta_store.decrypt_user_secrets(uid) if (beta_store is not None and uid) else None

        def _build_role_model_payload(rid: str, cfg: dict[str, Any]) -> dict[str, Any]:
            slot = cfg["slot"]
            matched = _find_preset_model_spec(cfg["base_url"], cfg["model"])
            is_fast = rid == "fast_extract"
            is_author = rid == "author_reasoning"
            if matched:
                params = dict(
                    matched.get("fast_parameters") if (is_fast and matched.get("fast_parameters"))
                    else (matched.get("deep_parameters") if (is_author and matched.get("deep_parameters")) else matched.get("parameters") or {})
                )
                ctx_win = int(matched.get("context_window") or 262144)
                max_out = int(matched.get("max_output_tokens") or 32768)
                in_p = int(matched.get("input_microusd") or 300_000)
                out_p = int(matched.get("output_microusd") or 1_200_000)
                cached_p = int(matched.get("cached_input_microusd") or (in_p // 2))
                thinking_on = (params.get("thinking") or {}).get("type") == "enabled" or (
                    bool(params.get("reasoning_effort")) and str(params.get("reasoning_effort")).strip().lower() != "none"
                )
                smode = (
                    str(matched.get("fast_structured_mode") or "json_schema")
                    if (is_fast and not thinking_on and matched.get("fast_structured_mode"))
                    else str(matched.get("structured_mode") or "json_schema")
                )
                reasoning_out = bool(thinking_on or matched.get("reasoning_in_output") is True)
                rate_grp = str(matched.get("rate_group") or f"role-{rid}")
            else:
                inferred = _infer_custom_model_defaults(cfg["model"], cfg["base_url"], cfg["model_family"], rid)
                params = dict(inferred["parameters"])
                ctx_win = int(inferred["context_window"])
                max_out = int(inferred["max_output_tokens"])
                in_p = 300_000
                out_p = 1_200_000
                cached_p = 150_000
                smode = str(inferred["structured_mode"])
                reasoning_out = bool(inferred["reasoning_in_output"])
                rate_grp = f"role-{rid}"

            evidence_tag = "workbench-role-config/v1"
            probed_caps = getattr(app.state, "_probed_role_caps", None)
            if isinstance(probed_caps, dict):
                pkey = (uid or "local", cfg["base_url"].casefold(), cfg["model"].casefold(), rid)
                probed = probed_caps.get(pkey)
                if isinstance(probed, dict):
                    if probed.get("structured_mode") in {"json_schema", "json_object", "prompt"}:
                        smode = str(probed["structured_mode"])
                    probed_params = probed.get("parameters")
                    if isinstance(probed_params, dict):
                        # Preserve full role output token limit while adopting live-probed safe params.
                        token_key = "max_completion_tokens" if "max_completion_tokens" in params else "max_tokens"
                        full_limit = params.get(token_key)
                        params = dict(probed_params)
                        if full_limit is not None:
                            params.pop("max_tokens", None)
                            params.pop("max_completion_tokens", None)
                            params[token_key] = full_limit
                    evidence_tag = "workbench-role-config-probed/v1"

            payload: dict[str, Any] = {
                "profile_id": slot["profile_id"],
                "account_id": f"acct-{rid}",
                "rate_group": rate_grp,
                "base_url": cfg["base_url"],
                "model": cfg["model"],
                "credential_env": cfg["credential_env"],
                "model_family": cfg["model_family"],
                "context_window": ctx_win,
                "max_output_tokens": max_out,
                "context_margin": 4096,
                "capability_source": evidence_tag,
                "capability_verified": True,
                "capability_basis": "endpoint",
                "pricing": {
                    "version": "role-config-2026-11",
                    "input_microusd_per_million": in_p,
                    "output_microusd_per_million": out_p,
                    "cached_input_microusd_per_million": cached_p,
                    "source_url": cfg["base_url"],
                    "checked_on": "2026-11-30",
                    "verified": True,
                },
                "parameters": params,
                "structured_output": {
                    "mode": smode,
                    "endpoint": cfg["base_url"] + "/chat/completions",
                    "evidence": evidence_tag,
                    "verified": True,
                },
            }
            if reasoning_out:
                payload["reasoning_in_output"] = True
            return payload

        def _save_all() -> dict[str, Any]:
            existing_models = {
                m["profile_id"]: m
                for m in (store.list_models() or ())
                if isinstance(m, dict) and m.get("profile_id") and m.get("current") is not False
            }
            existing_execs = {
                e["profile_id"]: e
                for e in (store.list_executions() or ())
                if isinstance(e, dict) and e.get("profile_id") and e.get("current") is not False
            }
            saved_versions: dict[str, str] = {}
            for rid, cfg in normalized.items():
                mpayload = _build_role_model_payload(rid, cfg)
                mpid = cfg["slot"]["profile_id"]
                prev_m = existing_models.get(mpid)
                saved = store.save_model(
                    mpid,
                    mpayload,
                    expected_version=(prev_m or {}).get("version_id"),
                    idempotency_key=f"{req.idempotency_key}:{rid}",
                )
                saved_versions[rid] = saved["version_id"]

            roles_payload: dict[str, Any] = {
                "author_reasoning": saved_versions["author_reasoning"],
                "fast_extract": saved_versions["fast_extract"],
                "review_panel": [
                    saved_versions["reviewer_1"],
                    saved_versions["reviewer_2"],
                    saved_versions["reviewer_3"],
                ],
                "arbiter": saved_versions["arbiter"],
            }
            if "standby" in saved_versions:
                roles_payload["standby_review_panel"] = [saved_versions["standby"]]

            exec_payload: dict[str, Any] = {
                "mode": "live",
                "execution_profile": req.execution_profile,
                "roles": roles_payload,
                "settings": {"supplement_source": ",".join(DEFAULT_SEARCH_SOURCES), "min_papers": 3, "max_papers": 10},
                "evidence_search_policy": "idea-first-evidence/v3",
                "research_tree": {
                    "protocol": "tree-pipeline/v2",
                    "execution_profile": req.execution_profile,
                    "completion_target": "plan_delivered",
                },
                "final_plan_review_required": True,
                "plan_closeout_policy": "budget-reserve/v1",
                "review_panel_resilience": "panel-resilience/v1",
                "policy_guidance_version": "goal-context/v8",
                "rubric_policy": "stage-rubrics/v11",
                "authorization_scope": "research_plan",
            }
            prev_e = existing_execs.get("role-config-active")
            ep_saved = store.save_execution(
                "role-config-active",
                exec_payload,
                expected_version=(prev_e or {}).get("version_id"),
                idempotency_key=f"{req.idempotency_key}:exec",
            )
            snap = _current_role_config_snapshot()
            return {
                "status": "ready",
                "execution_profile": ep_saved,
                "role_config": snap,
            }

        if fresh_secrets is not None:
            with scoped_credentials(fresh_secrets, allow_env_fallback=False):
                return _save_all()
        return _save_all()

    @app.post("/api/role-config/test")
    async def test_role_config(req: RoleConfigTestRequest):
        """Run lightweight live connectivity checks for 1..7 role configurations."""
        import asyncio
        import time as _time
        import httpx
        from ..providers.credentials import resolve_credential
        from ..providers.live import _endpoint, output_token_param_name, transport_timeout
        from ..providers.probe import _adapt_parameters_on_400, _extract_content_json, _extract_error_text, _probe_body
        from .beta_auth import current_beta_user_id

        beta_store = getattr(app.state, "beta_auth_store", None)
        uid = current_beta_user_id()
        vault_secrets: dict[str, str] = {}
        if beta_store is not None and uid:
            vault_secrets = beta_store.decrypt_user_secrets(uid)
        snap = _current_role_config_snapshot()
        snap_by_id = {r["role_id"]: r for r in snap.get("roles") or ()}
        slot_by_id = {s["role_id"]: s for s in SYSTEM_ROLE_SLOTS}
        custom_sender = getattr(app.state, "_role_test_sender", None)
        probed_caps = getattr(app.state, "_probed_role_caps", None)
        if not isinstance(probed_caps, dict):
            probed_caps = {}
            app.state._probed_role_caps = probed_caps

        async def _probe_one(item: RoleSlotInput) -> dict[str, Any]:
            rid = item.role_id
            slot = slot_by_id[rid]
            if not item.enabled and not slot["required"]:
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": True,
                    "skipped": True,
                    "message": "已关闭（跳过测试）",
                }
            burl = item.base_url.strip().rstrip("/")
            model = item.model.strip()
            if not burl or not model:
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": False,
                    "message": "请先填写接口地址（Base URL）和模型名称（Model）",
                }
            try:
                endpoint = _endpoint(burl)
            except FrameworkError as exc:
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": False,
                    "message": f"接口地址无效：{exc}（仅支持公网 HTTPS 接口）",
                }

            raw_key = (item.api_key or "").strip()
            if not raw_key:
                # Fall back to the user's saved encrypted key (never exposed to client).
                prev_env = str((snap_by_id.get(rid) or {}).get("credential_env") or slot["credential_env"])
                if beta_store is not None and uid:
                    raw_key = vault_secrets.get(slot["credential_env"]) or vault_secrets.get(prev_env) or ""
                else:
                    raw_key = resolve_credential(slot["credential_env"]) or resolve_credential(prev_env) or ""
            if not raw_key:
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": False,
                    "message": "未填写 API Key（密钥库中也没有该角色已保存的密钥）",
                }

            token_param = output_token_param_name(model)
            headers = {
                "Authorization": f"Bearer {raw_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }

            async def _send(req_body: dict[str, Any]) -> tuple[int, bytes]:
                if custom_sender is not None:
                    return await custom_sender(endpoint, headers, req_body, 20.0)
                async with httpx.AsyncClient(
                    timeout=transport_timeout(20.0, max_read_seconds=20.0),
                    trust_env=False,
                ) as client:
                    resp = await client.post(endpoint, headers=headers, json=req_body)
                    return resp.status_code, resp.content

            if req.probe_capabilities:
                # Universal provider-agnostic capability auto-discovery:
                # probe candidate wire mode (json_schema -> json_object -> prompt) and
                # automatically strip any vendor-rejected parameter (thinking / temperature).
                matched = _find_preset_model_spec(burl, model)
                fam = (item.model_family or "").strip().casefold() or _infer_family(model)
                is_fast = rid == "fast_extract"
                is_author = rid == "author_reasoning"
                if matched:
                    cand_params = dict(
                        matched.get("fast_parameters") if (is_fast and matched.get("fast_parameters"))
                        else (matched.get("deep_parameters") if (is_author and matched.get("deep_parameters")) else matched.get("parameters") or {})
                    )
                    pref_mode = (
                        str(matched.get("fast_structured_mode") or "json_schema")
                        if (is_fast and matched.get("fast_structured_mode"))
                        else str(matched.get("structured_mode") or "json_schema")
                    )
                else:
                    inferred = _infer_custom_model_defaults(model, burl, fam, rid)
                    cand_params = dict(inferred["parameters"])
                    pref_mode = str(inferred["structured_mode"])

                mode_chain = (
                    ("json_schema", "json_object", "prompt")
                    if pref_mode == "json_schema"
                    else (("json_object", "prompt") if pref_mode == "json_object" else ("prompt",))
                )
                active_params = dict(cand_params)
                adapted_notes: list[str] = []
                last_status: int | None = None
                last_bytes = b""
                t0 = _time.monotonic()
                try:
                    for mode in mode_chain:
                        for param_round in range(4):
                            pbody = _probe_body(model, mode, active_params)
                            status_code, content_bytes = await _send(pbody)
                            last_status, last_bytes = status_code, content_bytes
                            if status_code == 200:
                                parsed_json = _extract_content_json(content_bytes)
                                # Accept valid JSON object; for prompt mode also accept any OpenAI choices reply
                                ok_payload = isinstance(parsed_json, dict) and (mode != "json_schema" or parsed_json.get("ok") is True)
                                if not ok_payload and mode == "prompt":
                                    try:
                                        top = json.loads(content_bytes.decode("utf-8", errors="replace"))
                                        ok_payload = isinstance(top, dict) and bool(top.get("choices"))
                                    except ValueError:
                                        ok_payload = False
                                if ok_payload:
                                    ms = int((_time.monotonic() - t0) * 1000)
                                    probed_caps[(uid or "local", burl.casefold(), model.casefold(), rid)] = {
                                        "structured_mode": mode,
                                        "parameters": dict(active_params),
                                        "adapted_notes": list(adapted_notes),
                                    }
                                    extra = f" · 协议 {mode}"
                                    if adapted_notes or mode != pref_mode:
                                        extra += "（已自动适配参数）"
                                    return {
                                        "role_id": rid,
                                        "title": slot["title"],
                                        "ok": True,
                                        "http_status": 200,
                                        "latency_ms": ms,
                                        "token_param": token_param,
                                        "structured_mode": mode,
                                        "adapted_notes": adapted_notes,
                                        "message": f"连通正常 · {ms}ms{extra}",
                                    }
                                break
                            if status_code in (401, 403, 404, 429):
                                break
                            if status_code == 400 and param_round < 3:
                                err_txt = _extract_error_text(content_bytes)
                                adapted, notes = _adapt_parameters_on_400(active_params, err_txt)
                                if notes:
                                    active_params = adapted
                                    adapted_notes.extend(notes)
                                    continue
                            break
                        if last_status in (401, 403, 404, 429):
                            break
                except httpx.TimeoutException:
                    ms = int((_time.monotonic() - t0) * 1000)
                    return {
                        "role_id": rid,
                        "title": slot["title"],
                        "ok": False,
                        "latency_ms": ms,
                        "token_param": token_param,
                        "message": f"连接超时（{ms}ms），请检查服务器能否访问该接口地址",
                    }
                except Exception as exc:
                    ms = int((_time.monotonic() - t0) * 1000)
                    return {
                        "role_id": rid,
                        "title": slot["title"],
                        "ok": False,
                        "latency_ms": ms,
                        "token_param": token_param,
                        "message": f"网络错误：{type(exc).__name__}: {str(exc)[:180]}",
                    }

                ms = int((_time.monotonic() - t0) * 1000)
                status_code, content_bytes = (last_status or 0), last_bytes
                err_detail = _extract_error_text(content_bytes)
                if status_code in (401, 403):
                    hint = f"密钥无效或无权限（HTTP {status_code}）"
                elif status_code == 404:
                    hint = "接口地址或模型名称不存在（HTTP 404）"
                elif status_code == 429:
                    hint = "接口限流或账户余额不足（HTTP 429）"
                elif status_code == 200:
                    hint = "HTTP 200 但模型未按 OpenAI JSON 格式返回内容，请检查接口地址与模型名"
                else:
                    hint = f"接口返回错误（HTTP {status_code}）"
                msg = f"{hint}：{err_detail}" if err_detail else hint
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": False,
                    "http_status": status_code,
                    "latency_ms": ms,
                    "token_param": token_param,
                    "message": msg[:360],
                }

            body: dict[str, Any] = {
                "model": model,
                "messages": [{"role": "user", "content": "Reply with OK."}],
                "stream": False,
                token_param: 256,
            }
            t0 = _time.monotonic()
            try:
                status_code, content_bytes = await _send(body)
            except httpx.TimeoutException:
                ms = int((_time.monotonic() - t0) * 1000)
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": False,
                    "latency_ms": ms,
                    "token_param": token_param,
                    "message": f"连接超时（{ms}ms），请检查服务器能否访问该接口地址",
                }
            except Exception as exc:
                ms = int((_time.monotonic() - t0) * 1000)
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": False,
                    "latency_ms": ms,
                    "token_param": token_param,
                    "message": f"网络错误：{type(exc).__name__}: {str(exc)[:180]}",
                }

            ms = int((_time.monotonic() - t0) * 1000)
            if status_code == 200:
                model_returned = model
                try:
                    parsed = json.loads(content_bytes.decode("utf-8", errors="replace"))
                    if isinstance(parsed, dict) and parsed.get("model"):
                        model_returned = str(parsed["model"])
                    choices = parsed.get("choices") if isinstance(parsed, dict) else None
                    if not isinstance(choices, list) or not choices:
                        return {
                            "role_id": rid,
                            "title": slot["title"],
                            "ok": False,
                            "http_status": 200,
                            "latency_ms": ms,
                            "token_param": token_param,
                            "message": "HTTP 200 但响应不含 OpenAI 兼容 choices 字段，请检查 Base URL 是否正确",
                        }
                except ValueError:
                    return {
                        "role_id": rid,
                        "title": slot["title"],
                        "ok": False,
                        "http_status": 200,
                        "latency_ms": ms,
                        "token_param": token_param,
                        "message": "HTTP 200 但返回内容不是合法 JSON（可能填成了网页地址而非 API Base URL）",
                    }
                return {
                    "role_id": rid,
                    "title": slot["title"],
                    "ok": True,
                    "http_status": 200,
                    "latency_ms": ms,
                    "token_param": token_param,
                    "model_returned": model_returned,
                    "message": f"连通正常 · {ms}ms",
                }

            err_detail = _extract_error_text(content_bytes)
            if status_code in (401, 403):
                hint = f"密钥无效或无权限（HTTP {status_code}）"
            elif status_code == 404:
                hint = f"接口地址或模型名称不存在（HTTP 404）"
            elif status_code == 429:
                hint = f"接口限流或账户余额不足（HTTP 429）"
            else:
                hint = f"接口返回错误（HTTP {status_code}）"
            msg = f"{hint}：{err_detail}" if err_detail else hint
            return {
                "role_id": rid,
                "title": slot["title"],
                "ok": False,
                "http_status": status_code,
                "latency_ms": ms,
                "token_param": token_param,
                "message": msg[:360],
            }

        results = await asyncio.gather(*(_probe_one(r) for r in req.roles))
        active = [r for r in results if not r.get("skipped")]
        passed = sum(1 for r in active if r.get("ok"))
        return {
            "all_ok": bool(active) and passed == len(active),
            "tested_count": len(active),
            "passed_count": passed,
            "results": results,
        }
