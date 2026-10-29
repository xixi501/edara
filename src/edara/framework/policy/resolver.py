"""Deterministic binding from semantic ActionIntent to exact PolicyDecision."""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from ..p1a.db import Database
from ..policy.science import PolicyScienceService
from .intent import ActionIntent
from .models import PolicyDecision
from .science_models import ACTIONS


def _current(db: Database, kind: str, observation: dict) -> dict | None:
    for artifact in observation["research"]["artifacts"]:
        if artifact["kind"] == kind and artifact.get("version_id"):
            return artifact
    return None


def _head(db: Database, artifact_id: str) -> str | None:
    row = db.fetchone("SELECT version_id FROM research_heads WHERE artifact_id=?", (artifact_id,))
    return row["version_id"] if row else None


def _family(db: Database, version_id: str | None) -> str | None:
    if not version_id:
        return None
    return PolicyScienceService(db.conn).family_for(version_id)


def _candidate(observation: dict) -> dict | None:
    return next((item for item in observation.get("candidates", [])
                 if item.get("eligibility", {}).get("qualification") == "eligible"), None)


def resolve(intent: ActionIntent, observation: dict, db: Database) -> tuple[PolicyDecision, dict]:
    if intent.action not in ACTIONS:
        raise FrameworkError("invalid_intent", "Unknown action: " + intent.action)
    report = {"selector": None, "resolved": {}}
    contract = observation["research"]["topic_contract"]
    target = intent.target
    selector = target.selector if target else None
    value = target.value if target else None
    if isinstance(selector, str) and ":" in selector:
        prefix, _, rest = selector.partition(":")
        if prefix in {"staged_document", "literature_hit", "evidence", "rq", "problem"} and rest:
            selector, value = prefix, value or rest
    report["selector"] = selector

    target_version = None
    expected_head = None
    family_id = None
    parent_versions: list[str] = []
    parameters = dict(intent.parameters or {})
    if not parameters.get("queries") and isinstance(parameters.get("query_directions"), list):
        parameters["queries"] = parameters.pop("query_directions")
    problem_id = parameters.pop("problem_id", None)
    if not parameters.get("problem_ids") and problem_id:
        parameters["problem_ids"] = [problem_id]
    target_id = None

    if selector in {"current_idea", "selected_idea"}:
        artifact = _current(db, "idea", observation)
        if artifact:
            target_version = artifact["version_id"]
            expected_head = target_version
            family_id = _family(db, target_version)
    elif selector in {"current_method"}:
        artifact = _current(db, "method", observation)
        if artifact:
            target_version = artifact["version_id"]
            expected_head = target_version
            family_id = _family(db, target_version)
    elif selector in {"current_proposal"}:
        artifact = _current(db, "proposal", observation)
        if artifact:
            target_version = artifact["version_id"]
            expected_head = target_version
            family_id = _family(db, target_version)
    elif selector in {"latest_eligible_candidate", "selected_candidate"}:
        artifact = _candidate(observation)
        if artifact:
            target_version = artifact["version_id"]
            expected_head = target_version
            family_id = _family(db, target_version)
    elif selector == "new_idea":
        family_id = "topic"
    elif selector == "staged_document":
        target_id = value
        parameters.update({"source": "uploads", "document_sha256": value})
    elif selector in {"literature_hit", "evidence", "rq", "problem"}:
        target_id = value

    if intent.action == "author_artifact":
        if intent.artifact_kind == "idea":
            if selector not in {None, "new_idea", "current_idea"}:
                raise FrameworkError("invalid_intent", "Idea authoring accepts new_idea/current_idea")
            if selector == "new_idea":
                target_version = expected_head = family_id = None
                family_id = "topic"
            parent_versions = []
        elif intent.artifact_kind == "method":
            idea = _current(db, "idea", observation)
            if not idea:
                raise FrameworkError("invalid_intent", "Method requires a current Idea")
            parent_versions = [idea["version_id"]]
            family_id = _family(db, idea["version_id"])
            target_version = expected_head = None
        elif intent.artifact_kind == "proposal":
            method = _current(db, "method", observation)
            if not method:
                raise FrameworkError("invalid_intent", "Proposal requires a current Method")
            parent_versions = [method["version_id"]]
            family_id = _family(db, method["version_id"])
            target_version = expected_head = None
        else:
            raise FrameworkError("invalid_intent", "Authoring requires idea/method/proposal")
    elif intent.action in {"review_version"}:
        if not target_version:
            raise FrameworkError("invalid_intent", "review_version requires an exact current artifact selector")
    elif intent.action == "select_candidate":
        if not target_version:
            raise FrameworkError("invalid_intent", "select_candidate requires an eligible candidate")
    elif intent.action == "admit_evidence":
        if selector == "staged_document" and value:
            parameters.update({"source": "uploads", "document_sha256": value})
        elif selector == "literature_hit" and value:
            target_id = value
            parameters["hit_id"] = value
        else:
            raise FrameworkError("invalid_intent", "admit_evidence requires staged_document:<sha256> or literature_hit:<id>")
    elif intent.action == "inspect":
        if selector in {"staged_document", "literature_hit", "evidence", "rq", "problem", "current_idea",
                        "current_method", "current_proposal"} and (value or target_version):
            target_id = target_id or target_version
        elif selector == "literature_hit" and observation.get("literature_hits"):
            target_id = (observation["literature_hits"][0].get("hit_id")
                         or observation["literature_hits"][0].get("id"))
        elif selector is None:
            hits = observation.get("literature_hits") or []
            if hits:
                target_id = hits[0].get("hit_id") or hits[0].get("id")
            elif observation.get("problems"):
                target_id = observation["problems"][0].get("problem_id")
            if not target_id:
                raise FrameworkError("invalid_intent", "inspect requires an exact stored identity selector")
        else:
            raise FrameworkError("invalid_intent", "inspect requires an exact stored identity selector")
    elif intent.action == "request_user_input":
        target_version = expected_head = family_id = None
        parent_versions = []

    report["resolved"] = {"target_version": target_version, "expected_head": expected_head,
                          "family_id": family_id, "parent_versions": parent_versions,
                          "target": target_id}
    budget_microusd = int(parameters.pop("budget_microusd", 0) or 0)
    if intent.action == "seek_evidence" and budget_microusd <= 0:
        budget_microusd = 300_000
    decision = PolicyDecision(
        action=intent.action, artifact_kind=intent.artifact_kind,
        budget_microusd=budget_microusd,
        target=target_id or target_version,
        target_version=target_version, expected_head=expected_head,
        parent_versions=tuple(parent_versions), family_id=family_id,
        problem_ids=tuple(parameters.pop("problem_ids", [])) or (
            tuple(item["problem_id"] for item in observation.get("problems", []) if item.get("problem_id"))
            if intent.action == "seek_evidence" else ()),
        evidence_refs=tuple(parameters.pop("evidence_refs", [])),
        strategy=parameters.pop("strategy", {}) or {
            "kind": intent.action,
            "mechanism": (" ".join(parameters.get("queries") or []) if intent.action == "seek_evidence"
                          else intent.reason)},
        reason=intent.reason, proposed_change=intent.expected_information or intent.reason,
        expected_information_or_resolution=intent.expected_information or intent.reason,
        mandate_version=observation["mandate"]["version_id"],
        observation_id=observation["observation_id"],
        contract_version=contract["version_id"],
        expected_selection_revision=observation["research"]["selection_revision"],
        parameters=parameters)
    return decision, report
