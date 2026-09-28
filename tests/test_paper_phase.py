from __future__ import annotations

from pathlib import Path
import hashlib
import json
from types import SimpleNamespace
import pytest
from edara.errors import ArtifactValidationError

from edara.agent.paper_phase import (
    MANUSCRIPT_SECTIONS,
    PAPER_MANUSCRIPT_SCHEMA,
    PAPER_MATERIALS_SCHEMA,
    PAPER_EXPORT_SCHEMA,
    build_paper_materials,
    manuscript_tex,
    paper_evidence_issues,
    validate_paper_manuscript,
    validate_paper_materials,
    validate_paper_review,
    export_accepted_paper,
    PAPER_ANALYSIS_INPUTS,
    _content_id,
)
from edara.agent.paper_skills import PaperModelPort, PaperReviewSkill
from edara.agent.paper_skills import PaperExportSkill
from edara.agent.skill_contracts import build_skill_invocation
from edara.agent.store_v2 import StateRef, StateStoreError
from proposal_fixture import MemoryWorkspace, REVIEWER_IDENTITY, SOURCE_SNAPSHOT, _model_receipt, _digest


def _paper_payload():
    from edara.agent import api_analysis as analysis
    from edara.agent.proposal_contracts import compile_complete_execution_card, build_complete_experiment_plan
    from edara.agent.subject_api import COLLECTION_SCHEMA, validate_subject_collection
    from edara.agent.subject_api_analysis import check_collection_coverage
    from proposal_fixture import _complete_base_artifacts, _complete_experiment_payload
    from test_api_analysis import plan, result
    from test_subject_api import _collection_plan

    workspace = MemoryWorkspace()
    proposal = _complete_base_artifacts(workspace)
    fields = _complete_experiment_payload()
    subject_plan = _collection_plan()
    subject_plan['metrics'] = fields['metrics']
    fields.update(execution_target='subject_api', subject_api=subject_plan,
                  analysis_plan=plan(), repetitions=subject_plan['repetitions'])
    proposal['experiment'] = build_complete_experiment_plan(candidate_sha256=proposal['candidate_sha'],
        method_sha256=proposal['method_sha'], **fields)
    workspace.write_json(proposal['experiment'])
    card = compile_complete_execution_card(candidate_sha256=proposal['candidate_sha'],
        method_sha256=proposal['method_sha'], evidence_view_sha256=proposal['view_sha'],
        experiment_plan=proposal['experiment'])
    state = StateRef('paper-fixture', 1, SOURCE_SNAPSHOT).as_dict()
    conditions = [dict(condition_id='observed', protocol='independent', rounds=1)]
    rows = [dict(item_id='item', condition_id='observed', replicate=0, agent_id='subject',
        round=0, port='subject', request_sha256='1'*64, response_sha256='2'*64,
        provider_raw_sha256='3'*64, model_content_sha256='4'*64, status='completed')]
    coverage = check_collection_coverage(rows, items=['item'], conditions=conditions,
        agents=['subject'], repetitions=1)
    body = dict(schema_version=COLLECTION_SCHEMA, source_state_ref=state,
        execution_card_sha256=_digest(card), protocol='independent', items=[dict(item_id='item')],
        conditions=conditions, agents=[dict(agent_id='subject')], rounds=1, repetitions=1,
        shared_initial_judgments=False, responses=rows, coverage_sha256=_digest(coverage),
        status='complete', usage=dict(input_tokens=1, output_tokens=1, cost_microusd=0,
            model_calls=1, unknown_usage_calls=0), created_at='2026-09-17T00:00:00Z')
    collection = validate_subject_collection(dict(body, collection_id='subject-collection-'+_digest(body)))
    frozen_plan = plan()
    execution = dict(schema_version=analysis.EXECUTION_SCHEMA, analysis_plan_sha256=_digest(frozen_plan),
        collection_sha256=_digest(collection), implementation_sha256='5'*64, code_review_sha256='6'*64,
        manifest_sha256='7'*64, environment_image='sha256:'+'8'*64,
        known_case_checks=[dict(name='known answer', operation_sha256='9'*64, passed=True,
            checks=[dict(key='mean', passed=True, reason=None)])], operation_sha256='9'*64,
        result=result(0.1, n=1), passed=True)
    independent = dict(execution, implementation_sha256='a'*64)
    verification = dict(schema_version=analysis.VERIFICATION_SCHEMA,
        analysis_plan_sha256=_digest(frozen_plan), primary_execution_sha256=_digest(execution),
        independent_execution_sha256=_digest(independent),
        **analysis.compare_results(frozen_plan, execution['result'], independent['result']))
    bindings = dict(execution_card_sha256=_digest(card), collection_sha256=_digest(collection),
        analysis_plan_sha256=_digest(frozen_plan), primary_execution_sha256=_digest(execution),
        verification_sha256=_digest(verification))
    review = dict(schema_version=analysis.REVIEW_SCHEMA, **bindings,
        scientifically_valid=True, outcome='negative', conclusions=['The observed mean is 0.1.'],
        limitations=['One fixture response.'], issues=[], reviewer_identity=REVIEWER_IDENTITY,
        receipt_sha256='b'*64)
    candidate = dict(schema_version='edara.paper-candidate/v2', candidate_id='paper-fixture',
        title='Prior work', doi=None, arxiv_id='1234.5678', access_locations=[])
    candidate_set = dict(schema_version='edara.paper-candidate-set/v2', candidates=[candidate])
    for value in (card, collection, frozen_plan, execution, independent, verification, review, candidate_set):
        workspace.write_json(value)
    return dict(state_ref=state, paper_inputs=dict(bindings, result_review_sha256=_digest(review)),
        materials=[dict(ref=dict(sha256=sha), value=value) for sha,value in workspace.values.items()])


def _manuscript(materials, *, evidence=None):
    body = {
        "source_state_ref": materials["source_state_ref"],
        "materials_sha256": _digest(materials),
        "language": "en",
        "title": "A bounded correction reduces accumulated error",
        "abstract": "A fixed local comparison evaluates the correction.",
        "sections": {name: ("The corrected condition reduced the measured error." if name == "results"
                            else f"Content for {name}.") for name in MANUSCRIPT_SECTIONS},
        "claims": [
            {
                "claim_id": "claim-1",
                "text": "The corrected condition reduced the measured error.",
                "status": "supported",
                "evidence_sha256": list(evidence or []),
                "citation_ids": [materials["sources"][0]["source_id"]],
                "locations": [{"section": "results", "paragraph": 1}],
                "result_refs": [{"execution_sha256": materials["bindings"]["primary_execution_sha256"],
                                 "quantity_key": "mean", "unit": "fraction", "value": 0.1,
                                 "lower_bound": None, "upper_bound": None}],
            }
        ],
    }
    return validate_paper_manuscript({
        "schema_version": PAPER_MANUSCRIPT_SCHEMA,
        "manuscript_id": _content_id("paper-manuscript", body),
        **body,
    })


def test_paper_materials_and_manuscript_bind_existing_results():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    assert materials["schema_version"] == PAPER_MATERIALS_SCHEMA
    assert materials["primary_execution"]["result"]["quantities"][0]["value"] == 0.1
    manuscript = _manuscript(materials, evidence=[materials["bindings"]["primary_execution_sha256"]])
    assert paper_evidence_issues(manuscript, materials) == []
    latex, bib = manuscript_tex(manuscript, materials["sources"])
    assert "\\section{Results}" in latex
    assert "@misc" in bib
    assert r"\cite{source1}" in latex


def test_paper_claim_without_committed_evidence_is_rejected():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=["f" * 64])
    issues = paper_evidence_issues(manuscript, materials)
    assert any(issue["kind"] == "unsupported_claim" for issue in issues)


def test_a61_claim_binds_body_location_and_exact_result_quantity():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[materials["bindings"]["primary_execution_sha256"]])
    manuscript["claims"][0]["result_refs"][0]["value"] = 0.2
    manuscript["manuscript_id"] = _content_id("paper-manuscript", {
        key: manuscript[key] for key in manuscript if key not in {"manuscript_id", "schema_version"}
    })
    issues = paper_evidence_issues(manuscript, materials)
    assert any(issue["kind"] == "numeric_mismatch" for issue in issues)


@pytest.mark.parametrize("lower,upper", [(0.0, None), (0.3, 0.2)])
def test_claim_range_binding_is_fail_closed(lower, upper):
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[materials["bindings"]["primary_execution_sha256"]])
    ref = manuscript["claims"][0]["result_refs"][0]
    ref.update(value=None, lower_bound=lower, upper_bound=upper)
    body = {key: manuscript[key] for key in manuscript if key not in {"manuscript_id", "schema_version"}}
    manuscript["manuscript_id"] = _content_id("paper-manuscript", body)
    with pytest.raises(ArtifactValidationError):
        validate_paper_manuscript(manuscript)


def test_claim_unit_and_review_binding_mismatches_remain_structural():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[materials["bindings"]["primary_execution_sha256"]])
    manuscript["claims"][0]["result_refs"][0]["unit"] = "percent"
    body = {key: manuscript[key] for key in manuscript if key not in {"manuscript_id", "schema_version"}}
    manuscript["manuscript_id"] = _content_id("paper-manuscript", body)
    issues = paper_evidence_issues(manuscript, materials)
    assert any(issue["kind"] == "numeric_mismatch" for issue in issues)


def test_a62_exploratory_hypothesis_cannot_be_marked_as_verified_fact():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[materials["bindings"]["primary_execution_sha256"]])
    manuscript["claims"][0]["text"] = "The exploratory hypothesis is verified by this sample."
    manuscript["manuscript_id"] = _content_id("paper-manuscript", {
        key: manuscript[key] for key in manuscript if key not in {"manuscript_id", "schema_version"}
    })
    issues = paper_evidence_issues(manuscript, materials)
    assert any(issue["kind"] == "overclaim" for issue in issues)


class _AcceptedReviewerModel:
    def __init__(self):
        self.receipt = _model_receipt(REVIEWER_IDENTITY, role="research_reviewer",
                                      label="paper-review")

    def call(self, *, system, prompt):
        assert "independent scientific paper reviewer" in system
        return (
            {"verdict": "accepted", "issues": [], "checked_claim_ids": ["claim-1"]},
            self.receipt,
            {"cost_microusd": 0, "executor_calls": 1, "model_calls": 1, "network_requests": 0},
        )


def test_paper_review_is_independent_and_rejects_unbound_claims():
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[])
    workspace = MemoryWorkspace()
    manuscript_ref = workspace.write_json(manuscript)
    materials_ref = workspace.write_json(materials)
    skill = PaperReviewSkill(
        workspace,
        PaperModelPort(_AcceptedReviewerModel(), REVIEWER_IDENTITY, role="scientific_reviewer"),
    )
    invocation = build_skill_invocation(
        skill_spec=skill.skill_spec,
        source_state_ref=StateRef("paper-fixture", 1, SOURCE_SNAPSHOT).as_dict(),
        plan_node_id="paper-review-node",
        granted_permissions=skill.skill_spec["required_permissions"],
        inputs={"manuscript_sha256": manuscript_ref["sha256"],
                "paper_materials_sha256": materials_ref["sha256"]},
        created_at="2026-09-14T00:00:00Z",
    )
    result = skill.execute(invocation)
    review = validate_paper_review(workspace.read_json(result["outputs"]["paper_review_sha256"]))
    assert result["outputs"]["accepted"] is False
    assert review["verdict"] == "revision_required"
    assert review["issues"][0]["kind"] == "unsupported_claim"


@pytest.mark.parametrize('field', ['collection_sha256', 'analysis_plan_sha256', 'primary_execution_sha256'])
def test_paper_rejects_mixed_analysis_inputs(field):
    payload = _paper_payload()
    payload['paper_inputs'][field] = 'f'*64
    with pytest.raises(Exception, match='missing or differs'):
        build_paper_materials(payload)


def test_paper_rejects_disagreeing_independent_results():
    from edara.errors import ArtifactValidationError
    materials = build_paper_materials(_paper_payload())
    materials['independent_execution']['result']['quantities'][0]['value'] = 0.9
    independent_sha = _digest(materials['independent_execution'])
    materials['bindings']['independent_execution_sha256'] = independent_sha
    materials['verification']['independent_execution_sha256'] = independent_sha
    verification_sha = _digest(materials['verification'])
    materials['bindings']['verification_sha256'] = verification_sha
    materials['result_review']['verification_sha256'] = verification_sha
    materials['bindings']['result_review_sha256'] = _digest(materials['result_review'])
    with pytest.raises(ArtifactValidationError, match='independently matching'):
        validate_paper_materials(materials)


def _review(manuscript, materials, *, verdict='revision_required', issues=None):
    from edara.agent.paper_phase import PAPER_REVIEW_SCHEMA
    body = dict(source_state_ref=manuscript['source_state_ref'], manuscript_sha256=_digest(manuscript),
        materials_sha256=_digest(materials), reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='e'*64, verdict=verdict, issues=issues or [],
        checked_claim_ids=[claim['claim_id'] for claim in manuscript['claims']],
        created_at='2026-09-17T00:00:00Z')
    return dict(schema_version=PAPER_REVIEW_SCHEMA, review_id=_content_id('paper-review', body), **body)


class _Writer:
    def __init__(self):
        self.prompts = []

    def call(self, *, system, prompt):
        from proposal_fixture import PROPOSER_IDENTITY, USAGE
        request = json.loads(prompt)
        self.prompts.append(request)
        manuscript = _manuscript(request['materials'],
            evidence=[request['materials']['bindings']['primary_execution_sha256']])
        claims = [{key: value for key,value in claim.items() if key != 'claim_id'}
                  for claim in manuscript['claims']]
        return dict(title='Revised writing', abstract=manuscript['abstract'],
            sections=manuscript['sections'], claims=claims), _model_receipt(PROPOSER_IDENTITY,
            role='research_proposer', label='paper-writing'), dict(USAGE)


def test_writing_revision_reads_only_fixed_paper_materials():
    from edara.agent.paper_skills import PaperComposeSkill
    from proposal_fixture import PROPOSER_IDENTITY
    materials = build_paper_materials(_paper_payload())
    manuscript = _manuscript(materials, evidence=[materials['bindings']['primary_execution_sha256']])
    review = _review(manuscript, materials)
    workspace = MemoryWorkspace()
    for value in (materials, manuscript, review):
        workspace.write_json(value)
    writer = _Writer()
    skill = PaperComposeSkill(workspace, PaperModelPort(writer, PROPOSER_IDENTITY, role='proposer'))
    inputs = {key: materials['bindings'][key] for key in PAPER_ANALYSIS_INPUTS}
    inputs.update(previous_manuscript_sha256=_digest(manuscript), paper_review_sha256=_digest(review),
                  paper_materials_sha256=_digest(materials))
    invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=manuscript['source_state_ref'],
        plan_node_id='writing-revision', granted_permissions=skill.skill_spec['required_permissions'],
        inputs=inputs, created_at='2026-09-17T00:00:01Z')
    output = skill.execute(invocation)
    assert output['outputs']['paper_materials_sha256'] == _digest(materials)
    assert writer.prompts[0]['previous_manuscript'] == manuscript
    assert writer.prompts[0]['review'] == review
    assert workspace.store is None


def test_scientific_paper_revision_cannot_enter_writing_retry():
    from edara.agent.paper_skills import PaperComposeSkill
    from proposal_fixture import PROPOSER_IDENTITY
    materials = build_paper_materials(_paper_payload())
    manuscript = _manuscript(materials, evidence=[materials['bindings']['primary_execution_sha256']])
    review = _review(manuscript, materials, verdict='rejected', issues=[dict(issue_id='science',
        kind='scientific_revision', claim_id='claim-1', message='A new control condition is required.',
        evidence_sha256=[materials['bindings']['primary_execution_sha256']])])
    workspace = MemoryWorkspace()
    for value in (materials, manuscript, review):
        workspace.write_json(value)
    writer = _Writer()
    skill = PaperComposeSkill(workspace, PaperModelPort(writer, PROPOSER_IDENTITY, role='proposer'))
    inputs = {key: materials['bindings'][key] for key in PAPER_ANALYSIS_INPUTS}
    inputs.update(previous_manuscript_sha256=_digest(manuscript), paper_review_sha256=_digest(review),
                  paper_materials_sha256=_digest(materials))
    invocation = build_skill_invocation(skill_spec=skill.skill_spec, source_state_ref=manuscript['source_state_ref'],
        plan_node_id='science-revision', granted_permissions=skill.skill_spec['required_permissions'],
        inputs=inputs, created_at='2026-09-17T00:00:01Z')
    with pytest.raises(Exception, match='writing-only revision'):
        skill.execute(invocation)
    assert not writer.prompts


def test_paper_review_preserves_scientific_revision_details():
    materials = build_paper_materials(_paper_payload())
    manuscript = _manuscript(materials, evidence=[materials['bindings']['primary_execution_sha256']])
    issue = dict(kind='scientific_revision', claim_id='claim-1',
        message='Add a held-out control condition before comparing the measured error.',
        evidence_sha256=[materials['bindings']['primary_execution_sha256']])

    class Reviewer(_AcceptedReviewerModel):
        def call(self, *, system, prompt):
            payload, receipt, usage = super().call(system=system, prompt=prompt)
            payload['issues'] = [issue]
            return payload, receipt, usage

    workspace = MemoryWorkspace()
    manuscript_ref = workspace.write_json(manuscript)
    materials_ref = workspace.write_json(materials)
    skill = PaperReviewSkill(workspace,
        PaperModelPort(Reviewer(), REVIEWER_IDENTITY, role='scientific_reviewer'))
    invocation = build_skill_invocation(skill_spec=skill.skill_spec,
        source_state_ref=manuscript['source_state_ref'], plan_node_id='paper-review-node',
        granted_permissions=skill.skill_spec['required_permissions'],
        inputs=dict(manuscript_sha256=manuscript_ref['sha256'],
            paper_materials_sha256=materials_ref['sha256']), created_at='2026-09-17T00:00:01Z')
    output = skill.execute(invocation)['outputs']
    review = validate_paper_review(workspace.read_json(output['paper_review_sha256']))
    assert output['requires_research_revision'] is True
    assert output['accepted'] is False
    assert review['verdict'] == 'rejected'
    assert {key: review['issues'][0][key] for key in issue} == issue
    assert review['manuscript_sha256'] == manuscript_ref['sha256']
    assert review['materials_sha256'] == materials_ref['sha256']


class _PaperWorkspace(MemoryWorkspace):
    def __init__(self, run_dir):
        super().__init__()
        self.store = type("Store", (), {"run_dir": run_dir, "view": lambda self, ref: None})()

    def write_bytes(self, data, *, suffix):
        return {
            "path": f"fixture/{suffix}/{len(data)}",
            "sha256": __import__("hashlib").sha256(data).hexdigest(),
            "size_bytes": len(data),
        }


def _compile_paper(tmp_path, monkeypatch, compiler):
    materials = validate_paper_materials(build_paper_materials(_paper_payload()))
    manuscript = _manuscript(materials, evidence=[materials["bindings"]["primary_execution_sha256"]])
    workspace = _PaperWorkspace(tmp_path / "run")
    materials_ref = workspace.write_json(materials)
    manuscript_ref = workspace.write_json(manuscript)
    receipt_ref = workspace.write_json(_model_receipt(
        REVIEWER_IDENTITY, role="research_reviewer", label="paper-export-review"))
    review_body = {
        "source_state_ref": manuscript["source_state_ref"],
        "manuscript_sha256": manuscript_ref["sha256"],
        "materials_sha256": materials_ref["sha256"],
        "reviewer_identity": dict(REVIEWER_IDENTITY),
        "reviewer_receipt_sha256": receipt_ref["sha256"],
        "verdict": "accepted",
        "issues": [],
        "checked_claim_ids": ["claim-1"],
        "created_at": "2026-09-14T00:00:00Z",
    }
    from edara.agent.paper_phase import PAPER_REVIEW_SCHEMA, validate_paper_review
    review = validate_paper_review({
        "schema_version": PAPER_REVIEW_SCHEMA,
        "review_id": _content_id("paper-review", review_body),
        **review_body,
    })
    review_ref = workspace.write_json(review)
    monkeypatch.setattr(
        "edara.agent.paper_skills.paper_runtime_config",
        lambda view: {"tectonic_executable": str(compiler)},
    )
    skill = PaperExportSkill(workspace)
    invocation = build_skill_invocation(
        skill_spec=skill.skill_spec,
        source_state_ref=manuscript["source_state_ref"],
        plan_node_id="paper-export-node",
        granted_permissions=skill.skill_spec["required_permissions"],
        inputs={
            "manuscript_sha256": manuscript_ref["sha256"],
            "paper_materials_sha256": materials_ref["sha256"],
            "paper_review_sha256": review_ref["sha256"],
        },
        created_at="2026-09-14T00:00:01Z",
    )
    result = skill.execute(invocation)
    pdf = workspace.store.run_dir / "reports" / (
        "paper-" + manuscript_ref["sha256"][:12]
    ) / "paper.pdf"
    assert pdf.is_file() and pdf.stat().st_size > 0
    return workspace, result, pdf.parent


@pytest.fixture
def compiled_paper(tmp_path, monkeypatch):
    import subprocess

    compiler = tmp_path / 'tectonic.exe'
    compiler.touch()

    def compile_fixture(command, **kwargs):
        root = Path(command[command.index('--outdir') + 1])
        (root / 'paper.pdf').write_bytes(b'%PDF-1.7\nfixture\n')
        return subprocess.CompletedProcess(command, 0, stdout='compiled', stderr='')

    monkeypatch.setattr('edara.agent.paper_skills.subprocess.run', compile_fixture)
    workspace, result, root = _compile_paper(tmp_path, monkeypatch, compiler)
    refs = {sha: SimpleNamespace(sha256=sha, object_schema=value['schema_version'])
            for sha, value in workspace.values.items()}
    view = SimpleNamespace(
        references=lambda collection: list(refs.items()),
        reference=lambda collection, sha: refs.get(sha),
        read_object=lambda ref: workspace.values[ref.sha256])
    store = SimpleNamespace(run_dir=workspace.store.run_dir, view=lambda reference: view)
    return store, workspace, result, root


def test_paper_export_delivers_exact_compiled_bytes(compiled_paper, tmp_path):
    store, workspace, result, root = compiled_paper
    destination = tmp_path / 'delivery'
    output = export_accepted_paper(store, destination)
    export = workspace.read_json(result['outputs']['paper_export_sha256'])
    for name, field in {'paper.tex': 'latex_sha256', 'references.bib': 'bib_sha256',
                        'claim-evidence.json': 'manifest_sha256', 'paper.pdf': 'pdf_sha256'}.items():
        data = (destination / name).read_bytes()
        assert data == (root / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == export[field]
    assert output['pdf_sha256'] == export['pdf_sha256']


def test_paper_export_requires_explicit_version_when_fixed_view_has_multiple_exports(compiled_paper, tmp_path):
    store, workspace, result, _ = compiled_paper
    view = store.view(None)
    original_references = view.references
    export_ref = next(ref for _, ref in original_references("research_artifacts")
                      if ref.object_schema == PAPER_EXPORT_SCHEMA)
    alternate_ref = SimpleNamespace(sha256="f" * 64, object_schema=PAPER_EXPORT_SCHEMA)
    workspace.values[alternate_ref.sha256] = workspace.values[export_ref.sha256]
    view.references = lambda collection: (*original_references(collection),
                                           ("historical-version", alternate_ref)) if collection == "research_artifacts" else original_references(collection)
    with pytest.raises(StateStoreError, match="explicitly selected"):
        export_accepted_paper(store, tmp_path / "ambiguous")
    destination = tmp_path / "selected"
    output = export_accepted_paper(store, destination,
                                   export_sha256=export_ref.sha256)
    assert output["paper_export_sha256"] == export_ref.sha256


@pytest.mark.parametrize('name', ['paper.tex', 'references.bib', 'claim-evidence.json', 'paper.pdf'])
def test_paper_export_rejects_tampered_files_before_delivery(compiled_paper, tmp_path, name):
    store, _, _, root = compiled_paper
    path = root / name
    original = path.read_bytes()
    path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    destination = tmp_path / 'delivery'
    with pytest.raises(StateStoreError, match='differs from its committed content'):
        export_accepted_paper(store, destination)
    assert not destination.exists()


def test_paper_export_compiles_pdf_with_tectonic(tmp_path, monkeypatch):
    import os

    compiler = Path(os.environ.get('EDARA_TECTONIC_EXECUTABLE', ''))
    if not compiler.is_file():
        pytest.skip('Tectonic is not configured for this test session.')
    _compile_paper(tmp_path, monkeypatch, compiler)
