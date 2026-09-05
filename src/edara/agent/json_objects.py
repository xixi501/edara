from __future__ import annotations

import json
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes

def _parse_canonical_json(content: bytes, context: str) -> dict[str, object]:
    try:
        parsed = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ArtifactValidationError(f"{context} is not valid JSON.") from error
    if not isinstance(parsed, dict) or canonical_json_bytes(parsed) != content:
        raise ArtifactValidationError(f"{context} is not canonical JSON.")
    return parsed
