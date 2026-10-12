"""Native Proposal source binding and the non-terminal W11 gate."""
from __future__ import annotations

from . import proposal_contracts as contracts
from .evidence_state import read_evidence
from .plan_state import read_plan
from .proposal_skills import EVIDENCE_BIND_CAPABILITY, _ProposalSkill
from .research_capability_routing import research_node
from .skill_contracts import build_skill_spec
from .research_memory import context_query
from .store_v2 import ObjectCodec, ObjectRef, StateRef, StateStoreError
from .exploration_design import REVISION_SCHEMA, validate_linked_revision
from .paper_phase import (
    PAPER_EXPORT_SCHEMA,
    PAPER_MANUSCRIPT_SCHEMA,
    PAPER_MATERIALS_SCHEMA,
    PAPER_REVIEW_SCHEMA,
    validate_paper_export,
    validate_paper_manuscript,
    validate_paper_materials,
    validate_paper_review,
)
from .paper_skills import PAPER_EXPORT_CAPABILITY
from . import proposal_conditions
from . import proposal_delivery

PROPOSAL_VALIDATORS = {
    'edara.proposal-candidate-assessment/v1': proposal_conditions.validate_assessment_artifact,
    proposal_delivery.PLAN: proposal_delivery.validate_plan,
    proposal_delivery.PLAN_V2: proposal_delivery.validate_plan,
    proposal_conditions.ANCHOR: proposal_conditions.validate_anchor,
    proposal_conditions.CANDIDATE: proposal_conditions.validate_candidate,
    proposal_conditions.CANDIDATE_V3: proposal_conditions.validate_candidate,
    proposal_conditions.SET: proposal_conditions.validate_set,
    proposal_conditions.SET_V3: proposal_conditions.validate_set,
    proposal_conditions.COMPARISON: proposal_conditions.validate_comparison,
    proposal_conditions.COMPARISON_V2: proposal_conditions.validate_comparison,
    'edara.proposal-issue-ledger/v3': contracts.validate_proposal_issue_ledger,
    'edara.proposal-evidence-view/v5': contracts.validate_proposal_evidence_view,
    contracts.COMPLETE_PREPARATION_SCHEMA: contracts.validate_complete_preparation_experiment,
    "edara.method-design/v3": contracts.validate_method_design,
    contracts.EXPERIMENT_PREPARATION_SCHEMA: contracts.validate_preparation_experiment,
    REVISION_SCHEMA: validate_linked_revision,
    contracts.PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA: contracts.validate_proposal_evidence_view,
    contracts.PROBLEM_ANCHOR_SCHEMA: contracts.validate_problem_anchor,
    contracts.HYPOTHESIS_CANDIDATE_SCHEMA: contracts.validate_hypothesis_candidate,
    contracts.HYPOTHESIS_SET_SCHEMA: contracts.validate_hypothesis_set,
    contracts.METHOD_DESIGN_SCHEMA: contracts.validate_method_design,
    contracts.METHOD_DOCUMENT_SCHEMA: contracts.validate_method_design,
    contracts.COMPLETE_EXPERIMENT_PLAN_SCHEMA: contracts.validate_complete_experiment_plan,
    contracts.EXPERIMENT_PLAN_SCHEMA: contracts.validate_experiment_plan_v1,
    contracts.PROPOSAL_ISSUE_LEDGER_SCHEMA: contracts.validate_proposal_issue_ledger,
    contracts.PROPOSAL_ISSUE_LEDGER_V2_SCHEMA: contracts.validate_proposal_issue_ledger_v2,
    contracts.PROPOSAL_RESPONSE_SCHEMA: contracts.validate_proposal_response_v1,
    contracts.PROPOSAL_REVIEW_ROUND_SCHEMA: contracts.validate_proposal_review_round_v1,
    contracts.PROPOSAL_REVIEW_ROUND_V2_SCHEMA: contracts.validate_proposal_review_round_v1,
    contracts.PROPOSAL_REVIEW_BUDGET_V2_SCHEMA: contracts.validate_proposal_review_budget_v2,
    contracts.PROPOSAL_REVIEW_BUDGET_V3_SCHEMA: contracts.validate_proposal_review_budget_v2,
    contracts.PROPOSAL_ADJUDICATION_V2_SCHEMA: contracts.validate_proposal_adjudication_v2,
    contracts.COMPLETE_EXECUTION_CARD_SCHEMA: contracts.validate_complete_execution_card,
    PAPER_MATERIALS_SCHEMA: validate_paper_materials,
    PAPER_MANUSCRIPT_SCHEMA: validate_paper_manuscript,
    PAPER_REVIEW_SCHEMA: validate_paper_review,
    PAPER_EXPORT_SCHEMA: validate_paper_export,
}
PROPOSAL_CODECS = tuple(ObjectCodec('research_artifact', schema, validator, 'artifact_json')
                        for schema, validator in sorted(PROPOSAL_VALIDATORS.items()))
COMPLETION_SCHEMA = 'edara.api-research-completion/v1'

def validate_proposal_completion(value):
    if (not isinstance(value,dict) or set(value) != {'schema_version','source_state_ref','material_refs','verdict'}
            or value['schema_version'] != COMPLETION_SCHEMA):
        raise StateStoreError('API research completion fields differ.')
    StateRef.parse(value['source_state_ref'])
    expected = ({'execution_card','evidence_view','candidate','method','experiment_plan','issue_ledger'}
        if value['verdict'] == 'proposal_design_completed' else
        {'execution_card','collection','analysis_plan','primary_execution','independent_execution',
         'verification','result_review','paper_export'})
    if set(value['material_refs']) != expected:
        raise StateStoreError('API research completion material bindings differ.')
    for reference in value['material_refs'].values():
        if ObjectRef.parse(reference).kind != 'research_artifact':
            raise StateStoreError('API research completion requires research artifacts.')
    if value['verdict'] not in {'proposal_design_completed','paper_delivery_completed'}:
        raise StateStoreError('API research completion requires reviewed design or paper delivery.')
    return value

PROPOSAL_CODECS += (ObjectCodec('completion', COMPLETION_SCHEMA, validate_proposal_completion, 'artifact_json'),)
PROPOSAL_CODECS += (ObjectCodec('completion', proposal_delivery.COMPLETION, proposal_delivery.validate_completion, 'artifact_json'),)
PROPOSAL_CODECS += (ObjectCodec('completion', proposal_delivery.COMPLETION_V2, proposal_delivery.validate_completion, 'artifact_json'),)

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
            view.read_object(view.reference('research_artifacts', gap_sha))
            for gap_sha in coverage['open_gap_sha256']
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
        graph = view.read_object(ObjectRef.parse(completion['graph_ref']))
        required = set(graph['accepted_relation_sha256'])
        active = {item['artifact']['sha256'] for item in read_evidence(view)}
        inactive = sorted({
            (item['target_atom_id'], item['artifact']['sha256'])
            for item in read_evidence(view, include_invalidated=True)
            if item['status'] == 'invalidated'
            and item['artifact']['sha256'] in required - active
        })
        open_questions += tuple(
            f"Historical accepted relation {sha} for {atom_id} lacks active Evidence; independent revalidation remains open."
            for atom_id, sha in inactive
        )
        limitations += tuple(
            f"Invalidated Evidence for {atom_id} ({sha}) cannot support an established claim."
            for atom_id, sha in inactive
        )
    result = contracts.build_native_proposal_evidence_view(
        source_state_ref=view.state_ref.as_dict() if source_state_ref is None else source_state_ref,
        completion_ref=ref.as_dict(), evidence_prefix_verdict=completion['verdict'],
        evidence_sources=evidence_sources(view),
        open_questions=open_questions,
        limitations=limitations,
    )
    from .proposal_rubrics import effective
    if effective(view) is not None:
        from .proposal_evidence_v5 import build
        return build(result, view.read_object)
    return result


def evidence_gate_nodes(view, completion_ref, *, completion=None):
    from .research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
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
    node = research_node(EVIDENCE_BIND_CAPABILITY, dependencies,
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
    def __init__(self, workspace, *, rubrics=None):
        super().__init__(workspace)
        self._spec = build_skill_spec(skill_id='skill.proposal.native-evidence-bind', skill_version='v3' if rubrics is not None else 'v2',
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
    from .proposal_skills import DESIGN_REVIEW_CAPABILITY
    for update in batch.updates:
        if update.collection == 'skill_invocations':
            from .research_kernel import native_kernel
            from .execution_state import validate_prepared_skill
            prepared = validate_prepared_skill(view.read_object(update.value))
            call = prepared['invocation']
            from .engineering_repair import match_new_invocation, pending_repair
            if match_new_invocation(view, call):
                expected_inputs = pending_repair(view)['original_inputs']
            else:
                expected_inputs = native_kernel(view).prepare_native_invocation(view=view,
                    capability_id=call['capability_id'],plan_node_id=call['plan_node_id'],
                    skill_spec=prepared['skill_spec']).inputs
            if call['inputs'] != expected_inputs:
                raise StateStoreError('Skill inputs differ from the fixed coordinator sources.')
        if update.collection != 'model_requests':
            continue
        request = view.read_object(update.value)
        invocation_id = request['operation_id'].split(':model:',1)[0]
        prepared = view.get('skill_invocations',invocation_id)
        if prepared is not None:
            from .proposal_rubrics_native import validate_author_request
            validate_author_request(view, prepared, request)
        if (prepared is not None and prepared['skill_spec']['skill_version'] in {'v2','v3'}
                and prepared['invocation']['capability_id'] in {'analysis.primary.generate','analysis.independent.generate'}):
            from .analysis_work_progress import validate_request
            validate_request(view, request, prepared['invocation'])
        if prepared is None or prepared['invocation']['capability_id'] != DESIGN_REVIEW_CAPABILITY:
            continue
        from .output_context import scientific_prompt
        query = scientific_prompt(view, request)
        prompt = json.loads(query.split('\n<output_correction>\n',1)[0])
        if prompt.get('operation') == 'proposal.review.staged':
            from .proposal_review_staged import validate_request
            validate_request(view, prepared, request, prompt)
            continue
        if prompt.get('operation') == 'proposal.review.readable':
            from .review_handoff import validate_request
            validate_request(view, prepared, request, prompt)
            continue
        if prepared['skill_spec']['skill_version'] in {'v4','v5','v6'}:
            from .proposal_review_v3 import validate_request_sources
            validate_request_sources(view, prepared, prompt)
            continue
        from .exploration_design import frozen_resources
        from .preparation_materials import resource_view
        resource_summary = resource_view(view, prepared['invocation'])
        if resource_summary is None: resource_summary = frozen_resources(view)
        if prompt.get('resource_summary') != resource_summary:
            raise StateStoreError('Proposal resource summary differs from its frozen environment.')
        if prompt.get('review_history',[]) != proposal_review_history(view,invocation_id):
            raise StateStoreError('Proposal review history differs from its issue-bound revision sources.')
    executions = [u for u in batch.updates if u.collection == 'executions']
    native_views = [u for u in batch.updates if u.collection == 'research_artifacts'
                    and u.value.object_schema in {contracts.PROPOSAL_EVIDENCE_VIEW_V4_SCHEMA,
                                                  'edara.proposal-evidence-view/v5'}]
    if native_views and not executions:
        raise StateStoreError('Native Proposal Evidence cannot bypass its binding execution.')
    for update in executions:
        execution = view.read_object(update.value)
        prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
        call = prepared['invocation']
        from .proposal_rubrics_native import validate_author_execution
        validate_author_execution(view, batch, call, execution['skill_result'])
        from .proposal_review_state import validate_proposal_review_response
        validate_proposal_review_response(view, execution, batch)
        from .exploration_design import validate_linked_execution
        validate_linked_execution(view, execution, batch)
        from .skill_contracts import canonical_sha256
        expected_artifacts = set(execution['skill_result']['output_artifact_sha256']) | {
            canonical_sha256(item) for item in proposal_observations(view, update.value, batch.audit_refs)}
        actual_artifacts = [u.key for u in batch.updates if u.collection == 'research_artifacts']
        if set(actual_artifacts) != expected_artifacts or len(actual_artifacts) != len(expected_artifacts):
            raise StateStoreError('Research artifacts differ from Skill outputs and coordinator observations.')
        if call['capability_id'] != EVIDENCE_BIND_CAPABILITY:
            if native_views:
                raise StateStoreError('Only native Evidence binding may produce a Proposal view.')
            continue
        ref = view.reference('completions', call['inputs']['completion_sha256'])
        if ref is None:
            raise StateStoreError('Proposal execution lacks a committed gate.')
        expected = derive_native_evidence_view(view, ref.as_dict(), source_state_ref=call['source_state_ref'])
        sha = execution['skill_result']['outputs']['evidence_view_sha256']
        outputs = [u for u in batch.updates if u.collection == 'research_artifacts' and u.key == sha]
        if len(outputs) != 1 or view.read_object(outputs[0].value) != expected:
            raise StateStoreError('Proposal binding differs from its complete native Evidence sources.')


def derive_proposal_completion(view):
    from .completion_checks import validate_review_causality
    from .execution_state import read_skill_executions
    from .proposal_skills import DESIGN_REVIEW_CAPABILITY, EXECUTION_CARD_CAPABILITY
    from .research_workspace_v2 import ResearchArtifactReadView
    plan = read_plan(view)
    nodes = {node['node_id']:node for node in plan['nodes']}
    executions = [entry for entry in read_skill_executions(view)
        if nodes[entry['skill_invocation']['plan_node_id']]['state'] == 'verified'
        and entry['skill_result']['status'] == 'completed']
    cards = [entry for entry in executions if entry['skill_invocation']['capability_id'] == EXECUTION_CARD_CAPABILITY]
    if not cards:
        raise StateStoreError('Proposal completion requires its reviewed execution card.')
    source = cards[-1]
    dependencies = nodes[source['skill_invocation']['plan_node_id']]['dependencies']
    reviews = [entry for entry in executions
        if entry['skill_invocation']['plan_node_id'] in dependencies
        and entry['skill_invocation']['capability_id'] == DESIGN_REVIEW_CAPABILITY]
    if len(reviews) != 1:
        raise StateStoreError('Proposal card requires one active joint design review.')
    review = reviews[0]
    hashes = {key:source['skill_invocation']['inputs'][key + '_sha256']
              for key in ('evidence_view','candidate','method','experiment_plan')}
    hashes.update(execution_card=source['skill_result']['outputs']['execution_card_sha256'],
                  issue_ledger=review['skill_result']['outputs']['ledger_sha256'])
    refs = {key:view.reference('research_artifacts',sha) for key,sha in hashes.items()}
    if any(ref is None for ref in refs.values()):
        raise StateStoreError('Proposal completion lacks its committed design materials.')
    workspace = ResearchArtifactReadView(view)
    ledger = contracts.validate_proposal_issue_ledger(workspace.read_json(hashes['issue_ledger']))
    if (any(issue['status'] == 'open' for issue in ledger['issues'])
            or any(review['skill_invocation']['inputs'].get(key + '_sha256') != hashes[key]
                   for key in ('evidence_view','candidate','method','experiment_plan'))):
        raise StateStoreError('Proposal completion requires the reviewed unchanged design without open issues.')
    card = contracts.validate_complete_execution_card(workspace.read_json(hashes['execution_card']))
    if any(card[key + '_sha256'] != hashes[key] for key in ('evidence_view','candidate','method','experiment_plan')):
        raise StateStoreError('Proposal execution card differs from its reviewed design.')
    evidence_view = workspace.read_json(hashes['evidence_view'])
    if evidence_view != derive_native_evidence_view(view,evidence_view['completion_ref'],
                                                   source_state_ref=evidence_view['source_state_ref']):
        raise StateStoreError('Proposal completion uses stale evidence.')
    validate_review_causality(plan=plan, executions=executions,
        attempts=[view.read_object(ref) for _,ref in view.references('action_attempts')],
        review=ledger, review_sha256=hashes['issue_ledger'],
        receipt=workspace.read_json(ledger['reviewer_receipt_sha256']),
        capability=DESIGN_REVIEW_CAPABILITY, output_name='ledger_sha256', state_view=view)
    return validate_proposal_completion(dict(schema_version=COMPLETION_SCHEMA,
        source_state_ref=view.state_ref.as_dict(),material_refs={key:ref.as_dict() for key,ref in refs.items()},
        verdict='proposal_design_completed'))


def target_completion(view):
    from .run_control import control_config, derive_completion
    if control_config(view)['target']=='resource-preparation':
        from .resource_selection import completion
        return completion(view)
    from .proposal_capability_routing import PROPOSAL_CAPABILITIES
    if any(n['state'] not in {'invalidated','superseded'} and n['capability_id'] in PROPOSAL_CAPABILITIES
           for n in read_plan(view)['nodes']):
        if proposal_delivery.enabled(view):
            return proposal_delivery.derive_completion(view)
        return (derive_proposal_completion(view) if control_config(view)['target'] == 'proposal-prefix'
                else derive_experiment_completion(view))
    return derive_completion(view)


def completion_status(completion, target):
    if completion['schema_version'] in {proposal_delivery.COMPLETION, proposal_delivery.COMPLETION_V2}:
        proposal_delivery.validate_completion(completion)
        if target != 'proposal-prefix':
            raise StateStoreError('Research proposal delivery cannot complete an execution task.')
        return 'completed'
    if target=='resource-preparation':
        from .resource_discovery import validate_completion
        validate_completion(completion)
        return 'completed'
    if completion['schema_version'] == COMPLETION_SCHEMA:
        if completion['verdict'] == 'proposal_design_completed':
            return 'completed' if target == 'proposal-prefix' else 'running'
        return 'completed'
    status = completion['verdict']['status']
    if status not in {'accepted','accepted_with_open_questions'}:
        return 'paused'
    return 'completed' if target == 'evidence-prefix' else 'running'


def derive_experiment_completion(view):
    from .execution_state import read_skill_executions
    from .api_analysis import validate_review, validate_verification
    from .api_analysis_skills import RESULT_REVIEW, verified_inputs
    from .research_workspace_v2 import ResearchArtifactReadView
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    executions = [e for e in read_skill_executions(view)
        if nodes[e['skill_invocation']['plan_node_id']]['state'] == 'verified'
        and e['skill_result']['status'] == 'completed']
    reviews = [e for e in executions if e['skill_invocation']['capability_id'] == RESULT_REVIEW]
    exports = [e for e in executions if e['skill_invocation']['capability_id'] == PAPER_EXPORT_CAPABILITY]
    if not reviews or not exports:
        raise StateStoreError('API research completion requires independent results and an accepted PDF export.')
    workspace = ResearchArtifactReadView(view)
    review_sha = reviews[-1]['skill_result']['outputs']['result_review_sha256']
    review = validate_review(workspace.read_json(review_sha))
    if not review['scientifically_valid']:
        raise StateStoreError('A rejected result cannot complete the research.')
    verification = validate_verification(workspace.read_json(review['verification_sha256']))
    _, _, _, comparison = verified_inputs(workspace,{**review,
        'independent_execution_sha256':verification['independent_execution_sha256']})
    if not verification['passed'] or comparison != {k:verification[k] for k in ('passed','checks')}:
        raise StateStoreError('Completion requires reproducible agreement of the frozen analyses.')
    export_sha = exports[-1]['skill_result']['outputs']['paper_export_sha256']
    export = validate_paper_export(workspace.read_json(export_sha))
    paper_review = validate_paper_review(workspace.read_json(export['review_sha256']))
    manuscript = validate_paper_manuscript(workspace.read_json(export['manuscript_sha256']))
    materials = validate_paper_materials(workspace.read_json(export['materials_sha256']))
    if (paper_review['verdict'] != 'accepted'
            or paper_review['manuscript_sha256'] != export['manuscript_sha256']
            or manuscript['materials_sha256'] != export['materials_sha256']
            or materials['bindings']['result_review_sha256'] != review_sha
            or materials['bindings']['verification_sha256'] != review['verification_sha256']):
        raise StateStoreError('Paper export differs from its accepted frozen analysis materials.')
    hashes = {key:review[key + '_sha256'] for key in
              ('execution_card','collection','analysis_plan','primary_execution','verification')}
    hashes.update(independent_execution=verification['independent_execution_sha256'],
                  result_review=review_sha,paper_export=export_sha)
    references = {key:view.reference('research_artifacts',sha) for key,sha in hashes.items()}
    if any(ref is None for ref in references.values()):
        raise StateStoreError('API completion lacks its committed artifacts.')
    return validate_proposal_completion(dict(schema_version=COMPLETION_SCHEMA,
        source_state_ref=view.state_ref.as_dict(),material_refs={k:v.as_dict() for k,v in references.items()},
        verdict='paper_delivery_completed'))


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
    from .proposal_capability_routing import (
        ProposalDesignCoordinator,
        REQUEST_EVIDENCE_PREFIX,
        REOPEN_SEARCH_PREFIX,
    )
    from .proposal_skills import DESIGN_REVISE_CAPABILITY, EVIDENCE_BIND_CAPABILITY
    from .research_evidence_skills import EVIDENCE_GRAPH_CAPABILITY, EVIDENCE_COVERAGE_CAPABILITY
    capability, node_id = call['capability_id'], call['plan_node_id']
    recovery_prefix = node_id.startswith((REQUEST_EVIDENCE_PREFIX, REOPEN_SEARCH_PREFIX))
    if (capability not in {DESIGN_REVISE_CAPABILITY, EVIDENCE_BIND_CAPABILITY}
            and not recovery_prefix):
        return None
    owner = ProposalDesignCoordinator(context)
    if capability == DESIGN_REVISE_CAPABILITY:
        revision = contracts.validate_proposal_revision(context.workspace.read_json(result['outputs']['revision_sha256']))
        return owner.revision_reduction(context,node_id=node_id,attempt_sha256=attempt_sha256,
            namespaces=set(revision['changes']))
    if capability == EVIDENCE_BIND_CAPABILITY:
        reduction = owner.recovery_evidence_reduction(
            context,
            node_id=node_id,
            evidence_view_sha256=result['outputs']['evidence_view_sha256'],
        )
        if reduction is None:
            return None
        return reduction
    if node_id.startswith(REQUEST_EVIDENCE_PREFIX):
        # A query plan only declares how evidence will be sought.  It must not
        # retire design work before any new source-bound material exists.
        return owner.recovery_query_reduction(
            context,
            node_id=node_id,
            attempt_sha256=attempt_sha256,
            query_plan_sha256=result['outputs']['query_plan_sha256'],
        )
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
    from .proposal_skills import DESIGN_REVIEW_CAPABILITY
    from .api_analysis_skills import RESULT_REVIEW
    from .paper_skills import PAPER_REVIEW_CAPABILITY
    from .execution_state import read_skill_executions
    prepared = view.get('skill_invocations',invocation_id)
    if prepared is None or prepared['invocation']['capability_id'] != DESIGN_REVIEW_CAPABILITY:
        return []
    nodes = {n['node_id']:n for n in read_plan(view)['nodes']}
    selected = nodes[prepared['invocation']['plan_node_id']]
    for execution in reversed(read_skill_executions(view)):
        call = execution['skill_invocation']
        if call['plan_node_id'] not in selected['dependencies']:
            continue
        field = {RESULT_REVIEW:'result_review_sha256', PAPER_REVIEW_CAPABILITY:'paper_review_sha256'}.get(call['capability_id'])
        if field is not None:
            ref = view.reference('research_artifacts', execution['skill_result']['outputs'][field])
            if ref is None:
                raise StateStoreError('Scientific design re-review lacks its source review.')
            review = view.read_object(ref)
            material_keys = (('analysis_plan', 'primary_execution', 'verification')
                if call['capability_id'] == RESULT_REVIEW else ('manuscript', 'materials'))
            materials = {}
            for key in material_keys:
                material_ref = view.reference('research_artifacts', review[key + '_sha256'])
                if material_ref is None:
                    raise StateStoreError('Scientific design re-review lacks its rejected materials.')
                materials[key] = dict(reference=material_ref.as_dict(), value=view.read_object(material_ref))
            return [dict(kind='scientific_result_revision', review_ref=ref.as_dict(),
                         source_review=review, original_issues=review['issues'], materials=materials)]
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
                    original_issues=ledger['issues'],changes=dict(changed_artifacts=revision['changes'],
                        responses=revision['responses'], reason=revision['reason']))]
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
