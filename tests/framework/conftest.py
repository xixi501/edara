"""Framework acceptance runs are offline even when host credentials exist."""
import os
import pytest
from offline_guard import install_network_guard


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    # Test failures can format os.environ; real account values have no role in
    # an offline fixture and must not reach those diagnostics or child tests.
    for name in tuple(os.environ):
        if name.upper().endswith(("API_KEY", "TOKEN", "SECRET", "PASSWORD")) or name.upper() in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}:
            monkeypatch.delenv(name, raising=False)
    install_network_guard(monkeypatch)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
