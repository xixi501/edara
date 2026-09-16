from __future__ import annotations

from pathlib import Path
from typing import Mapping, Sequence
from .research_contracts import RESEARCH_ARTIFACT_VALIDATORS, RESEARCH_SCOPE_SCHEMA, RESEARCH_SCOPE_SCHEMA_V2, RESEARCH_MODEL_CALL_SCHEMA, RESEARCH_MODEL_CALL_SCHEMA_V2, RESEARCH_MODEL_FAILED_CALL_SCHEMA
from .research_evidence_contracts import STAGE0_V2_VALIDATORS, STAGE1_VALIDATORS, STAGE2_VALIDATORS, RESEARCH_MODEL_FAILURE_SCHEMA, validate_research_model_failure
from .research_evidence_skills import RESEARCH_TOPIC_INPUT_SCHEMA, RESEARCH_TOPIC_INPUT_SCHEMA_V3, validate_research_topic_input
from .store_v2 import AgentStateStoreV2, ObjectCodec, ObjectRef, StateReadView, StateStoreError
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
from .subject_api import (
    REQUEST_SCHEMA as SUBJECT_API_REQUEST_SCHEMA,
    REQUEST_SCHEMA_V2 as SUBJECT_API_REQUEST_SCHEMA_V2,
    REQUEST_SCHEMA_V3 as SUBJECT_API_REQUEST_SCHEMA_V3,
    REQUEST_SCHEMA_V4 as SUBJECT_API_REQUEST_SCHEMA_V4,
    RESPONSE_SCHEMA as SUBJECT_API_RESPONSE_SCHEMA,
    validate_request as validate_subject_api_request,
    validate_response as validate_subject_api_response,
)
from .subject_api_analysis import COVERAGE_SCHEMA, validate_response_coverage

RESEARCH_VALIDATORS = {
    DESIGN_REQUEST_SCHEMA: validate_design_request,
    SUBJECT_API_REQUEST_SCHEMA: validate_subject_api_request,
    SUBJECT_API_REQUEST_SCHEMA_V2: validate_subject_api_request,
    SUBJECT_API_REQUEST_SCHEMA_V3: validate_subject_api_request,
    SUBJECT_API_REQUEST_SCHEMA_V4: validate_subject_api_request,
    SUBJECT_API_RESPONSE_SCHEMA: validate_subject_api_response,
    COVERAGE_SCHEMA: validate_response_coverage,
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

    def read_topic(self, digest: str) -> dict[str, object]:
        ref = self._inputs.get(digest)
        if ref is None:
            raise StateStoreError("Topic is outside this run's captured inputs.")
        return validate_research_topic_input(self.store.read_object(ref))

    def write_json(self, value: Mapping[str, object]) -> dict[str, object]:
        return self.store.put_object("research_artifact", dict(value)).as_dict()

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


class ResearchArtifactReadView:
    """Fixed research JSON plus explicitly scoped pending outputs; no writer."""

    __slots__ = ("__view", "__refs")

    def __init__(self, view: StateReadView, *, staged_refs: Sequence[ObjectRef] = ()) -> None:
        self.__view = view
        self.__refs = {
            ref.sha256: ref
            for collection in ("inputs", "research_artifacts")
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

    def read_json(self, digest: str) -> dict[str, object]:
        ref = self.__refs.get(digest)
        if ref is None:
            raise StateStoreError("Research artifact is outside the fixed routing view.")
        return self.__view.read_object(ref)
