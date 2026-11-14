import json
import sqlite3
from copy import deepcopy
from pathlib import Path
import pytest
from edara.framework.policy.bootstrap import StartupScopeAudit
from edara.framework.topic.scope_audit import CLAIM_BOUND_PROTOCOL, validate
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.domain.contracts import FrameworkError
from tests.framework.test_startup_contract_v2 import PLAN, _boot
from tests.framework.test_research_versions import research  # noqa: F401


def plan(n=2):
    p=deepcopy(PLAN);p['problem_questions']=p['problem_questions'][:1]
    p['validation_requirements']=p['validation_requirements'][:n]
    p['required_question_indices_by_stage']={k:[1] for k in ['idea','method','proposal']}
    keys=['scope','rq:rq-1']+[f'validation:val-{i+1}' for i in range(n)]
    p['requirement_basis']={k:{'origin':'research_focus','source_ref':'user_topic',
        'reason':'Choose a minimum coherent prospective question.'} for k in keys}
    return p


def audit(n=2, optional=False):
    keys=['scope','rq:rq-1']+[f'validation:val-{i+1}' for i in range(n)]
    return {'verdict':'revise' if optional else 'approve','reason':'Inspect original request and minimum claim.',
        'required_changes':['Move the separable additional duty to optional extensions.'] if optional else [],
        'scope_checks':[{'duty_ref':k,'dimension':'A separable design dimension.',
            'necessity':'optional' if optional and k=='validation:val-2' else 'minimum_claim',
            'source_refs':['user_topic'],'reason':'Removing the central dimension prevents testing the selected minimal claim.'} for k in keys]}


def test_native_startup_revises_an_optional_required_duty(tmp_path):
    result,planner,auditor=_boot(tmp_path,plans=[plan(),plan(1)],audits=[audit(optional=True),audit(1)],
        idea_portfolio={'protocol':'candidate-comparison/v2','oversight_protocol':'research-design/v1','supervision_protocol':'bounded-design/v1'},
        scope_audit_protocol='minimal-scope-audit/v1')
    assert result['status']=='bootstrapped'
    assert len(planner.calls)==len(auditor.calls)==2
    assert len(result['contract']['payload']['validation_requirements'])==1
    assert auditor.calls[0][1]['scope_audit_protocol']=='minimal-scope-audit/v1'


@pytest.mark.parametrize('problem',['optional_approved','missing_duty','foreign_reference'])
def test_invalid_audit_cannot_approve_by_field_completeness(problem):
    a=audit();p={'required_rq_ids_by_stage':{'idea':['rq-1']},
        'required_validation_ids_by_stage':{'method':['val-1','val-2']},
        'requirement_basis':plan()['requirement_basis'],'requirement_basis_inputs':{'user_topic':'Original question.'}}
    if problem=='optional_approved':a['scope_checks'][-1]['necessity']='optional'
    if problem=='missing_duty':a['scope_checks'].pop()
    if problem=='foreign_reference':a['scope_checks'][-1]['source_refs']=['planner_inclusion']
    with pytest.raises(FrameworkError):validate(StartupScopeAudit.model_validate(a),p)


def test_scope_audit_wire_is_opt_in():
    old=contract_for_call('startup_audit','{}')
    new=contract_for_call('startup_audit',json.dumps({'scope_audit_protocol':'minimal-scope-audit/v1'}))
    assert 'scope_checks' not in old.output_schema['properties']
    assert 'scope_checks' in new.output_schema['required']
    assert new.semantic_validator != old.semantic_validator
    claim_bound = contract_for_call('startup_audit', json.dumps({'scope_audit_protocol': CLAIM_BOUND_PROTOCOL}))
    assert claim_bound.output_schema == new.output_schema


@pytest.mark.parametrize('user_secondary', [False, True])
def test_claim_bound_startup_projects_only_required_work(tmp_path, research, user_secondary):
    from edara.framework.policy.actions import ResearchActions
    from edara.framework.policy.observation_projection import compact_decision_observation, compact_policy_observation
    from edara.framework.research.service import contract_payload
    from tests.framework.test_research_dfs import method as make_method
    from tests.framework.test_research_versions import approve, idea_request

    user = 'Propose a testable main hypothesis.'
    secondary = 'Also evaluate transfer to a second population.'
    constraints = ['Design only. No experiment execution.']
    p = plan()
    p['problem_questions'].append(secondary)
    p['required_question_indices_by_stage']['method'].append(2)
    p['required_question_indices_by_stage']['proposal'].append(2)
    p['question_requirement_reasons'] = {'2': 'Test transfer as an additional research objective.'}
    p['requirement_basis']['rq:rq-2'] = {'origin': 'scientific_necessity', 'source_ref': 'rq:rq-1',
                                       'reason': 'The Planner considers transfer informative.'}
    a = audit(0)
    if user_secondary:
        constraints.append(secondary)
        p['required_question_indices_by_stage']['method'] = [1]
        p['required_question_indices_by_stage']['proposal'] = [1]
        p['requirement_basis']['rq:rq-2'] = {'origin': 'user_requirement', 'source_ref': 'user_constraints:1',
                                           'quote': secondary, 'reason': 'Preserve the explicit user objective.'}
        a['scope_checks'].append({'duty_ref': 'rq:rq-2', 'dimension': 'Required transfer objective',
            'necessity': 'user_required', 'source_refs': ['user_constraints:1'], 'reason': 'The user explicitly requests this.'})

    result, planner, auditor = _boot(tmp_path / 'startup', plans=[p], audits=[a], user_request=user,
                               user_constraints=constraints, scope_audit_protocol=CLAIM_BOUND_PROTOCOL)
    assert result['status'] == 'bootstrapped'
    payload = result['contract']['payload']
    required = ['rq-1', 'rq-2'] if user_secondary else ['rq-1']
    assert payload['required_rq_ids_by_stage']['method'] == required
    assert payload['user_constraints'] == constraints
    assert (secondary in payload['optional_extensions']) is not user_secondary
    assert auditor.calls[0][1]['plan']['required_validation_ids_by_stage']['method'] == []
    assert planner.calls[0][1]['context']['scope_audit_protocol'] == CLAIM_BOUND_PROTOCOL
    assert len(payload['validation_requirements']) == 2  # Preserve the original proposals for audit.
    with pytest.raises(FrameworkError, match='deferred design suggestions'):
        contract_payload({**payload, 'required_validation_ids_by_stage': {
            **payload['required_validation_ids_by_stage'], 'method': ['val-1']}})
    with pytest.raises(FrameworkError, match='depend on a deferred suggestion'):
        contract_payload({**payload, 'requirement_basis': {**payload['requirement_basis'], 'rq:rq-1': {
            'origin': 'scientific_necessity', 'source_ref': 'validation:val-1',
            'reason': 'An invalid circular-in-substance justification.'}}})

    author_topic = ResearchActions._topic(None, result['contract'], 'method')
    assert author_topic['required_rq_ids'] == required
    assert author_topic['user_constraints'] == constraints
    assert 'validation:val-1' not in author_topic['requirement_basis']
    observation = {'research': {'topic_contract': result['contract']}}
    for project in (compact_decision_observation, compact_policy_observation):
        policy_topic = project(observation)['research']['topic_contract']['payload']
        assert [q['rq_id'] for q in policy_topic['questions']] == required
        assert 'validation_requirements' not in policy_topic
    assert len(payload['validation_requirements']) == 2

    db, service, _ = research
    contract = service.register_contract(payload, expected_version=service.current_contract()['version_id'])
    idea = service.create_version(idea_request(contract, key='claim-bound-idea'))
    assert approve(db, service, idea, key='claim-bound-idea-review')['qualification'] == 'eligible'
    if not user_secondary:
        method = make_method(service, contract, idea, 'claim-bound-method')
        packet = service.review_packet(method['version_id'])
        assert packet['topic']['user_constraints'] == constraints
        assert packet['topic']['required_rq_ids'] == ['rq-1']
        assert not packet['topic']['validation_requirements']
        assert not packet['topic']['optional_extensions']
        assert not any(key.startswith('validation:') for key in packet['required_criteria'])


@pytest.mark.parametrize('source_refs', [['rq:rq-1'], ['scope:CIRCULAR']])
def test_claim_bound_audit_cannot_approve_self_citing_primary_duty(source_refs):
    p = {
        'scope_audit_protocol': CLAIM_BOUND_PROTOCOL,
        'scope_rq_ids': ['rq-1'],
        'required_rq_ids_by_stage': {'idea': ['rq-1']},
        'required_validation_ids_by_stage': {'method': []},
        'requirement_basis_inputs': {'user_topic': 'Original question.'},
        'requirement_basis': {
            'scope': {'origin': 'user_requirement', 'source_ref': 'user_topic', 'quote': 'Original', 'reason': 'Grounded.'},
            'scope:CIRCULAR': {'origin': 'scientific_necessity', 'source_ref': 'rq:rq-1', 'reason': 'Depends on rq-1.'},
            'rq:rq-1': {'origin': 'research_focus', 'source_ref': 'user_topic', 'reason': 'Focused question.'},
        },
    }
    a = audit(0)
    a['scope_checks'][-1]['source_refs'] = source_refs
    with pytest.raises(FrameworkError, match='without citing themselves'):
        validate(StartupScopeAudit.model_validate(a), p)


def test_claim_bound_audit_repairs_self_citing_source_refs_and_avoids_planner_format(tmp_path):
    bad = audit(0)
    bad['scope_checks'][0]['source_refs'] = ['scope', 'rq:rq-1']
    good = audit(0)
    result, planner, auditor = _boot(
        tmp_path, plans=[plan()], audits=[bad, good],
        user_request='Propose a testable main hypothesis.',
        scope_audit_protocol=CLAIM_BOUND_PROTOCOL,
    )
    assert result['status'] == 'bootstrapped'
    assert len(planner.calls) == 1 and len(auditor.calls) == 2
    assert 'audit_repair' in auditor.calls[1][1]
    assert 'without citing themselves' in auditor.calls[1][1]['audit_repair']['validation_error']['message']
    schema = contract_for_call('startup_audit', json.dumps({'scope_audit_protocol': CLAIM_BOUND_PROTOCOL})).output_schema
    assert 'never cite duty_ref itself' in schema['$defs']['ScopeCheck']['properties']['source_refs']['description']
    with sqlite3.connect(Path(result['workspace']) / 'research.db') as conn:
        row = conn.execute("SELECT payload FROM jobs WHERE job_id=?", (result['audit_job_id'],)).fetchone()
    assert 'Return requirement_basis' not in json.loads(row[0])['system']


def test_claim_bound_audit_stops_after_failed_repair(tmp_path):
    bad = audit(0)
    bad['scope_checks'][0]['source_refs'] = ['scope']
    with pytest.raises(FrameworkError, match='without citing themselves'):
        _boot(
            tmp_path, plans=[plan()], audits=[bad, bad],
            user_request='Propose a testable main hypothesis.',
            scope_audit_protocol=CLAIM_BOUND_PROTOCOL,
        )


def test_claim_bound_planner_repairs_unexpected_optional_basis_key_after_audit_revise(tmp_path):
    bad_plan = plan(1)
    bad_plan['requirement_basis']['optional:extra'] = {
        'origin': 'optional_extension',
        'source_ref': 'rq:rq-1',
        'reason': 'Descriptive enrichment only.',
    }
    revise = audit(2, optional=True)
    good_plan = plan(1)
    result, planner, auditor = _boot(
        tmp_path,
        plans=[plan(2), bad_plan, good_plan],
        audits=[revise, audit(1)],
        user_request='Propose a testable main hypothesis.',
        scope_audit_protocol=CLAIM_BOUND_PROTOCOL,
    )
    assert result['status'] == 'bootstrapped'
    assert len(planner.calls) == 3 and len(auditor.calls) == 2
    from edara.framework.topic.requirement_basis import AUDIT_GUIDANCE, GUIDANCE
    assert 'optional:*' in GUIDANCE and 'optional:*' in AUDIT_GUIDANCE
    rev = planner.calls[2][1]['revision']
    assert rev['startup_audit']['verdict'] == 'revise'
    assert "unexpected=['optional:extra']" in rev['validation_error']['message']


def test_claim_bound_startup_allows_second_revision_on_progress_and_stops_when_stagnant(tmp_path):
    p0 = plan(1)
    p1 = {**p0, 'problem_scope': p0['problem_scope'] + ' Optional descriptor.'}
    p2 = {**p0, 'optional_extensions': [*p0['optional_extensions'], 'Optional descriptor.']}
    revise = audit(0)
    revise['verdict'] = 'revise'
    revise['required_changes'] = ['Remove the optional descriptor from problem_scope; keep it only in optional_extensions.']
    result, planner, auditor = _boot(
        tmp_path / 'progress',
        plans=[p0, p1, p2],
        audits=[revise, revise, audit(0)],
        user_request='Propose a testable main hypothesis.',
        scope_audit_protocol=CLAIM_BOUND_PROTOCOL,
    )
    assert result['status'] == 'bootstrapped'
    assert len(planner.calls) == 3 and len(auditor.calls) == 3
    assert planner.calls[2][1]['revision']['startup_audit']['verdict'] == 'revise'

    stagnant, s_planner, s_auditor = _boot(
        tmp_path / 'stagnant',
        plans=[p0, p0, p2],
        audits=[revise, revise, audit(0)],
        user_request='Propose a testable main hypothesis.',
        scope_audit_protocol=CLAIM_BOUND_PROTOCOL,
    )
    assert stagnant['status'] == 'startup_revision_required'
    assert len(s_planner.calls) == 2 and len(s_auditor.calls) == 2
    from edara.framework.topic.scope_audit import CLAIM_BOUND_AUDIT_GUIDANCE, CLAIM_BOUND_PLANNER_GUIDANCE
    assert 'optional_extensions' in CLAIM_BOUND_PLANNER_GUIDANCE
    assert 'Do not emit validation:*' in CLAIM_BOUND_AUDIT_GUIDANCE
