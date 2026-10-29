"""Generic resolution of the two independent P2 gates."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GateResolution:
    action: str
    reason: str


def resolve(critic: str, topic: str) -> GateResolution:
    """Resolve critic and topic verdicts without topic-specific rules."""
    critic_ok = critic in {"accepted", "accepted_with_limits"}
    topic_ok = topic == "aligned"
    topic_partial = topic == "partially_aligned"
    if critic_ok and topic_ok:
        return GateResolution("promote", "both gates passed")
    if critic_ok and topic_partial:
        return GateResolution("revise_topic", "critic passed; topic needs scoped repair")
    if not critic_ok and topic_ok:
        return GateResolution("revise_critic", "topic passed; critic needs repair")
    if not critic_ok and topic_partial:
        return GateResolution("revise_both", "both gates need bounded repair")
    return GateResolution("reject", "at least one gate is terminally misaligned")
