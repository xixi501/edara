"""Direct acceptance for the boundary between repairable output and hard errors."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from edara.agent.api_analysis_skills import APIAnalysisCapabilityPack
from edara.agent.output_feedback import ModelOutputError
from edara.agent.paper_skills import PaperComposeSkill, PaperModelPort
from edara.agent.proposal_skills import HypothesisComposeSkill
from edara.agent.research_evidence_skills import (
    TopicFrameV2Skill,
    build_research_topic_input,
)
from edara.agent.research_model_ports import DeepSeekEvidenceProposer
from edara.agent.runtime_registration import CODECS
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import AgentStateStoreV2, StateRef, StateStoreError
from proposal_fixture import (
    PROPOSER_IDENTITY,
    REVIEWER_IDENTITY,
    USAGE,
    MemoryWorkspace,
    _complete_base_artifacts,
    _digest,
    _model_receipt,
)
from test_api_analysis import Model as AnalysisModel
from test_api_analysis import LocalFixtureExecutor, plan, run_skill
from test_paper_phase import _Writer, _manuscript, _paper_payload, _review
from test_subject_api import CollectionPort, _collection_fixture, _collection_plan


SOURCE_STATE = StateRef("w02-skill-errors", 1, "a" * 64).as_dict()


class _FaultWorkspace(MemoryWorkspace):
    """Inject an engineering failure after the model call has already happened."""

    def __init__(self):
        super().__init__()
        self.fail_schema = None

    def write_json(self, value):
        if self.fail_schema is not None and value.get("schema_version") == self.fail_schema:
            raise StateStoreError("Synthetic durable write failure.")
        return super().write_json(value)


class _BoundaryModel:
    def __init__(self, payload, identity, *, role):
        self.payload = payload
        self.identity = dict(identity)
        self.role = role
        self.call_ids = ["paid-call"]
        self.calls = 0

    def call(self, **_kwargs):
        self.calls += 1
        return (
            self.payload,
            _model_receipt(self.identity, role=self.role, label="w02-boundary"),
            dict(USAGE),
        )


def _invocation(skill, inputs):
    return build_skill_invocation(
        skill_spec=skill.skill_spec,
        source_state_ref=SOURCE_STATE,
        plan_node_id="w02-boundary",
        granted_permissions=skill.skill_spec["required_permissions"],
        inputs=inputs,
        created_at="2026-09-23T00:00:00Z",
    )


def test_paper_output_error_is_repairable_but_store_failure_is_not():
    from edara.agent.paper_phase import (
        PAPER_ANALYSIS_INPUTS,
        PAPER_MANUSCRIPT_SCHEMA,
        build_paper_materials,
    )

    materials = build_paper_materials(_paper_payload())
    manuscript = _manuscript(
        materials, evidence=[materials["bindings"]["primary_execution_sha256"]]
    )
    review = _review(manuscript, materials)
    inputs = {key: materials["bindings"][key] for key in PAPER_ANALYSIS_INPUTS}
    inputs.update(
        previous_manuscript_sha256=_digest(manuscript),
        paper_review_sha256=_digest(review),
        paper_materials_sha256=_digest(materials),
    )

    invalid_workspace = MemoryWorkspace()
    for value in (materials, manuscript, review):
        invalid_workspace.write_json(value)
    invalid_model = _BoundaryModel(
        {"title": "incomplete"}, PROPOSER_IDENTITY, role="research_proposer"
    )
    invalid_skill = PaperComposeSkill(
        invalid_workspace, PaperModelPort(invalid_model, PROPOSER_IDENTITY, role="proposer")
    )
    with pytest.raises(ModelOutputError) as invalid:
        invalid_skill.execute(_invocation(invalid_skill, inputs))
    assert invalid.value.errors
    assert invalid_model.calls == 1

    hard_workspace = _FaultWorkspace()
    for value in (materials, manuscript, review):
        hard_workspace.write_json(value)
    hard_workspace.fail_schema = PAPER_MANUSCRIPT_SCHEMA
    writer = _Writer()
    hard_skill = PaperComposeSkill(
        hard_workspace, PaperModelPort(writer, PROPOSER_IDENTITY, role="proposer")
    )
    with pytest.raises(StateStoreError, match="durable write failure") as hard:
        hard_skill.execute(_invocation(hard_skill, inputs))
    assert type(hard.value) is StateStoreError
    assert len(writer.prompts) == 1


class _ProposalBoundaryPort:
    identity = dict(PROPOSER_IDENTITY)

    def __init__(self, payload):
        self.payload = payload
        self.model = SimpleNamespace(call_ids=["paid-call"])
        self.calls = 0

    def compose_hypothesis(self, **_kwargs):
        self.calls += 1
        return (
            self.payload,
            _model_receipt(
                self.identity, role="research_proposer", label="w02-proposal"
            ),
            dict(USAGE),
        )


def test_proposal_output_error_is_repairable_but_store_failure_is_not():
    from proposal_fixture import FakeProposer

    invalid_workspace = MemoryWorkspace()
    values = _complete_base_artifacts(invalid_workspace)
    invalid_port = _ProposalBoundaryPort({})
    invalid_skill = HypothesisComposeSkill(invalid_workspace, invalid_port)
    invalid_inputs = {
        "anchor_sha256": values["anchor_sha"],
        "evidence_view_sha256": values["view_sha"],
        "hypothesis_set_sha256": "0" * 64,
    }
    with pytest.raises(ModelOutputError) as invalid:
        invalid_skill.execute(_invocation(invalid_skill, invalid_inputs))
    assert invalid.value.errors
    assert invalid_port.calls == 1

    hard_workspace = _FaultWorkspace()
    values = _complete_base_artifacts(hard_workspace)
    hard_workspace.fail_schema = values["candidate"]["schema_version"]
    valid_payload, _, _ = FakeProposer().compose_hypothesis(
        anchor=values["anchor"], evidence_view=values["view"], parent=None,
        trigger_reason="minimum_initial_hypothesis"
    )
    hard_port = _ProposalBoundaryPort(valid_payload)
    hard_skill = HypothesisComposeSkill(hard_workspace, hard_port)
    hard_inputs = {
        "anchor_sha256": values["anchor_sha"],
        "evidence_view_sha256": values["view_sha"],
        "hypothesis_set_sha256": "0" * 64,
    }
    with pytest.raises(StateStoreError, match="durable write failure") as hard:
        hard_skill.execute(_invocation(hard_skill, hard_inputs))
    assert type(hard.value) is StateStoreError
    assert hard_port.calls == 1


class _InvalidAnalysisModel(AnalysisModel):
    def __init__(self, identity):
        super().__init__(identity)
        self.call_ids = ["paid-call"]

    def call(self, *, system, prompt):
        payload, receipt, usage = super().call(system=system, prompt=prompt)
        if json_operation(prompt).startswith("implement_"):
            payload = {"code": ""}
        return payload, receipt, usage


def json_operation(prompt):
    import json

    return json.loads(prompt)["operation"]


def test_analysis_output_error_is_repairable_but_store_failure_is_not(tmp_path):
    from edara.agent.subject_api import validate_subject_call_transition

    with AgentStateStoreV2.create(
        tmp_path / "invalid-store",
        codecs=CODECS,
        validators={"subject_calls": validate_subject_call_transition},
        source_manifest={"fixture": "w02-invalid-analysis"},
    ) as store:
        workspace, collect, call = _collection_fixture(
            store, _collection_plan(), CollectionPort(), analysis_plan=plan()
        )
        values = dict(collect.execute(call)["outputs"])
        model = _InvalidAnalysisModel(PROPOSER_IDENTITY)
        skill = APIAnalysisCapabilityPack(
            workspace, model, AnalysisModel(REVIEWER_IDENTITY),
            PROPOSER_IDENTITY, REVIEWER_IDENTITY, LocalFixtureExecutor(),
            tmp_path / "invalid-analysis",
        ).skills()[0]
        with pytest.raises(ModelOutputError) as invalid:
            run_skill(skill, store, values)
        assert invalid.value.errors
        assert model.call_ids == ["paid-call"]

    with AgentStateStoreV2.create(
        tmp_path / "hard-store",
        codecs=CODECS,
        validators={"subject_calls": validate_subject_call_transition},
        source_manifest={"fixture": "w02-hard-analysis"},
    ) as store:
        workspace, collect, call = _collection_fixture(
            store, _collection_plan(), CollectionPort(), analysis_plan=plan()
        )
        values = dict(collect.execute(call)["outputs"])
        model = AnalysisModel(PROPOSER_IDENTITY)
        skill = APIAnalysisCapabilityPack(
            workspace, model, AnalysisModel(REVIEWER_IDENTITY),
            PROPOSER_IDENTITY, REVIEWER_IDENTITY, LocalFixtureExecutor(),
            tmp_path / "hard-analysis",
        ).skills()[0]

        def fail_write(*_args, **_kwargs):
            raise StateStoreError("Synthetic durable write failure.")

        workspace.write_bytes = fail_write
        with pytest.raises(StateStoreError, match="durable write failure") as hard:
            run_skill(skill, store, values)
        assert type(hard.value) is StateStoreError
        assert model.prompts


class _EvidenceBoundaryWorkspace(MemoryWorkspace):
    def __init__(self, topic, *, fail_writes=False):
        super().__init__()
        self.topic = topic
        self.fail_writes = fail_writes

    def read_topic(self, _digest):
        return self.topic

    def write_json(self, value):
        if self.fail_writes:
            raise StateStoreError("Synthetic durable write failure.")
        return super().write_json(value)


class _EvidenceBoundaryModel:
    call_ids = ["paid-call"]

    def __init__(self, payload, *, fail=False):
        self.payload = payload
        self.fail = fail
        self.calls = 0

    def call(self, **_kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("Synthetic program error after model output.")
        return self.payload, None, {}


def _evidence_scope_payload():
    return {
        key: ["bounded evidence"]
        for key in (
            "objects", "tasks", "methods", "mechanisms", "constraints",
            "unknowns", "include", "exclude",
        )
    }


def test_evidence_output_error_is_repairable_but_program_error_is_not():
    topic = build_research_topic_input(
        topic="Bounded evidence",
        intent="Test output error routing",
        source_id="w02-evidence",
        source_sha256="b" * 64,
        source_text="Bounded evidence source text.",
    )
    invalid_workspace = _EvidenceBoundaryWorkspace(topic)
    invalid_model = _EvidenceBoundaryModel({"wrong": []})
    invalid_skill = TopicFrameV2Skill(
        invalid_workspace, DeepSeekEvidenceProposer(invalid_model)
    )
    invalid_inputs = {"topic_sha256": "c" * 64}
    with pytest.raises(ModelOutputError) as invalid:
        invalid_skill.execute(_invocation(invalid_skill, invalid_inputs))
    assert invalid.value.errors
    assert invalid_model.calls == 1

    hard_workspace = _EvidenceBoundaryWorkspace(topic, fail_writes=True)
    hard_model = _EvidenceBoundaryModel(_evidence_scope_payload(), fail=True)
    hard_skill = TopicFrameV2Skill(
        hard_workspace, DeepSeekEvidenceProposer(hard_model)
    )
    with pytest.raises(RuntimeError, match="program error") as hard:
        hard_skill.execute(_invocation(hard_skill, invalid_inputs))
    assert type(hard.value) is RuntimeError
    assert hard_model.calls == 1
