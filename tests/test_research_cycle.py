import pytest

from edara.agent.research_cycle import CONFIG_SCHEMA, validate_cycle_config
from edara.agent.store_v2 import StateStoreError


def test_continuous_cycle_contract_is_versioned_and_explicit():
    value = {"schema_version": CONFIG_SCHEMA, "completion": "policy_stop"}
    assert validate_cycle_config(value) == value


@pytest.mark.parametrize("value", [
    None,
    {},
    {"schema_version": CONFIG_SCHEMA, "completion": "all_nodes_verified"},
    {"schema_version": "edara.research-cycle-config/v0", "completion": "policy_stop"},
])
def test_continuous_cycle_rejects_implicit_completion(value):
    with pytest.raises(StateStoreError):
        validate_cycle_config(value)
