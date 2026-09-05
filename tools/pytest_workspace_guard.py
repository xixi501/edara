"""Reject pytest processes that bypass the bounded E-DARA test runner."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Mapping


REPO_ID_PATTERN = re.compile(r"r-[0-9a-f]{12}\Z")
SESSION_ID_PATTERN = re.compile(r"[0-9a-f]{12}\Z")


class PytestWorkspaceError(RuntimeError):
    """The pytest process is not bound to one owned external session."""


def _resolved(value: str | Path) -> Path:
    return Path(value).expanduser().resolve(strict=False)


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def validate_pytest_workspace(
    *,
    repo_root: Path,
    basetemp: str | Path | None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Validate the exact environment and directory layout owned by test_runner."""

    environment = os.environ if env is None else env
    required = (
        "EDARA_TEST_ROOT",
        "EDARA_TEST_SESSION_ROOT",
        "EDARA_RUNTIME_ROOT",
        "TEMP",
        "TMP",
        "TMPDIR",
    )
    missing = [name for name in required if not environment.get(name, "").strip()]
    if missing:
        raise PytestWorkspaceError(
            "pytest must run through tools/test_runner.py; missing "
            + ", ".join(missing)
        )
    if basetemp is None:
        raise PytestWorkspaceError("the E-DARA test runner must own --basetemp")

    repo = _resolved(repo_root)
    test_root = _resolved(environment["EDARA_TEST_ROOT"])
    session = _resolved(environment["EDARA_TEST_SESSION_ROOT"])
    actual_basetemp = _resolved(basetemp)
    runtime = _resolved(environment["EDARA_RUNTIME_ROOT"])
    temp = _resolved(environment["TEMP"])
    tmp = _resolved(environment["TMP"])
    tmpdir = _resolved(environment["TMPDIR"])

    if test_root == Path(test_root.anchor) or _inside(test_root, repo):
        raise PytestWorkspaceError(
            "EDARA_TEST_ROOT must be outside the repository and drive root"
        )
    try:
        relative_session = session.relative_to(test_root)
    except ValueError as exc:
        raise PytestWorkspaceError(
            "test session must be inside EDARA_TEST_ROOT"
        ) from exc
    if (
        len(relative_session.parts) != 2
        or not REPO_ID_PATTERN.fullmatch(relative_session.parts[0])
        or not SESSION_ID_PATTERN.fullmatch(relative_session.parts[1])
    ):
        raise PytestWorkspaceError("test session identity or depth is invalid")
    expected = {
        "basetemp": session / "p",
        "runtime": session / "r",
        "TEMP": session / "t",
        "TMP": session / "t",
        "TMPDIR": session / "t",
    }
    actual = {
        "basetemp": actual_basetemp,
        "runtime": runtime,
        "TEMP": temp,
        "TMP": tmp,
        "TMPDIR": tmpdir,
    }
    drift = [name for name in expected if actual[name] != expected[name]]
    if drift:
        raise PytestWorkspaceError(
            "pytest workspace paths differ from the owned session: "
            + ", ".join(drift)
        )


__all__ = ["PytestWorkspaceError", "validate_pytest_workspace"]
