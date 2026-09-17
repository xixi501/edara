"""Native Proposal source binding and the non-terminal W11 gate."""
from __future__ import annotations

from . import proposal_contracts as contracts
from .experiment_resources import RESOURCE_PREPARATION_SCHEMA, ENVIRONMENT_RESOURCE_SCHEMA, validate_resource_preparation
from .exploration_basis import EXPLORATION_BASIS_SCHEMA, validate_exploration_basis
from .evidence_state import read_evidence
from .plan_state import read_plan
from .proposal_skills import EVIDENCE_BIND_CAPABILITY, _ProposalSkill
from .research_capability_routing import research_node
from .skill_contracts import build_skill_spec
from .research_memory import context_query
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError
from .exploration_design import REVISION_SCHEMA, PACKAGE_SCHEMA, validate_linked_revision, validate_joint_package
from .paper_phase import (
    PAPER_EXPORT_SCHEMA,
    PAPER_MANUSCRIPT_SCHEMA,
    PAPER_MATERIALS_SCHEMA,
    PAPER_REVIEW_SCHEMA,
    paper_configured,
    validate_paper_export,
    validate_paper_manuscript,
    validate_paper_materials,
    validate_paper_review,
)
from .paper_skills import PAPER_EXPORT_CAPABILITY

PROPOSAL_VALIDATORS = {
    REVISION_SCHEMA: validate_linked_revision,
    PACKAGE_SCHEMA: validate_joint_package,
    contracts.PROPOSAL_EVIDENCE_VIEW_V2_SCHEMA: contracts.validate_proposal_evidence_view,
    contracts.PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA: contracts.validate_proposal_evidence_view,
    contracts.PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA: contracts.validate_proposal_evidence_view,
    EXPLORATION_BASIS_SCHEMA: validate_exploration_basis,
    contracts.PROBLEM_ANCHOR_SCHEMA: contracts.validate_problem_anchor,
    contracts.HYPOTHESIS_CANDIDATE_SCHEMA: contracts.validate_hypothesis_candidate,
    contracts.HYPOTHESIS_SET_SCHEMA: contracts.validate_hypothesis_set,
    contracts.HYPOTHESIS_REVIEW_SCHEMA: contracts.validate_hypothesis_review,
    contracts.METHOD_DESIGN_SCHEMA: contracts.validate_method_design,
    contracts.MINIMUM_EXPERIMENT_PLAN_SCHEMA: contracts.validate_minimum_experiment_plan,
    contracts.COMPLETE_EXPERIMENT_PLAN_SCHEMA: contracts.validate_complete_experiment_plan,
    contracts.PROPOSAL_ISSUE_LEDGER_SCHEMA: contracts.validate_proposal_issue_ledger,
    contracts.PROPOSAL_REVIEW_BUDGET_SCHEMA: contracts.validate_proposal_review_budget,
    contracts.PROPOSAL_ADJUDICATION_SCHEMA: contracts.validate_proposal_adjudication,
    contracts.PROPOSAL_REVISION_SCHEMA: contracts.validate_proposal_revision,
    contracts.DIAGNOSTIC_EXECUTION_CARD_SCHEMA: contracts.validate_diagnostic_execution_card,
    contracts.COMPLETE_EXECUTION_CARD_SCHEMA: contracts.validate_complete_execution_card,
    contracts.AGENT_PROPOSAL_PACKAGE_SCHEMA: contracts.validate_agent_proposal_package,
    RESOURCE_PREPARATION_SCHEMA: validate_resource_preparation,
    ENVIRONMENT_RESOURCE_SCHEMA: validate_resource_preparation,
    PAPER_MATERIALS_SCHEMA: validate_paper_materials,
    PAPER_MANUSCRIPT_SCHEMA: validate_paper_manuscript,
    PAPER_REVIEW_SCHEMA: validate_paper_review,
    PAPER_EXPORT_SCHEMA: validate_paper_export,
}
PROPOSAL_CODECS = tuple(ObjectCodec('research_artifact', schema, validator, 'artifact_json')
                        for schema, validator in sorted(PROPOSAL_VALIDATORS.items()))
COMPLETION_SCHEMA = 'edara.agent-proposal-completion/v1'
EXPERIMENT_COMPLETION_SCHEMA = 'edara.agent-experiment-completion/v1'
EXPERIMENT_COMPLETION_V2_SCHEMA = 'edara.agent-experiment-completion/v2'


def validate_proposal_completion(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version','source_state_ref','material_refs',
            'package_ref','evaluator_identity','verdict'} or value['schema_version'] != COMPLETION_SCHEMA):
        raise StateStoreError('Native Proposal completion fields differ.')
    StateRef.parse(value['source_state_ref'])
    for ref in [value['package_ref'], *value['material_refs'].values()]:
        ObjectRef.parse(ref)
    contracts.validate_proposal_prefix_verdict(value['verdict'])
    return value


PROPOSAL_CODECS += (ObjectCodec('completion', COMPLETION_SCHEMA, validate_proposal_completion, 'artifact_json'),)


def validate_experiment_completion(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version','source_state_ref',
            'feedback_decision_ref','result_review_ref','experiment_result_ref','verdict'}
            or value['schema_version'] != EXPERIMENT_COMPLETION_SCHEMA):
        raise StateStoreError('Exploratory experiment completion fields differ.')
    StateRef.parse(value['source_state_ref'])
    for name in ('feedback_decision_ref','result_review_ref','experiment_result_ref'):
        ObjectRef.parse(value[name])
    if value['verdict'] not in {'feedback_round_completed'}:
        raise StateStoreError('Exploratory experiment completion verdict is invalid.')
    return value


PROPOSAL_CODECS += (ObjectCodec('completion', EXPERIMENT_COMPLETION_SCHEMA,
                                validate_experiment_completion, 'artifact_json'),)


def validate_experiment_completion_v2(value):
    if (not isinstance(value, dict) or set(value) != {'schema_version','source_state_ref',
            'feedback_decision_ref','result_review_ref','experiment_result_ref',
            'paper_export_ref','verdict'}
            or value['schema_version'] != EXPERIMENT_COMPLETION_V2_SCHEMA):
        raise StateStoreError('Paper-bound experiment completion fields differ.')
    StateRef.parse(value['source_state_ref'])
    for name in ('feedback_decision_ref','result_review_ref','experiment_result_ref','paper_export_ref'):
        ObjectRef.parse(value[name])
    if value['verdict'] not in {'paper_delivery_completed'}:
        raise StateStoreError('Paper-bound completion verdict is invalid.')
    return value


PROPOSAL_CODECS += (ObjectCodec('completion', EXPERIMENT_COMPLETION_V2_SCHEMA,
                                validate_experiment_completion_v2, 'artifact_json'),)


def evidence_sources(view):
    return [dict(evidence=item, relation=view.read_object(ObjectRef.parse(item['artifact'])),
                 statement=view.read_object(ObjectRef.parse(item['bindings']['statement'])))
            for item in read_evidence(view)]


def derive_native_evidence_view(view, completion_ref, *, source_state_ref=None):
    from .run_control import derive_completion, COMPLETION_SCHEMA
    ref = ObjectRef.parse(completion_ref)
    if view.reference('completions', ref.sha256) != ref or ref.object_schema != COMPLETION_SCHEMA:
        raise StateStoreError('Proposal Evidence requires its committed W11 completion.')
    completion = view.read_object(ref)
    expected = derive_completion(view)
    if ({k:v for k,v in completion.items() if k != 'source_state_ref'} !=
            {k:v for k,v in expected.items() if k != 'source_state_ref'}):
        raise StateStoreError('W11 gate no longer covers the current complete Evidence set.')
    open_questions = ()
    limitations = ()
    if completion['verdict']['status'] == 'accepted_with_open_questions':
        coverage = view.read_object(ObjectRef.parse(completion['coverage_ref']))
        gaps = [
            view.read_object(ObjectRef.parse(gap_ref))
            for gap_ref in coverage['open_gap_sha256']
        ]
        open_questions = tuple(
            f"{gap['required_relation']}: {gap['description']}"
            for gap in gaps
        )
        limitations = tuple(
            f"Unresolved relation {gap['required_relation']} for {gap['atom_id']}"
            for gap in gaps
        )
        if not open_questions:
            issues = [
                item['atom_id']
                for item in coverage['items']
                if not item['complete']
            ]
            open_questions = tuple(
                f"Coverage remains incomplete for {atom_id}"
                for atom_id in issues
            )
            limitations = tuple(
                f"Unresolved coverage for {atom_id}"
                for atom_id in issues
            )
    return contracts.build_native_proposal_evidence_view(
        source_state_ref=view.state_ref.as_dict() if source_state_ref is None else source_state_ref,
        completion_ref=ref.as_dict(), evidence_prefix_verdict=completion['verdict'],
        evidence_sources=evidence_sources(view),
        open_questions=open_questions,
        limitations=limitations,
    )


def evidence_gate_nodes(view, completion_ref, *, completion=None):
    from .research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
    from .run_control import control_config
    nodes = [dict(n) for n in read_plan(view)['nodes']]
    node_by_id = {node['node_id']: node for node in nodes}
    completion_ref = (
        completion_ref
        if isinstance(completion_ref, ObjectRef)
        else ObjectRef.parse(completion_ref)
    )
    completion = view.read_object(completion_ref) if completion is None else completion
    graph_sha = ObjectRef.parse(completion['graph_ref']).sha256
    coverage_sha = ObjectRef.parse(completion['coverage_ref']).sha256
    source_nodes = {graph_sha: set(), coverage_sha: set()}
    for _, attempt_ref in view.references('action_attempts'):
        attempt = view.read_object(attempt_ref)
        outputs = {
            ObjectRef.parse(reference).sha256
            for reference in attempt['output_artifacts']
        }
        for sha in source_nodes.keys() & outputs:
            source_nodes[sha].add(attempt['plan_node_id'])
    for sha, candidates in source_nodes.items():
        active = {
            node_id
            for node_id in candidates
            if node_id in node_by_id
            and node_by_id[node_id]['state'] not in {'invalidated', 'superseded'}
        }
        source_nodes[sha] = active or candidates
    if len(source_nodes[graph_sha]) != 1 or len(source_nodes[coverage_sha]) != 1:
        raise StateStoreError('Proposal gate needs its active graph and coverage nodes.')
    dependencies = set(source_nodes[graph_sha])
    coverage_node = next(iter(source_nodes[coverage_sha]))
    if node_by_id[coverage_node]['state'] not in {'invalidated', 'superseded'}:
        dependencies.add(coverage_node)
    dependencies = sorted(dependencies)
    target = control_config(view)['target']
    if target == 'proposal-prefix':
        capability = EVIDENCE_BIND_CAPABILITY
    else:
        capability = EVIDENCE_BIND_CAPABILITY
    node = research_node(capability, dependencies,
                         {'completion_ref': completion_ref.as_dict()}, state='ready')
    if any(n['node_id'] == node['node_id'] for n in nodes):
        raise StateStoreError('W11 gate was already consumed.')
    return sorted([*nodes, node], key=lambda n:n['node_id'])


def binding_inputs(view):
    current = view.get('run_control', 'current')
    if current is None or current['completion_ref'] is None:
        raise StateStoreError('Proposal binding lacks its non-terminal W11 gate.')
    ref = ObjectRef.parse(current['completion_ref'])
    derive_native_evidence_view(view, ref.as_dict())
    return {'completion_sha256': ref.sha256}


class NativeEvidenceBindSkill(_ProposalSkill):
    def __init__(self, workspace):
        super().__init__(workspace)
        self._spec = build_skill_spec(skill_id='skill.proposal.native-evidence-bind', skill_version='v2',
            capability_id=EVIDENCE_BIND_CAPABILITY, input_schema={'completion_sha256':'sha256'},
            output_schema={'evidence_view_sha256':'sha256'}, required_permissions=['filesystem_read','filesystem_write'],
            evidence_requirement='independent_evaluator', failure_classes=['harness_failure','plan_error'],
            idempotency='content_hash', compensation_action=None)

    def execute(self, invocation):
        call = self._call(invocation)
        view = self.workspace.store.view(StateRef.parse(call['source_state_ref']))
        ref = view.reference('completions', call['inputs']['completion_sha256'])
        if ref is None:
            raise StateStoreError('Proposal binding references an unavailable completion.')
        artifact = derive_native_evidence_view(view, ref.as_dict())
        output = self.workspace.write_json(artifact)
        return self._complete(call, reason='native_evidence_view_bound',
            outputs={'evidence_view_sha256':output['sha256']}, artifacts=[output['sha256']])


def validate_native_proposal_transition(view, batch):
    """Recompute binding outputs; unreviewed or partial Evidence cannot enter Proposal."""
    import json
    from .proposal_skills import HYPOTHESIS_REVIEW_CAPABILITY, DESIGN_REVIEW_CAPABILITY
    for update in batch.updates:
        if update.collection == 'skill_invocations':
            from .research_kernel import native_kernel
            call = view.read_object(update.value)['invocation']
            expected_inputs = native_kernel(view).prepare_native_invocation(view=view,
                capability_id=call['capability_id'],plan_node_id=call['plan_node_id']).inputs
            if call['inputs'] != expected_inputs:
                raise StateStoreError('Skill inputs differ from the fixed coordinator sources.')
        if update.collection != 'model_requests':
            continue
        request = view.read_object(update.value)
        invocation_id = request['operation_id'].split(':model:',1)[0]
        prepared = view.get('skill_invocations',invocation_id)
        if prepared is None or prepared['invocation']['capability_id'] not in {HYPOTHESIS_REVIEW_CAPABILITY,DESIGN_REVIEW_CAPABILITY}:
            continue
        query = context_query(request)
        prompt = json.loads(query.split('\n<output_correction>\n',1)[0])
        from .exploration_design import frozen_resources
        if prompt.get('resource_summary') != frozen_resources(view):
            raise StateStoreError('Proposal resource summary differs from its frozen environment.')
        if prompt.get('review_history',[]) != proposal_review_history(view,invocation_id):
            raise StateStoreError('Proposal review history differs from its issue-bound revision sources.')
    executions = [u for u in batch.updates if u.collection == 'executions']
    native_views = [u for u in batch.updates if u.collection == 'research_artifacts'
                    and u.value.object_schema in {contracts.PROPOSAL_EVIDENCE_VIEW_V2_SCHEMA,
                                                  contracts.PROPOSAL_EVIDENCE_VIEW_V3_SCHEMA,
                                                  contracts.PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA}]
    if native_views and not executions:
        raise StateStoreError('Native Proposal Evidence cannot bypass its binding execution.')
    from .experiment_cycle import ISOLATED_IMPLEMENTATION_SCHEMA, ISOLATED_ATTEMPT_SCHEMA, ISOLATED_RESULT_SCHEMA
    from .experiment_feedback import FEEDBACK_SCHEMA
    if not executions and any(u.collection == 'research_artifacts' and u.value.object_schema in {
            ISOLATED_IMPLEMENTATION_SCHEMA, ISOLATED_ATTEMPT_SCHEMA, ISOLATED_RESULT_SCHEMA, FEEDBACK_SCHEMA}
            for u in batch.updates):
        raise StateStoreError('Isolated experiment artifacts require their native research execution.')
    for update in executions:
        execution = view.read_object(update.value)
        prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
        call = prepared['invocation']
        from .proposal_review_state import validate_proposal_review_response
        validate_proposal_review_response(view, execution, batch)
        from .exploration_design import validate_linked_execution
        validate_linked_execution(view, execution, batch)
        from .experiment_resources import validate_environment_execution
        validate_environment_execution(view, execution, batch)
        from .isolated_experiment import validate_native_isolated_execution
        validate_native_isolated_execution(view, execution, batch)
        from .skill_contracts import canonical_sha256
        expected_artifacts = set(execution['skill_result']['output_artifact_sha256']) | {
            canonical_sha256(item) for item in proposal_observations(view, update.value, batch.audit_refs)}
        actual_artifacts = [u.key for u in batch.updates if u.collection == 'research_artifacts']
        if set(actual_artifacts) != expected_artifacts or len(actual_artifacts) != len(expected_artifacts):
            raise StateStoreError('Research artifacts differ from Skill outputs and coordinator observations.')
        from .exploration_basis import EXPLORATION_BIND_CAPABILITY, build_exploration_view
        from .research_design import CAPABILITY as RESEARCH_BIND_CAPABILITY, derive_binding
        if call['capability_id'] == RESEARCH_BIND_CAPABILITY:
            basis, bound, scope = derive_binding(view, call)
            for key, value in (('basis_sha256', basis), ('evidence_view_sha256', bound), ('scope_sha256', scope)):
                sha = execution['skill_result']['outputs'][key]
                matches = [u for u in batch.updates if u.collection == 'research_artifacts' and u.key == sha]
                if len(matches) != 1 or view.read_object(matches[0].value) != value:
                    raise StateStoreError('Research design binding differs from its Policy-selected native sources.')
            continue
        if call['capability_id'] == 'experiment.design.adopt':
            # The dedicated validator rebuilds the complete adopted view and
            # design from captured input; no old control/completion is imported.
            from .experiment_input import validate_adoption_transition
            validate_adoption_transition(view, batch)
            continue
        if call['capability_id'] not in {EVIDENCE_BIND_CAPABILITY, EXPLORATION_BIND_CAPABILITY}:
            if native_views:
                raise StateStoreError('Only native Evidence binding may produce a Proposal view.')
            continue
        if call['capability_id'] == EVIDENCE_BIND_CAPABILITY:
            ref = view.reference('completions', call['inputs']['completion_sha256'])
            if ref is None:
                raise StateStoreError('Proposal execution lacks a committed gate.')
            expected = derive_native_evidence_view(view, ref.as_dict(), source_state_ref=call['source_state_ref'])
        else:
            basis_ref = view.reference('exploration_basis', 'current')
            if basis_ref is None or basis_ref.sha256 != call['inputs']['basis_sha256']:
                raise StateStoreError('Exploration binding lacks its frozen basis.')
            expected = build_exploration_view(basis=view.read_object(basis_ref),
                                              source_state_ref=call['source_state_ref'])
        sha = execution['skill_result']['outputs']['evidence_view_sha256']
        outputs = [u for u in batch.updates if u.collection == 'research_artifacts' and u.key == sha]
        if len(outputs) != 1 or view.read_object(outputs[0].value) != expected:
            raise StateStoreError('Proposal binding differs from its complete native Evidence sources.')


def derive_proposal_completion(view):
    from .completion_checks import validate_review_causality
    from .execution_state import read_skill_executions
    from .proposal_skills import PACKAGE_PROJECT_CAPABILITY, HYPOTHESIS_REVIEW_CAPABILITY, DESIGN_REVIEW_CAPABILITY
    from .research_workspace_v2 import ResearchArtifactReadView
    from .task_state import read_task_root
    from .store_v2 import digest
    plan = read_plan(view)
    nodes = {n['node_id']:n for n in plan['nodes']}
    executions = read_skill_executions(view)
    packages = [e for e in executions if e['skill_invocation']['capability_id'] == PACKAGE_PROJECT_CAPABILITY
                and nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified']
    if len(packages) != 1:
        raise StateStoreError('Proposal completion requires one verified native package execution.')
    execution = packages[0]
    package_ref = view.reference('research_artifacts', execution['skill_result']['outputs']['proposal_package_sha256'])
    package = view.read_object(package_ref)
    workspace = ResearchArtifactReadView(view)
    fields = {'problem_anchor':'anchor_sha256','evidence_view':'evidence_view_sha256',
              'hypothesis_review':'hypothesis_review_sha256','method':'method_sha256',
              'experiment_plan':'experiment_plan_sha256','diagnostic_card':'diagnostic_card_sha256',
              'issue_ledger':'design_ledger_sha256'}
    refs = {name:view.reference('research_artifacts',package[field]) for name,field in fields.items()}
    refs['hypothesis_set'] = view.reference('research_artifacts',execution['skill_invocation']['inputs']['hypothesis_set_sha256'])
    materials = {name:view.read_object(ref) for name,ref in refs.items()}
    evidence_view = materials['evidence_view']
    expected = derive_native_evidence_view(view, evidence_view['completion_ref'],
                                           source_state_ref=evidence_view['source_state_ref'])
    if evidence_view != expected:
        raise StateStoreError('Proposal package uses stale or incomplete Evidence.')
    attempts = [view.read_object(ref) for _,ref in view.references('action_attempts')]
    for name,capability,output in [('hypothesis_review',HYPOTHESIS_REVIEW_CAPABILITY,'review_sha256'),
                                   ('issue_ledger',DESIGN_REVIEW_CAPABILITY,'ledger_sha256')]:
        review = materials[name]
        validate_review_causality(plan=plan, executions=executions, attempts=attempts, review=review,
            review_sha256=refs[name].sha256, receipt=workspace.read_json(review['reviewer_receipt_sha256']),
            capability=capability, output_name=output)
    bindings = {'problem_anchor_bound':'problem_anchor','hypothesis_available':'hypothesis_set',
        'hypothesis_selected':'hypothesis_set','hypothesis_reviewed':'hypothesis_review','method_evidence_bound':'method',
        'minimum_experiment_falsifiable':'experiment_plan','proposal_review_complete':'issue_ledger',
        'blocking_issues_resolved':'issue_ledger','diagnostic_handoff_verified':'diagnostic_card'}
    obligation_state = contracts.build_proposal_obligation_state(satisfied={k:refs[v].sha256 for k,v in bindings.items()})
    evaluator = read_task_root(view)['reviewer_identity']
    prefix = view.read_object(ObjectRef.parse(evidence_view['completion_ref']))['verdict']
    verdict = contracts.evaluate_proposal_prefix(package=package, **materials,
        evidence_prefix_verdict=prefix, evidence_sources=evidence_sources(view),
        obligation_state=obligation_state, evaluator_identity=evaluator)
    return dict(schema_version=COMPLETION_SCHEMA, source_state_ref=view.state_ref.as_dict(),
                package_ref=package_ref.as_dict(), material_refs={k:v.as_dict() for k,v in refs.items()},
                evaluator_identity=evaluator, verdict=verdict)


def target_completion(view):
    from .run_control import control_config, derive_completion
    from .experiment_skills import EXPERIMENT_CAPABILITIES
    from .proposal_skills import PROPOSAL_CAPABILITIES
    target = control_config(view)['target']
    if target == 'exploratory-experiment':
        active = [
            node
            for node in read_plan(view)['nodes']
            if node['state'] not in {'invalidated', 'superseded'}
        ]
        if any(
            node['capability_id'] in EXPERIMENT_CAPABILITIES
            for node in active
        ):
            return derive_experiment_completion(view)
        if any(
            node['capability_id'] in PROPOSAL_CAPABILITIES
            for node in active
        ):
            return derive_proposal_completion(view)
        return derive_completion(view)
    if target == 'proposal-prefix' and any(
        n['state'] not in {'invalidated', 'superseded'}
        and n['capability_id'] in PROPOSAL_CAPABILITIES
        for n in read_plan(view)['nodes']
    ):
        return derive_proposal_completion(view)
    return derive_completion(view)


def completion_status(completion, target):
    if completion['schema_version'] == EXPERIMENT_COMPLETION_V2_SCHEMA:
        return 'completed'
    if completion['schema_version'] == EXPERIMENT_COMPLETION_SCHEMA:
        return 'completed'
    if completion['schema_version'] == COMPLETION_SCHEMA:
        return 'completed' if completion['verdict']['status'] == 'ready_for_diagnostic' else 'paused'
    if completion['verdict']['status'] not in {
        'accepted',
        'accepted_with_open_questions',
    }:
        return 'paused'
    if completion['verdict']['status'] == 'accepted_with_open_questions':
        return 'completed' if target == 'evidence-prefix' else 'running'
    return 'completed' if target == 'evidence-prefix' else 'running'


def derive_experiment_completion(view):
    from .experiment_skills import FEEDBACK_ACTIONS, RESULT_REVIEW_CAPABILITY, EXPERIMENT_RUN_CAPABILITY
    from .measurement_skills import VERIFY_CAPABILITY
    from .execution_state import read_skill_executions
    plan = read_plan(view)
    nodes = {item['node_id']: item for item in plan['nodes']}
    executions = [item for item in read_skill_executions(view)
                  if nodes[item['skill_invocation']['plan_node_id']]['state'] == 'verified']
    decisions = [item for item in executions if item['skill_invocation']['capability_id'] in FEEDBACK_ACTIONS]
    if not decisions:
        raise StateStoreError('Exploratory completion requires a Policy-selected feedback action.')
    decision = decisions[-1]
    from .research_cycle import continuous_research, can_finish_research
    if continuous_research(view) and not can_finish_research(view, plan=plan):
        raise StateStoreError('Continuous research completes only after a committed Policy stop.')
    decision_node = nodes[decision['skill_invocation']['plan_node_id']]
    if len(decision_node['dependencies']) != 1:
        raise StateStoreError('Exploratory feedback does not bind one result review.')
    review_node_id = str(decision_node['dependencies'][0])
    decision_ref = view.reference('research_artifacts',
        decision['skill_result']['outputs']['feedback_decision_sha256'])
    review_execution = next((item for item in executions
        if item['skill_invocation']['capability_id'] == RESULT_REVIEW_CAPABILITY
        and item['skill_invocation']['plan_node_id'] == review_node_id), None)
    review_node = nodes.get(review_node_id)
    run_node_id = (str(review_node['dependencies'][0])
                   if review_node is not None and len(review_node['dependencies']) == 1 else None)
    run_execution = next((item for item in executions
        if item['skill_invocation']['capability_id'] in {EXPERIMENT_RUN_CAPABILITY, VERIFY_CAPABILITY}
        and item['skill_invocation']['plan_node_id'] == run_node_id), None)
    if decision_ref is None or review_execution is None or run_execution is None:
        raise StateStoreError('Exploratory completion lacks its result chain.')
    from .experiment_feedback import require_executed_followup
    require_executed_followup(view.read_object(decision_ref), decision_node['node_id'], nodes, executions)
    review_ref = view.reference('research_artifacts',
        review_execution['skill_result']['outputs']['result_review_sha256'])
    result_ref = view.reference('research_artifacts',
        run_execution['skill_result']['outputs']['experiment_result_sha256'])
    if review_ref is None or result_ref is None:
        raise StateStoreError('Exploratory completion result chain is unavailable.')
    if view.read_object(review_ref)['result_sha256'] != result_ref.sha256:
        raise StateStoreError('Exploratory completion review refers to a different result.')
    if paper_configured(view):
        exports = [item for item in executions
                   if item['skill_invocation']['capability_id'] == PAPER_EXPORT_CAPABILITY
                   and item['skill_result']['status'] == 'completed']
        if not exports:
            raise StateStoreError('Continuous paper delivery requires a committed PDF export.')
        export_execution = exports[-1]
        export_ref = view.reference('research_artifacts',
            export_execution['skill_result']['outputs']['paper_export_sha256'])
        if export_ref is None:
            raise StateStoreError('Paper export completion lacks its committed export record.')
        export = validate_paper_export(view.read_object(export_ref))
        manuscript_ref = view.reference('research_artifacts', export['manuscript_sha256'])
        review_ref = view.reference('research_artifacts', export['review_sha256'])
        materials_ref = view.reference('research_artifacts', export['materials_sha256'])
        if manuscript_ref is None or review_ref is None or materials_ref is None:
            raise StateStoreError('Paper export completion lacks its fixed source materials.')
        manuscript = validate_paper_manuscript(view.read_object(manuscript_ref))
        review = validate_paper_review(view.read_object(review_ref))
        materials = validate_paper_materials(view.read_object(materials_ref))
        if (review['verdict'] != 'accepted'
                or review['manuscript_sha256'] != manuscript_ref.sha256
                or manuscript['materials_sha256'] != materials_ref.sha256
                or export['source_state_ref'] != view.state_ref.as_dict()):
            raise StateStoreError('Paper export is not bound to its accepted fixed state.')
        return validate_experiment_completion_v2(dict(
            schema_version=EXPERIMENT_COMPLETION_V2_SCHEMA,
            source_state_ref=view.state_ref.as_dict(),
            feedback_decision_ref=decision_ref.as_dict(),
            result_review_ref=review_ref.as_dict(),
            experiment_result_ref=result_ref.as_dict(),
            paper_export_ref=export_ref.as_dict(),
            verdict='paper_delivery_completed'))
    return validate_experiment_completion(dict(schema_version=EXPERIMENT_COMPLETION_SCHEMA,
        source_state_ref=view.state_ref.as_dict(), feedback_decision_ref=decision_ref.as_dict(),
        result_review_ref=review_ref.as_dict(), experiment_result_ref=result_ref.as_dict(),
        verdict='feedback_round_completed'))


def proposal_observations(view, execution_ref, output_refs):
    from .native_routing import native_routing_context
    from .proposal_capability_routing import ProposalDesignCoordinator, PROPOSAL_PRIMARY_OUTPUT
    execution = view.read_object(execution_ref)
    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
    call = prepared['invocation']
    if (call['capability_id'] not in PROPOSAL_PRIMARY_OUTPUT
            or execution['skill_result']['status'] != 'completed'):
        return ()
    context = native_routing_context(view, staged_refs=tuple(r for r in output_refs if r.kind == 'research_artifact'))
    result = ProposalDesignCoordinator(context).reduce_execution(context, {
        'skill_invocation':call,'skill_spec':prepared['skill_spec'],'skill_result':execution['skill_result'],
        'observation':execution['observation']})
    return result.observations


def proposal_pivot(context, *, call, result, attempt_sha256):
    from dataclasses import replace
    from .proposal_capability_routing import ProposalDesignCoordinator, REQUEST_EVIDENCE_PREFIX, REOPEN_SEARCH_PREFIX
    from .proposal_skills import DESIGN_REVISE_CAPABILITY
    from .research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
    capability, node_id = call['capability_id'], call['plan_node_id']
    if capability != DESIGN_REVISE_CAPABILITY and not node_id.startswith((REQUEST_EVIDENCE_PREFIX, REOPEN_SEARCH_PREFIX)):
        return None
    owner = ProposalDesignCoordinator(context)
    if capability == DESIGN_REVISE_CAPABILITY:
        revision = contracts.validate_proposal_revision(context.workspace.read_json(result['outputs']['revision_sha256']))
        return owner.revision_reduction(context,node_id=node_id,attempt_sha256=attempt_sha256,
            namespaces=(set(revision['changes']) if revision['schema_version'] == REVISION_SCHEMA else
                        {operation['path'].split('/')[1] for operation in revision['operations']}))
    if node_id.startswith(REQUEST_EVIDENCE_PREFIX):
        reduction = owner.recovery_query_reduction(context,node_id=node_id,attempt_sha256=attempt_sha256,
                                                   query_plan_sha256=result['outputs']['query_plan_sha256'])
    else:
        node = next(n for n in context.plan['nodes'] if n['node_id'] == node_id)
        reduction = owner.recovery_reinspect_reduction(context,node_id=node_id,attempt_sha256=attempt_sha256,
                                                       source_dependencies=node['dependencies'])
    # Preserve the evidence-producing prefix; retire only its old projections
    # and the Proposal suffix when new coverage is requested.
    projections = {n['node_id'] for n in context.plan['nodes'] if n['state'] not in {'invalidated','superseded'}
                   and n['capability_id'] in {EVIDENCE_GRAPH_CAPABILITY,EVIDENCE_COVERAGE_CAPABILITY}}
    invalidated = set(reduction.invalidation_candidates) | projections
    return replace(reduction,node_states=tuple((n,'invalidated') for n in sorted(invalidated)),
                   invalidation_candidates=tuple(sorted(invalidated)))


def proposal_review_history(view, invocation_id):
    """Exact prior issues and changes for a re-review; no researcher self-verdict."""
    from .proposal_capability_routing import REVISION_CONTINUATION_PREFIX
    from .proposal_skills import HYPOTHESIS_REVIEW_CAPABILITY, DESIGN_REVIEW_CAPABILITY
    prepared = view.get('skill_invocations',invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] not in {HYPOTHESIS_REVIEW_CAPABILITY,DESIGN_REVIEW_CAPABILITY}:
        return []
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    frontier, seen = [prepared['invocation']['plan_node_id']], set()
    attempts = {ref.sha256:ref for _,ref in view.references('action_attempts')}
    while frontier:
        next_layer = []
        for node_id in sorted(frontier):
            if node_id in seen:
                continue
            seen.add(node_id)
            if node_id.startswith(REVISION_CONTINUATION_PREFIX):
                ref = attempts.get(node_id.removeprefix(REVISION_CONTINUATION_PREFIX))
                if ref is None:
                    raise StateStoreError('Re-review lacks its source revision attempt.')
                attempt = view.read_object(ref)
                execution = view.read_object(ObjectRef.parse(attempt['source_execution']))
                original = view.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation']['inputs']
                ledger_ref = view.reference('research_artifacts', original['ledger_sha256'])
                revision_ref = view.reference('research_artifacts',execution['skill_result']['outputs']['revision_sha256'])
                ledger,revision = view.read_object(ledger_ref),view.read_object(revision_ref)
                return [dict(kind='issue_bound_revision',source_attempt_ref=ref.as_dict(),
                    issue_ledger_ref=ledger_ref.as_dict(),revision_ref=revision_ref.as_dict(),
                    original_issues=ledger['issues'],changes=(dict(changed_artifacts=revision['changes'],
                        responses=revision['responses'], reason=revision['reason'])
                        if revision['schema_version'] == REVISION_SCHEMA else revision['operations']))]
            next_layer.extend(nodes[node_id]['dependencies'])
        frontier = next_layer
    # A new EvidenceView after an actual W11 return carries the original gap,
    # not a fabricated reviewer verdict or a final quality score.
    pivots = [(view.read_object(ref),ref) for _,ref in view.references('pivot_cases')]
    gaps = [(record,ref) for record,ref in pivots if record['pivot_kind']=='proposal_evidence_gap']
    if not gaps:
        return []
    pivot,pivot_ref = max(gaps,key=lambda pair:StateRef.parse(pair[0]['source_state_ref']).sequence)
    attempt_ref = ObjectRef.parse(pivot['trigger_attempt'])
    attempt = view.read_object(attempt_ref)
    execution = view.read_object(ObjectRef.parse(attempt['source_execution']))
    original = view.read_object(ObjectRef.parse(execution['prepared_ref']))['invocation']['inputs']
    gap_ref = view.reference('research_artifacts',original['evidence_gap_sha256'])
    gap = view.read_object(gap_ref)
    return [dict(kind='evidence_supplement',pivot_ref=pivot_ref.as_dict(),gap_ref=gap_ref.as_dict(),
                 original_gap=gap)]


def proposal_gap_reference(view, node_id):
    from .proposal_capability_routing import REOPEN_SEARCH_PREFIX, REQUEST_EVIDENCE_PREFIX
    from .research_evidence_contracts import EVIDENCE_GAP_SCHEMA
    from .skill_contracts import canonical_sha256
    strategies = {REOPEN_SEARCH_PREFIX:'reinspect_existing_fulltext', REQUEST_EVIDENCE_PREFIX:'request_w11_evidence'}
    prefix = next((p for p in strategies if node_id.startswith(p)),None)
    if prefix is None:
        return None
    matches = []
    for _,ref in view.references('action_attempts'):
        attempt = view.read_object(ref)
        for raw in attempt['output_artifacts']:
            artifact = ObjectRef.parse(raw)
            if artifact.object_schema != EVIDENCE_GAP_SCHEMA:
                continue
            expected = prefix + canonical_sha256({'gap_sha256':artifact.sha256,
                'source_node':attempt['plan_node_id'],'strategy':strategies[prefix]})
            if expected == node_id:
                matches.append(artifact)
    if len(matches) != 1:
        raise StateStoreError('Proposal recovery lacks one source-bound gap observation.')
    return matches[0]
