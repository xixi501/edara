from __future__ import annotations

import hashlib
import re
from typing import Mapping, Sequence
from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes, validate_plan_graph
from .plan_state import PLAN_SCHEMA as PLAN_GRAPH_V2_SCHEMA, validate_projected_plan

RESEARCH_PLAN_INTENT_SCHEMA = "edara.research-plan-intent/v1"


RESEARCH_OBLIGATION_STATE_SCHEMA = "edara.research-obligation-state/v1"


_IDENTIFIER = re.compile(r"[a-z][a-z0-9._:-]{0,159}\Z")


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


_STRATEGIES = {"breadth_first", "mechanism_first", "boundary_first"}


_STATUSES = {"blocked", "satisfied", "unsatisfied"}


def _exact(value: object, fields: set[str], context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ArtifactValidationError(f"{context} fields are invalid.")
    return value


def _identifier(value: object, context: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ArtifactValidationError(f"{context} is invalid.")
    return value


def _safe_text(value: object, context: str, *, limit: int = 4096) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ArtifactValidationError(f"{context} is invalid.")
    if any(ord(character) < 32 and character not in "\n\t" for character in value):
        raise ArtifactValidationError(f"{context} contains control characters.")
    return value


def _text_list(value: object, context: str, *, maximum: int = 32) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > maximum:
        raise ArtifactValidationError(f"{context} is invalid.")
    result = [_safe_text(item, context, limit=1024) for item in value]
    if len(result) != len(set(result)):
        raise ArtifactValidationError(f"{context} contains duplicates.")
    return result


def _derived_id(prefix: str, body: Mapping[str, object]) -> str:
    return f"{prefix}-{hashlib.sha256(canonical_json_bytes(body)).hexdigest()}"


def validate_research_plan_intent(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "evidence_goals",
            "intent_id",
            "priorities",
            "question",
            "schema_version",
            "strategy",
            "uncertainties",
        },
        "ResearchPlanIntent",
    )
    if payload["schema_version"] != RESEARCH_PLAN_INTENT_SCHEMA:
        raise ArtifactValidationError("ResearchPlanIntent schema is unsupported.")
    strategy = payload["strategy"]
    if strategy not in _STRATEGIES:
        raise ArtifactValidationError("ResearchPlanIntent strategy is invalid.")
    normalized: dict[str, object] = {
        "schema_version": RESEARCH_PLAN_INTENT_SCHEMA,
        "intent_id": _identifier(payload["intent_id"], "Research intent ID"),
        "question": _safe_text(payload["question"], "Research intent question"),
        "evidence_goals": _text_list(
            payload["evidence_goals"], "Research intent evidence goals"
        ),
        "priorities": _text_list(payload["priorities"], "Research intent priorities"),
        "strategy": strategy,
        "uncertainties": _text_list(
            payload["uncertainties"], "Research intent uncertainties"
        ),
    }
    body = {key: item for key, item in normalized.items() if key != "intent_id"}
    if normalized["intent_id"] != _derived_id("research-intent", body):
        raise ArtifactValidationError("ResearchPlanIntent ID is not content-derived.")
    return normalized


def build_research_plan_intent(
    *,
    question: str,
    evidence_goals: Sequence[str],
    priorities: Sequence[str],
    strategy: str,
    uncertainties: Sequence[str],
) -> dict[str, object]:
    body: dict[str, object] = {
        "schema_version": RESEARCH_PLAN_INTENT_SCHEMA,
        "question": question,
        "evidence_goals": list(evidence_goals),
        "priorities": list(priorities),
        "strategy": strategy,
        "uncertainties": list(uncertainties),
    }
    return validate_research_plan_intent(
        {"intent_id": _derived_id("research-intent", body), **body}
    )


def default_research_plan_intent(*, strategy: str = "mechanism_first") -> dict[str, object]:
    return build_research_plan_intent(
        question=(
            "Which source-grounded mechanisms, evaluation protocols, adverse results, "
            "and boundaries answer the bounded research topic?"
        ),
        evidence_goals=[
            "source-grounded mechanism evidence",
            "evaluation protocol evidence",
            "boundary or conflict evidence",
        ],
        priorities=[
            "preserve verified sources",
            "resolve the highest-value open evidence obligation",
        ],
        strategy=strategy,
        uncertainties=["source availability", "independent boundary coverage"],
    )


def _obligation(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "kind",
            "legal_capabilities",
            "obligation_id",
            "recovery_strategies",
            "status",
            "subject_id",
            "verification_sha256",
        },
        "Research obligation",
    )
    if payload["status"] not in _STATUSES:
        raise ArtifactValidationError("Research obligation status is invalid.")
    verification = payload["verification_sha256"]
    if verification is not None and (
        not isinstance(verification, str) or _SHA256.fullmatch(verification) is None
    ):
        raise ArtifactValidationError("Research obligation verification hash is invalid.")
    capabilities = payload["legal_capabilities"]
    recoveries = payload["recovery_strategies"]
    if not isinstance(capabilities, list) or not capabilities or len(capabilities) > 16:
        raise ArtifactValidationError("Research obligation capabilities are invalid.")
    if not isinstance(recoveries, list) or not recoveries or len(recoveries) > 16:
        raise ArtifactValidationError("Research obligation recovery strategies are invalid.")
    return {
        "obligation_id": _identifier(payload["obligation_id"], "Research obligation ID"),
        "kind": _identifier(payload["kind"], "Research obligation kind"),
        "subject_id": _identifier(payload["subject_id"], "Research obligation subject"),
        "status": payload["status"],
        "legal_capabilities": [
            _identifier(item, "Research obligation capability") for item in capabilities
        ],
        "recovery_strategies": [
            _identifier(item, "Research obligation recovery") for item in recoveries
        ],
        "verification_sha256": verification,
    }


def validate_research_obligation_state(value: object) -> dict[str, object]:
    payload = _exact(
        value,
        {
            "obligations",
            "plan_id",
            "plan_revision",
            "schema_version",
            "state_id",
        },
        "ResearchObligationState",
    )
    if payload["schema_version"] != RESEARCH_OBLIGATION_STATE_SCHEMA:
        raise ArtifactValidationError("ResearchObligationState schema is unsupported.")
    if isinstance(payload["plan_revision"], bool) or not isinstance(
        payload["plan_revision"], int
    ) or payload["plan_revision"] < 1:
        raise ArtifactValidationError("ResearchObligationState plan revision is invalid.")
    raw = payload["obligations"]
    if not isinstance(raw, list) or not raw or len(raw) > 256:
        raise ArtifactValidationError("ResearchObligationState obligations are invalid.")
    obligations = sorted((_obligation(item) for item in raw), key=lambda item: item["obligation_id"])
    ids = [str(item["obligation_id"]) for item in obligations]
    if len(ids) != len(set(ids)):
        raise ArtifactValidationError("ResearchObligationState obligations are duplicated.")
    normalized: dict[str, object] = {
        "schema_version": RESEARCH_OBLIGATION_STATE_SCHEMA,
        "state_id": _identifier(payload["state_id"], "Research obligation state ID"),
        "plan_id": _identifier(payload["plan_id"], "Research obligation plan ID"),
        "plan_revision": payload["plan_revision"],
        "obligations": obligations,
    }
    body = {key: item for key, item in normalized.items() if key != "state_id"}
    if normalized["state_id"] != _derived_id("research-obligations", body):
        raise ArtifactValidationError("ResearchObligationState ID is not content-derived.")
    return normalized


_OBLIGATION_KIND = {
    "agent.plan.minimum": "research_intent",
    "research.topic.frame": "topic_scoped",
    "literature.query.plan": "discovery_coverage",
    "literature.search": "discovery_coverage",
    "literature.identity.merge": "candidate_identity_verified",
    "literature.screen": "shortlist_reviewed",
    "literature.shortlist.verify": "shortlist_reviewed",
    "literature.fulltext.acquire": "fulltext_available",
    "literature.pdf.parse": "fulltext_available",
    "literature.passage.rank": "atom_source_grounded",
    "literature.atom.plan": "atom_source_grounded",
    "literature.atom.extract": "atom_source_grounded",
    "literature.atom.review": "atom_reviewed",
    "literature.atom.focus": "atom_reviewed",
    "evidence.query.plan": "evidence_relation_reviewed",
    "evidence.statement.extract": "evidence_relation_reviewed",
    "evidence.relation.review": "evidence_relation_reviewed",
    "evidence.graph.build": "evidence_relation_reviewed",
    "evidence.coverage.inspect": "boundary_or_conflict_covered",
}


def capability_execution_mode(capability_id: str) -> str:
    """Return the audited control mode for one W11 capability."""

    if capability_id in {
        "literature.screen",
        "literature.atom.review",
        "evidence.relation.review",
        "evidence.coverage.inspect",
    }:
        return "reviewer_gate"
    if capability_id in {
        "literature.search",
        "literature.identity.merge",
        "literature.shortlist.verify",
        "literature.pdf.parse",
        "literature.atom.extract",
        "literature.atom.focus",
        "evidence.statement.extract",
        "evidence.graph.build",
    }:
        return "kernel_auto"
    return "policy_choice"


def derive_research_obligation_state(
    plan: Mapping[str, object],
) -> dict[str, object]:
    normalized_plan = (validate_projected_plan(plan) if plan.get("schema_version") == PLAN_GRAPH_V2_SCHEMA
                       else validate_plan_graph(plan))
    obligations = []
    for node in normalized_plan["nodes"]:
        if node["state"] in {"invalidated", "superseded"}:
            continue
        status = {
            "failed": "blocked",
            "verified": "satisfied",
        }.get(str(node["state"]), "unsatisfied")
        capability = str(node["capability_id"])
        body = {
            "kind": _OBLIGATION_KIND.get(capability, "research_progress"),
            "subject_id": str(node["node_id"]),
            "status": status,
            "legal_capabilities": [capability],
            "recovery_strategies": [
                "retry_same_capability" if status == "blocked" else "satisfy_dependency"
            ],
            "verification_sha256": (
                hashlib.sha256(canonical_json_bytes(node)).hexdigest()
                if status == "satisfied"
                else None
            ),
        }
        obligations.append(
            {"obligation_id": _derived_id("obligation", body), **body}
        )
    body = {
        "schema_version": RESEARCH_OBLIGATION_STATE_SCHEMA,
        "plan_id": normalized_plan["plan_id"],
        "plan_revision": normalized_plan["revision"],
        "obligations": sorted(
            obligations, key=lambda item: str(item["obligation_id"])
        ),
    }
    return validate_research_obligation_state(
        {"state_id": _derived_id("research-obligations", body), **body}
    )


def obligation_state_sha256(value: Mapping[str, object]) -> str:
    return hashlib.sha256(
        canonical_json_bytes(validate_research_obligation_state(value))
    ).hexdigest()


def policy_obligation_projection(
    value: Mapping[str, object],
) -> list[dict[str, object]]:
    state = validate_research_obligation_state(value)
    return [
        {
            "obligation_id": item["obligation_id"],
            "kind": item["kind"],
            "subject_id": item["subject_id"],
            "status": item["status"],
            "legal_capabilities": item["legal_capabilities"],
            "recovery_strategies": item["recovery_strategies"],
        }
        for item in state["obligations"]
        if item["status"] != "satisfied"
    ][:64]


__all__ = [
    "RESEARCH_OBLIGATION_STATE_SCHEMA",
    "RESEARCH_PLAN_INTENT_SCHEMA",
    "build_research_plan_intent",
    "capability_execution_mode",
    "default_research_plan_intent",
    "derive_research_obligation_state",
    "obligation_state_sha256",
    "policy_obligation_projection",
    "validate_research_obligation_state",
    "validate_research_plan_intent",
]
