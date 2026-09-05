from __future__ import annotations


class EDARAError(Exception):
    """Base error for E-DARA pipeline."""
    pass


class LLMError(EDARAError):
    """LLM API failure (after all retries exhausted)."""
    pass


class SearchAPIError(EDARAError):
    """Search API failure (arXiv or OpenAlex)."""
    pass


class ArtifactWriteError(EDARAError):
    """A run artifact could not be written atomically."""

    def __init__(self, message: str, *, reason_code: str = "artifact_write_error"):
        super().__init__(message)
        self.reason_code = reason_code


class ArtifactValidationError(EDARAError):
    """A run artifact failed schema or content-integrity validation."""
    pass


class NetworkPolicyError(EDARAError):
    """Safe configuration, policy, or cache decision failure."""

    def __init__(self, message: str, *, category: str = "provider_error"):
        super().__init__(message)
        self.category = category


class NetworkPolicyDeniedError(NetworkPolicyError):
    """A selected network mode denied a live operation."""

    def __init__(self, operation: str):
        super().__init__(
            f"Network policy denied operation: {operation}",
            category="policy_denied",
        )


class NetworkCacheError(NetworkPolicyError):
    """A cache lookup failed with a safe normalized category."""
    pass
