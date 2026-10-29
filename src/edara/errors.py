"""Shared errors for filesystem publication."""


class EDARAError(Exception):
    """Base error for shared E-DARA utilities."""


class ArtifactWriteError(EDARAError):
    """A run artifact could not be written atomically."""

    def __init__(self, message: str, *, reason_code: str = "artifact_write_error"):
        super().__init__(message)
        self.reason_code = reason_code
