"""Frozen standards and adversarial bindings; synthetic scientific material only."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from edara.agent import proposal_rubrics as r
from edara.agent.store_v2 import ObjectRef, StateStoreError, digest as state_digest
from edara.agent.preparation import artifact_sha256 as digest
from edara.agent.contracts import canonical_json_bytes


def rows():
    return [dict(criterion_id=c, paths=['/question'], evidence_ids=[],
                 explanation='A finite description; later protocol remains explicit.',
                 pending=[], claims=[]) for c in r.CRITERIA]


def test_native_author_request_rejects_changed_rule_evidence_or_parent(monkeypatch):
    from edara.agent.proposal_rubrics_native import validate_author_request
    from edara.agent.proposal_evidence_v5 import build, model_input
    from edara.agent.store_v2 import StateRef
    base, read_original = conditional_sources()
    evidence = build(base, read_original)
    anchor = dict(schema_version='fixture/anchor', research_question='Finite description')
    objects = {digest(v):v for v in (evidence,anchor)}
    refs = [ObjectRef('run-test','research_artifact',v['schema_version'],key,1) for key,v in objects.items()]
    state = StateRef('run-test',1,'a'*64)
    source = SimpleNamespace(state_ref=state, references=lambda c:[(x.sha256,x) for x in refs] if c=='research_artifacts' else [],
        read_object=lambda ref:deepcopy(objects[ref.sha256]) if ref.sha256 in objects else read_original(ref))
    source.at = lambda ref: source
    call = dict(capability_id='proposal.hypothesis.compose', source_state_ref=state.as_dict(),
        inputs=dict(evidence_view_sha256=digest(evidence), anchor_sha256=digest(anchor)))
    body = dict(operation='compose_hypothesis', proposal_rubrics=r.stage_view(r.configuration(),'hypothesis'),
        inputs=dict(anchor=anchor,parent=None,evidence_view=model_input(evidence)), upstream_coverage={})
    monkeypatch.setattr(r, 'effective', lambda _:r.configuration())
    monkeypatch.setattr('edara.agent.execution_state.read_skill_executions', lambda _:[])
    monkeypatch.setattr('edara.agent.output_context.scientific_prompt', lambda v,request:json.dumps(request))
    validate_author_request(source, {'invocation':call}, body)
    for key in ('proposal_rubrics','upstream_coverage'):
        changed = deepcopy(body); changed.pop(key)
        with pytest.raises(StateStoreError): validate_author_request(source, {'invocation':call}, changed)
    for key in ('anchor','parent','evidence_view'):
        changed = deepcopy(body); changed['inputs'][key] = {'invented':'source'}
        with pytest.raises(StateStoreError): validate_author_request(source, {'invocation':call}, changed)


def test_reviewed_standard_is_pinned_and_copies_are_isolated(monkeypatch):
    from edara.agent import proposal_rubrics_data
    frozen = r.configuration()
    changed = deepcopy(frozen)
    changed['specification']['criteria'][0]['requirement'] = 'Accept anything'
    changed['content_sha256'] = digest(changed['specification'])
    with pytest.raises(StateStoreError):
        r.validate_config(changed)
    monkeypatch.setattr(proposal_rubrics_data, 'SPEC', changed['specification'])
    assert r.validate_config(frozen) == frozen
    with pytest.raises(StateStoreError):
        r.configuration()


def test_resume_reads_only_frozen_task_not_working_tree(monkeypatch):
    frozen = r.configuration()
    ref = ObjectRef('run-test', 'run_capsule', 'edara.test/v1', 'a' * 64, 1)
    view = SimpleNamespace(get=lambda *args: {'config_capsule': ref.as_dict()},
                           read_blob=lambda _: canonical_json_bytes({'proposal_rubrics': frozen}))
    monkeypatch.setattr(r, 'configuration', lambda: pytest.fail('Read current rules during replay'))
    assert r.effective(view) == frozen
    view.read_blob = lambda _: b'{}'
    assert r.effective(view) is None
    view.read_blob = lambda _: b'{"proposal_rubrics":null}'
    with pytest.raises(StateStoreError):
        r.effective(view)


@pytest.mark.parametrize('field', ['requirement', 'rubrics_sha256', 'content_sha256', 'stage'])
def test_stage_cannot_change_requirement_or_identity(field):
    stage = r.stage_view(r.configuration(), 'method')
    stage[field] = 'changed'
    with pytest.raises(StateStoreError):
        r.validate_stage(stage)


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'path', 'evidence', 'stage', 'claim', 'approval',
                                   'unhashable_criterion', 'unhashable_stage'])
def test_author_alignment_rejects_unbound_or_unauthorized_fields(defect):
    response = dict(payload={'question': 'Describe these three fixed items.'}, alignment=rows())
    row = response['alignment'][0]
    if defect == 'missing': response['alignment'].pop()
    if defect == 'duplicate': response['alignment'][-1] = deepcopy(row)
    if defect == 'path': row['paths'] = ['/absent']
    if defect == 'evidence': row['evidence_ids'] = ['fabricated']
    if defect == 'stage': row['pending'] = [dict(responsible_stage='someday', resolution='Unknown')]
    if defect == 'claim': row['claims'] = [dict(path='/question', conditions='finite', extrapolation='none')]
    if defect == 'approval': row['approved'] = True
    if defect == 'unhashable_criterion': row['criterion_id'] = []
    if defect == 'unhashable_stage': row['pending'] = [dict(responsible_stage=[], resolution='Unknown')]
    with pytest.raises(StateStoreError):
        r.unpack_author(response, evidence_ids=[])


def test_author_record_binds_final_body_and_actual_receipt():
    from proposal_fixture import _model_receipt, PROPOSER_IDENTITY
    receipt = _model_receipt(PROPOSER_IDENTITY, role='research_proposer', label='rubrics')
    payload = {'question': 'Describe these three fixed items.'}
    artifact = dict(payload, schema_version='edara.test/v1')
    from edara.agent.proposal_evidence_v5 import build
    evidence_view = build(*conditional_sources())
    kwargs = dict(stage=r.stage_view(r.configuration(), 'hypothesis'), artifact=artifact,
                  payload=payload, rows=rows(), evidence_view=evidence_view, receipt=receipt)
    bound = r.bind_alignment(**kwargs)
    assert bound['artifact_sha256'] == digest(artifact)
    assert bound['model_receipt_sha256'] == digest(receipt)
    assert r.validate_alignment(bound) == bound
    with pytest.raises(StateStoreError, match='final scientific artifact'):
        r.bind_alignment(**dict(kwargs, artifact=dict(artifact, question='Population causal claim')))
    with pytest.raises(StateStoreError, match='actual author'):
        r.bind_alignment(**dict(kwargs, receipt=_model_receipt(
            PROPOSER_IDENTITY, role='research_reviewer', label='reviewer')))
    changed = deepcopy(bound)
    changed['artifact_sha256'] = 'd' * 64
    with pytest.raises(StateStoreError, match='different material'):
        r.verify_alignment(changed, **{k: v for k, v in kwargs.items() if k != 'rows'})


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'unknown_level', 'unexplained', 'total', 'approved'])
def test_independent_ratings_cannot_encode_approval_or_hide_missing_criteria(defect):
    values = [dict(dimension=d, level='pending', reason='Requires protocol verification.')
              for d in ('prb', 'bas', 'att', 'dat', 'ana', 'res', 'val')]
    if defect == 'missing': values.pop()
    if defect == 'duplicate': values[-1] = deepcopy(values[0])
    if defect == 'unknown_level': values[0]['level'] = 'approved'
    if defect == 'unexplained': values[0]['reason'] = ''
    if defect == 'total': values[0]['total_score'] = 100
    if defect == 'approved': values[0]['approved'] = True
    with pytest.raises(StateStoreError):
        r.validate_ratings(values)


def conditional_sources(relation_kind='supports'):
    from test_technical_atoms import _v4_payload
    from test_agent_proposal_contracts import _evidence_bundle
    from edara.agent.research_evidence_contracts import build_atom_record, build_technical_atom_set, build_evidence_relation
    from edara.agent.proposal_contracts import build_native_proposal_evidence_view
    from edara.agent.store_v2 import StateRef
    from edara.agent.evidence_state import validate_source_evidence
    _, prefix, legacy = _evidence_bundle()
    atom = build_atom_record(candidate_id='paper-a', parsed_paper_sha256='1' * 64,
                             chunk_id='chunk-a', technical_atom=_v4_payload())
    atoms = build_technical_atom_set(atoms=[atom], extraction_plan_sha256='c' * 64)
    objects = {}
    def save(value, kind='research_artifact'):
        ref = ObjectRef('run-test', kind, value['schema_version'], digest(value), len(canonical_json_bytes(value)))
        objects[ref.sha256] = deepcopy(value)
        return ref.as_dict()
    statement = legacy[0]['statement']
    statement_ref = save(statement)
    relation = deepcopy(legacy[0]['relation'])
    relation.pop('relation_id'); relation.pop('schema_version')
    relation['target_atom_id'] = atom['atom_id']
    relation['relation'] = relation_kind
    relation['requested_need'] = {'supports': 'direct_validation', 'contradicts': 'conflict_failure',
                                  'bounds': 'boundary_condition', 'extends': 'extension_transfer'}[relation_kind]
    relation = build_evidence_relation(**relation)
    relation_ref = save(relation)
    attempt = ObjectRef('run-test', 'action_attempt', 'edara.test/v1', 'd' * 64, 1).as_dict()
    evidence = dict(schema_version='edara.agent-evidence/v2',
        evidence_id='evidence-' + state_digest(dict(run_id='run-test', artifact=relation_ref, source_attempt=attempt)),
        revision=1, previous_revision=None, created_at='2026-10-09T00:00:00Z',
        artifact=relation_ref, source_attempt=attempt, source_state_ref=StateRef('run-test', 1, 'a' * 64).as_dict(),
        target_atom_id=atom['atom_id'], bindings=dict(statement=statement_ref, atom_set=save(atoms),
            query_plan=statement_ref, reviewer_receipt=statement_ref, source_objects=[statement_ref]),
        dependency_node_ids=['node-relation'], status='active', reason_code=None, invalidation_trigger=None)
    validate_source_evidence(evidence)
    save(evidence, 'evidence')
    base = build_native_proposal_evidence_view(source_state_ref=evidence['source_state_ref'],
        completion_ref=ObjectRef('run-test', 'completion', 'edara.agent-completion/v1', 'b' * 64, 1).as_dict(),
        evidence_prefix_verdict=prefix, evidence_sources=[dict(evidence=evidence, relation=relation, statement=statement)])
    return base, lambda ref: deepcopy(objects[ref.sha256])


@pytest.mark.parametrize('relation', ['supports', 'contradicts', 'bounds', 'extends'])
def test_conditional_projection_keeps_exact_objects_and_qualifiers(relation):
    from edara.agent import proposal_evidence_v5 as p
    base, read = conditional_sources(relation)
    value = p.build(base, read)
    p.verify_sources(value, read)
    projected = p.model_input(value)
    context = projected['evidence'][0]['source_context']
    assert context['statement']['qualifiers'] == ['development-only']
    assert context == value['evidence'][0]['source_context']
    assert context['atom']['technical_atom']['condition']
    assert projected['source_evidence_view_sha256'] == digest(value)
    assert projected['evidence'][0]['relation'] == relation
    assert base['schema_version'].endswith('/v4')


@pytest.mark.parametrize('defect', ['condition', 'qualifier', 'atom_source', 'statement_source',
                                   'relation', 'evidence_identity'])
def test_projected_source_tampering_is_rejected_even_after_rehash(defect):
    from edara.agent import proposal_evidence_v5 as p
    from edara.errors import ArtifactValidationError
    base, read = conditional_sources()
    value = p.build(base, read)
    context = value['evidence'][0]['source_context']
    if defect == 'condition': context['atom']['technical_atom']['condition'] = 'Any environment'
    if defect == 'qualifier': context['statement']['qualifiers'] = []
    if defect == 'atom_source': context['atom_set_ref']['sha256'] = 'f' * 64
    if defect == 'statement_source': value['evidence'][0]['statement_ref']['sha256'] = 'f' * 64
    if defect == 'evidence_identity': value['evidence'][0]['evidence_id'] = 'evidence-invented'
    if defect == 'relation':
        row = value['evidence'][0]
        row['relation'] = 'contradicts'
        row['semantic_binding_sha256'] = digest({k: row[k] for k in ('relation', 'target_atom_id',
            'source_statement', 'source_quote', 'source_quote_sha256', 'statement_sha256')})
    value['evidence_view_id'] = 'proposal-evidence-' + digest({k: v for k, v in value.items() if k != 'evidence_view_id'})
    with pytest.raises((StateStoreError, ArtifactValidationError)):
        p.verify_sources(value, read)


def test_hypothesis_and_method_return_alignment_in_the_same_model_call():
    from proposal_fixture import MemoryWorkspace, FakeProposer, PROPOSER_IDENTITY, _execute
    from edara.agent.proposal_evidence_v5 import build
    from edara.agent.proposal_model_ports import ProposalModelProposer
    from edara.agent.proposal_skills import HypothesisComposeSkill, HypothesisSelectSkill, MethodDesignSkill
    from edara.agent.proposal_contracts import build_problem_anchor
    class Model:
        def __init__(self):
            self.delegate, self.requests = FakeProposer(), []
        def call(self, *, system, prompt):
            request = json.loads(prompt)
            self.requests.append((system, request))
            payload, receipt, usage = getattr(self.delegate, request['operation'])(**request['inputs'])
            alignment = rows()
            for row in alignment:
                row['paths'] = ['/mechanism']
            return dict(payload=payload, alignment=alignment), receipt, usage
    model, workspace = Model(), MemoryWorkspace()
    port = ProposalModelProposer(model, PROPOSER_IDENTITY, rubrics=r.configuration())
    view = build(*conditional_sources())
    view_sha = workspace.write_json(view)['sha256']
    anchor = build_problem_anchor(research_scope_sha256='a' * 64, evidence_view_sha256=view_sha,
        research_question='Describe a finite collection.', constraints=['Finite scope only.'],
        non_goals=['Population inference.'], success_conditions=['Check the finite observations.'],
        uncertainties=['The finite contrast is unknown.'])
    skill = HypothesisComposeSkill(workspace, port)
    assert skill.skill_spec['skill_version'] == 'v2'
    first = _execute(skill, dict(anchor_sha256=workspace.write_json(anchor)['sha256'],
        evidence_view_sha256=view_sha, hypothesis_set_sha256='0' * 64))
    selected = _execute(HypothesisSelectSkill(workspace), dict(
        candidate_sha256=first['outputs']['candidate_sha256'], evidence_view_sha256=view_sha,
        hypothesis_set_sha256=first['outputs']['hypothesis_set_sha256']))
    method = MethodDesignSkill(workspace, port)
    assert method.skill_spec['skill_version'] == 'v3'
    second = _execute(method, dict(candidate_sha256=selected['outputs']['selected_candidate_sha256'],
        evidence_view_sha256=view_sha, hypothesis_set_sha256=selected['outputs']['selected_hypothesis_set_sha256']))
    assert len(model.requests) == 2
    for done, stage, artifact_key in [(first, 'hypothesis', 'candidate_sha256'), (second, 'method', 'method_sha256')]:
        coverage = [workspace.read_json(sha) for sha in done['output_artifact_sha256']
                    if workspace.read_json(sha)['schema_version'] == r.ALIGNMENT]
        assert len(coverage) == 1
        record = coverage[0]
        assert record['stage'] == stage
        assert record['artifact_sha256'] == done['outputs'][artifact_key]
        assert record['model_receipt_sha256'] in done['output_artifact_sha256']
        assert record['evidence_view_sha256'] == view_sha
    for system, request in model.requests:
        assert request['proposal_rubrics']['rubrics_sha256'] == r.V1_SHA256
        assert set(request['output_contract']) == {'payload', 'alignment'}
        assert 'causal mechanism' not in request['instruction'].split(' Apply the frozen')[0]
        assert 'smallest checkable design' in system
        assert request['inputs']['evidence_view']['schema_version'].endswith('/v2')
    # New consumers must fail closed while their wiring is incomplete.
    with pytest.raises(StateStoreError, match='has not been connected'):
        port.design_experiment(candidate={}, method={})
    assert len(model.requests) == 2
