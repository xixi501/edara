"""Repository-wide pytest workspace boundary."""

from pathlib import Path

import pytest

from tools.pytest_workspace_guard import (
    PytestWorkspaceError,
    validate_pytest_workspace,
)


def pytest_configure(config: pytest.Config) -> None:
    try:
        validate_pytest_workspace(
            repo_root=Path(__file__).resolve().parent,
            basetemp=config.getoption("basetemp"),
        )
    except PytestWorkspaceError as exc:
        raise pytest.UsageError(str(exc)) from exc
