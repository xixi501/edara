"""Reporting scenarios select upstream work; their labels never reach a model."""
from ..domain.contracts import FrameworkError


REPORT_PROFILES = ("report_proposal", "report_negative", "report_exploratory", "report_stopped")
_BASES = dict(zip(REPORT_PROFILES, (
    "proposal_unknown", "study_shift", "study_exploratory", "proposal_insufficient")))


def profile(name: str) -> dict:
    if name not in _BASES:
        raise FrameworkError("invalid_profile", "Unknown report profile")
    return {"base_profile": _BASES[name], "report_enabled": True}
