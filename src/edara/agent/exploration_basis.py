"""Source-bound material input for an exploratory experiment run."""
from __future__ import annotations

import hashlib
from typing import Mapping

from edara.errors import ArtifactValidationError

from .contracts import canonical_json_bytes
from .proposal_contracts import (
    PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA,
    validate_proposal_evidence_view,
)
from .proposal_skills import _ProposalSkill
from .research_contracts import build_research_scope
from .skill_contracts import build_skill_spec
from .store_v2 import ObjectRef, StateRef


EXPLORATION_BASIS_SCHEMA = "edara.exploration-basis/v1"
EXPLORATION_BIND_CAPABILITY = "proposal.exploration.bind"


def _sha(value: object, context: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ArtifactValidationError(f"{context} hash is invalid.")
    try:
        int(value, 16)
    except ValueError as error:
        raise ArtifactValidationError(f"{context} hash is invalid.") from error
    return value


def validate_exploration_basis(value: object) -> dict[str, object]:
    fields = {
        "schema_version", "basis_id", "source_run_id", "source_state_ref",
        "source_code_identity", "topic_sha256", "materials", "created_at",
    }
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ArtifactValidationError("Exploration basis fields differ.")
    if value["schema_version"] != EXPLORATION_BASIS_SCHEMA:
        raise ArtifactValidationError("Exploration basis schema is unsupported.")
    StateRef.parse(value["source_state_ref"])
    if not isinstance(value["source_run_id"], str) or not value["source_run_id"]:
        raise ArtifactValidationError("Exploration source run identity is invalid.")
    if not isinstance(value["source_code_identity"], str) or not value["source_code_identity"]:
        raise ArtifactValidationError("Exploration source code identity is invalid.")
    materials = value["materials"]
    if not isinstance(materials, list) or not materials or len(materials) > 128:
        raise ArtifactValidationError("Exploration basis needs a bounded material set.")
    normalized = []
    for item in materials:
        required = {
            "material_id", "kind", "artifact_sha256", "review_sha256",
            "scientific_status", "title", "summary", "source_quote",
            "source_locator", "content",
        }
        if not isinstance(item, Mapping) or set(item) != required:
            raise ArtifactValidationError("Exploration material fields differ.")
        if item["kind"] not in {"technical_atom", "source_statement", "evidence", "unresolved_question"}:
            raise ArtifactValidationError("Exploration material kind is invalid.")
        if item["scientific_status"] not in {"accepted", "rejected", "unreviewed", "uncertain"}:
            raise ArtifactValidationError("Exploration material status is invalid.")
        if not isinstance(item["content"], Mapping):
            raise ArtifactValidationError("Exploration material content is invalid.")
        row = dict(item)
        row["artifact_sha256"] = _sha(row["artifact_sha256"], "Exploration artifact")
        if row["review_sha256"] is not None:
            row["review_sha256"] = _sha(row["review_sha256"], "Exploration review")
        for name in ("material_id", "title", "summary", "source_quote", "source_locator"):
            if not isinstance(row[name], str) or not row[name].strip():
                raise ArtifactValidationError(f"Exploration material {name} is invalid.")
        normalized.append(row)
    if len({str(item["material_id"]) for item in normalized}) != len(normalized):
        raise ArtifactValidationError("Exploration basis repeats a material identity.")
    body = {
        "schema_version": EXPLORATION_BASIS_SCHEMA,
        "source_run_id": value["source_run_id"],
        "source_state_ref": StateRef.parse(value["source_state_ref"]).as_dict(),
        "source_code_identity": value["source_code_identity"],
        "topic_sha256": _sha(value["topic_sha256"], "Exploration topic"),
        "materials": normalized,
        "created_at": value["created_at"],
    }
    expected = "exploration-basis-" + hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    if value["basis_id"] != expected:
        raise ArtifactValidationError("Exploration basis identity differs from its content.")
    return {"basis_id": expected, **body}


def build_exploration_basis(**fields: object) -> dict[str, object]:
    body = {"schema_version": EXPLORATION_BASIS_SCHEMA, **fields}
    return validate_exploration_basis({
        "basis_id": "exploration-basis-" + hashlib.sha256(canonical_json_bytes(body)).hexdigest(),
        **body,
    })


def build_exploration_view(*, basis: Mapping[str, object], source_state_ref: Mapping[str, object]) -> dict[str, object]:
    source = validate_exploration_basis(basis)
    body = {
        "schema_version": PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA,
        "source_state_ref": StateRef.parse(source_state_ref).as_dict(),
        "basis_sha256": hashlib.sha256(canonical_json_bytes(source)).hexdigest(),
        "evidence_prefix_verdict_sha256": "0" * 64,
        "evidence": [],
        "materials": source["materials"],
    }
    body["evidence_view_id"] = "proposal-evidence-" + hashlib.sha256(canonical_json_bytes(body)).hexdigest()
    return validate_proposal_evidence_view(body)


class NativeExplorationBindSkill(_ProposalSkill):
    def __init__(self, workspace):
        super().__init__(workspace)
        self._spec = build_skill_spec(
            skill_id="skill.proposal.exploration-bind", skill_version="v1",
            capability_id=EXPLORATION_BIND_CAPABILITY,
            input_schema={"basis_sha256": "sha256"},
            output_schema={"evidence_view_sha256": "sha256", "scope_sha256": "sha256"},
            required_permissions=["filesystem_read", "filesystem_write"],
            evidence_requirement="none",
            failure_classes=["harness_failure", "plan_error"],
            idempotency="content_hash", compensation_action=None,
        )

    def execute(self, invocation):
        call = self._call(invocation)
        basis = validate_exploration_basis(self.workspace.read_json(call["inputs"]["basis_sha256"]))
        view = build_exploration_view(basis=basis, source_state_ref=call["source_state_ref"])
        from .task_state import read_task_root
        topic_ref = next((item for item in read_task_root(self.workspace.store.view())["initial_input_capsules"]
                          if self.workspace.store.read_object(ObjectRef.parse(item)).get("source_sha256") == basis["topic_sha256"]), None)
        if topic_ref is None:
            raise ArtifactValidationError("Exploration basis topic is not the captured run input.")
        topic = self.workspace.read_topic(topic_ref["sha256"])
        scope = build_research_scope(topic=topic["topic"], intent=topic["intent"],
            objects=[topic["topic"]], tasks=["Design and run one informative exploratory experiment."],
            methods=["Select a method from the bound reviewed materials."],
            mechanisms=["Treat proposed mechanisms as hypotheses until the experiment is reviewed."],
            constraints=["Preserve each source and review status."],
            unknowns=["The imported material set does not claim complete literature coverage."],
            include=["One executable local exploratory experiment."],
            exclude=["Final-test claims and settled scientific conclusions."])
        reference = self.workspace.write_json(view)
        scope_ref = self.workspace.write_json(scope)
        return self._complete(call, reason="exploratory_materials_bound",
            outputs={"evidence_view_sha256": reference["sha256"], "scope_sha256": scope_ref["sha256"]},
            artifacts=[reference["sha256"], scope_ref["sha256"]])


class NativeResearchMaterialsBindSkill(_ProposalSkill):
    """Bind Policy-selected in-run materials without importing a legacy completion."""
    def __init__(self, workspace):
        super().__init__(workspace)
        from .research_design import CAPABILITY
        self._spec = build_skill_spec(skill_id='skill.proposal.research-bind', skill_version='v1',
            capability_id=CAPABILITY, input_schema={'request_sha256': 'sha256', 'scope_sha256': 'sha256'},
            output_schema={'basis_sha256': 'sha256', 'evidence_view_sha256': 'sha256', 'scope_sha256': 'sha256'},
            required_permissions=['filesystem_read', 'filesystem_write'], evidence_requirement='none',
            failure_classes=['harness_failure', 'plan_error'], idempotency='content_hash', compensation_action=None)

    def execute(self, invocation):
        from .research_design import derive_binding
        call = self._call(invocation)
        basis, bound, scope = derive_binding(self.workspace.store.view(StateRef.parse(call['source_state_ref'])), call)
        outputs = {key: self.workspace.write_json(value)['sha256'] for key, value in (
            ('basis_sha256', basis), ('evidence_view_sha256', bound), ('scope_sha256', scope))}
        return self._complete(call, reason='current_research_materials_bound', outputs=outputs,
                              artifacts=list(outputs.values()))

