import json
from copy import deepcopy
import pytest
from edara.framework.policy.bootstrap import StartupScopeAudit
from edara.framework.topic.scope_audit import validate
from edara.framework.execution.output_catalog import contract_for_call
from edara.framework.domain.contracts import FrameworkError
from tests.framework.test_startup_contract_v2 import PLAN, _boot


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
