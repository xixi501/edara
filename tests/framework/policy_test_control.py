"""Explicit finite fixture input, implemented through the real user pause API.

The product has no step cap. Only tests supplying a finite schedule use this
adapter; the schedule is neither persisted in execution config nor checkpointed.
"""
from __future__ import annotations

from edara.framework.execution.context import current_context
from edara.framework.policy.loop import PolicyLoop


class ControlledPolicyLoop(PolicyLoop):
    def __init__(self, *args, max_steps=None, **kwargs):
        if max_steps is not None and (type(max_steps) is not int or max_steps < 1):
            raise ValueError("A finite fixture schedule needs a positive integer")
        self._fixture_steps = set()
        self._fixture_limit = max_steps
        super().__init__(*args, **kwargs)

    def _step(self, number):
        if number not in self._fixture_steps:
            if self._fixture_limit is not None and len(self._fixture_steps) >= self._fixture_limit:
                context = current_context(self.db.conn)
                state = self.runtime.get_execution(self.execution_id)
                if state["desired_control"] == "run":
                    self.runtime.control(self.execution_id, "pause", expected_control_revision=state["control_revision"],
                        idempotency_key=f"fixture-pause:{self.run_id}:{number}:{state['control_revision']}",
                        reason="The offline fixture requests a pause after its supplied step schedule.")
                self.runtime.assert_dispatch(self.execution_id, context["owner_token"], context["control_revision"])
            self._fixture_steps.add(number)
        return super()._step(number)
