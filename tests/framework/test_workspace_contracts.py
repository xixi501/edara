import pytest
from pydantic import ValidationError
from edara.framework.domain.workspace import Quote, AccountLimits, DecisionDraft


def test_simulation_contracts_are_bounded():
    for args in ({"cost_bound_microusd": -1}, {"cost_bound_microusd": 1.2}, {"mode": "live"}):
        with pytest.raises(ValidationError):
            Quote(**args)
    with pytest.raises(ValidationError):
        AccountLimits(concurrent=0)
    with pytest.raises(ValidationError):
        DecisionDraft(action="dispatch", role="evidence", targets=(), reason="invalid")
