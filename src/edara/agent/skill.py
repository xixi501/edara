from __future__ import annotations

import json
from typing import Mapping, Protocol, Sequence, final
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .skill_contracts import OFFLINE_FAKE_SKILL_MODE, build_digest_echo_skill_spec, build_skill_result, validate_skill_invocation

class SkillPort(Protocol):
    @property
    def skill_spec(self) -> Mapping[str, object]: ...

    @property
    def adapter_mode(self) -> str: ...

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]: ...


class SkillRegistry:
    """Explicit capability registry; it never imports or discovers code dynamically."""

    def __init__(self, skills: Sequence[SkillPort]) -> None:
        registered: dict[str, SkillPort] = {}
        for skill in skills:
            spec = skill.skill_spec
            capability_id = str(spec["capability_id"])
            if capability_id in registered:
                raise ArtifactValidationError(
                    "Skill Registry contains a duplicate capability."
                )
            registered[capability_id] = skill
        if not registered:
            raise ArtifactValidationError("Skill Registry cannot be empty.")
        self._skills = registered

    def resolve(self, capability_id: str) -> SkillPort:
        """Return the explicitly registered implementation for a capability."""

        try:
            return self._skills[capability_id]
        except KeyError as error:
            raise ArtifactValidationError(
                "Requested capability is not registered."
            ) from error

    def extend(self, skills: Sequence[SkillPort]) -> SkillRegistry:
        """Return a new registry containing these and additional explicit Skills."""

        return SkillRegistry((*self._skills.values(), *skills))


def _copy_json(value: object) -> dict[str, object]:
    copied = json.loads(canonical_json_bytes(value).decode("utf-8"))
    if not isinstance(copied, dict):  # pragma: no cover - internal invariant
        raise TypeError("Skill contract copy must remain an object.")
    return copied


@final
class FakeSkillAdapter:
    """Deterministic digest echo; performs no external action."""

    __slots__ = ("_skill_spec", "call_count", "last_invocation")
    adapter_mode = OFFLINE_FAKE_SKILL_MODE

    def __init__(self) -> None:
        self._skill_spec = build_digest_echo_skill_spec()
        self.call_count = 0
        self.last_invocation: dict[str, object] | None = None

    @property
    def skill_spec(self) -> Mapping[str, object]:
        return _copy_json(self._skill_spec)

    def execute(self, invocation: Mapping[str, object]) -> Mapping[str, object]:
        call = validate_skill_invocation(
            invocation, skill_spec=self._skill_spec
        )
        self.last_invocation = _copy_json(call)
        self.call_count += 1
        subject_sha256 = call["inputs"]["subject_sha256"]
        return build_skill_result(
            skill_spec=self._skill_spec,
            invocation=call,
            status="completed",
            outcome="not_assessed",
            failure_class=None,
            reason_code="fake_digest_observed",
            outputs={"observed_sha256": subject_sha256},
            output_artifact_sha256=[],
            usage={
                "cost_microusd": 0,
                "executor_calls": 0,
                "model_calls": 0,
                "network_requests": 0,
            },
            created_at=str(call["created_at"]),
        )
