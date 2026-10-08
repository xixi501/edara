from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from edara.artifacts import atomic_write_json, read_json_object
from edara.errors import LLMError

LEGACY_POLICY_SCHEMA_VERSION = "edara.llm-budget-policy/v1"


POLICY_SCHEMA_VERSION = "edara.llm-budget-policy/v2"

COST_ONLY_POLICY_SCHEMA_VERSION = "edara.llm-budget-policy/v4"


def cost_only(policy):
    return policy.get('schema_version') == COST_ONLY_POLICY_SCHEMA_VERSION


def limit_reached(policy, field, amount, *, inclusive=False):
    limit = policy[field]
    return limit is not None and (amount >= limit if inclusive else amount > limit)


OBSERVE_ONLY_POLICY_SCHEMA_VERSION = "edara.llm-budget-policy/v3"


LEGACY_RECEIPT_SCHEMA_VERSION = "edara.llm-budget-receipt/v1"


RECEIPT_SCHEMA_VERSION = "edara.llm-budget-receipt/v2"


OBSERVE_ONLY_RECEIPT_SCHEMA_VERSION = "edara.llm-budget-receipt/v3"


REPRICED_RECEIPT_SCHEMA_VERSION = "edara.llm-budget-receipt/v4"

# A prospective, explicitly authorized estimate; historical attempts are unchanged.
EXCEPTION_RECEIPT_SCHEMA_VERSION = "edara.llm-budget-receipt/v5"
RESPONSE_MODEL_EXCEPTION = {
    "schema_version": "edara.response-model-exception/v1",
    "base_url": "https://api.deepseek.com",
    "requested_model": "deepseek-v4-flash",
    "response_model": "deepseek-flash",
    "authorization": "user-approved-temporary",
    "pricing": "frozen-request-rate-estimate",
}


RECEIPT_PATH = Path("control/development/llm-budget-receipt.json")


_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


_MAX_RESPONSE_MODEL_ALIASES = 16


_MAX_RESPONSE_MODEL_CHARS = 256


MAX_POLICY_CALLS = 10_000


MAX_POLICY_COST_MICRO_USD = 1_000_000_000_000  # $1,000,000


MAX_POLICY_TOTAL_TOKENS = 1_000_000_000


_POLICY_FIELDS = {
    "currency",
    "max_calls",
    "max_cost_microusd",
    "max_total_tokens",
    "pricing",
    "schema_version",
}


_OBSERVE_ONLY_POLICY_FIELDS = {
    "currency",
    "mode",
    "pricing",
    "schema_version",
}


_LEGACY_PRICE_FIELDS = {
    "base_url",
    "input_microusd_per_million_tokens",
    "model",
    "output_microusd_per_million_tokens",
    "source_checked_on",
    "source_url",
}


_PRICE_FIELDS = _LEGACY_PRICE_FIELDS | {"response_model_aliases"}


_LEGACY_ATTEMPT_FIELDS = {
    "base_url",
    "charged_cost_microusd",
    "completion_tokens",
    "error_category",
    "input_token_upper_bound",
    "model",
    "output_token_limit",
    "prompt_tokens",
    "reservation_id",
    "reserved_cost_microusd",
    "reserved_tokens",
    "status",
    "total_tokens",
}


_ATTEMPT_FIELDS = _LEGACY_ATTEMPT_FIELDS | {"response_model"}


_PRICING_EPOCH_FIELDS = {
    "first_attempt",
    "last_attempt",
    "policy",
    "policy_sha256",
}


class LLMBudgetError(LLMError):
    """A live request cannot proceed within its exact aggregate budget."""

    def __init__(self, code: str, message: str, *, limit: str | None = None):
        super().__init__(message)
        self.code = code
        self.limit = limit


def _canonical_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    ).encode("utf-8")


def policy_sha256(policy: Mapping[str, object]) -> str:
    validate_budget_policy(policy)
    return hashlib.sha256(_canonical_bytes(policy)).hexdigest()


def pricing_extends(frozen: object, current: object) -> bool:
    """Allow unchanged prices with explicitly appended identities and aliases."""
    if not isinstance(frozen, list) or not isinstance(current, list):
        return False
    frozen_rows = {}
    current_rows = {}
    for row in frozen:
        if not isinstance(row, Mapping):
            return False
        key = (row.get("base_url"), row.get("model"))
        if key in frozen_rows:
            return False
        frozen_rows[key] = row
    for row in current:
        if not isinstance(row, Mapping):
            return False
        key = (row.get("base_url"), row.get("model"))
        if key in current_rows:
            return False
        current_rows[key] = row
    for key, row in frozen_rows.items():
        updated = current_rows.get(key)
        if updated == row:
            continue
        if not isinstance(updated, Mapping):
            return False
        old_aliases, new_aliases = row.get('response_model_aliases'), updated.get('response_model_aliases')
        if (not isinstance(old_aliases, list) or not isinstance(new_aliases, list)
                or new_aliases[:len(old_aliases)] != old_aliases
                or {k:v for k,v in row.items() if k != 'response_model_aliases'}
                   != {k:v for k,v in updated.items() if k != 'response_model_aliases'}):
            return False
    return True


def policy_extends(frozen: Mapping[str, object], current: Mapping[str, object]) -> bool:
    """Allow monotonic limits and explicitly appended pricing identities."""
    if frozen == current:
        return True
    if (
        not isinstance(frozen, Mapping)
        or not isinstance(current, Mapping)
        or (frozen.get("schema_version") != current.get("schema_version")
            and not (frozen.get('schema_version') == POLICY_SCHEMA_VERSION and cost_only(current)))
        or frozen.get("currency") != current.get("currency")
    ):
        return False
    if any(
        current.get(field) is not None and (frozen.get(field) is None or current[field] < frozen[field])
        for field in ("max_calls", "max_cost_microusd", "max_total_tokens")
    ):
        return False
    return pricing_extends(frozen.get("pricing"), current.get("pricing"))


def _positive_int(value: object, *, allow_zero: bool = False) -> bool:
    minimum = 0 if allow_zero else 1
    return (
        not isinstance(value, bool)
        and isinstance(value, int)
        and value >= minimum
    )


def validate_budget_policy(policy: Mapping[str, object]) -> None:
    policy_schema = policy.get("schema_version")
    observe_only = policy_schema == OBSERVE_ONLY_POLICY_SCHEMA_VERSION
    if (
        set(policy) != (
            _OBSERVE_ONLY_POLICY_FIELDS if observe_only else _POLICY_FIELDS
        )
        or policy_schema
        not in {
            LEGACY_POLICY_SCHEMA_VERSION,
            POLICY_SCHEMA_VERSION,
            OBSERVE_ONLY_POLICY_SCHEMA_VERSION,
            COST_ONLY_POLICY_SCHEMA_VERSION,
        }
        or policy.get("currency") != "USD"
        or observe_only
        and policy.get("mode") != "observe_only"
        or not observe_only
        and (
            (policy.get('max_calls') is not None if cost_only(policy) else not _positive_int(policy.get("max_calls")))
            or not _positive_int(policy.get("max_cost_microusd"))
            or (policy.get('max_total_tokens') is not None if cost_only(policy) else not _positive_int(policy.get("max_total_tokens")))
        )
    ):
        raise LLMBudgetError("budget_policy_invalid", "LLM budget policy is invalid.")
    if not observe_only and not cost_only(policy) and policy['max_calls'] > MAX_POLICY_CALLS:
        raise LLMBudgetError("budget_policy_invalid", "LLM call limit is too large.")
    if not observe_only and policy["max_cost_microusd"] > MAX_POLICY_COST_MICRO_USD:
        raise LLMBudgetError("budget_policy_invalid", "LLM cost limit is too large.")
    if not observe_only and not cost_only(policy) and policy["max_total_tokens"] > MAX_POLICY_TOTAL_TOKENS:
        raise LLMBudgetError("budget_policy_invalid", "LLM token limit is too large.")
    pricing = policy.get("pricing")
    if not isinstance(pricing, list) or not pricing:
        raise LLMBudgetError("budget_policy_invalid", "LLM pricing is required.")
    identities: set[tuple[str, str]] = set()
    for item in pricing:
        price_fields = (
            _LEGACY_PRICE_FIELDS
            if policy_schema == LEGACY_POLICY_SCHEMA_VERSION
            else _PRICE_FIELDS
        )
        if not isinstance(item, dict) or set(item) != price_fields:
            raise LLMBudgetError("budget_policy_invalid", "LLM pricing is invalid.")
        base_url = item.get("base_url")
        model = item.get("model")
        source_url = item.get("source_url")
        checked_on = item.get("source_checked_on")
        if (
            not isinstance(base_url, str)
            or not base_url.startswith("https://")
            or base_url.endswith("/")
            or not isinstance(model, str)
            or not model.strip()
            or not isinstance(source_url, str)
            or not source_url.startswith("https://")
            or not isinstance(checked_on, str)
            or not _DATE.fullmatch(checked_on)
            or not _positive_int(
                item.get("input_microusd_per_million_tokens"), allow_zero=True
            )
            or not _positive_int(
                item.get("output_microusd_per_million_tokens"), allow_zero=True
            )
        ):
            raise LLMBudgetError("budget_policy_invalid", "LLM pricing is invalid.")
        identity = (base_url, model)
        if identity in identities:
            raise LLMBudgetError(
                "budget_policy_invalid", "LLM pricing identities must be unique."
            )
        identities.add(identity)
        if policy_schema != LEGACY_POLICY_SCHEMA_VERSION:
            aliases = item.get("response_model_aliases")
            if (
                not isinstance(aliases, list)
                or not aliases
                or len(aliases) > _MAX_RESPONSE_MODEL_ALIASES
                or any(
                    not isinstance(alias, str)
                    or not alias.strip()
                    or alias != alias.strip()
                    or len(alias) > _MAX_RESPONSE_MODEL_CHARS
                    or "\n" in alias
                    or "\r" in alias
                    or "*" in alias
                    or "?" in alias
                    for alias in aliases
                )
                or len(aliases) != len(set(aliases))
                or model not in aliases
            ):
                raise LLMBudgetError(
                    "budget_policy_invalid",
                    "LLM response model aliases are invalid.",
                )


def _accepted_response_models(price: Mapping[str, object]) -> set[str]:
    aliases = price.get("response_model_aliases")
    if isinstance(aliases, list):
        return set(aliases)
    return {str(price["model"])}


def _priced_microusd(tokens: int, rate: int) -> int:
    if tokens == 0 or rate == 0:
        return 0
    return (tokens * rate + 999_999) // 1_000_000


def _policy_price_index(
    policy: Mapping[str, object],
) -> dict[tuple[str, str], Mapping[str, object]]:
    validate_budget_policy(policy)
    return {
        (str(item["base_url"]), str(item["model"])): item
        for item in policy["pricing"]
    }


def _validate_pricing_epochs(
    receipt: Mapping[str, object], attempts: list[object]
) -> list[dict[str, object]]:
    epochs = receipt.get("pricing_epochs")
    if not isinstance(epochs, list) or len(epochs) < 2:
        raise LLMBudgetError(
            "budget_receipt_invalid", "Repriced LLM budget epochs are invalid."
        )
    validated: list[dict[str, object]] = []
    expected_first = 1
    for index, value in enumerate(epochs):
        if not isinstance(value, dict) or set(value) != _PRICING_EPOCH_FIELDS:
            raise LLMBudgetError(
                "budget_receipt_invalid", "Repriced LLM budget epoch is invalid."
            )
        policy = value.get("policy")
        digest = value.get("policy_sha256")
        first = value.get("first_attempt")
        last = value.get("last_attempt")
        if (
            not isinstance(policy, dict)
            or not isinstance(digest, str)
            or policy_sha256(policy) != digest
            or not _positive_int(first)
            or first != expected_first
            or (index == len(epochs) - 1 and last is not None)
            or (
                index < len(epochs) - 1
                and (not _positive_int(last) or int(last) < int(first))
            )
        ):
            raise LLMBudgetError(
                "budget_receipt_invalid", "Repriced LLM budget epoch is invalid."
            )
        validated.append(dict(value))
        if last is not None:
            expected_first = int(last) + 1
    if (
        validated[-1]["policy"] != receipt.get("policy")
        or validated[-1]["policy_sha256"] != receipt.get("policy_sha256")
        or expected_first != int(validated[-1]["first_attempt"])
        or int(validated[-1]["first_attempt"]) > len(attempts) + 1
    ):
        raise LLMBudgetError(
            "budget_receipt_invalid", "Repriced LLM budget epoch binding drifted."
        )
    return validated


def _policy_for_attempt(
    *,
    receipt: Mapping[str, object],
    receipt_schema: str,
    pricing_epochs: list[dict[str, object]],
    attempt_index: int,
) -> Mapping[str, object]:
    if receipt_schema != REPRICED_RECEIPT_SCHEMA_VERSION:
        return receipt["policy"]
    for epoch in pricing_epochs:
        first = int(epoch["first_attempt"])
        last = epoch["last_attempt"]
        if attempt_index >= first and (last is None or attempt_index <= int(last)):
            return epoch["policy"]
    raise LLMBudgetError(
        "budget_receipt_invalid", "LLM budget attempt has no pricing epoch."
    )


def reprice_budget_receipt(
    receipt: Mapping[str, object],
    target_policy: Mapping[str, object],
    *,
    allow_fully_charged_uncertain: bool = False,
) -> dict[str, object]:
    """Create a new receipt epoch without repricing settled attempts."""

    validate_budget_receipt(receipt)
    validate_budget_policy(target_policy)
    if receipt.get("schema_version") not in {
        RECEIPT_SCHEMA_VERSION,
        REPRICED_RECEIPT_SCHEMA_VERSION,
    } or target_policy.get("schema_version") != POLICY_SCHEMA_VERSION:
        raise LLMBudgetError(
            "budget_repricing_invalid", "Budget repricing source is unsupported."
        )
    attempts = receipt.get("attempts")
    if (
        not isinstance(attempts, list)
        or not attempts
        or any(
            not isinstance(item, Mapping)
            or item.get("status")
            not in {
                "completed",
                "cancelled_before_transport",
            }
            and not (
                allow_fully_charged_uncertain
                and item.get("status") == "billing_uncertain"
                and item.get("charged_cost_microusd")
                == item.get("reserved_cost_microusd")
            )
            for item in attempts
        )
    ):
        raise LLMBudgetError(
            "budget_repricing_invalid",
            "Budget repricing cannot carry an active or unapproved uncertain reservation.",
        )
    source_policy = receipt["policy"]
    source_prices = _policy_price_index(source_policy)
    target_prices = _policy_price_index(target_policy)
    if set(source_prices) != set(target_prices):
        raise LLMBudgetError(
            "budget_repricing_invalid", "Budget pricing identity changed."
        )
    if any(
        target_policy[field] is not None and (source_policy[field] is None or target_policy[field] < source_policy[field])
        for field in ("max_calls", "max_cost_microusd", "max_total_tokens")
    ):
        raise LLMBudgetError(
            "budget_repricing_invalid", "Budget limits cannot decrease."
        )
    for identity, source_price in source_prices.items():
        target_price = target_prices[identity]
        if (
            target_price.get("response_model_aliases")
            != source_price.get("response_model_aliases")
            or str(target_price.get("source_checked_on", ""))
            < str(source_price.get("source_checked_on", ""))
            or int(target_price["input_microusd_per_million_tokens"])
            < int(source_price["input_microusd_per_million_tokens"])
            or int(target_price["output_microusd_per_million_tokens"])
            < int(source_price["output_microusd_per_million_tokens"])
        ):
            raise LLMBudgetError(
                "budget_repricing_invalid", "Budget pricing cannot decrease or drift."
            )
    if dict(source_policy) == dict(target_policy):
        raise LLMBudgetError(
            "budget_repricing_invalid", "Budget repricing must change the policy."
        )

    target = copy.deepcopy(dict(receipt))
    current_count = len(attempts)
    if receipt["schema_version"] == REPRICED_RECEIPT_SCHEMA_VERSION:
        epochs = copy.deepcopy(receipt["pricing_epochs"])
        if epochs[-1]["first_attempt"] > current_count:
            raise LLMBudgetError(
                "budget_repricing_invalid", "Budget repricing epoch has no calls."
            )
        epochs[-1]["last_attempt"] = current_count
    else:
        epochs = [{
            "first_attempt": 1,
            "last_attempt": current_count,
            "policy": copy.deepcopy(source_policy),
            "policy_sha256": receipt["policy_sha256"],
        }]
    target_digest = policy_sha256(target_policy)
    epochs.append({
        "first_attempt": current_count + 1,
        "last_attempt": None,
        "policy": copy.deepcopy(dict(target_policy)),
        "policy_sha256": target_digest,
    })
    target.update({
        "policy": copy.deepcopy(dict(target_policy)),
        "policy_sha256": target_digest,
        "pricing_epochs": epochs,
        "schema_version": REPRICED_RECEIPT_SCHEMA_VERSION,
        "status": "active",
    })
    validate_budget_receipt(target)
    return target


@dataclass(frozen=True)
class BudgetReservation:
    reservation_id: str


class LLMBudgetLedger:
    """Thread-safe budget ledger persisted after every state transition."""

    def __init__(
        self,
        policy: Mapping[str, object],
        receipt_path: Path,
        *,
        allow_monotonic_extension: bool = False,
    ):
        validate_budget_policy(policy)
        self._policy = json.loads(json.dumps(policy))
        self._policy_sha256 = policy_sha256(policy)
        self._receipt_path = receipt_path
        self._receipt_schema_version = (
            OBSERVE_ONLY_RECEIPT_SCHEMA_VERSION
            if policy["schema_version"] == OBSERVE_ONLY_POLICY_SCHEMA_VERSION
            else RECEIPT_SCHEMA_VERSION
        )
        self._lock = threading.Lock()
        self._attempts: list[dict[str, object]] = []
        self._pricing_epochs: list[dict[str, object]] | None = None
        persist_required = not receipt_path.exists()
        if receipt_path.exists():
            receipt = read_json_object(receipt_path)
            validate_budget_receipt(receipt)
            if receipt["policy_sha256"] != self._policy_sha256:
                if not allow_monotonic_extension or not policy_extends(
                    self._policy, receipt["policy"]
                ):
                    raise LLMBudgetError(
                        "budget_policy_drift", "Existing LLM budget policy has drifted."
                    )
                self._policy = json.loads(json.dumps(receipt["policy"]))
                self._policy_sha256 = str(receipt["policy_sha256"])
            self._receipt_schema_version = str(receipt["schema_version"])
            self._attempts = json.loads(json.dumps(receipt["attempts"]))
            if self._receipt_schema_version == REPRICED_RECEIPT_SCHEMA_VERSION:
                self._pricing_epochs = json.loads(
                    json.dumps(receipt["pricing_epochs"])
                )
            for item in self._attempts:
                if item["status"] == "reserved":
                    item["status"] = "billing_uncertain"
                    item["error_category"] = "interrupted_after_reservation"
                    persist_required = True
        if persist_required:
            self._persist_locked()

    @property
    def policy_digest(self) -> str:
        return self._policy_sha256

    def _pricing(self, base_url: str, model: str) -> Mapping[str, object]:
        matches = [
            item
            for item in self._policy["pricing"]
            if item["base_url"] == base_url and item["model"] == model
        ]
        if len(matches) != 1:
            raise LLMBudgetError(
                "budget_model_unpriced",
                "The exact LLM endpoint and model are not present in the budget policy.",
            )
        return matches[0]

    def _totals_locked(self) -> dict[str, int]:
        charged = sum(int(item["charged_cost_microusd"]) for item in self._attempts)
        charged_tokens = sum(
            (
                int(item["total_tokens"])
                if item["status"] in {"completed", "estimated"}
                else 0
                if item["status"] == "cancelled_before_transport"
                else int(item["reserved_tokens"])
            )
            for item in self._attempts
        )
        reported_tokens = sum(
            int(item["total_tokens"] or 0) for item in self._attempts
        )
        return {
            "attempted_calls": len(self._attempts),
            "charged_tokens": charged_tokens,
            "charged_cost_microusd": charged,
            "reported_tokens": reported_tokens,
        }

    def _receipt_locked(self) -> dict[str, object]:
        totals = self._totals_locked()
        observing = self._policy["schema_version"] == OBSERVE_ONLY_POLICY_SCHEMA_VERSION
        receipt = {
            "attempts": json.loads(json.dumps(self._attempts)),
            "currency": "USD",
            "policy": json.loads(json.dumps(self._policy)),
            "policy_sha256": self._policy_sha256,
            "schema_version": self._receipt_schema_version,
            "scientific_validity": "not_established",
            "status": (
                "observing"
                if observing
                else "exhausted"
                if limit_reached(self._policy, "max_calls", totals["attempted_calls"], inclusive=True)
                or totals["charged_cost_microusd"] >= self._policy["max_cost_microusd"]
                or limit_reached(self._policy, "max_total_tokens", totals["charged_tokens"], inclusive=True)
                else "active"
            ),
            "totals": totals,
        }
        if self._receipt_schema_version == REPRICED_RECEIPT_SCHEMA_VERSION:
            receipt["pricing_epochs"] = json.loads(
                json.dumps(self._pricing_epochs)
            )
        return receipt

    def _persist_locked(self) -> None:
        atomic_write_json(self._receipt_path, self._receipt_locked())

    def receipt(self) -> dict[str, object]:
        with self._lock:
            return self._receipt_locked()

    @property
    def receipt_path(self) -> Path:
        return self._receipt_path

    def attempt_record(self, reservation: BudgetReservation) -> dict[str, object]:
        """Return an immutable snapshot of one reservation in any state."""
        with self._lock:
            matches = [
                item
                for item in self._attempts
                if item["reservation_id"] == reservation.reservation_id
            ]
            if len(matches) != 1:
                raise LLMBudgetError(
                    "budget_receipt_invalid", "LLM budget reservation is unknown."
                )
            return json.loads(json.dumps(matches[0]))

    def reserve(
        self,
        *,
        base_url: str,
        model: str,
        input_token_upper_bound: int,
        output_token_limit: int,
        response_model_exception=None,
    ) -> BudgetReservation:
        if response_model_exception is not None and (
            response_model_exception != RESPONSE_MODEL_EXCEPTION
            or base_url != RESPONSE_MODEL_EXCEPTION['base_url']
            or model != RESPONSE_MODEL_EXCEPTION['requested_model']
            or self._receipt_schema_version not in {RECEIPT_SCHEMA_VERSION, EXCEPTION_RECEIPT_SCHEMA_VERSION}
        ):
            raise LLMBudgetError('budget_reservation_invalid', 'Response model exception differs from the explicit authorization.')
        if not _positive_int(input_token_upper_bound) or not _positive_int(
            output_token_limit
        ):
            raise LLMBudgetError(
                "budget_reservation_invalid", "LLM token reservation is invalid."
            )
        price = self._pricing(base_url, model)
        reserved_tokens = input_token_upper_bound + output_token_limit
        reserved_cost = _priced_microusd(
            input_token_upper_bound,
            int(price["input_microusd_per_million_tokens"]),
        ) + _priced_microusd(
            output_token_limit,
            int(price["output_microusd_per_million_tokens"]),
        )
        with self._lock:
            totals = self._totals_locked()
            if self._policy["schema_version"] != OBSERVE_ONLY_POLICY_SCHEMA_VERSION:
                if limit_reached(self._policy, "max_calls", totals["attempted_calls"] + 1):
                    raise LLMBudgetError("budget_exhausted", "LLM call budget is exhausted.", limit="calls")
                if (
                    limit_reached(self._policy, "max_total_tokens", totals["charged_tokens"] + reserved_tokens)
                ):
                    raise LLMBudgetError("budget_exhausted", "LLM token budget is exhausted.", limit="tokens")
                if (
                    totals["charged_cost_microusd"] + reserved_cost
                    > self._policy["max_cost_microusd"]
                ):
                    raise LLMBudgetError("budget_exhausted", "LLM cost budget is exhausted.", limit="cost")
            reservation_id = f"call-{len(self._attempts) + 1:04d}"
            attempt = {
                "base_url": base_url,
                "charged_cost_microusd": reserved_cost,
                "completion_tokens": None,
                "error_category": None,
                "input_token_upper_bound": input_token_upper_bound,
                "model": model,
                "output_token_limit": output_token_limit,
                "prompt_tokens": None,
                "reservation_id": reservation_id,
                "reserved_cost_microusd": reserved_cost,
                "reserved_tokens": reserved_tokens,
                "status": "reserved",
                "total_tokens": None,
            }
            if response_model_exception is not None:
                self._receipt_schema_version = EXCEPTION_RECEIPT_SCHEMA_VERSION
                attempt['response_model_exception'] = dict(response_model_exception)
            if self._receipt_schema_version != LEGACY_RECEIPT_SCHEMA_VERSION:
                attempt["response_model"] = None
            self._attempts.append(attempt)
            self._persist_locked()
        return BudgetReservation(reservation_id)

    def _attempt_locked(self, reservation: BudgetReservation, *, reconcile=False) -> dict[str, object]:
        matches = [
            item
            for item in self._attempts
            if item["reservation_id"] == reservation.reservation_id
        ]
        allowed = {"reserved", "billing_uncertain"} if reconcile else {"reserved"}
        if len(matches) != 1 or matches[0]["status"] not in allowed:
            raise LLMBudgetError(
                "budget_receipt_invalid", "LLM budget reservation is not active."
            )
        return matches[0]

    def cancel(self, reservation: BudgetReservation, category: str) -> None:
        with self._lock:
            attempt = self._attempt_locked(reservation)
            attempt["charged_cost_microusd"] = 0
            attempt["error_category"] = category
            attempt["status"] = "cancelled_before_transport"
            self._persist_locked()

    def retain_uncertain(self, reservation: BudgetReservation, category: str) -> None:
        with self._lock:
            attempt = self._attempt_locked(reservation)
            attempt["error_category"] = category
            attempt["status"] = "billing_uncertain"
            self._persist_locked()

    def reconcile(
        self,
        reservation: BudgetReservation,
        *,
        response_model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
    ) -> None:
        response_model_valid = (
            isinstance(response_model, str) and bool(response_model.strip())
        )
        usage_valid = not any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in (prompt_tokens, completion_tokens, total_tokens)
        ) and total_tokens > 0 and total_tokens >= prompt_tokens + completion_tokens
        with self._lock:
            # A restarted ledger keeps its reservation until the journal's
            # saved provider response can reconcile the exact same request.
            attempt = self._attempt_locked(reservation, reconcile=True)
            if self._receipt_schema_version != LEGACY_RECEIPT_SCHEMA_VERSION:
                attempt["response_model"] = (
                    response_model if response_model_valid else None
                )
            if not response_model_valid:
                attempt["error_category"] = "response_model_unavailable"
                attempt["status"] = "billing_uncertain"
                self._persist_locked()
                raise LLMBudgetError(
                    "response_model_unavailable",
                    "Provider response model cannot be audited.",
                )
            if not usage_valid:
                attempt["error_category"] = "usage_unavailable"
                attempt["status"] = "billing_uncertain"
                self._persist_locked()
                raise LLMBudgetError(
                    "usage_unavailable", "Provider usage cannot be audited."
                )
            price = self._pricing(str(attempt["base_url"]), str(attempt["model"]))
            estimated = (attempt.get('response_model_exception') == RESPONSE_MODEL_EXCEPTION
                         and response_model == RESPONSE_MODEL_EXCEPTION['response_model'])
            if response_model not in _accepted_response_models(price) and not estimated:
                attempt["error_category"] = "response_model_drift"
                attempt["status"] = "billing_uncertain"
                self._persist_locked()
                raise LLMBudgetError(
                    "response_model_drift", "Provider response model differs from policy."
                )
            if (
                prompt_tokens > attempt["input_token_upper_bound"]
                or completion_tokens > attempt["output_token_limit"]
                or total_tokens > attempt["reserved_tokens"]
            ):
                attempt["error_category"] = "usage_exceeds_reservation"
                attempt["status"] = "billing_uncertain"
                self._persist_locked()
                raise LLMBudgetError(
                    "usage_exceeds_reservation",
                    "Provider usage exceeds the conservative reservation.",
                )
            actual_cost = _priced_microusd(
                prompt_tokens,
                int(price["input_microusd_per_million_tokens"]),
            ) + _priced_microusd(
                completion_tokens,
                int(price["output_microusd_per_million_tokens"]),
            )
            attempt["charged_cost_microusd"] = actual_cost
            attempt["completion_tokens"] = completion_tokens
            attempt["prompt_tokens"] = prompt_tokens
            attempt["status"] = "estimated" if estimated else "completed"
            attempt["error_category"] = "authorized_model_identity_unconfirmed" if estimated else None
            attempt["total_tokens"] = total_tokens
            self._persist_locked()


def validate_budget_receipt(receipt: Mapping[str, object]) -> None:
    receipt_schema = receipt.get("schema_version")
    expected = {
        "attempts",
        "currency",
        "policy",
        "policy_sha256",
        "schema_version",
        "scientific_validity",
        "status",
        "totals",
    }
    if receipt_schema == REPRICED_RECEIPT_SCHEMA_VERSION:
        expected.add("pricing_epochs")
    if (
        set(receipt) != expected
        or receipt.get("schema_version")
        not in {
            LEGACY_RECEIPT_SCHEMA_VERSION,
            RECEIPT_SCHEMA_VERSION,
            OBSERVE_ONLY_RECEIPT_SCHEMA_VERSION,
            REPRICED_RECEIPT_SCHEMA_VERSION,
            EXCEPTION_RECEIPT_SCHEMA_VERSION,
        }
        or receipt.get("currency") != "USD"
        or receipt.get("scientific_validity") != "not_established"
        or not isinstance(receipt.get("policy"), dict)
        or not isinstance(receipt.get("policy_sha256"), str)
        or not _SHA256.fullmatch(receipt["policy_sha256"])
        or policy_sha256(receipt["policy"]) != receipt["policy_sha256"]
        or not isinstance(receipt.get("attempts"), list)
        or not isinstance(receipt.get("totals"), dict)
    ):
        raise LLMBudgetError("budget_receipt_invalid", "LLM budget receipt is invalid.")
    policy = receipt["policy"]
    attempts = receipt["attempts"]
    receipt_schema = str(receipt_schema)
    observe_only = receipt_schema == OBSERVE_ONLY_RECEIPT_SCHEMA_VERSION
    if (
        observe_only
        and policy.get("schema_version") != OBSERVE_ONLY_POLICY_SCHEMA_VERSION
        or not observe_only
        and policy.get("schema_version") == OBSERVE_ONLY_POLICY_SCHEMA_VERSION
        or receipt["status"] not in ({"observing"} if observe_only else {"active", "exhausted"})
    ):
        raise LLMBudgetError("budget_receipt_invalid", "LLM budget receipt is invalid.")
    attempt_fields = (
        _LEGACY_ATTEMPT_FIELDS
        if receipt_schema == LEGACY_RECEIPT_SCHEMA_VERSION
        else _ATTEMPT_FIELDS
    )
    pricing_epochs = (
        _validate_pricing_epochs(receipt, attempts)
        if receipt_schema == REPRICED_RECEIPT_SCHEMA_VERSION
        else []
    )
    computed_cost = 0
    computed_charged_tokens = 0
    computed_reported_tokens = 0
    for index, item in enumerate(attempts, start=1):
        exception = item.get('response_model_exception') if isinstance(item, dict) else None
        expected_fields = attempt_fields | ({'response_model_exception'} if exception is not None else set())
        if exception is not None and (
            receipt_schema != EXCEPTION_RECEIPT_SCHEMA_VERSION or exception != RESPONSE_MODEL_EXCEPTION
            or item.get('base_url') != exception['base_url'] or item.get('model') != exception['requested_model']
        ):
            raise LLMBudgetError('budget_receipt_invalid', 'Response model exception binding is invalid.')
        if not isinstance(item, dict) or set(item) != expected_fields:
            raise LLMBudgetError(
                "budget_receipt_invalid", "LLM budget attempt is invalid."
            )
        response_model = item.get("response_model")
        if receipt_schema != LEGACY_RECEIPT_SCHEMA_VERSION and not (
            response_model is None
            or isinstance(response_model, str) and bool(response_model.strip())
        ):
            raise LLMBudgetError(
                "budget_receipt_invalid", "LLM response model identity is invalid."
            )
        if (
            item.get("reservation_id") != f"call-{index:04d}"
            or item.get("status")
            not in {
                "reserved",
                "completed",
                "estimated",
                "billing_uncertain",
                "cancelled_before_transport",
            }
            or not isinstance(item.get("base_url"), str)
            or not isinstance(item.get("model"), str)
            or not _positive_int(item.get("input_token_upper_bound"))
            or not _positive_int(item.get("output_token_limit"))
            or not _positive_int(item.get("reserved_tokens"))
            or not _positive_int(item.get("reserved_cost_microusd"), allow_zero=True)
            or not _positive_int(item.get("charged_cost_microusd"), allow_zero=True)
            or item["reserved_tokens"]
            != item["input_token_upper_bound"] + item["output_token_limit"]
            or item["charged_cost_microusd"] > item["reserved_cost_microusd"]
        ):
            raise LLMBudgetError(
                "budget_receipt_invalid", "LLM budget attempt is invalid."
            )
        attempt_policy = _policy_for_attempt(
            receipt=receipt,
            receipt_schema=receipt_schema,
            pricing_epochs=pricing_epochs,
            attempt_index=index,
        )
        matches = [
            price
            for price in attempt_policy["pricing"]
            if price["base_url"] == item["base_url"]
            and price["model"] == item["model"]
        ]
        if len(matches) != 1:
            raise LLMBudgetError(
                "budget_receipt_invalid", "LLM budget pricing binding is invalid."
            )
        if item["status"] in {"completed", "estimated"}:
            estimated = item['status'] == 'estimated'
            if estimated and (exception is None or response_model != exception['response_model']):
                raise LLMBudgetError('budget_receipt_invalid', 'Estimated usage lacks its authorized response identity.')
            values = (
                item.get("prompt_tokens"),
                item.get("completion_tokens"),
                item.get("total_tokens"),
            )
            if any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in values
            ) or item["total_tokens"] <= 0 or item["total_tokens"] < (
                item["prompt_tokens"] + item["completion_tokens"]
            ) or item.get("error_category") != ('authorized_model_identity_unconfirmed' if estimated else None) or (
                receipt_schema != LEGACY_RECEIPT_SCHEMA_VERSION
                and response_model not in _accepted_response_models(matches[0])
                and not estimated
            ):
                raise LLMBudgetError(
                    "budget_receipt_invalid", "Completed LLM budget usage is invalid."
                )
            expected_cost = _priced_microusd(
                item["prompt_tokens"],
                matches[0]["input_microusd_per_million_tokens"],
            ) + _priced_microusd(
                item["completion_tokens"],
                matches[0]["output_microusd_per_million_tokens"],
            )
            if item["charged_cost_microusd"] != expected_cost:
                raise LLMBudgetError(
                    "budget_receipt_invalid", "Completed LLM budget cost is invalid."
                )
            computed_reported_tokens += item["total_tokens"]
            computed_charged_tokens += item["total_tokens"]
        elif item["status"] == "cancelled_before_transport":
            if item["charged_cost_microusd"] != 0 or not isinstance(
                item.get("error_category"), str
            ) or (
                receipt_schema != LEGACY_RECEIPT_SCHEMA_VERSION
                and response_model is not None
            ):
                raise LLMBudgetError(
                    "budget_receipt_invalid", "Cancelled LLM budget attempt is invalid."
                )
        elif item["status"] == "billing_uncertain":
            if (
                item["charged_cost_microusd"] != item["reserved_cost_microusd"]
                or not isinstance(item.get("error_category"), str)
            ):
                raise LLMBudgetError(
                    "budget_receipt_invalid", "Uncertain LLM budget attempt is invalid."
                )
            if item["error_category"] == "response_model_drift" and (
                receipt_schema != LEGACY_RECEIPT_SCHEMA_VERSION
                and (
                    not isinstance(response_model, str)
                    or response_model in _accepted_response_models(matches[0])
                )
            ):
                raise LLMBudgetError(
                    "budget_receipt_invalid",
                    "Drifted LLM response model identity is invalid.",
                )
            computed_charged_tokens += item["reserved_tokens"]
        elif item.get("error_category") is not None or (
            receipt_schema != LEGACY_RECEIPT_SCHEMA_VERSION
            and response_model is not None
        ):
            raise LLMBudgetError(
                "budget_receipt_invalid", "Reserved LLM budget attempt is invalid."
            )
        else:
            computed_charged_tokens += item["reserved_tokens"]
        computed_cost += item["charged_cost_microusd"]
    expected_totals = {
        "attempted_calls": len(attempts),
        "charged_tokens": computed_charged_tokens,
        "charged_cost_microusd": computed_cost,
        "reported_tokens": computed_reported_tokens,
    }
    expected_status = (
        "observing"
        if observe_only
        else "exhausted"
        if limit_reached(policy, "max_calls", len(attempts), inclusive=True)
        or computed_cost >= policy["max_cost_microusd"]
        or limit_reached(policy, "max_total_tokens", computed_charged_tokens, inclusive=True)
        else "active"
    )
    if (
        not observe_only
        and (
            limit_reached(policy, "max_calls", len(attempts))
            or computed_cost > policy["max_cost_microusd"]
            or limit_reached(policy, "max_total_tokens", computed_charged_tokens)
        )
        or receipt["totals"] != expected_totals
        or receipt["status"] != expected_status
    ):
        raise LLMBudgetError(
            "budget_receipt_invalid", "LLM budget totals are invalid."
        )


__all__ = [
    "BudgetReservation",
    "LEGACY_POLICY_SCHEMA_VERSION",
    "LEGACY_RECEIPT_SCHEMA_VERSION",
    "LLMBudgetError",
    "LLMBudgetLedger",
    "MAX_POLICY_CALLS",
    "MAX_POLICY_COST_MICRO_USD",
    "MAX_POLICY_TOTAL_TOKENS",
    "OBSERVE_ONLY_POLICY_SCHEMA_VERSION",
    "OBSERVE_ONLY_RECEIPT_SCHEMA_VERSION",
    "POLICY_SCHEMA_VERSION",
    "RECEIPT_PATH",
    "RECEIPT_SCHEMA_VERSION",
    "REPRICED_RECEIPT_SCHEMA_VERSION",
    "policy_sha256",
    "reprice_budget_receipt",
    "validate_budget_policy",
    "validate_budget_receipt",
]
