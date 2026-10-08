"""Explicit preparation diagnostics retain scientific lineage and pause safety."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from edara.agent import preparation_revision as prep, research_revision as revision
from edara.agent.store_v2 import ObjectRef, StateRef, StateUpdate, CommitBatch, StateStoreError, digest

NOW = '2026-01-01T00:00:00Z'


@pytest.fixture
def bound(monkeypatch):
    from edara.agent import preparation_resources, execution_state, turn_state, model_recovery, preparation_holds
    state = StateRef('fixture', 7, 'a'*64)
    objects, collections = {}, {}
    def put(collection, key, value, kind, schema):
        ref = ObjectRef('fixture', kind, schema, digest(value), len(str(value)))
        objects[ref.sha256] = deepcopy(value)
        collections.setdefault(collection, {})[key] = ref
        return ref
    parent = dict(schema_version=revision.SCHEMA, request_id='parent', instructions='Preserve scientific scope.')
    parent_ref = put('revision_requests', 'parent', parent, 'revision_request', revision.SCHEMA)
    target = put('research_artifacts', 'target', dict(preparation_requirements=[{'acceptance':'fixture'}]),
        'research_artifact', 'edara.method-design/v3')
    collections['research_artifacts'][target.sha256] = target
    spec = put('research_artifacts', 'spec', dict(source_ref=target.as_dict()), 'research_artifact', 'edara.preparation-spec/v1')
    collections['research_artifacts'][spec.sha256] = spec
    review = dict(skill_invocation=dict(invocation_id='review', capability_id='preparation.review'),
        skill_result=dict(status='completed', outputs=dict(spec_sha256=spec.sha256, passed=True)))
    review_ref = put('executions', 'review', review, 'skill_execution', 'edara.agent-skill-execution/v2')
    producer = dict(skill_invocation=dict(invocation_id='author', capability_id='proposal.method.design'))
    producer_ref = put('executions', 'author', producer, 'skill_execution', 'edara.agent-skill-execution/v2')
    control = dict(status='paused')
    view = SimpleNamespace(state_ref=state, references=lambda c:list(collections.get(c, {}).items()),
        reference=lambda c,k:collections.get(c, {}).get(k), read_object=lambda r:deepcopy(objects[r.sha256]))
    view.get = lambda c,k: control if c=='run_control' else view.read_object(view.reference(c,k)) if view.reference(c,k) else None
    node = dict(node_id='current-author', dependencies=[], state='verified')
    rows = [(target, node, view.read_object(target))]
    owner = [parent]; calls = []; held = {'held-author'}; turn = [None]
    monkeypatch.setattr(preparation_resources, 'active_designs', lambda v:rows)
    monkeypatch.setattr(revision, 'node_request', lambda v,n:owner[0])
    monkeypatch.setattr(revision, 'read_skill_execution', lambda v,r:v.read_object(r))
    monkeypatch.setattr(execution_state, 'read_skill_execution', lambda v,r:v.read_object(r))
    monkeypatch.setattr(turn_state, 'pending_turn', lambda v:turn[0])
    monkeypatch.setattr(model_recovery, 'active_calls', lambda v:calls)
    monkeypatch.setattr(preparation_holds, 'held_invocations', lambda v:held)
    monkeypatch.setattr(prep, 'author_consumer', lambda *a:None)
    monkeypatch.setattr(revision, 'preview', lambda v,t,i,**kw:dict(state_ref=state.as_dict(),
        target_ref=target.as_dict(), execution_ref=producer_ref.as_dict(), instructions=i.strip(), impact={}))
    return SimpleNamespace(**locals())


def request(b):
    return prep.operator_request(b.view, b.target.sha256, 'Independent counterexample; retain the actual approved Review.',
        review_execution='review', created_at=NOW)


def stage(b, value):
    ref = ObjectRef('fixture', 'revision_request', prep.OPERATOR_SCHEMA, digest(value), len(str(value)))
    b.objects[ref.sha256] = value
    return StateUpdate('revision_requests', value['request_id'], ref)


def test_bound_child_preserves_parent_review_and_history(bound):
    b=bound; before=deepcopy(b.objects)
    value=request(b); update=stage(b,value)
    revision.validate_transition(b.view, CommitBatch((update,), reason='operator_preparation_revision_requested'))
    assert value['parent_ref']==b.parent_ref.as_dict()
    assert value['origin']['review_execution_ref']==b.review_ref.as_dict()
    assert all(b.objects[k]==v for k,v in before.items())
    b.collections['revision_requests'][value['request_id']]=update.value
    assert revision.active_requests(b.view)==[value]
    assert b.parent in revision.pending_requests(b.view)
    assert prep.operator_blocked(b.view,b.target.as_dict())
    # Even an unchanged author output cannot validate the diagnosed old contract.
    b.put('revision_outcomes', value['request_id'], {}, 'revision_outcome', revision.OUTCOME_SCHEMA)
    assert revision.active_requests(b.view)==[b.parent]
    assert prep.operator_blocked(b.view,b.target.as_dict())
    with pytest.raises(StateStoreError,match='already has'):
        request(b)


@pytest.mark.parametrize('phase,held,allowed', [
    ('prepared',True,True),('received',True,True),('committed',False,True),
    ('dispatched',True,False),('prepared',False,False),('received',False,False)])
def test_real_model_boundary_not_activity_label(bound,phase,held,allowed):
    b=bound; ref=b.put('requests','call',dict(operation_id=('held-author' if held else 'unrelated')+':model:0'),
        'model_request','edara.model-request/v1')
    b.calls.append(('call',dict(phase=phase,request_ref=ref.as_dict())))
    if allowed: assert request(b)['schema_version']==prep.OPERATOR_SCHEMA
    else:
        with pytest.raises(StateStoreError,match='Unresolved unrelated'):
            request(b)


@pytest.mark.parametrize('defect', ['running','pending_turn','no_parent','unrelated_parent','inactive_target','empty_contract','wrong_review','wrong_source'])
def test_diagnosis_rejects_unbound_or_non_idle_sources(bound,defect):
    b=bound
    if defect=='running':b.control['status']='running'
    if defect=='pending_turn':b.turn[0]={'turn':'active'}
    if defect=='no_parent':b.collections['revision_requests'].clear()
    if defect=='unrelated_parent':b.owner[0]={'request_id':'unrelated'}
    if defect=='inactive_target':b.rows.clear()
    if defect=='empty_contract':b.rows[0][2]['preparation_requirements']=[]
    if defect=='wrong_review':b.objects[b.review_ref.sha256]['skill_invocation']['capability_id']='preparation.generate'
    if defect=='wrong_source':b.objects[b.spec.sha256]['source_ref']=dict(b.target.as_dict(),sha256='b'*64)
    with pytest.raises(StateStoreError):request(b)


@pytest.mark.parametrize('field', ['parent_ref','source_state_ref','execution_ref','origin'])
def test_transaction_rederives_every_source_binding(bound,field):
    b=bound; value=request(b)
    if field=='origin':value[field]['review_execution_ref']=b.producer_ref.as_dict()
    else:value[field]=dict(value[field],sha256='c'*64)
    value['request_id']='revision-'+digest({k:v for k,v in value.items() if k!='request_id'})
    update=stage(b,value)
    with pytest.raises((StateStoreError,KeyError)):
        revision.validate_transition(b.view, CommitBatch((update,)))


def test_diagnosis_cannot_bundle_rewrites_or_close_parent(bound):
    b=bound; value=request(b); update=stage(b,value)
    extra=StateUpdate('revision_outcomes','parent',b.parent_ref)
    with pytest.raises(StateStoreError,match='only appends'):
        revision.validate_transition(b.view,CommitBatch((update,extra)))


def test_old_preparation_and_downstream_are_blocked(bound,monkeypatch):
    from edara.agent import preparation_planning as planning
    b=bound; value=request(b); update=stage(b,value)
    b.collections['revision_requests'][value['request_id']]=update.value
    b.objects[b.spec.sha256]['resource_refs']={}
    monkeypatch.setattr(planning,'current',lambda v: {'enabled':True})
    for capability,inputs in [('preparation.run',dict(spec_sha256=b.spec.sha256)),
            ('proposal.design.review',dict(method_sha256=b.target.sha256))]:
        if capability.startswith('proposal'):
            b.objects[b.target.sha256]['schema_version']='edara.method-design/v3'
        assert planning.blockers(b.view,capability,inputs)[0]['reason']=='preparation_operator_revision_required'


def test_cli_requires_review_identity_without_changing_ordinary_revision():
    from edara.agent.cli import parser
    args=['research','revision','preview','--run-dir','fixture','--artifact','a'*64,'--instructions','Diagnosis']
    assert parser().parse_args(args).preparation_review is None
    assert parser().parse_args(args+['--preparation-review','review']).preparation_review=='review'


def test_native_choice_routes_only_child_to_original_author(bound,monkeypatch):
    from edara.agent import plan_state, discovery_planning
    monkeypatch.setattr(discovery_planning, 'choices', lambda *a,**kw:[])
    b=bound; value=request(b); update=stage(b,value)
    b.collections['revision_requests'][value['request_id']]=update.value
    b.objects[b.producer_ref.sha256]['skill_invocation']['plan_node_id']='current-author'
    monkeypatch.setattr(plan_state,'read_plan',lambda v:dict(nodes=[b.node]))
    options=revision.choices(SimpleNamespace(store=SimpleNamespace(view=b.view)))
    assert len(options)==1 and options[0]['capability_id']=='proposal.method.design'
    assert value['request_id'] in options[0]['description']
    assert 'revision:parent' not in options[0]['description']
    assert b.parent in revision.pending_requests(b.view)


def test_diagnostic_context_preserves_current_target_and_parent(bound,monkeypatch):
    b=bound; value=request(b); update=stage(b,value)
    b.collections['revision_requests'][value['request_id']]=update.value
    monkeypatch.setattr(revision,'invocation_request',lambda *a:value)
    system=revision.revision_system(b.view,'author','Original system',role='proposer')
    assert 'current_scientific_target' in system and 'unresolved_parent' in system
    assert 'not a Reviewer rejection' in system and 'review_execution_ref' in system
    assert revision.revision_system(b.view,'review','Original system',role='scientific_reviewer')=='Original system'


def test_diagnosed_source_is_removed_from_preparation_policy_options(bound,monkeypatch):
    from edara.agent import preparation_selection as selection, preparation_resources, execution_state, research_capability_routing
    b=bound; value=request(b); update=stage(b,value)
    b.collections['revision_requests'][value['request_id']]=update.value
    monkeypatch.setattr(selection,'current',lambda v: {'enabled':True})
    monkeypatch.setattr(execution_state,'read_skill_executions',lambda v:[])
    monkeypatch.setattr(research_capability_routing,'outputs_by_node',lambda v:{})
    monkeypatch.setattr(preparation_resources,'requirements',lambda v:[(b.target,'current-author',{})])
    context=SimpleNamespace(store=SimpleNamespace(view=b.view),plan=dict(nodes=[b.node]))
    assert selection.available(context)==[]
