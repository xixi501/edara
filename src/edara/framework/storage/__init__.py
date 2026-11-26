"""Storage access primitives and read-only enforcement guards."""
from __future__ import annotations

from .readonly import is_readonly_workspace, open_readonly_sqlite, readonly_connection

__all__ = [
    "is_readonly_workspace",
    "open_readonly_sqlite",
    "readonly_connection",
]
