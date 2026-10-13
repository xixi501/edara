"""Framework acceptance runs are offline even when host credentials exist."""
import pytest
from offline_guard import install_network_guard


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    install_network_guard(monkeypatch)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
