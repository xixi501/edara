from copy import deepcopy
from types import SimpleNamespace
import pytest

from edara.agent import proposal_capability_routing as routing
from edara.agent.parameterized_planning import catalogue, bind_selection
from edara.agent.proposal_contracts import build_proposal_issue_from_finding, build_proposal_issue_ledger
from edara.agent.proposal_skills import DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY
from proposal_fixture import PROPOSER_IDENTITY, REVIEWER_IDENTITY


@pytest.fixture(autouse=True)
def legacy_lightweight_context(monkeypatch):
    from edara.agent import experiment_commitment
    original = experiment_commitment.enabled
    monkeypatch.setattr(experiment_commitment, 'enabled',
        lambda view: original(view) if hasattr(view, 'state_ref') else False)
    from edara.agent import research_work_policy
    policy = research_work_policy.effective
    monkeypatch.setattr(research_work_policy, 'effective',
        lambda view, invocation=None: policy(view, invocation) if hasattr(view, 'state_ref') else None)


def plan_node(name, capability, dependencies=()):
    return dict(node_id=name, capability_id=capability, dependencies=list(dependencies), state='verified')


@pytest.mark.parametrize('existing_design', [False, True])
def test_supplemental_search_cannot_admit_using_old_coverage(existing_design):
    from edara.agent.research_kernel import ResearchEvidenceAgentKernel
    from edara.agent.research_evidence_skills import EVIDENCE_COVERAGE_CAPABILITY, QUERY_PLAN_CAPABILITY
    nodes = [plan_node('old-coverage', EVIDENCE_COVERAGE_CAPABILITY),
             plan_node('node-human-supplement-query', QUERY_PLAN_CAPABILITY)]
    if existing_design:
        nodes.append(plan_node('old-design', DESIGN_REVIEW_CAPABILITY, ['old-coverage']))
    kernel = ResearchEvidenceAgentKernel(SimpleNamespace(store=SimpleNamespace(source_manifest={'package_sources':{}})))
    assert kernel._evidence_admission(dict(nodes=nodes)) is None


def execution(name, capability, outputs, inputs=None):
    inputs = inputs or {}
    return dict(skill_invocation=dict(invocation_id=name, plan_node_id=name, capability_id=capability, inputs=inputs),
                skill_spec=dict(input_schema={k:'sha256' for k in inputs if k.endswith('_sha256')}),
                skill_result=dict(status='completed', outputs=outputs,
                    output_artifact_sha256=[v for k,v in outputs.items() if k.endswith('_sha256')]))


def test_joint_review_alternatives_are_materials_until_one_is_selected(monkeypatch):
    issues = [build_proposal_issue_from_finding(dict(rule_id=rule, evidence_ids=[], message='A local design defect.'),
              candidate_sha256='a' * 64)
              for rule in ('method_error', 'experiment_unidentifiable')]
    ledger = build_proposal_issue_ledger(candidate_sha256='a' * 64, review_sha256='b' * 64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='c' * 64, issues=issues)
    plan = dict(nodes=[plan_node('review', DESIGN_REVIEW_CAPABILITY)])
    context = SimpleNamespace(plan=plan, store=SimpleNamespace(view=SimpleNamespace(get=lambda *_: None, references=lambda *_: ())),
                              task_root={'allowed_capabilities':[DESIGN_REVISE_CAPABILITY]})
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator.joint_review = True
    coordinator.workspace = SimpleNamespace(read_json=lambda _: ledger)
    monkeypatch.setattr(routing, 'execution_history', lambda _: [execution('review', DESIGN_REVIEW_CAPABILITY,
        {'ledger_sha256':'d' * 64})])
    before = deepcopy(plan)
    options = coordinator.joint_review_choices(context)
    actions, materials = catalogue(options)
    assert plan == before
    assert len(actions) == 1 and len(materials) == 2
    method = next(m for m in materials if 'revise-method-' in m['binding']['material_ids'][0])
    node, _ = bind_selection(dict(materials=materials), actions[0], [method['material_id']])
    assert node['dependencies'] == ['review']
    assert node['node_id'].startswith('node-proposal-revise-method-')
    assert node['state'] == 'pending'


def test_experiment_revision_preserves_method_and_unrelated_branch():
    nodes = [plan_node('anchor', routing.PROBLEM_ANCHOR_CAPABILITY),
             plan_node('method', routing.METHOD_DESIGN_CAPABILITY, ['anchor']),
             plan_node('experiment', routing.EXPERIMENT_DESIGN_CAPABILITY, ['method']),
             plan_node('unrelated', routing.EXPERIMENT_DESIGN_CAPABILITY, ['method']),
             plan_node('review', DESIGN_REVIEW_CAPABILITY, ['experiment']),
             plan_node('revise', DESIGN_REVISE_CAPABILITY, ['review'])]
    source = execution('review', DESIGN_REVIEW_CAPABILITY, {},
        dict(candidate_sha256='a' * 64, method_sha256='b' * 64, experiment_plan_sha256='c' * 64))
    history = [source, execution('method', routing.METHOD_DESIGN_CAPABILITY, {'method_sha256':'b' * 64}),
        execution('experiment', routing.EXPERIMENT_DESIGN_CAPABILITY, {'experiment_plan_sha256':'c' * 64}),
        execution('unrelated', routing.EXPERIMENT_DESIGN_CAPABILITY, {'experiment_plan_sha256':'d' * 64})]
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator.joint_review = True
    coordinator._validate_context = lambda _: None
    coordinator.dependency_execution = lambda **_: source
    coordinator.execution_by_node = lambda *_: {e['skill_invocation']['plan_node_id']: e for e in history}
    context = SimpleNamespace(plan=dict(nodes=nodes), store=SimpleNamespace(view=None))
    reduction = coordinator.revision_reduction(context, node_id='revise', attempt_sha256='e' * 64,
                                               namespaces={'experiment'})
    assert set(reduction.invalidation_candidates) == {'experiment', 'review', 'revise'}
    assert reduction.continuations[0]['capability_id'] == DESIGN_REVIEW_CAPABILITY


def test_joint_pack_has_no_standalone_hypothesis_review_or_adjudication():
    from edara.agent.proposal_skills import ProposalDesignCapabilityPack
    from proposal_fixture import MemoryWorkspace, FakeProposer, FakeReviewer
    skills = ProposalDesignCapabilityPack(MemoryWorkspace(), FakeProposer(), FakeReviewer()).skills()
    capabilities = {skill.skill_spec['capability_id'] for skill in skills}
    assert 'proposal.hypothesis.review' not in capabilities
    assert 'proposal.adjudicate' not in capabilities
    assert DESIGN_REVIEW_CAPABILITY in capabilities


def test_scientific_paper_rejection_offers_bound_design_review(monkeypatch):
    source = execution('paper-review', routing.PAPER_REVIEW_CAPABILITY,
        dict(paper_review_sha256='a' * 64, accepted=False, requires_research_revision=True))
    issues = [dict(kind='scientific_revision', message='The primary comparison omits missing observations.',
                   claim_id='claim-1', evidence_sha256='b' * 64)]
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator.workspace = SimpleNamespace(read_json=lambda _: dict(verdict='rejected', issues=issues))
    monkeypatch.setattr(routing, 'execution_history', lambda _: [source])
    context = SimpleNamespace(store=SimpleNamespace(view=SimpleNamespace(get=lambda *_: None, references=lambda *_: ())),
        plan=dict(nodes=[plan_node('paper-review', routing.PAPER_REVIEW_CAPABILITY)]),
        task_root=dict(allowed_capabilities=[DESIGN_REVIEW_CAPABILITY]))
    options = coordinator.progression_choices(context)
    assert len(options) == 1 and options[0]['capability_id'] == DESIGN_REVIEW_CAPABILITY
    assert issues[0]['message'] in options[0]['description']
    assert 'a' * 64 in options[0]['description']
    assert len(context.plan['nodes']) == 1


def test_rejected_analysis_result_returns_to_design():
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    source = execution('result-review', routing.RESULT_REVIEW,
                       dict(result_review_sha256='a' * 64, scientifically_valid=False))
    context = SimpleNamespace(store=SimpleNamespace(view=SimpleNamespace(get=lambda *_:None)))
    candidates = coordinator.successors(context, source)
    assert candidates[0]['capability_id'] == DESIGN_REVIEW_CAPABILITY
    assert candidates[0]['dependencies'] == ['result-review']


def test_scientific_refusal_limit_is_bound_to_operation_and_design(monkeypatch):
    inputs = dict(candidate_sha256='a' * 64, evidence_view_sha256='b' * 64,
        method_sha256='c' * 64, experiment_plan_sha256='d' * 64,
        research_review_sha256=routing.ZERO_SHA256)
    history = [execution(str(index), DESIGN_REVIEW_CAPABILITY, {'accepted':False},
        {**inputs, 'research_review_sha256':format(index, '064x')}) for index in range(3)]
    monkeypatch.setattr(routing, 'execution_history', lambda _:history)
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator.prepare_invocation = lambda *_:dict(inputs)
    context = SimpleNamespace(store=SimpleNamespace(view=None))
    node = plan_node('review', DESIGN_REVIEW_CAPABILITY)
    assert coordinator.scientific_rejection_exhausted(context, node)
    for field in ('experiment_plan_sha256', 'evidence_view_sha256'):
        assert not coordinator.scientific_rejection_exhausted(context, node,
            inputs={**inputs, field:'e' * 64})
    assert not coordinator.scientific_rejection_exhausted(context,
        plan_node('result', routing.RESULT_REVIEW), inputs=inputs)
    history.append(execution('accepted', DESIGN_REVIEW_CAPABILITY, {'accepted':True}, inputs))
    history.append(execution('one-refusal', DESIGN_REVIEW_CAPABILITY, {'accepted':False}, inputs))
    assert not coordinator.scientific_rejection_exhausted(context, node)


def test_writing_rejection_does_not_exhaust_scientific_review(monkeypatch):
    inputs = dict(manuscript_sha256='a' * 64, paper_materials_sha256='b' * 64)
    history = [execution(str(index), routing.PAPER_REVIEW_CAPABILITY,
        dict(accepted=False, requires_research_revision=False), inputs) for index in range(4)]
    monkeypatch.setattr(routing, 'execution_history', lambda _:history)
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    context = SimpleNamespace(store=SimpleNamespace(view=None))
    node = plan_node('paper-review', routing.PAPER_REVIEW_CAPABILITY)
    assert not coordinator.scientific_rejection_exhausted(context, node, inputs=inputs)
    for entry in history[:3]:
        entry['skill_result']['outputs']['requires_research_revision'] = True
    assert coordinator.scientific_rejection_exhausted(context, node, inputs=inputs)


def test_exhausted_review_preserves_local_revision_choices(monkeypatch):
    issue = build_proposal_issue_from_finding(dict(rule_id='experiment_unidentifiable',
        evidence_ids=[], message='The uncertainty calculation needs revision.'), candidate_sha256='a' * 64)
    ledger = build_proposal_issue_ledger(candidate_sha256='a' * 64, review_sha256='b' * 64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='c' * 64, issues=[issue])
    inputs = dict(candidate_sha256='a' * 64, evidence_view_sha256='b' * 64,
                  method_sha256='c' * 64, experiment_plan_sha256='d' * 64)
    history = [execution('review-' + str(index), DESIGN_REVIEW_CAPABILITY,
        dict(accepted=False, ledger_sha256='e' * 64), inputs) for index in range(3)]
    nodes = [plan_node(entry['skill_invocation']['plan_node_id'], DESIGN_REVIEW_CAPABILITY)
             for entry in history]
    nodes.append({**plan_node('ready-review', DESIGN_REVIEW_CAPABILITY), 'state':'ready'})
    context = SimpleNamespace(store=SimpleNamespace(view=SimpleNamespace(get=lambda *_: None, reference=lambda *_:None, references=lambda *_: ())), plan=dict(nodes=nodes),
        task_root=dict(allowed_capabilities=[DESIGN_REVIEW_CAPABILITY, DESIGN_REVISE_CAPABILITY]))
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator._validate_context = lambda _:None
    coordinator.prepare_invocation = lambda *_:dict(inputs)
    coordinator.workspace = SimpleNamespace(read_json=lambda _:ledger)
    monkeypatch.setattr(routing, 'execution_history', lambda _:history)
    before = deepcopy(context.plan)
    assert coordinator.prepare_actions(context) == []
    choices = coordinator.joint_review_choices(context)
    assert len(choices) == 1 and choices[0]['capability_id'] == DESIGN_REVISE_CAPABILITY
    assert context.plan == before


def analysis_revision_context(monkeypatch, *, changed=None, paper=False):
    from edara.agent.api_analysis import REVIEW_SCHEMA
    from edara.agent.exploration_design import revise_linked_design
    from edara.agent.paper_phase import PAPER_REVIEW_SCHEMA
    from edara.agent.proposal_contracts import build_complete_experiment_plan, compile_complete_execution_card
    from proposal_fixture import MemoryWorkspace, _joint_base_artifacts, _complete_experiment_payload
    from test_api_analysis import plan as analysis_plan
    from test_subject_api import _collection_plan

    workspace = MemoryWorkspace()
    artifacts = _joint_base_artifacts(workspace)
    subject = _collection_plan()
    fields = {**_complete_experiment_payload(), 'execution_target':'subject_api',
        'subject_api':subject, 'analysis_plan':analysis_plan(), 'repetitions':subject['repetitions'],
        'metrics':subject['metrics'], 'measurements':[dict(metric='risk_score', definition='Observed judgment.',
            inputs=['raw responses'], aggregation='Reviewed analysis.', interpretation='Pending review.')]}
    experiment = build_complete_experiment_plan(candidate_sha256=artifacts['candidate_sha'],
        method_sha256=artifacts['method_sha'], **fields)
    workspace.write_json(experiment)
    old_card = compile_complete_execution_card(candidate_sha256=artifacts['candidate_sha'],
        method_sha256=artifacts['method_sha'], evidence_view_sha256=artifacts['view_sha'],
        experiment_plan=experiment)
    card_sha = workspace.write_json(old_card)['sha256']
    collection_sha = workspace.write_json({'execution_card_sha256':card_sha})['sha256']
    binding = dict(execution_card_sha256=card_sha, collection_sha256=collection_sha)
    if paper:
        materials_sha = workspace.write_json(dict(bindings=binding))['sha256']
        refusal = dict(schema_version=PAPER_REVIEW_SCHEMA, materials_sha256=materials_sha)
    else:
        refusal = dict(schema_version=REVIEW_SCHEMA, **binding)
    refusal_sha = workspace.write_json(refusal)['sha256']
    issue = build_proposal_issue_from_finding(dict(rule_id='experiment_unidentifiable', evidence_ids=[],
        message='Revise the frozen uncertainty method.'), candidate_sha256=artifacts['candidate_sha'])
    ledger = build_proposal_issue_ledger(candidate_sha256=artifacts['candidate_sha'], review_sha256='b' * 64,
        proposer_identity=PROPOSER_IDENTITY, reviewer_identity=REVIEWER_IDENTITY,
        reviewer_receipt_sha256='c' * 64, issues=[issue])
    revised_analysis = {**analysis_plan(), 'uncertainty':'Revised after collection: report the observed mean only.'}
    replacement = {'analysis_plan':revised_analysis}
    if changed == 'prompt':
        replacement['subject_api'] = deepcopy(subject)
        replacement['subject_api']['items'][0]['prompt'] = 'Estimate a different case.'
    elif changed == 'repetitions':
        replacement['repetitions'] = 2
    elif changed == 'claim':
        replacement['claim'] = 'A narrower scientific claim.'
    revision, revised = revise_linked_design(candidate=artifacts['candidate'], method=artifacts['method'],
        experiment=experiment, issues=[issue], payload=dict(hypothesis=None, method=None,
            experiment=replacement, responses=[dict(issue_id=issue['issue_id'], response='Updated the plan.')],
            reason='Revise the uncertainty method.'))
    outputs = [workspace.write_json(value) for value in [*revised.values(), ledger, revision]]
    attempt = dict(action_type=DESIGN_REVISE_CAPABILITY, plan_node_id='revise', output_artifacts=outputs)
    attempt_sha = routing.canonical_sha256(attempt)
    revision_node = routing.REVISION_CONTINUATION_PREFIX + attempt_sha
    revised_card = compile_complete_execution_card(candidate_sha256=artifacts['candidate_sha'],
        method_sha256=artifacts['method_sha'], evidence_view_sha256=artifacts['view_sha'],
        experiment_plan=revised['experiment'])
    revised_card_sha = workspace.write_json(revised_card)['sha256']
    nodes = [plan_node('old-review', DESIGN_REVIEW_CAPABILITY),
        plan_node('revise', DESIGN_REVISE_CAPABILITY, ['old-review']),
        plan_node(revision_node, DESIGN_REVIEW_CAPABILITY),
        plan_node('card', routing.EXECUTION_CARD_CAPABILITY, [revision_node])]
    for node in nodes[:2]:
        node['state'] = 'invalidated'
    card_execution = execution('card', routing.EXECUTION_CARD_CAPABILITY,
                               dict(execution_card_sha256=revised_card_sha))
    history = [execution('old-review', DESIGN_REVIEW_CAPABILITY, {},
                        dict(research_review_sha256=refusal_sha)), card_execution]
    monkeypatch.setattr(routing, 'execution_history', lambda _:history)
    from edara.agent import run_control
    monkeypatch.setattr(run_control, 'control_config', lambda _:dict(target='paper'))
    context = SimpleNamespace(store=SimpleNamespace(view=object()), plan=dict(nodes=nodes),
        head=dict(records=dict(action_attempts=[dict(sha256=attempt_sha)])))
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator.workspace = workspace
    coordinator.state = SimpleNamespace(read_object=lambda *_args, **_kwargs:attempt)
    coordinator._validate_context = lambda _:None
    return coordinator, context, card_execution, binding, history, revised_card


@pytest.mark.parametrize('paper', [False, True])
def test_analysis_only_revision_reuses_original_collection(monkeypatch, paper):
    coordinator, context, card, original, _, revised_card = analysis_revision_context(monkeypatch, paper=paper)
    choice = coordinator.successors(context, card)[0]
    assert choice['capability_id'] == routing.PRIMARY_GENERATE
    inputs = coordinator.prepare_invocation(context, choice)
    assert inputs == dict(execution_card_sha256=card['skill_result']['outputs']['execution_card_sha256'],
        collection_sha256=original['collection_sha256'],
        analysis_plan_sha256=routing.canonical_sha256(revised_card['analysis_plan']),
        revision_feedback_sha256=routing.ZERO_SHA256)
    assert inputs['execution_card_sha256'] != original['execution_card_sha256']
    assert coordinator.reduce_execution(context, card).observations == (revised_card['analysis_plan'],)


@pytest.mark.parametrize('changed', ['prompt', 'repetitions', 'claim'])
def test_other_experiment_changes_require_new_collection(monkeypatch, changed):
    coordinator, context, card, _, _, _ = analysis_revision_context(monkeypatch, changed=changed)
    assert coordinator.reusable_collection(context, card) is None
    assert coordinator.successors(context, card)[0]['capability_id'] == routing.SUBJECT_API_CAPABILITY


def test_analysis_revision_requires_exact_scientific_refusal_lineage(monkeypatch):
    from edara.errors import ArtifactValidationError
    coordinator, context, card, original, history, _ = analysis_revision_context(monkeypatch)
    source = history[0]['skill_invocation']['inputs']
    refusal_sha = source['research_review_sha256']
    source['research_review_sha256'] = routing.ZERO_SHA256
    assert coordinator.reusable_collection(context, card) is None
    source['research_review_sha256'] = refusal_sha
    coordinator.workspace.values[original['execution_card_sha256']]['experiment_plan_sha256'] = 'f' * 64
    with pytest.raises(ArtifactValidationError, match='refused experiment'):
        coordinator.reusable_collection(context, card)


@pytest.mark.parametrize('capability,parent_capability,feedback_key', [
    (routing.PRIMARY_GENERATE, routing.SUBJECT_API_CAPABILITY, None),
    (routing.INDEPENDENT_GENERATE, routing.PRIMARY_RUN, None),
    (routing.PRIMARY_GENERATE, routing.PRIMARY_REVIEW, 'primary_code_review_sha256'),
    (routing.PRIMARY_GENERATE, routing.PRIMARY_RUN, 'primary_execution_sha256'),
    (routing.INDEPENDENT_GENERATE, routing.INDEPENDENT_REVIEW, 'independent_code_review_sha256'),
    (routing.INDEPENDENT_GENERATE, routing.INDEPENDENT_RUN, 'independent_execution_sha256'),
    (routing.PRIMARY_GENERATE, routing.VERIFY, 'verification_sha256'),
])
def test_analysis_retry_binds_only_direct_failure(capability, parent_capability, feedback_key):
    collection_outputs = {key:format(index, '064x') for index,key in enumerate(routing.BASE, 1)}
    collection = execution('collection', routing.SUBJECT_API_CAPABILITY, collection_outputs)
    parent = (collection if parent_capability == routing.SUBJECT_API_CAPABILITY else
              execution('parent', parent_capability, {feedback_key or 'primary_execution_sha256':'a' * 64}))
    old_failure = execution('old-failure', routing.PRIMARY_REVIEW, {'primary_code_review_sha256':'b' * 64})
    parent_id = parent['skill_invocation']['plan_node_id']
    node = plan_node('generate', capability, [parent_id])
    nodes = [plan_node('collection', routing.SUBJECT_API_CAPABILITY),
             plan_node('old-failure', routing.PRIMARY_REVIEW, ['collection']), node]
    if parent_id != 'collection':
        nodes.append(plan_node(parent_id, parent_capability, ['collection']))
    coordinator = object.__new__(routing.ProposalDesignCoordinator)
    coordinator._validate_context = lambda _: None
    coordinator.execution_by_node = lambda *_: {
        item['skill_invocation']['plan_node_id']:item for item in (collection, old_failure, parent)}
    context = SimpleNamespace(plan=dict(nodes=nodes), store=SimpleNamespace(view=None))
    inputs = coordinator.prepare_invocation(context, node)
    assert inputs == {**collection_outputs,
                      'revision_feedback_sha256':routing.ZERO_SHA256 if feedback_key is None else 'a' * 64}


@pytest.mark.parametrize('source_capability', [routing.RESULT_REVIEW, routing.PAPER_REVIEW_CAPABILITY])
def test_joint_reviewer_receives_original_scientific_refusal(monkeypatch, source_capability):
    from edara.agent import native_proposal_state as native
    from edara.agent import execution_state
    from edara.agent.proposal_model_ports import ProposalModelReviewer
    from edara.agent.store_v2 import ObjectRef
    from test_agent_proposal_model_ports import setup_ports

    keys = (('analysis_plan', 'primary_execution', 'verification')
            if source_capability == routing.RESULT_REVIEW else ('manuscript', 'materials'))
    rejected_materials = {key:{'bound_material':key, 'result':'missing observations'} for key in keys}
    objects = {format(index, '064x'):value for index,value in enumerate(rejected_materials.values(), 1)}
    review = dict(issues=['The primary comparison omits missing observations.'],
                  scientifically_valid=False, conclusions=['The data do not support the proposed conclusion.'],
                  **{key + '_sha256':format(index, '064x') for index,key in enumerate(keys, 1)})
    objects['a' * 64] = review
    refs = {sha:ObjectRef('run', 'research_artifact', 'fixture/v1', sha, 1) for sha in objects}
    output_key = ('result_review_sha256' if source_capability == routing.RESULT_REVIEW else 'paper_review_sha256')
    source = execution('refusal', source_capability, {output_key:'a' * 64})
    plan = dict(nodes=[plan_node('refusal', source_capability),
                      plan_node('joint-review', DESIGN_REVIEW_CAPABILITY, ['refusal'])])
    prepared = dict(invocation=dict(capability_id=DESIGN_REVIEW_CAPABILITY, plan_node_id='joint-review'))
    view = SimpleNamespace(get=lambda *_:prepared, reference=lambda _,sha:refs.get(sha),
                           read_object=lambda ref:objects[ref.sha256])
    monkeypatch.setattr(native, 'read_plan', lambda _:plan)
    monkeypatch.setattr(execution_state, 'read_skill_executions', lambda _:[source])
    _, artifacts, _, template = setup_ports()
    reviewer = ProposalModelReviewer(template.model, template.identity,
        review_history=lambda:native.proposal_review_history(view, 'invocation'))
    reviewer.review_design(candidate=artifacts['candidate'], method=artifacts['method'],
                           experiment=artifacts['experiment'], evidence_view=artifacts['view'])
    history = reviewer.model.calls[-1][1]['review_history']
    assert history[0]['source_review'] == review
    assert history[0]['review_ref'] == refs['a' * 64].as_dict()
    assert {key:item['value'] for key,item in history[0]['materials'].items()} == rejected_materials


def test_proposal_supplemental_search_ignores_historical_shortlist():
    from edara.agent.discovery_planning import active_discovery, proposal_recovery_nodes
    from edara.agent.research_evidence_skills import (QUERY_PLAN_CAPABILITY,
        SHORTLIST_VERIFY_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY)
    root = routing.REQUEST_EVIDENCE_PREFIX + 'a' * 64
    retired = plan_node('old-proposal', routing.PROBLEM_ANCHOR_CAPABILITY)
    retired['state'] = 'invalidated'
    plan = dict(nodes=[plan_node('old-shortlist', SHORTLIST_VERIFY_CAPABILITY), retired,
                      plan_node(root, QUERY_PLAN_CAPABILITY)])
    assert active_discovery(plan)
    plan['nodes'].append(plan_node('new-shortlist', SHORTLIST_VERIFY_CAPABILITY, [root]))
    assert not active_discovery(plan)
    assert proposal_recovery_nodes(plan) == {root, 'new-shortlist'}
    revised = 'node-evidence-supplement-query-revision'
    plan['nodes'].append(plan_node(revised, QUERY_PLAN_CAPABILITY, [root]))
    assert active_discovery(plan)
    assert proposal_recovery_nodes(plan) == {revised}
    plan['nodes'].append(plan_node('supplement-coverage', EVIDENCE_COVERAGE_CAPABILITY, [revised]))
    assert not active_discovery(plan)


def test_native_policy_selects_only_one_joint_review_revision(tmp_path):
    import native_proposal_fixture as fixture
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.plan_state import read_plan
    from edara.agent.turn_state import pending_turn
    from test_agent_native_proposal import advance_to as advance
    with fixture.open_store(tmp_path, create=True) as store:
        loop, policy, transports = fixture.setup(store, initialize=True, joint_review=True)
        reviewer = transports[1].delegate
        reviewer.design_findings = [dict(rule_id='experiment_unidentifiable', evidence_ids=[],
                                        message='The uncertainty interpretation must be explicit.')]

        def revise_linked(**kwargs):
            reviewer.design_findings = []
            return (dict(hypothesis=None, method=None,
                         experiment=dict(inconclusive_interpretation='A confidence interval crossing zero is inconclusive.'),
                         responses=[dict(issue_id=issue['issue_id'], response='Defined the uncertainty boundary.')
                                    for issue in kwargs['issues']],
                         reason='Clarify the planned uncertainty interpretation.'), None, dict(input_tokens=0, output_tokens=0))

        transports[0].delegate.revise_linked_design = revise_linked
        advance(loop, policy, DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=fixture.NOW, policy_model=policy)
        before = read_plan(store.view())
        assert not any(node['capability_id'] == DESIGN_REVISE_CAPABILITY for node in before['nodes'])
        turn = loop.select_next(created_at=fixture.NOW, policy_model=policy)
        assert turn['selected_action']['action_type'] == 'propose_plan_delta'
        assert turn['selected_action']['capability_id'] == DESIGN_REVISE_CAPABILITY
        assert read_plan(store.view()) == before
        loop.step(created_at=fixture.NOW, policy_model=policy)
        advance(loop, policy, DESIGN_REVISE_CAPABILITY)
        loop.step(created_at=fixture.NOW, policy_model=policy)
        assert pending_turn(store.view()) is None
        assert loop.status()['status'] == 'running'
        history = read_skill_executions(store.view())
        revisions = [entry for entry in history
                     if entry['skill_invocation']['capability_id'] == DESIGN_REVISE_CAPABILITY]
        assert len(revisions) == 1 and revisions[0]['skill_result']['status'] == 'completed'
        method = next(node for node in read_plan(store.view())['nodes']
                      if node['capability_id'] == routing.METHOD_DESIGN_CAPABILITY)
        assert method['state'] == 'verified'
        advance(loop, policy, DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=fixture.NOW, policy_model=policy)
        assert reviewer.design_calls == 2
        assert all(entry['skill_invocation']['capability_id'] != 'proposal.adjudicate'
                   for entry in read_skill_executions(store.view()))
        store.verify()


@pytest.mark.parametrize('recovery_prefix', [routing.REOPEN_SEARCH_PREFIX, routing.REQUEST_EVIDENCE_PREFIX])
def test_native_policy_supplements_joint_design_and_reenters_proposal(tmp_path, recovery_prefix):
    import native_proposal_fixture as fixture
    from edara.agent.execution_state import read_skill_executions
    from edara.agent.plan_state import read_plan
    from edara.agent.proposal_skills import EVIDENCE_BIND_CAPABILITY
    from test_agent_native_proposal import advance_to as advance
    with fixture.open_store(tmp_path, create=True) as store:
        loop, policy, transports = fixture.setup(store, initialize=True, joint_review=True)
        advance(loop, policy, DESIGN_REVIEW_CAPABILITY)
        original_sources = dict(store.view().references('evidence'))
        focus = next(n.copy() for n in read_plan(store.view())['nodes']
                     if n['capability_id'] == routing.ATOM_FOCUS_CAPABILITY and n['state'] == 'verified')
        transports[1].delegate.design_findings = [dict(
            rule_id='method_evidence_gap', evidence_ids=[next(iter(original_sources))],
            message='Recheck whether the original source describes the intervention boundary.')]
        loop.step(created_at=fixture.NOW, policy_model=policy)
        policy.transport.preferred_prefix = recovery_prefix
        transports[1].delegate.design_findings = []
        loop.step(created_at=fixture.NOW, policy_model=policy)
        selected = next(n for n in read_plan(store.view())['nodes']
                        if n['node_id'].startswith(recovery_prefix) and n['state'] == 'ready')
        design_states = {
            node['node_id']: node['state']
            for node in read_plan(store.view())['nodes']
            if node['capability_id'] in routing.PROPOSAL_CAPABILITIES
        }
        loop.step(created_at=fixture.NOW, policy_model=policy)
        assert next(n for n in read_plan(store.view())['nodes'] if n['node_id'] == selected['node_id'])['state'] == 'verified'
        if recovery_prefix == routing.REQUEST_EVIDENCE_PREFIX:
            assert {
                node['node_id']: node['state']
                for node in read_plan(store.view())['nodes']
                if node['node_id'] in design_states
            } == design_states
            from edara.agent.research_evidence_skills import SEARCH_CAPABILITY
            def choose_search_once(view, default):
                option = next((a for a in view['legal_actions'] if a['capability_id'] == SEARCH_CAPABILITY), None)
                if option is not None:
                    policy.transport.choose_action = None
                    return option
                return default
            policy.transport.choose_action = choose_search_once
        design_before_evidence = {
            node['node_id']: node
            for node in read_plan(store.view())['nodes']
            if node['capability_id'] in routing.PROPOSAL_CAPABILITIES
        }
        advance(loop, policy, EVIDENCE_BIND_CAPABILITY)
        loop.step(created_at=fixture.NOW, policy_model=policy)
        plan = read_plan(store.view())
        assert any(
            node['node_id'] in design_before_evidence
            and node['capability_id'] != EVIDENCE_BIND_CAPABILITY
            and node['state'] == 'invalidated'
            for node in plan['nodes']
        )
        assert next(n for n in plan['nodes'] if n['node_id'] == focus['node_id']) == focus
        assert sum(n['capability_id'] == EVIDENCE_BIND_CAPABILITY and n['state'] == 'verified'
                   for n in plan['nodes']) == 1
        current_sources = dict(store.view().references('evidence'))
        assert all(current_sources[key] == ref for key, ref in original_sources.items())
        assert len(current_sources) > len(original_sources)
        advance(loop, policy, DESIGN_REVIEW_CAPABILITY)
        loop.step(created_at=fixture.NOW, policy_model=policy)
        reviews = [e for e in read_skill_executions(store.view())
                   if e['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY]
        assert len(reviews) == 2 and all(e['skill_result']['status'] == 'completed' for e in reviews)
        assert store.verify()['verdict'] == 'passed'
