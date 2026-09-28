from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Mapping, Protocol, Sequence
from edara.errors import ArtifactValidationError

@dataclass(frozen=True)
class CapabilityRoutingContext:
    """Detached routing values; native coordinators require fixed read-only ports."""

    plan: Mapping[str, object]
    head: Mapping[str, object] | None = None
    task_root: Mapping[str, object] | None = None
    store: object | None = None
    workspace: object | None = None

    def __post_init__(self) -> None:
        for field in ("plan", "head", "task_root"):
            object.__setattr__(self, field, deepcopy(getattr(self, field)))


@dataclass(frozen=True)
class CapabilityActionDraft:
    """A domain action before the Kernel assigns its legal action identity."""

    action_type: str
    capability_id: str
    plan_node_id: str
    description: str
    execution_mode: str
    fields: Mapping[str, object] = field(default_factory=dict)

    def as_mapping(self) -> dict[str, object]:
        return {
            "action_type": self.action_type,
            "capability_id": self.capability_id,
            "plan_node_id": self.plan_node_id,
            "description": self.description,
            **deepcopy(dict(self.fields)),
        }


@dataclass(frozen=True)
class CapabilityReduction:
    """An uncommitted domain reduction proposed by a coordinator.

    A reduction contains only declarative state changes.  It cannot write the
    StateStore, execute a Skill, call a model, or mark a run completed.
    """

    node_states: tuple[tuple[str, str], ...] = ()
    continuations: tuple[Mapping[str, object], ...] = ()
    invalidation_candidates: tuple[str, ...] = ()
    pivot_candidate: Mapping[str, object] | None = None
    canonical_evidence_candidates: tuple[Mapping[str, object], ...] = ()
    observations: tuple[Mapping[str, object], ...] = ()
    blockers: tuple[Mapping[str, object], ...] = ()


class CapabilityCoordinator(Protocol):
    """Internal ownership and routing protocol for one capability pack."""

    coordinator_id: str
    capability_ids: frozenset[str]

    def owns(self, capability_id: str) -> bool: ...

    def derive_obligations(
        self, context: CapabilityRoutingContext
    ) -> Sequence[Mapping[str, object]]: ...

    def prepare_actions(
        self, context: CapabilityRoutingContext
    ) -> Sequence[CapabilityActionDraft]: ...

    def prepare_invocation(
        self,
        context: CapabilityRoutingContext,
        node: Mapping[str, object],
    ) -> Mapping[str, object]: ...

    def reduce_execution(
        self,
        context: CapabilityRoutingContext,
        execution: Mapping[str, object],
    ) -> CapabilityReduction: ...


class CapabilityCoordinatorRegistry:
    """Fail-closed unique-owner registry used by task kernels."""

    def __init__(
        self,
        coordinators: Sequence[CapabilityCoordinator],
        *,
        expected_capabilities: Sequence[str],
    ) -> None:
        self._coordinators = tuple(coordinators)
        owners: dict[str, CapabilityCoordinator] = {}
        for coordinator in self._coordinators:
            for capability_id in coordinator.capability_ids:
                if capability_id in owners:
                    raise ArtifactValidationError(
                        f"Capability {capability_id} has multiple coordinators."
                    )
                if not coordinator.owns(capability_id):
                    raise ArtifactValidationError(
                        f"Coordinator {coordinator.coordinator_id} rejects its declared capability."
                    )
                owners[capability_id] = coordinator
        expected = set(expected_capabilities)
        missing = sorted(expected - set(owners))
        extra = sorted(set(owners) - expected)
        if missing or extra:
            raise ArtifactValidationError(
                "Capability coordinator ownership is incomplete: "
                f"missing={missing}, extra={extra}."
            )
        self._owners = owners

    @property
    def coordinators(self) -> tuple[CapabilityCoordinator, ...]:
        return self._coordinators

    def owner(self, capability_id: str) -> CapabilityCoordinator:
        try:
            return self._owners[capability_id]
        except KeyError as error:
            raise ArtifactValidationError(
                f"Capability {capability_id} has no coordinator."
            ) from error

    def assert_unique_ownership(self) -> None:
        """Re-run the externally useful invariant without mutating state."""

        for capability_id, owner in self._owners.items():
            matches = [
                coordinator
                for coordinator in self._coordinators
                if coordinator.owns(capability_id)
            ]
            if matches != [owner]:
                raise ArtifactValidationError(
                    f"Capability {capability_id} does not have exactly one owner."
                )
