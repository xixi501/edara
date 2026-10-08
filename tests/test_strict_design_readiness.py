from copy import deepcopy
from types import SimpleNamespace

import pytest

from edara.agent import design_readiness as readiness, stage_boundary as boundary
from edara.agent.store_v2 import ObjectRef, StateRef, StateStoreError, digest
from edara.agent.skill_contracts import canonical_sha256

RUN = '38027665-ed8c-44e3-bfe5-286d3003c5b1'
NOW = '2026-10-06T00:00:00Z'


def ref(kind, sha, schema='fixture/v1'):
    return ObjectRef.parse(dict(schema_version='edara.agent-object-ref/v2', run_id=RUN,
        kind=kind, object_schema=schema, sha256=sha, size_bytes=1))


@pytest.fixture
def case(monkeypatch):
    from edara.agent import native_proposal_state, proposal_contracts, plan_state, execution_state
    from edara.agent import research_revision, execution_preflight, experiment_commitment, effective_budget
    experiment = dict(execution_target='subject_api', analysis_plan={})
    experiment_sha = canonical_sha256(experiment)
    card = dict(execution_target='subject_api', experiment_plan_sha256=experiment_sha,
        candidate_sha256='c'*64, method_sha256='d'*64, evidence_view_sha256='e'*64)
    card_sha = canonical_sha256(card)
    card_ref = ref('research_artifact', card_sha)
    experiment_ref = ref('research_artifact', experiment_sha)
    producer_ref = ref('skill_execution', 'f'*64)
    budget_ref = ref('run_capsule', 'b'*64)
    state = StateRef.parse(dict(schema_version='edara.agent-state-ref/v2', run_id=RUN, sequence=10, sha256='a'*64))
    values = {card_ref:card, experiment_ref:experiment,
        producer_ref:dict(skill_invocation=dict(plan_node_id='card'))}
    references = {('research_artifacts',card_sha):card_ref,
        ('research_artifacts',experiment_sha):experiment_ref, ('executions','producer'):producer_ref,
        ('effective_budgets','budget'):budget_ref}
    class View:
        state_ref = state
        replaying = False
        def reference(self, collection, key): return references.get((collection,key))
        def references(self, collection): return [(k,r) for (c,k),r in references.items() if c==collection]
        def read_object(self, reference): return values[reference]
        def version_sequence(self, collection, key): return versions.get((collection,key),9)
    view = View()
    versions = {}
    design = dict(execution_card_sha256=card_sha,execution_id='producer',producer_ref=producer_ref.as_dict(),
        state_ref=state.as_dict(),oracle=dict(supported=True))
    oracle = dict(supported=True,reason=None)
    preflight = dict(experiment_sha256=experiment_sha,issues=[],estimated_new_cost_microusd=7)
    nodes = [dict(node_id='card',state='verified',dependencies=['review']),
        dict(node_id='review',state='verified',dependencies=[])]
    pending = []
    # These inputs stand for already validated Review/card contracts; this fixture
    # isolates the new joint gate rather than recreating the research workflow.
    monkeypatch.setattr(native_proposal_state,'derive_proposal_completion',lambda v: dict(material_refs=dict(execution_card=card_ref.as_dict())))
    monkeypatch.setattr(proposal_contracts,'validate_complete_execution_card',lambda c:c)
    monkeypatch.setattr(proposal_contracts,'compile_complete_execution_card',lambda **kw:deepcopy(card))
    monkeypatch.setattr(execution_state,'read_skill_execution',lambda v,r:values[r])
    monkeypatch.setattr(plan_state,'read_plan',lambda v:dict(nodes=nodes))
    monkeypatch.setattr(research_revision,'pending_requests',lambda v:pending)
    monkeypatch.setattr(boundary,'oracle_diagnostic',lambda c:deepcopy(oracle))
    monkeypatch.setattr(execution_preflight,'frozen_subject_config',lambda v:{'frozen':True})
    monkeypatch.setattr(experiment_commitment,'commitment_for_inputs',lambda v,e:{'commitment':{},'effective_budget':{}})
    monkeypatch.setattr(effective_budget,'budget_arguments',lambda v,e:dict(effective_budget=dict(snapshot_ref=budget_ref.as_dict())))
    monkeypatch.setattr(execution_preflight,'retained_request_keys',lambda v,c:((),[]))
    monkeypatch.setattr(execution_preflight,'execution_preflight',lambda e,**kw:deepcopy(preflight))
    monkeypatch.setattr(boundary,'current_design',lambda v:deepcopy(design))
    monkeypatch.setattr(boundary,'_latest',lambda v:(ref('run_capsule','1'*64),dict(schema_version=boundary.SCHEMA,action='arm',design=None)))
    return SimpleNamespace(view=view,design=design,oracle=oracle,preflight=preflight,nodes=nodes,
        pending=pending,references=references,versions=versions,card=card)


@pytest.mark.parametrize('failure', ['oracle','design','collection','wrong_preflight','revision','dependency','budget'])
def test_oracle_and_preflight_block_design_ready(case, failure):
    assert readiness.report(case.view,case.design)['ready']
    if failure=='oracle': case.oracle.update(supported=False,reason='unsupported_probability_definition')
    if failure in {'design','collection'}:
        case.preflight['issues']=[dict(kind='experiment_call_limit_exceeded' if failure=='design' else 'analysis_capability_gap',blocks=failure)]
    if failure=='wrong_preflight': case.preflight['experiment_sha256']='0'*64
    if failure=='revision': case.pending.append(dict(request_id='revision-pending'))
    if failure=='dependency': case.nodes[1]['state']='ready'
    if failure=='budget':
        case.references[('model_calls','new-call')]=ref('model_call','2'*64)
        case.versions[('model_calls','new-call')]=10
    checked=readiness.report(case.view,case.design)
    assert not checked['ready'] and checked['issues']
    assert boundary.status(case.view)['state']=='design_blocked'


def test_readiness_uses_exact_reviewed_experiment(case,monkeypatch):
    from edara.agent import execution_preflight, proposal_contracts
    seen=[]
    previous=execution_preflight.execution_preflight
    def inspect(experiment,**kwargs):
        seen.append(canonical_sha256(experiment))
        return previous(experiment,**kwargs)
    monkeypatch.setattr(execution_preflight,'execution_preflight',inspect)
    assert readiness.report(case.view,case.design)['ready']
    assert seen==[case.card['experiment_plan_sha256']]
    monkeypatch.setattr(proposal_contracts,'compile_complete_execution_card',lambda **kw:dict(case.card,repetitions=999))
    checked=readiness.report(case.view,case.design)
    assert checked['issues']==[dict(kind='reviewed_experiment_card_mismatch')]


def record(case, schema, report):
    body=dict(schema_version=schema,scope_id='scope',source_state_ref=case.view.state_ref.as_dict(),
        previous_ref=None,until='design_ready',action='reached',created_at=NOW,reason='Reviewed design.',
        design=case.design,inherited_from=None)
    if schema==boundary.SCHEMA_V2: body['readiness']=report
    return dict(body,boundary_id='stage-boundary-'+digest(body))


def test_v1_history_preserved_and_v2_requires_readiness(case):
    old=record(case,boundary.SCHEMA,None)
    old['design']['oracle']['supported']=False
    old['boundary_id']='stage-boundary-'+digest({k:v for k,v in old.items() if k!='boundary_id'})
    assert boundary._validate_record(old)==old
    case.view.replaying=True
    case.oracle['supported']=False
    assert boundary.status(case.view)['state']=='awaiting_release'
    case.view.replaying=False
    assert boundary.status(case.view)['state']=='design_blocked'
    value=readiness.report(case.view,case.design)
    with pytest.raises(StateStoreError,match='complete ready'):
        boundary._validate_record(record(case,boundary.SCHEMA_V2,value))


def test_v2_report_binds_card_state_and_zero_subject(case):
    value=readiness.report(case.view,case.design)
    assert boundary._validate_record(record(case,boundary.SCHEMA_V2,value))
    for key,bad in [('execution_card_sha256','0'*64),('source_state_ref',dict(value['source_state_ref'],sequence=11)),('subject_call_count',1),('subject_call_count',False)]:
        forged=dict(value,**{key:bad})
        with pytest.raises(StateStoreError,match='complete ready'):
            boundary._validate_record(record(case,boundary.SCHEMA_V2,forged))


def test_pause_captures_budget_before_versioned_reached(case,monkeypatch):
    from edara.agent import effective_budget, run_control
    events=[]
    ledger=object()
    class Store:
        def view(self): return case.view
        def head(self): return case.view.state_ref
        def commit(self,head,batch): events.append(('commit',batch))
    store=Store()
    monkeypatch.setattr(case.view,'get',lambda *args:dict(status='running'),raising=False)
    monkeypatch.setattr(effective_budget,'capture',lambda s,l:events.append(('capture',l)) or dict(snapshot_ref=readiness.report(case.view,case.design)['budget_snapshot_ref']))
    monkeypatch.setattr(run_control,'control_batch',lambda *args,**kw:SimpleNamespace(updates=()))
    monkeypatch.setattr(boundary,'_update',lambda s,**kw:events.append(('update',kw)) or 'boundary-update')
    assert not boundary.pause_if_reached(store,created_at=NOW)
    assert events==[]
    assert boundary.pause_if_reached(store,created_at=NOW,budget_ledger=ledger)
    assert [e[0] for e in events]==['capture','update','commit']
    assert events[1][1]['readiness']==readiness.report(case.view,case.design)
    assert events[1][1]['action']=='reached'
    events.clear();case.oracle['supported']=False
    assert not boundary.pause_if_reached(store,created_at=NOW,budget_ledger=ledger)
    assert events==[]


def test_v2_transition_recomputes_report_and_v1_replays(case,monkeypatch):
    import json
    from edara.agent import stage_checkpoints, effective_budget
    from edara.agent.store_v2 import CommitBatch, StateUpdate
    old_ref,old=boundary._latest(case.view)
    monkeypatch.setattr(stage_checkpoints,'execution_scope',lambda v:'scope')
    monkeypatch.setattr(case.view,'get',lambda *args:dict(status='running'),raising=False)
    monkeypatch.setattr(effective_budget,'capture',lambda *args:pytest.fail('Replay must not access a live ledger.'))
    original_read=case.view.read_object
    control_ref=ref('run_control','3'*64)
    monkeypatch.setattr(case.view,'read_object',lambda r:dict(status='paused',reason_code='stage_boundary_reached') if r==control_ref else original_read(r))
    def batch(schema):
        value=record(case,schema,readiness.report(case.view,case.design))
        value['previous_ref']=old_ref.as_dict()
        value['boundary_id']='stage-boundary-'+digest({k:v for k,v in value.items() if k!='boundary_id'})
        raw=json.dumps(value).encode()
        monkeypatch.setattr(case.view,'read_blob',lambda r:raw,raising=False)
        boundary_ref=ref('run_capsule',digest(value))
        return CommitBatch((StateUpdate('stage_boundaries',value['boundary_id'],boundary_ref),
            StateUpdate('run_control','current',control_ref)))
    valid=batch(boundary.SCHEMA_V2)
    boundary.validate_transition(case.view,valid)
    case.view.replaying=True
    boundary.validate_transition(case.view,valid)
    with monkeypatch.context() as tamper:
        forged=json.loads(case.view.read_blob(valid.updates[0].value))
        # Python considers 7 == 7.0; the persisted proof must still bind exact JSON.
        forged['readiness']['preflight']['estimated_new_cost_microusd']=7.0
        forged['boundary_id']='stage-boundary-'+digest({k:v for k,v in forged.items() if k!='boundary_id'})
        tamper.setattr(case.view,'read_blob',lambda r:json.dumps(forged).encode())
        forged_batch=CommitBatch((StateUpdate('stage_boundaries',forged['boundary_id'],ref('run_capsule',digest(forged))),
            valid.updates[1]))
        with pytest.raises(StateStoreError,match='readiness evidence'):
            boundary.validate_transition(case.view,forged_batch)
    case.oracle['supported']=False
    with pytest.raises(StateStoreError,match='readiness evidence'):
        boundary.validate_transition(case.view,valid)
    legacy=batch(boundary.SCHEMA)
    boundary.validate_transition(case.view,legacy)
    case.view.replaying=False
    with pytest.raises(StateStoreError,match='strict versioned contract'):
        boundary.validate_transition(case.view,legacy)


def test_existing_bound_release_is_not_revoked_by_collection_budget_refresh(case, monkeypatch):
    monkeypatch.setattr(boundary, '_latest', lambda v: (ref('run_capsule', '1'*64),
        dict(schema_version=boundary.SCHEMA, action='release', design=case.design)))
    case.references[('subject_calls', 'in-flight')]=ref('subject_call', '2'*64)
    case.versions[('subject_calls', 'in-flight')]=10
    result=boundary.status(case.view)
    assert result['state']=='released' and not result['readiness']['ready']
    boundary.assert_subject_allowed(case.view, case.design['execution_card_sha256'])
    case.design['oracle']['supported']=False
    with pytest.raises(boundary.StageBoundaryReached):
        boundary.assert_subject_allowed(case.view, case.design['execution_card_sha256'])


@pytest.mark.parametrize('entry', ['resume', '_finish', '_recover_pending_models', '_step'])
def test_native_boundary_consumers_share_exact_ledger(case, monkeypatch, entry):
    from edara.agent.native_loop import NativeResearchLoop
    from edara.agent import model_recovery, stage_checkpoints, cooperative_pause, review_handoff, retained_review
    ledger=object()
    loop=NativeResearchLoop.__new__(NativeResearchLoop)
    loop.store=SimpleNamespace(view=lambda:case.view)
    loop.model_ports=(SimpleNamespace(transport=SimpleNamespace(ledger=ledger)),
        SimpleNamespace(transport=SimpleNamespace(ledger=ledger)))
    loop.status=lambda **kw:dict(status='running')
    monkeypatch.setattr(case.view, 'get', lambda *args:dict(status='running'), raising=False)
    monkeypatch.setattr(model_recovery, 'active_calls', lambda v:[])
    monkeypatch.setattr(stage_checkpoints, 'record_latest', lambda s:None)
    monkeypatch.setattr(cooperative_pause, 'check_pause', lambda:None)
    monkeypatch.setattr(review_handoff, 'stop_reason', lambda v:None)
    monkeypatch.setattr(retained_review, 'awaiting_capacity', lambda v:False)
    observed=[]
    def pause(store, **kwargs):
        observed.append(kwargs['budget_ledger'])
        return True
    monkeypatch.setattr(boundary, 'pause_if_reached', pause)
    if entry=='_finish': loop._finish({}, NOW)
    else: getattr(loop, entry)(created_at=NOW)
    assert observed==[ledger]
    loop.model_ports+=(SimpleNamespace(transport=SimpleNamespace(ledger=object())),)
    with pytest.raises(StateStoreError, match='one shared campaign ledger'):
        loop._boundary_budget_ledger()


@pytest.mark.parametrize('matches', [True, False])
def test_cli_release_uses_original_campaign_scope_without_model_clients(case, monkeypatch, matches):
    import json
    from contextlib import contextmanager
    from pathlib import Path
    from edara.agent import cli, runtime, campaign_budget, stage_checkpoints
    store=SimpleNamespace(view=lambda:case.view, head=lambda:case.view.state_ref)
    @contextmanager
    def opened(*args, **kwargs):
        assert kwargs['writable'] is True
        yield store
    monkeypatch.setattr(runtime, 'open_store', opened)
    config=dict(campaign={'directory':'fake-campaign'}, billing_policy={'frozen':True}, response_model_exception={'bound':True})
    monkeypatch.setattr(runtime, 'stored_config', lambda s:config)
    monkeypatch.setattr(runtime, 'now', lambda:NOW)
    monkeypatch.setattr(stage_checkpoints, 'execution_scope', lambda v:'current-scope')
    monkeypatch.setattr(stage_checkpoints, 'ancestor_scopes', lambda v:('original-scope',))
    events=[]
    class Ledger:
        def __init__(self, binding, **kwargs):
            events.append(('open', binding, kwargs))
        def __enter__(self): return self
        def __exit__(self, *args): events.append(('close',))
        def receipt(self): return {'policy':config['billing_policy']}
    monkeypatch.setattr(campaign_budget, 'CampaignLedger', Ledger)
    monkeypatch.setattr(campaign_budget, 'policy_extends', lambda a,b:matches)
    def release(store, **kwargs):
        assert isinstance(kwargs['budget_ledger'], Ledger)
        assert kwargs['expected_state_ref']==case.view.state_ref
        events.append(('release',))
        return {'state':'released'}
    monkeypatch.setattr(boundary, 'release', release)
    args=SimpleNamespace(command='research', research_command='stage',run_dir=Path('fake-run'),
        expected_state_ref=json.dumps(case.view.state_ref.as_dict()),
        execution_card_sha256=case.design['execution_card_sha256'], reason='Fixture explicit release.')
    if matches:
        assert cli.execute(args)==({'state':'released'},0)
        assert events[-2:]==[('release',),('close',)]
    else:
        with pytest.raises(StateStoreError, match='frozen campaign'):
            cli.execute(args)
        assert events[-1]==('close',) and ('release',) not in events
    assert events[0][1:]==(config['campaign'],dict(scope_id='current-scope',
        ancestor_scopes=('original-scope',),response_model_exception=config['response_model_exception']))


def test_foreign_ledger_cannot_reuse_a_saved_ready_budget(case, monkeypatch):
    from edara.agent import effective_budget
    store=SimpleNamespace(view=lambda:case.view)
    monkeypatch.setattr(effective_budget, 'capture', lambda *args:None)
    with pytest.raises(StateStoreError, match='original campaign budget writer'):
        boundary._refresh_readiness(store,boundary.status(case.view),object())
    monkeypatch.setattr(effective_budget, 'capture', lambda *args:dict(snapshot_ref=ref('run_capsule','9'*64).as_dict()))
    with pytest.raises(StateStoreError, match='current campaign budget capture'):
        boundary._refresh_readiness(store,boundary.status(case.view),object())


@pytest.mark.parametrize('failure', ['revision', 'design', 'collection', 'wrong_preflight'])
def test_released_card_cannot_cross_new_scientific_blocker(case, monkeypatch, failure):
    monkeypatch.setattr(boundary, '_latest', lambda v: (ref('run_capsule','1'*64),
        dict(schema_version=boundary.SCHEMA_V2,action='release',design=case.design)))
    if failure=='revision': case.pending.append(dict(request_id='must-revise'))
    elif failure=='wrong_preflight': case.preflight['experiment_sha256']='0'*64
    else: case.preflight['issues']=[dict(kind='scientific_contract_gap',blocks=failure)]
    assert boundary.status(case.view)['state']=='design_blocked'
    with pytest.raises(boundary.StageBoundaryReached):
        boundary.assert_subject_allowed(case.view,case.design['execution_card_sha256'])


def test_existing_release_retains_in_flight_and_accounting_authority(case, monkeypatch):
    monkeypatch.setattr(boundary, '_latest', lambda v: (ref('run_capsule','1'*64),
        dict(schema_version=boundary.SCHEMA_V2,action='release',design=case.design)))
    case.preflight['issues']=[dict(kind='subject_response_pending',blocks='collection'),
        dict(kind='remaining_plan_exceeds_call_budget',blocks='design')]
    assert boundary.status(case.view)['state']=='released'
    boundary.assert_subject_allowed(case.view,case.design['execution_card_sha256'])
