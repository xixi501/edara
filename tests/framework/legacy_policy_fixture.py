"""Explicit offline regression harness for the frozen pre-R3 stage protocol.

These tests verify R1/R2 recovery history, not current autonomous research.
New research behavior is covered through the real R3 Dispatcher tests.
"""
from tests.framework.policy_test_control import ControlledPolicyLoop as _PolicyLoop


def PolicyLoop(*args, **kwargs):
    kwargs["config"] = {"policy_protocol": "stage-policy/v1", **(kwargs.get("config") or {})}
    return _PolicyLoop(*args, **kwargs)
