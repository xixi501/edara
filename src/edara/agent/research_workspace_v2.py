from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence
from .research_contracts import RESEARCH_ARTIFACT_VALIDATORS, RESEARCH_SCOPE_SCHEMA, RESEARCH_SCOPE_SCHEMA_V2, RESEARCH_MODEL_CALL_SCHEMA, RESEARCH_MODEL_CALL_SCHEMA_V2, RESEARCH_MODEL_FAILED_CALL_SCHEMA
from .research_evidence_contracts import STAGE0_V2_VALIDATORS, STAGE1_VALIDATORS, STAGE2_VALIDATORS, RESEARCH_MODEL_FAILURE_SCHEMA, validate_research_model_failure
from .research_evidence_skills import RESEARCH_TOPIC_INPUT_SCHEMA, RESEARCH_TOPIC_INPUT_SCHEMA_V3, validate_research_topic_input
from .store_v2 import AgentStateStoreV2, ObjectCodec, ObjectRef, StateReadView, StateRef, StateStoreError
from .discovery_planning import REQUEST_SCHEMA, validate_discovery_request

def _raw_bytes(value: object) -> bytes:
    if not isinstance(value, bytes) or not value:
        raise StateStoreError("Research source bytes must be nonempty.")
    return value


def _experiment_bytes(value: object) -> bytes:
    if not isinstance(value, bytes):
        raise StateStoreError('Experiment file content must be bytes.')
    return value


from .atomization_planning import REQUEST_SCHEMA as ATOM_REQUEST_SCHEMA, REQUEST_V2_SCHEMA as ATOM_REQUEST_V2_SCHEMA, validate_atomization_request

from .reading_selection import SCHEMA as READING_SCHEMA, validate_reading_selection
from .output_feedback import REQUEST_SCHEMA as REPAIR_SCHEMA, validate_request
from .research_design import REQUEST_SCHEMA as DESIGN_REQUEST_SCHEMA, validate_request as validate_design_request
from .research_revision import SELECTION_SCHEMA as REVISION_SELECTION_SCHEMA, validate_selection
from .retrieval_availability import SNAPSHOT_SCHEMA, DECISION_SCHEMA, validate_snapshot, validate_decision
from .task_control import (
    DIRECTION_SCHEMA, DIRECTION_CONTROL_SCHEMA, RESEARCH_REQUEST_SCHEMA,
    RESEARCH_REQUEST_RESULT_SCHEMA, RESEARCH_REQUEST_PARENT_RETURN_SCHEMA,
    validate_direction, validate_direction_control, validate_research_request,
    validate_research_request_result, validate_research_request_parent_return,
)

from .proposal_composition import SCHEMA as PROPOSAL_COMPOSITION_SCHEMA, validate_composition as validate_proposal_composition
from .proposal_review_v3 import DOSSIER_SCHEMA, validate_dossier

from .scientific_action_progress import EXCLUSION_SCHEMA, validate_exclusion

from .preparation import VALIDATORS as PREPARATION_VALIDATORS

from .preparation_selection import SCHEMA as PREPARATION_SELECTION_SCHEMA, validate as validate_preparation_selection

from .scientific_definition import VALIDATORS as SCIENTIFIC_VALIDATORS
from .scientific_feasibility import SELECTION as SCIENTIFIC_SELECTION, validate_selection as validate_scientific_selection

from .scientific_dialogue import VALIDATORS as DIALOGUE_VALIDATORS
from .proposal_rubrics import VALIDATORS as RUBRICS_VALIDATORS

RESEARCH_VALIDATORS = {
    **__import__('edara.agent.resource_discovery',fromlist=['VALIDATORS']).VALIDATORS,
    **RUBRICS_VALIDATORS,
    **DIALOGUE_VALIDATORS,
    **SCIENTIFIC_VALIDATORS,
    SCIENTIFIC_SELECTION: validate_scientific_selection,
    PREPARATION_SELECTION_SCHEMA: validate_preparation_selection,
    **PREPARATION_VALIDATORS,
    EXCLUSION_SCHEMA: validate_exclusion,
    PROPOSAL_COMPOSITION_SCHEMA: validate_proposal_composition,
    'edara.proposal-composition/v2': validate_proposal_composition,
    'edara.proposal-composition/v3': validate_proposal_composition,
    'edara.proposal-composition/v4': validate_proposal_composition,
    'edara.proposal-composition/v5': validate_proposal_composition,
    'edara.proposal-composition/v6': validate_proposal_composition,
    'edara.proposal-composition/v7': validate_proposal_composition,
    'edara.proposal-composition/v8': validate_proposal_composition,
    DOSSIER_SCHEMA: validate_dossier,
    'edara.proposal-review-dossier/v2': validate_dossier,
    'edara.proposal-review-dossier/v3': validate_dossier,
    'edara.proposal-review-dossier/v4': validate_dossier,
    'edara.proposal-review-dossier/v12': validate_dossier,
    'edara.proposal-review-dossier/v13': validate_dossier,
    'edara.proposal-review-dossier/v6': validate_dossier,
    'edara.proposal-review-dossier/v7': validate_dossier,
    'edara.proposal-review-dossier/v8': validate_dossier,
    'edara.proposal-review-dossier/v9': validate_dossier,
    'edara.proposal-review-dossier/v10': validate_dossier,
    'edara.proposal-review-dossier/v11': validate_dossier,
    SNAPSHOT_SCHEMA: validate_snapshot,
    DECISION_SCHEMA: validate_decision,
    REVISION_SELECTION_SCHEMA: validate_selection,
    DESIGN_REQUEST_SCHEMA: validate_design_request,
    REPAIR_SCHEMA: validate_request,
    READING_SCHEMA: validate_reading_selection,
    ATOM_REQUEST_SCHEMA: validate_atomization_request,
    ATOM_REQUEST_V2_SCHEMA: validate_atomization_request,
    REQUEST_SCHEMA: validate_discovery_request,
    **{schema: RESEARCH_ARTIFACT_VALIDATORS[schema] for schema in (
        RESEARCH_SCOPE_SCHEMA, RESEARCH_SCOPE_SCHEMA_V2, RESEARCH_MODEL_CALL_SCHEMA, RESEARCH_MODEL_CALL_SCHEMA_V2,
        RESEARCH_MODEL_FAILED_CALL_SCHEMA)},
    **STAGE0_V2_VALIDATORS, **STAGE1_VALIDATORS, **STAGE2_VALIDATORS,
    RESEARCH_MODEL_FAILURE_SCHEMA: validate_research_model_failure,
    RESEARCH_TOPIC_INPUT_SCHEMA: validate_research_topic_input,
    RESEARCH_TOPIC_INPUT_SCHEMA_V3: validate_research_topic_input,
    DIRECTION_SCHEMA: validate_direction,
    DIRECTION_CONTROL_SCHEMA: validate_direction_control,
    RESEARCH_REQUEST_SCHEMA: validate_research_request,
    RESEARCH_REQUEST_RESULT_SCHEMA: validate_research_request_result,
    RESEARCH_REQUEST_PARENT_RETURN_SCHEMA: validate_research_request_parent_return,
}


RESEARCH_CODECS = tuple(ObjectCodec("research_artifact", schema, validate, "artifact_json")
                        for schema, validate in sorted(RESEARCH_VALIDATORS.items())) + (
    ObjectCodec("research_pdf", "edara.research-pdf/v1", _raw_bytes, "bytes"),
    ObjectCodec("research_text", "edara.research-text/v1", _raw_bytes, "bytes"),
    ObjectCodec("experiment_file", "edara.experiment-file/v1", _experiment_bytes, "bytes"),
)


_BYTE_KINDS = {"pdf": ("research_pdf", "edara.research-pdf/v1"),
               "experiment": ("experiment_file", "edara.experiment-file/v1"),
               "txt": ("research_text", "edara.research-text/v1")}


class ResearchWorkspaceV2:
    def __init__(self, store: AgentStateStoreV2, *, input_refs: Sequence[ObjectRef],
                 local_pdf_catalog: Sequence[Mapping[str, object]] = ()) -> None:
        self.store = store
        self._inputs = {ref.sha256: ref for ref in input_refs}
        for ref in input_refs:
            if (ref.run_id != store.run_id or ref.kind != "research_artifact"
                    or ref.object_schema not in {RESEARCH_TOPIC_INPUT_SCHEMA, RESEARCH_TOPIC_INPUT_SCHEMA_V3}):
                raise StateStoreError("Research input is not this run's captured topic.")
            store.read_object(ref)
        self.local_pdf_catalog = tuple(dict(item) for item in local_pdf_catalog)

    def accepts_review_response(self, identity, response_model):
        from .model_transport import reviewer_response_matches
        return reviewer_response_matches(self.store.view(), identity, response_model)

    def read_topic(self, digest: str) -> dict[str, object]:
        ref = self._inputs.get(digest)
        if ref is None:
            raise StateStoreError("Topic is outside this run's captured inputs.")
        return validate_research_topic_input(self.store.read_object(ref))

    def write_json(self, value: Mapping[str, object]) -> dict[str, object]:
        return self.store.put_object("research_artifact", dict(value)).as_dict()

    def create_research_request(self, **kwargs) -> dict[str, object]:
        """Create a request through the single request codec."""
        from .task_control import build_research_request
        return self.write_json(build_research_request(**kwargs))

    def create_research_request_result(self, *, request: Mapping[str, object], **kwargs) -> dict[str, object]:
        from .task_control import build_research_request_result
        return self.write_json(build_research_request_result(request=request, **kwargs))

    def read_json(self, digest: str) -> dict[str, object]:
        ref = self.store.object_ref(digest)
        if ref.kind != "research_artifact":
            raise StateStoreError("Research JSON lookup cannot read control or binary objects.")
        return self.store.read_object(ref)

    def write_bytes(self, data: bytes, *, suffix: str) -> dict[str, object]:
        if suffix not in _BYTE_KINDS:
            raise StateStoreError("Unsupported research source format.")
        kind, schema = _BYTE_KINDS[suffix]
        return self.store.put_blob(kind, schema, data).as_dict()

    def read_bytes(self, digest: str, *, suffix: str) -> bytes:
        ref = self.store.object_ref(digest)
        if _BYTE_KINDS.get(suffix) != (ref.kind, ref.object_schema):
            raise StateStoreError("Research source format differs from its stored identity.")
        return self.store.read_blob(ref)

    def byte_path(self, digest: str, *, suffix: str) -> Path:
        self.read_bytes(digest, suffix=suffix)
        # A parser needs an actual file. Binary CAS objects already have one;
        # do not create a second runtime-artifacts copy or a fictitious DB path.
        return self.store._blob_path(digest)

    def active_evidence_relation_sha256s(self) -> set[str]:
        from .evidence_state import read_evidence

        return {
            str(item["artifact"]["sha256"])
            for item in read_evidence(self.store.view())
        }


class ResearchArtifactReadView:
    """Fixed research JSON plus explicitly scoped pending outputs; no writer."""

    __slots__ = ("__view", "__refs")

    def __init__(self, view: StateReadView, *, staged_refs: Sequence[ObjectRef] = ()) -> None:
        self.__view = view
        self.__refs = {
            ref.sha256: ref
            for collection in ("inputs", "research_artifacts", "research_requests", "research_request_results",
                               "research_request_bindings", "research_request_parent_returns")
            for _, ref in view.references(collection)
            if ref.kind == "research_artifact"
        }
        for ref in staged_refs:
            if ref.kind != "research_artifact":
                raise StateStoreError("Routing outputs must be research JSON.")
            view.read_object(ref)
            self.__refs[ref.sha256] = ref

    @property
    def state_ref(self):
        return self.__view.state_ref

    @property
    def bound_view(self):
        return self.__view

    def accepts_review_response(self, identity, response_model):
        from .model_transport import reviewer_response_matches
        return reviewer_response_matches(self.__view, identity, response_model)

    def read_json(self, digest: str) -> dict[str, object]:
        ref = self.__refs.get(digest)
        if ref is None:
            raise StateStoreError("Research artifact is outside the fixed routing view.")
        return self.__view.read_object(ref)

    def read_request(self, request_id: str, *, parent_task_id: str | None = None,
                     direction_id: str | None = None, source_state_ref: Mapping[str, object] | None = None) -> dict[str, object]:
        from .task_control import validate_research_request
        ref = self.__view.reference("research_requests", request_id)
        if ref is None or ref.sha256 not in self.__refs:
            raise StateStoreError("Research request is outside the fixed routing view.")
        request = validate_research_request(self.__view.read_object(ref))
        if parent_task_id is not None and request["parent_task_id"] != parent_task_id:
            raise StateStoreError("Research request belongs to another parent task.")
        if direction_id is not None and request["direction_id"] != direction_id:
            raise StateStoreError("Research request belongs to another direction.")
        if source_state_ref is not None and request["source_state_ref"] != source_state_ref:
            raise StateStoreError("Research request belongs to another StateRef.")
        if request["source_state_ref"]["run_id"] != self.__view.state_ref.run_id:
            raise StateStoreError("Research request belongs to another run.")
        if request["source_state_ref"]["sequence"] > self.__view.state_ref.sequence:
            raise StateStoreError("Research request is from a future StateRef.")
        self.__view.changed_keys(StateRef.parse(request["source_state_ref"]), ())
        return request

    def read_request_result(self, result_id: str, *, request: Mapping[str, object] | None = None) -> dict[str, object]:
        from .task_control import validate_research_request_result
        ref = self.__view.reference("research_request_results", result_id)
        if ref is None or ref.sha256 not in self.__refs:
            raise StateStoreError("Research request result is outside the fixed routing view.")
        result = validate_research_request_result(self.__view.read_object(ref))
        if request is not None:
            from .task_control import validate_request_result_for_request
            result = validate_request_result_for_request(request, result)
        if result["source_state_ref"]["run_id"] != self.__view.state_ref.run_id:
            raise StateStoreError("Research request result belongs to another run.")
        if result["source_state_ref"]["sequence"] > self.__view.state_ref.sequence:
            raise StateStoreError("Research request result is from a future StateRef.")
        self.__view.changed_keys(StateRef.parse(result["source_state_ref"]), ())
        return result

    def read_request_parent_return(self, request_id: str) -> dict[str, object]:
        from .task_control import validate_research_request_parent_return
        ref = self.__view.reference("research_request_parent_returns", request_id)
        if ref is None or ref.sha256 not in self.__refs:
            raise StateStoreError("Research parent return is outside the fixed routing view.")
        result = validate_research_request_parent_return(self.__view.read_object(ref))
        if result["request_id"] != request_id:
            raise StateStoreError("Research parent return request identity differs.")
        if result["source_state_ref"]["run_id"] != self.__view.state_ref.run_id:
            raise StateStoreError("Research parent return belongs to another run.")
        if result["source_state_ref"]["sequence"] > self.__view.state_ref.sequence:
            raise StateStoreError("Research parent return is from a future StateRef.")
        self.__view.changed_keys(StateRef.parse(result["source_state_ref"]), ())
        return result

    def active_evidence_relation_sha256s(self) -> set[str]:
        from .evidence_state import read_evidence

        return {
            str(item["artifact"]["sha256"])
            for item in read_evidence(self.__view)
        }
