"""Fixed engineering material, never benchmark or historical research data."""
from ..domain.contracts import FrameworkError

GOAL = "Determine whether synthetic method M merits experiment design; return an unreviewed draft or a stop reason."
PROFILES = {
    "supplement_supported": ("unknown", "supported"),
    "supported": ("supported", None),
    "contradicted": ("contradicted", None),
    "supplement_contradicted": ("unknown", "contradicted"),
    "no_progress": ("unknown", "unknown"),
}


def materials(profile: str) -> list[dict]:
    if profile not in PROFILES:
        raise FrameworkError("invalid_profile", "Unknown offline profile.")
    initial, extra = PROFILES[profile]
    items = [{"source_id": "primary", "condition": initial,
              "text": "Synthetic applicability observation for method M: " + initial}]
    if extra:
        items.append({"source_id": "supplement", "condition": extra,
                      "text": "Additional synthetic applicability observation: " + extra})
    return items
