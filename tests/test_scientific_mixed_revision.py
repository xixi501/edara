from copy import deepcopy
from types import SimpleNamespace
import json
import pytest
from edara.agent import scientific_revision as revision
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError


def ref(kind, schema, char):
    return ObjectRef.parse(dict(schema_version='edara.agent-object-ref/v2',
        run_id='fixture-run', kind=kind, object_schema=schema, sha256=char*64, size_bytes=10))


def fixture(monkeypatch, owners):
    record=ref('research_artifact','edara.scientific-definition/v1','a')
    target=ref('research_artifact','edara.hypothesis-candidate/v1','b')
    execution=ref('skill_execution','edara.agent-skill-execution/v2','c')
    parent=ref('revision_request','edara.research-revision-request/v1','d')
    source=dict(hypothesis=target.as_dict(),method=target.as_dict())
    issues=[dict(code='issue_'+owner,owner=owner,source='method',path='/',
                 message='Original '+owner+' finding') for owner in owners]
    view=SimpleNamespace(get=lambda *_:None,state_ref=StateRef.parse(dict(schema_version='edara.agent-state-ref/v2',
        run_id='fixture-run',sequence=10,sha256='e'*64)),
        reference=lambda *_:parent)
    monkeypatch.setattr(revision,'findings',lambda _:[(source,record,issues)])
    selected=[]
    monkeypatch.setattr(revision,'author_target',lambda v,s,o:selected.append(o) or target.sha256)
    monkeypatch.setattr('edara.agent.research_revision.preview',
        lambda *args:dict(target_ref=target.as_dict(),execution_ref=execution.as_dict()))
    monkeypatch.setattr('edara.agent.research_revision.active_requests',lambda _:[dict(request_id='parent')])
    return view,record,issues,parent,selected


def test_mixed_budget_routes_original_author_and_preserves_constraints(monkeypatch):
    view,record,issues,parent,selected=fixture(monkeypatch,['method','hypothesis','budget'])
    before=deepcopy(issues)
    result=revision.build(view,record.sha256,created_at='2026-01-01T00:00:00Z')
    assert result['schema_version']==revision.MIXED_SCHEMA
    assert selected==['hypothesis'] and result['parent_ref']==parent.as_dict()
    assert result['origin']['record_ref']==record.as_dict()
    assert json.dumps(issues,ensure_ascii=False,sort_keys=True) in result['instructions']
    assert 'Budget findings remain unresolved constraints' in result['instructions']
    assert 'No preparation, collection or approval' in result['instructions']
    assert issues==before
    assert revision.build(view,record.sha256,created_at=result['created_at'],
                          schema=revision.MIXED_SCHEMA)==result


@pytest.mark.parametrize('owners',[['budget'],['engineering'],['budget','engineering','hypothesis']])
def test_pure_budget_and_engineering_still_stop(monkeypatch,owners):
    view,record,_,_,_=fixture(monkeypatch,owners)
    with pytest.raises(StateStoreError,match='own stop'):
        revision.build(view,record.sha256,created_at='2026-01-01T00:00:00Z')


def test_legacy_v6_rejects_mixed_budget(monkeypatch):
    view,record,_,_,_=fixture(monkeypatch,['hypothesis','budget'])
    with pytest.raises(StateStoreError,match='own stop'):
        revision.build(view,record.sha256,created_at='2026-01-01T00:00:00Z',schema=revision.SCHEMA)


def test_legacy_v6_request_is_stable(monkeypatch):
    view,record,_,_,_=fixture(monkeypatch,['hypothesis'])
    value=revision.build(view,record.sha256,created_at='2026-01-01T00:00:00Z')
    assert value['schema_version']==revision.SCHEMA
    assert revision.build(view,record.sha256,created_at=value['created_at'],schema=revision.SCHEMA)==value


@pytest.mark.parametrize('owners,stops',[
    (['method','budget'],False),(['budget'],True),(['method','engineering'],True)])
def test_mixed_findings_do_not_mask_revision_and_stops_explain_reason(monkeypatch,owners,stops):
    from edara.agent import scientific_feasibility as science,output_feedback
    from edara.agent.proposal_kernel import ProposalAgentKernel
    from edara.agent.contracts import PLAN_GRAPH_SCHEMA
    view,_,issues,_,_=fixture(monkeypatch,owners)
    plan=dict(schema_version=PLAN_GRAPH_SCHEMA,plan_id='fixture',revision=1,authority='agent',
        previous_plan=None,created_at='2026-01-01T00:00:00Z',nodes=[
        dict(node_id='method',capability_id='proposal.method.design',dependencies=[],state='verified',
             compatibility_stage_hint=None,legacy_step_id=None)])
    kernel=ProposalAgentKernel.__new__(ProposalAgentKernel)
    kernel.context=SimpleNamespace(store=SimpleNamespace(view=view),plan=plan)
    monkeypatch.setattr(science,'enabled',lambda _:True)
    monkeypatch.setattr(science,'candidates',lambda _:[])
    monkeypatch.setattr(output_feedback,'repair_choices',lambda _:[])
    turn=science.prepare_turn(kernel,plan)
    if stops:
        assert turn.diagnostics['scientific_stop_findings']==[i for i in issues if i['owner'] in {'budget','engineering'}]
        assert all(a['action_type']=='pause' for a in turn.legal_actions)
    else:
        assert turn is None


def test_mixed_diagnostics_still_block_preparation(monkeypatch):
    from edara.agent import scientific_feasibility as science,preparation_planning as prep
    view,record,issues,_,_=fixture(monkeypatch,['method','budget'])
    source=dict(schema_version='edara.method-design/v3')
    view.read_object=lambda _:source
    monkeypatch.setattr(science,'enabled',lambda _:True)
    monkeypatch.setattr(prep,'artifact',lambda *_:(record,dict(source_ref=record.as_dict())))
    monkeypatch.setattr(science,'preparation_source_issues',lambda *_:issues)
    for capability in ['preparation.generate','preparation.review','preparation.run','preparation.verify']:
        assert science.blockers(view,capability,dict(spec_sha256='a'*64))[0]['diagnostics']==issues
