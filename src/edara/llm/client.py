from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Mapping
from edara.errors import LLMError
from edara.llm.budget import LLMBudgetLedger
from edara.network_cache import NetworkCache, request_fingerprint
from edara.network_policy import NetworkMode, NetworkOperation, NetworkPolicy, load_network_policy, resolve_proxy_route

logger = logging.getLogger(__name__)


EXTRACT_JSON_MAX_ATTEMPTS = 2


_LATEX_JSON_COMMAND = re.compile(
    r"(?<!\\)\\(?=(?:"
    r"bar|begin|beta|boxed|cdot|chi|delta|Delta|ell|epsilon|eta|"
    r"frac|gamma|ge|geq|hat|infty|kappa|lambda|le|leq|left|"
    r"mathbb|mathbf|mathrm|mu|nabla|nu|omega|operatorname|partial|"
    r"phi|pi|prod|psi|rho|right|sigma|sqrt|sum|tau|text|theta|"
    r"tilde|times|top|underbrace|upsilon|varepsilon|varphi|xi|zeta"
    r")\b)"
)


_INVALID_JSON_ESCAPE = re.compile(r'(?<!\\)\\(?!["\\/bfnrtu])')


_REQUEST_OPTION_KEYS = {"do_sample", "reasoning_effort", "stream", "thinking"}


_REASONING_EFFORTS = {
    "high",
    "low",
    "max",
    "medium",
    "minimal",
    "none",
    "xhigh",
}


def _emit_progress(message: str) -> None:
    """Best-effort progress output that cannot affect a completed request.

    Long-running jobs are often launched under a supervising shell whose stderr
    pipe can disappear while the provider request is still in flight.  Progress
    output is observability only; a closed stream must never turn an otherwise
    completed LLM call into an ``OSError`` and abort the pipeline.
    """
    try:
        print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # ``ValueError`` is raised by Python for a closed text stream and
        # ``OSError`` covers a detached/invalid Windows pipe.
        return


def _repair_json_backslashes(content: str) -> str:
    """Escape common LLM-emitted LaTeX and otherwise invalid JSON slashes."""
    repaired = _LATEX_JSON_COMMAND.sub(lambda _: "\\\\", content)
    return _INVALID_JSON_ESCAPE.sub(lambda _: "\\\\", repaired)


def parse_json_response(content: str) -> tuple[object, tuple[str, ...]]:
    """Parse the exact model response and report bounded parser transforms."""
    if not isinstance(content, str):
        raise TypeError("Structured model response must be text.")
    parsed_text = content.strip()
    transforms: list[str] = []
    if parsed_text.startswith("```"):
        # Accept only one complete fenced value.  Text after the closing fence
        # is model-authored commentary and must remain a validation error.
        fenced = re.fullmatch(
            r"```(?:json)?[ \t]*\r?\n(?P<body>[\s\S]*?)\r?\n```",
            parsed_text,
            flags=re.IGNORECASE,
        )
        if fenced is not None:
            parsed_text = fenced.group("body").strip()
            transforms.append("markdown_fence_removed")
    else:
        # Some JSON-mode providers append an incomplete closing Markdown fence.
        # Strip only isolated trailing backticks when the remaining text is one
        # complete JSON value.  Any model-authored commentary still fails.
        trailing_fence = re.search(r"\r?\n`{1,3}\s*$", parsed_text)
        candidate = parsed_text[: trailing_fence.start()].rstrip() if trailing_fence else None
        try:
            if candidate is None:
                raise ValueError
            json.loads(_repair_json_backslashes(candidate))
        except (TypeError, ValueError):
            pass
        else:
            parsed_text = candidate
            transforms.append("trailing_markdown_fence_removed")
    repaired = _repair_json_backslashes(parsed_text)
    if repaired != parsed_text:
        parsed_text = repaired
        transforms.append("invalid_backslash_escaped")
    return json.loads(parsed_text), tuple(transforms)


def _safe_network_category(error: Exception) -> str:
    category = getattr(error, "category", None)
    if category in {
        "cache_invalid",
        "cache_miss",
        "cache_stale",
        "policy_denied",
        "provider_error",
        "auth_error",
        "model_unavailable",
        "rate_limited",
        "provider_5xx",
        "proxy_auth_error",
        "proxy_error",
        "timeout",
    }:
        return category
    if isinstance(error, urllib.error.HTTPError):
        if error.code in {401, 403}:
            return "auth_error"
        if error.code == 404:
            return "model_unavailable"
        if error.code == 429:
            return "rate_limited"
        if error.code >= 500:
            return "provider_5xx"
        return "proxy_auth_error" if error.code == 407 else "provider_error"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, urllib.error.URLError) and isinstance(
        error.reason, TimeoutError
    ):
        return "timeout"
    return "provider_error"


def decode_chat_response(raw: bytes, *, streaming: bool = False) -> dict[str, object]:
    """Decode one OpenAI-compatible response, including a complete SSE stream."""
    if not streaming:
        result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError("Provider response must be a JSON object.")
        return result

    events: list[dict[str, object]] = []
    done = False
    for line in raw.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            raise ValueError("Streaming provider response contains a non-SSE line.")
        data = line[5:].strip()
        if data == "[DONE]":
            done = True
            continue
        event = json.loads(data)
        if not isinstance(event, dict):
            raise ValueError("Streaming provider event must be a JSON object.")
        events.append(event)
    if not done or not events:
        raise ValueError("Streaming provider response is incomplete.")

    models = {event.get("model") for event in events if event.get("model")}
    if len(models) != 1:
        raise ValueError("Streaming provider model identity is missing or inconsistent.")
    content: list[str] = []
    reasoning: list[str] = []
    finish_reason = None
    usage = None
    for event in events:
        if isinstance(event.get("usage"), dict):
            usage = event["usage"]
        choices = event.get("choices")
        if not isinstance(choices, list):
            raise ValueError("Streaming provider choices are invalid.")
        if not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            raise ValueError("Streaming provider choice is invalid.")
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            raise ValueError("Streaming provider delta is invalid.")
        for key, target in (("content", content), ("reasoning_content", reasoning)):
            value = delta.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError("Streaming provider text delta is invalid.")
                target.append(value)
        if choice.get("finish_reason") is not None:
            finish_reason = choice["finish_reason"]
    if usage is None:
        raise ValueError("Streaming provider response lacks final usage.")
    message: dict[str, object] = {"role": "assistant", "content": "".join(content)}
    if reasoning:
        message["reasoning_content"] = "".join(reasoning)
    return {
        "model": models.pop(),
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
        "usage": usage,
    }


@dataclass
class LLMResponse:
    """LLM 调用结果"""
    content: str
    model: str = ""
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    audit_attempts: tuple[dict[str, object], ...] = ()
    elapsed_sec: float = 0.0


DEFAULT_PRIMARY_MODEL = "deepseek-v4-pro"


DEFAULT_REVIEWER_MODEL = "deepseek-v4-pro"


_DEFAULT_MODELS_BY_SECTION = {
    "llm": DEFAULT_PRIMARY_MODEL,
    "reviewer_llm": DEFAULT_REVIEWER_MODEL,
}


def _strip_json_fence(content: str) -> str:
    content = content.strip()
    if not content.startswith("```"):
        return content
    lines = content.splitlines()
    lines = lines[1:]
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].strip().startswith("```"):
            lines = lines[:index]
            break
    return "\n".join(lines).strip()


_TIMEOUT_ENV_BY_SECTION = {
    "llm": "EDARA_LLM_TIMEOUT",
    "reviewer_llm": "EDARA_REVIEWER_LLM_TIMEOUT",
}


def _request_slot(function):
    from functools import wraps
    @wraps(function)
    def wrapped(self, *args, **kwargs):
        gate = getattr(self, 'request_gate', None)
        if gate is None:
            return function(self, *args, **kwargs)
        # Queueing precedes reserve/dispatch and is outside provider-error accounting.
        with gate.acquire():
            return function(self, *args, **kwargs)
    return wrapped


class LLMClient:
    """通用 LLM 客户端，支持 OpenAI 兼容 API"""

    _global_tokens: int = 0
    _global_calls: int = 0
    _stats_lock = threading.Lock()
    _budget_ledger: LLMBudgetLedger | None = None

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str = DEFAULT_PRIMARY_MODEL,
        max_tokens: int = 8192,
        temperature: float = 0.3,
        max_retries: int = 3,
        timeout: int = 300,
        *,
        retry_delay_sec: float | None = None,
        api_key_env: str | None = None,
        network_policy: NetworkPolicy | None = None,
        network_cache: NetworkCache | None = None,
        request_options: Mapping[str, object] | None = None,
        response_format_json: bool = True,
        request_capability: Mapping[str, object] | None = None,
        billing_prompt_token_upper_bound: int | None = None,
        billing_completion_token_upper_bound: int | None = None,
        billing_mode: str = "priced",
    ):
        self.request_gate = None
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.api_key_env = api_key_env
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.max_retries = max_retries
        self.timeout = timeout
        self.retry_delay_sec = retry_delay_sec
        self.runtime_instruction = ""
        from .request_wire import ASCII_JSON
        self.request_wire_encoding = ASCII_JSON
        self.network_policy = network_policy or load_network_policy({})
        self.network_cache = network_cache
        self._policy_enforced = network_policy is not None
        self.request_options = self._validate_request_options(request_options or {})
        self.response_format_json = response_format_json
        if billing_mode not in {"priced", "unpriced_authorized"}:
            raise ValueError("billing mode is invalid")
        if billing_mode == "unpriced_authorized" and (
            max_retries != 0
            or billing_prompt_token_upper_bound is None
            or billing_completion_token_upper_bound is None
            or api_key_env is None
            or network_policy is None
        ):
            raise ValueError(
                "unpriced authorized calls require one attempt, explicit token bounds, credential identity, and network policy"
            )
        self.billing_mode = billing_mode
        if billing_completion_token_upper_bound is not None and (
            isinstance(billing_completion_token_upper_bound, bool)
            or not isinstance(billing_completion_token_upper_bound, int)
            or billing_completion_token_upper_bound < 1
            or billing_completion_token_upper_bound > 1_000_000_000
        ):
            raise ValueError(
                "billing completion token upper bound must be a positive integer"
            )
        self.billing_completion_token_upper_bound = (
            billing_completion_token_upper_bound
        )
        self.request_capacity_decision = None
        if billing_prompt_token_upper_bound is not None and (
            isinstance(billing_prompt_token_upper_bound, bool)
            or not isinstance(billing_prompt_token_upper_bound, int)
            or billing_prompt_token_upper_bound < 1
            or billing_prompt_token_upper_bound > 1_000_000_000
        ):
            raise ValueError(
                "billing prompt token upper bound must be a positive integer"
            )
        self.billing_prompt_token_upper_bound = billing_prompt_token_upper_bound
        self.request_capability = None
        if request_capability is not None:
            from edara.provider_request_capability import ProviderRequestCapability

            self.request_capability = ProviderRequestCapability.from_payload(
                request_capability,
                endpoint=self.base_url,
                model=self.model,
            )
            self.request_capability.validate_static_options(
                request_options=self.request_options,
                response_format_json=self.response_format_json,
            )

    @staticmethod
    def _validate_request_options(
        options: Mapping[str, object],
    ) -> dict[str, object]:
        if set(options) - _REQUEST_OPTION_KEYS:
            raise ValueError("Unsupported provider request option.")
        do_sample = options.get("do_sample")
        if do_sample is not None and not isinstance(do_sample, bool):
            raise ValueError("do_sample request option must be boolean.")
        thinking = options.get("thinking")
        if thinking is not None and (
            not isinstance(thinking, Mapping)
            or set(thinking) != {"type"}
            or thinking.get("type") not in {"disabled", "enabled"}
        ):
            raise ValueError("thinking request option is invalid.")
        effort = options.get("reasoning_effort")
        if effort is not None and effort not in _REASONING_EFFORTS:
            raise ValueError("reasoning_effort request option is invalid.")
        stream = options.get("stream")
        if stream is not None and not isinstance(stream, bool):
            raise ValueError("stream request option must be boolean.")
        return dict(options)

    @classmethod
    def reset_stats(cls) -> None:
        with cls._stats_lock:
            cls._global_tokens = 0
            cls._global_calls = 0

    @classmethod
    def configure_budget(cls, ledger: LLMBudgetLedger) -> None:
        if not isinstance(ledger, LLMBudgetLedger):
            raise TypeError("ledger must be an LLMBudgetLedger")
        with cls._stats_lock:
            cls._budget_ledger = ledger

    @classmethod
    def clear_budget(cls) -> None:
        with cls._stats_lock:
            cls._budget_ledger = None

    @classmethod
    def stats(cls) -> dict:
        with cls._stats_lock:
            tokens = cls._global_tokens
            calls = cls._global_calls
            ledger = cls._budget_ledger
        if ledger is not None:
            receipt = ledger.receipt()
            estimated_cost = receipt["totals"]["charged_cost_microusd"] / 1_000_000
            return {
                "total_calls": calls,
                "total_tokens": tokens,
                "estimated_cost_usd": round(estimated_cost, 6),
            }
        # DeepSeek V4 pricing: ~$0.14/1M input, ~$0.28/1M output
        est_input_cost = tokens * 0.14 / 1_000_000 * 0.5  # rough split
        est_output_cost = tokens * 0.28 / 1_000_000 * 0.5
        return {
            "total_calls": calls,
            "total_tokens": tokens,
            "estimated_cost_usd": round(est_input_cost + est_output_cost, 4),
        }

    def is_different_from(self, other: "LLMClient") -> bool:
        """检查两个客户端是否使用不同的模型或 API 端点。

        用于验证跨模型审查的独立性——Critic 应与 Proposer
        使用不同的模型或至少不同的 API 端点。不同 API Key
        只代表不同凭据，不能证明模型审查相互独立。
        """
        return (
            self.base_url != other.base_url
            or self.model != other.model
        )

    @classmethod
    def from_config(
        cls,
        config_path: str = "config.yaml",
        *,
        network_policy: NetworkPolicy | None = None,
        network_cache: NetworkCache | None = None,
    ) -> "LLMClient":
        """从 config.yaml 创建客户端（使用 llm 节）"""
        return cls.from_config_section(
            config_path,
            "llm",
            network_policy=network_policy,
            network_cache=network_cache,
        )

    @classmethod
    def from_config_section(
        cls,
        config_path: str = "config.yaml",
        section: str = "llm",
        *,
        network_policy: NetworkPolicy | None = None,
        network_cache: NetworkCache | None = None,
    ) -> "LLMClient":
        """从 config.yaml 的指定节创建客户端

        支持 llm（主模型）和 reviewer_llm（审查模型）两个节。
        环境变量优先于配置文件中的 legacy api_key。
        """
        import yaml

        with open(config_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}

        if not isinstance(cfg, dict) or section not in cfg:
            raise ValueError(
                f"Missing required config section '{section}' in {config_path}."
            )
        llm_cfg = cfg[section]
        if not isinstance(llm_cfg, dict):
            raise ValueError(f"Config section '{section}' must be a mapping.")

        default_env_names = {
            "llm": "DEEPSEEK_API_KEY",
            "reviewer_llm": "OPENAI_API_KEY",
        }
        api_key_env = llm_cfg.get("api_key_env") or default_env_names.get(section)
        if api_key_env is not None and not isinstance(api_key_env, str):
            raise ValueError(f"'{section}.api_key_env' must be a string.")

        api_key = os.environ.get(api_key_env, "") if api_key_env else ""
        if not api_key or api_key.startswith("YOUR_"):
            legacy_key = llm_cfg.get("api_key", "")
            if isinstance(legacy_key, str):
                api_key = legacy_key
        if api_key.startswith("YOUR_"):
            api_key = ""
        policy = network_policy or load_network_policy(
            cfg,
            config_dir=os.path.dirname(os.path.abspath(config_path)),
        )
        if not api_key and policy.mode is NetworkMode.STRICT:
            source = api_key_env or f"{section}.api_key_env"
            raise ValueError(
                f"API key not found for section '{section}'. "
                f"Set environment variable '{source}'."
            )

        timeout = llm_cfg.get("timeout", 300)
        timeout_env = _TIMEOUT_ENV_BY_SECTION.get(section)
        if timeout_env:
            raw_timeout = os.environ.get(timeout_env)
            if raw_timeout is not None:
                try:
                    parsed_timeout = int(raw_timeout.strip())
                except ValueError as exc:
                    raise ValueError(
                        f"{timeout_env} must be a positive integer."
                    ) from exc
                if parsed_timeout < 1:
                    raise ValueError(
                        f"{timeout_env} must be a positive integer."
                    )
                timeout = parsed_timeout
        return cls(
            base_url=llm_cfg["base_url"],
            api_key=api_key,
            model=llm_cfg.get(
                "primary_model",
                _DEFAULT_MODELS_BY_SECTION.get(section, DEFAULT_PRIMARY_MODEL),
            ),
            max_tokens=llm_cfg.get("max_tokens", 8192),
            temperature=llm_cfg.get("temperature", 0.3),
            request_options=llm_cfg.get("request_options"),
            response_format_json=llm_cfg.get("response_format_json", True),
            request_capability=llm_cfg.get("request_capability"),
            billing_completion_token_upper_bound=llm_cfg.get(
                "billing_completion_token_upper_bound"
            ),
            billing_prompt_token_upper_bound=llm_cfg.get(
                "billing_prompt_token_upper_bound"
            ),
            max_retries=llm_cfg.get("max_retries", 3),
            timeout=timeout,
            retry_delay_sec=llm_cfg.get("retry_delay_sec"),
            api_key_env=api_key_env,
            network_policy=policy,
            network_cache=network_cache,
        )

    def _require_api_key(self) -> str:
        key = self.api_key
        if not key and self.api_key_env:
            key = os.environ.get(self.api_key_env, "")
        if not key or key.startswith("YOUR_"):
            raise LLMError("LLM API key is not configured.")
        return key

    def _cache_fingerprint(self, payload: dict) -> str:
        return request_fingerprint({
            "base_url": self.base_url,
            "model": self.model,
            "payload": payload,
        })

    def _build_payload(
        self,
        messages: list[dict[str, str]],
        *,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        request_options_override: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        full_messages: list[dict[str, str]] = []
        if self.runtime_instruction:
            system = (
                f"{system}\n\n{self.runtime_instruction}"
                if system
                else self.runtime_instruction
            )
        if system:
            full_messages.append({"role": "system", "content": system})
        full_messages.extend(messages)

        effective_temp = temperature if temperature is not None else self.temperature
        if "moonshot" in self.base_url.lower() and effective_temp != 1.0:
            logger.warning(
                "Temperature %.1f clamped to 1.0 for Moonshot endpoint (%s)",
                effective_temp,
                self.model,
            )
            effective_temp = 1.0
        payload: dict[str, object] = {
            "model": self.model,
            "messages": full_messages,
            "max_tokens": max_tokens or self.max_tokens,
            "temperature": effective_temp,
        }
        effective_request_options = dict(self.request_options)
        if request_options_override is not None:
            effective_request_options.update(
                self._validate_request_options(request_options_override)
            )
        payload.update(effective_request_options)
        if json_mode and self.response_format_json:
            payload["response_format"] = {"type": "json_object"}
        if self.request_capability is not None:
            self.request_capability.validate_payload(payload)
        return payload

    def request_preflight(
        self,
        messages: list[dict[str, str]],
        *,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        request_options_override: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Build prompt-free request metadata without opening a transport."""
        from edara.provider_request_capability import (
            build_provider_request_preflight,
        )

        payload = self._build_payload(
            messages,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            request_options_override=request_options_override,
        )
        return build_provider_request_preflight(
            endpoint=self.base_url,
            model=self.model,
            payload=payload,
            capability=self.request_capability,
        )

    def _open_live(self, request: urllib.request.Request, endpoint_url: str, connection_trace=None):
        if not self._policy_enforced:
            return urllib.request.urlopen(request, timeout=self.timeout)
        route = resolve_proxy_route(
            self.network_policy,
            endpoint_url,
            NetworkOperation.LLM_COMPLETION,
        )
        handlers = []
        if connection_trace is not None:
            from .https_connection import TrackedHTTPSHandler, NoModelRedirect
            handlers = [TrackedHTTPSHandler(connection_trace), NoModelRedirect()]
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(
                {} if route.url is None else {
                    "http": route.url,
                    "https": route.url,
                }
            ), *handlers
        )
        return opener.open(request, timeout=self.timeout)

    @_request_slot
    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        system: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        request_options_override: Mapping[str, object] | None = None,
        response_observer: Callable[[bytes, Mapping[str, object] | None], None] | None = None,
        transfer_observer: Callable[[dict, bytes | None], None] | None = None,
        connection_recovery=None,
        before_request_write=None,
        connection_observer: Callable[[str, int], None] | None = None,
    ) -> LLMResponse:
        """发送聊天请求

        Args:
            messages: [{"role": "user", "content": "..."}]
            system: 系统提示词（可选）
            temperature: 覆盖默认温度
            max_tokens: 覆盖默认最大 token 数
            json_mode: 是否强制 JSON 输出

        Returns:
            LLMResponse

        Raises:
            RuntimeError: 所有重试均失败
        """
        if response_observer is not None and (
            self.max_retries != 0 or self._policy_enforced and (
                self.network_policy.cache_read or self.network_policy.cache_write
            )
        ):
            raise ValueError("Raw response capture requires one attempt and disabled response caching.")
        t_start = time.time()
        payload = self._build_payload(
            messages,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
            request_options_override=request_options_override,
        )

        endpoint_url = f"{self.base_url}/chat/completions"
        fingerprint = self._cache_fingerprint(payload)
        if self._policy_enforced and self.network_policy.cache_read:
            if self.network_cache is None:
                if self.network_policy.mode is NetworkMode.OFFLINE:
                    raise LLMError("cache_miss")
            else:
                try:
                    cached = self.network_cache.read(
                        "llm", "completion", fingerprint
                    )
                    if not isinstance(cached, dict):
                        raise ValueError
                    return LLMResponse(**cached)
                except Exception as error:
                    category = getattr(error, "category", "cache_invalid")
                    if self.network_policy.mode is NetworkMode.OFFLINE:
                        raise LLMError(category) from error

        if self._policy_enforced:
            self.network_policy.require_live(NetworkOperation.LLM_COMPLETION)

        last_error = ""
        from .request_wire import encode_request_payload
        decision = self.request_capacity_decision
        data = encode_request_payload(payload, self.request_wire_encoding, canonical_order=decision is not None)
        if decision is not None:
            import hashlib
            if (max_tokens is None or max_tokens != decision['max_tokens']
                    or payload['max_tokens'] != decision['max_tokens']
                    or hashlib.sha256(data).hexdigest() != decision['wire_sha256']
                    or self.request_wire_encoding != decision['request_wire_encoding']
                    or len(data) + 1024 != decision['billing_input_token_upper_bound']
                    or self.billing_prompt_token_upper_bound != decision['billing_input_token_upper_bound']
                    or self.billing_completion_token_upper_bound != decision['billing_output_token_limit']):
                raise LLMError('capacity_decision_wire_mismatch')
        from edara.provider_error_diagnostics import request_envelope

        safe_request_envelope = request_envelope(payload, data)
        audit_attempts: list[dict[str, object]] = []
        for attempt in range(self.max_retries + 1):
            with LLMClient._stats_lock:
                ledger = LLMClient._budget_ledger
            if self.billing_mode == "unpriced_authorized":
                ledger = None
            reservation = None
            if ledger is not None:
                reserve = ledger.reserve if connection_recovery is None else lambda **kw: connection_recovery.reserve(ledger, **kw)
                reservation = reserve(
                    base_url=self.base_url,
                    model=self.model,
                    input_token_upper_bound=max(
                        len(data) + 1024,
                        self.billing_prompt_token_upper_bound or 0,
                    ),
                    output_token_limit=max(
                        int(payload["max_tokens"]),
                        self.billing_completion_token_upper_bound or 0,
                    ),
                )
            try:
                api_key = self._require_api_key()
            except Exception as error:
                if ledger is not None and reservation is not None:
                    ledger.cancel(reservation, "credentials_unavailable")
                    audit_attempts.append(ledger.attempt_record(reservation))
                    error.audit_attempts = tuple(audit_attempts)
                    error.elapsed_sec = time.time() - t_start
                raise
            try:
                req = urllib.request.Request(
                    endpoint_url,
                    data=data,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {api_key}",
                    },
                )
                from .transfer_diagnostics import read_response, check_stream_error
                from .https_connection import ConnectionTrace
                trace = (ConnectionTrace(connection_observer, recovery=connection_recovery, before_write=before_request_write) if transfer_observer is not None
                         and self._policy_enforced and endpoint_url.startswith('https://') else None)
                raw_response_bytes = read_response(
                    lambda: self._open_live(req, endpoint_url, trace) if trace is not None else self._open_live(req, endpoint_url), req,
                    timeout=self.timeout, observer=transfer_observer, connection_trace=trace,
                    check_body=check_stream_error if payload.get('stream') is True else None)
                if response_observer is not None:
                    response_observer(raw_response_bytes, None if ledger is None or reservation is None
                                      else ledger.attempt_record(reservation))
                result = decode_chat_response(
                    raw_response_bytes, streaming=payload.get("stream") is True
                )

                choice = result["choices"][0]
                elapsed = time.time() - t_start
                usage = result.get("usage", {})
                tokens = usage.get("total_tokens", 0)
                prompt_tokens = usage.get("prompt_tokens", 0)
                completion_tokens = usage.get("completion_tokens", 0)
            except urllib.error.HTTPError as e:
                code = e.code
                if self.request_gate is not None and code in (429, 503):
                    self.request_gate.retry_after(e.headers.get('Retry-After') if e.headers is not None else None)
                last_error = _safe_network_category(e)
                if ledger is not None and reservation is not None:
                    ledger.retain_uncertain(reservation, last_error)
                    audit_attempts.append(ledger.attempt_record(reservation))
                    if not 400 <= code <= 599:
                        # The native transport refuses redirects. Preserve the
                        # transfer diagnostic without fabricating a 4xx/5xx record.
                        error = LLMError(last_error)
                        error.audit_attempts = tuple(audit_attempts)
                        error.elapsed_sec = time.time() - t_start
                        raise error from e
                    from edara.provider_error_diagnostics import (
                        build_provider_error_diagnostic,
                        response_body_sample,
                        run_dir_from_budget_receipt,
                        write_provider_error_diagnostic,
                    )

                    sample, truncated = response_body_sample(e)
                    headers = getattr(e, "headers", None)
                    header_names = (
                        [str(name).lower() for name in headers.keys()]
                        if headers is not None and hasattr(headers, "keys")
                        else []
                    )
                    diagnostic = build_provider_error_diagnostic(
                        call_id=reservation.reservation_id,
                        base_url=self.base_url,
                        model=self.model,
                        error_category=last_error,
                        http_status=int(code),
                        envelope=safe_request_envelope,
                        response_header_names=header_names,
                        body_sample=sample,
                        body_truncated=truncated,
                    )
                    diagnostic_run_dir = run_dir_from_budget_receipt(
                        ledger.receipt_path
                    )
                    if diagnostic_run_dir is not None:
                        write_provider_error_diagnostic(
                            diagnostic_run_dir, diagnostic
                        )
                    error = LLMError(last_error)
                    error.audit_attempts = tuple(audit_attempts)
                    error.provider_error_diagnostics = (diagnostic,)
                    error.provider_error_body_sample = sample
                    error.elapsed_sec = time.time() - t_start
                    raise error from e
                # 5xx 服务端错误和 429 限流 → 重试；4xx 客户端错误 → 不重试
                if code < 500 and code != 429:
                    raise LLMError(last_error) from e

            except (TimeoutError, OSError, urllib.error.URLError) as e:
                last_error = _safe_network_category(e)
                if ledger is not None and reservation is not None:
                    ledger.retain_uncertain(reservation, last_error)
                    audit_attempts.append(ledger.attempt_record(reservation))
                    error = LLMError(last_error)
                    error.audit_attempts = tuple(audit_attempts)
                    error.elapsed_sec = time.time() - t_start
                    raise error from e

            except Exception as e:
                last_error = _safe_network_category(e)
                if ledger is not None and reservation is not None:
                    ledger.retain_uncertain(reservation, last_error)
                    audit_attempts.append(ledger.attempt_record(reservation))
                    error = LLMError(last_error)
                    error.audit_attempts = tuple(audit_attempts)
                    error.elapsed_sec = time.time() - t_start
                    raise error from e

            else:
                response_model = result.get("model", self.model)
                if ledger is not None and reservation is not None:
                    try:
                        ledger.reconcile(
                            reservation,
                            response_model=response_model,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=tokens,
                        )
                    except Exception as error:
                        audit_attempts.append(ledger.attempt_record(reservation))
                        error.audit_attempts = tuple(audit_attempts)
                        error.elapsed_sec = time.time() - t_start
                        raise
                    audit_attempts.append(ledger.attempt_record(reservation))
                with LLMClient._stats_lock:
                    LLMClient._global_tokens += tokens
                    LLMClient._global_calls += 1
                _emit_progress(f"  [LLM] {elapsed:.1f}s, {tokens} tokens")
                # Some OpenAI-compatible providers settle usage successfully
                # but omit ``message.content`` (or return null) when a
                # reasoning-only completion never reaches its final answer.
                # Preserve that paid attempt as an empty response so the
                # caller's bounded parser/repair contract can record and
                # classify it. Raising KeyError here would lose the response
                # audit even though the budget ledger was already reconciled.
                message = (
                    choice.get("message") if isinstance(choice, dict) else None
                )
                content = (
                    message.get("content", "")
                    if isinstance(message, dict)
                    else ""
                )
                if not isinstance(content, str):
                    content = ""
                if not self.response_format_json and isinstance(content, str):
                    content = _strip_json_fence(content)
                response = LLMResponse(
                    content=content,
                    model=response_model,
                    tokens_used=tokens,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    audit_attempts=tuple(audit_attempts),
                    elapsed_sec=elapsed,
                )
                if self._policy_enforced and self.network_policy.cache_write:
                    if self.network_cache is not None:
                        self.network_cache.write(
                            "llm",
                            "completion",
                            fingerprint,
                            {
                                "content": response.content,
                                "model": response.model,
                                "tokens_used": response.tokens_used,
                                "prompt_tokens": response.prompt_tokens,
                                "completion_tokens": response.completion_tokens,
                            },
                        )
                return response

            logger.warning("LLM attempt %d/%d failed: %s",
                           attempt + 1, self.max_retries + 1, last_error)

            if attempt < self.max_retries:
                delay = (
                    self.retry_delay_sec
                    if self.retry_delay_sec is not None
                    else min(2 ** attempt + 1, 30)
                )
                _emit_progress(f"  [LLM] retry in {delay}s...")
                time.sleep(delay)

        raise LLMError(last_error or "provider_error")

    def chat_with_prompt(
        self, prompt: str, *, system: str | None = None,
        json_mode: bool = False, max_tokens: int | None = None,
        temperature: float | None = None,
        request_options_override: Mapping[str, object] | None = None,
    ) -> LLMResponse:
        """单轮对话快捷方法"""
        return self.chat(
            [{"role": "user", "content": prompt}],
            system=system, json_mode=json_mode,
            max_tokens=max_tokens, temperature=temperature,
            request_options_override=request_options_override,
        )

    def extract_json(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_attempts: int = EXTRACT_JSON_MAX_ATTEMPTS,
        max_tokens: int | None = None,
        request_options_override: Mapping[str, object] | None = None,
    ) -> object:
        """Request JSON and retry one structurally invalid response."""
        payload, _attempts = self.extract_json_with_trace(
            prompt,
            system=system,
            max_attempts=max_attempts,
            max_tokens=max_tokens,
            request_options_override=request_options_override,
        )
        return payload

    def extract_json_with_trace(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_attempts: int = EXTRACT_JSON_MAX_ATTEMPTS,
        max_tokens: int | None = None,
        request_options_override: Mapping[str, object] | None = None,
    ) -> tuple[object, list[dict[str, object]]]:
        """Request JSON while returning each thread-local provider response."""
        if (
            isinstance(max_attempts, bool)
            or max_attempts not in {1, EXTRACT_JSON_MAX_ATTEMPTS}
        ):
            raise ValueError("Structured JSON max_attempts must be one or two")
        validated_request_options = (
            self._validate_request_options(request_options_override)
            if request_options_override is not None
            else None
        )
        attempts: list[dict[str, object]] = []
        for call_attempt in range(1, max_attempts + 1):
            try:
                response = self.chat_with_prompt(
                    prompt,
                    system=system,
                    json_mode=True,
                    max_tokens=max_tokens,
                    request_options_override=validated_request_options,
                )
            except Exception as error:
                error.output_attempts = list(attempts)
                raise
            raw_response = response.content
            raw_bytes = raw_response.encode("utf-8")
            trace: dict[str, object] = {
                "call_attempt": call_attempt,
                "completion_tokens": response.completion_tokens,
                "model": response.model,
                "parse_error_code": None,
                "parse_status": "valid",
                "parser_transform_codes": [],
                "prompt_tokens": response.prompt_tokens,
                "purpose": "initial" if call_attempt == 1 else "json_retry",
                "raw_response": raw_response,
                "raw_response_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                "size_bytes": len(raw_bytes),
                "tokens_used": response.tokens_used,
            }
            try:
                payload, transforms = parse_json_response(raw_response)
            except json.JSONDecodeError as error:
                trace["parse_error_code"] = "invalid_json"
                trace["parse_status"] = "invalid"
                attempts.append(trace)
                error.output_attempts = list(attempts)
                if call_attempt < max_attempts:
                    logger.warning(
                        "Invalid structured LLM response; retrying once"
                    )
                    continue
                raise
            trace["parser_transform_codes"] = list(transforms)
            if "invalid_backslash_escaped" in transforms:
                logger.warning("Repaired unescaped backslashes in LLM JSON response")
            attempts.append(trace)
            return payload, attempts
        raise AssertionError("bounded JSON extraction loop did not terminate")

    def _extract_json_once(
        self, prompt: str, *, system: str | None = None
    ) -> object:
        """请求 JSON 输出并解析"""
        resp = self.chat_with_prompt(prompt, system=system, json_mode=True)
        content = resp.content.strip()
        # Strip markdown code fences (handle trailing whitespace and commentary)
        if content.startswith("```"):
            lines = content.split("\n")
            # Remove opening fence line (``` or ```json etc.)
            if len(lines) > 1:
                lines = lines[1:]
            # Remove closing fence line — scan backwards to handle trailing content
            for i in range(len(lines) - 1, -1, -1):
                if lines[i].strip().startswith("```"):
                    lines = lines[:i]
                    break
            content = "\n".join(lines)
        repaired = _repair_json_backslashes(content)
        if repaired != content:
            logger.warning("Repaired unescaped backslashes in LLM JSON response")
            content = repaired
        return json.loads(content)
