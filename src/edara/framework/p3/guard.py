"""Version freeze guard for the current v4 workspace."""
from __future__ import annotations

from pathlib import Path

from ..domain.contracts import FrameworkError


def require_allow_new_version(allow: bool) -> None:
    if not allow:
        raise FrameworkError(
            "new_version_blocked",
            "v4 is frozen. Use --allow-new-version only when explicitly creating a new version.",
        )
