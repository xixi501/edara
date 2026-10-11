from copy import deepcopy
from pathlib import Path
import json

import pytest

from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.effective_budget import calculate, capture, snapshot, admission_issues, validate_policy_binding
from edara.agent.store_v2 import ObjectRef, StateStoreError
from edara.agent.task_state import CAPSULE_SCHEMA
from edara.agent.contracts import canonical_json_bytes
from edara.agent.policy import validate_agent_policy_view_v3
from edara.agent.run_control import remaining_budget
from budget_fixture import _policy, BASE_URL, MODEL
from test_experiment_commitment import grant, policy_case
import control_fixture as f


def _reserve(ledger, name, inputs, outputs=1):
    ledger.bind_request(name, 'd' * 64)
    return ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=inputs, output_token_limit=outputs)


def _task_budget(cost=18147725, calls=268, inputs=3611129, outputs=1554731):
    return dict(cost_microusd=cost, model_calls=calls, input_tokens=inputs, output_tokens=outputs, steps=580)


def _setup(store, binding, monkeypatch):
    original = f.initialize_task
    def initialize(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign'] = binding
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        root['hard_budget']['max_cost_microusd'] = 20000000
        original(store, root)
    monkeypatch.setattr(f, 'initialize_task', initialize)
    return f.setup(store, initialize=True)


def test_actual_campaign_gap_is_visible_after_discarded_suffix_and_shadow_cost(tmp_path):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=20000000, max_tokens=20000000, max_calls=1000), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='discarded-suffix') as ledger:
        _reserve(ledger, 'historical-charge', 4104612)
    with CampaignLedger(binding, scope_id='successor', ancestor_scopes=('discarded-suffix',)) as ledger:
        remaining, campaign = calculate(_task_budget(), ledger.receipt())
        assert campaign['cost_microusd'] == remaining['cost_microusd'] == 15895386
        assert remaining['model_calls'] == 268
        assert ledger.receipt()['attempts'][0]['status'] == 'billing_uncertain'
    with CampaignLedger(binding, scope_id='local-comparison') as ledger:
        _reserve(ledger, 'shadow', 98)
    with CampaignLedger(binding, scope_id='successor') as ledger:
        assert calculate(_task_budget(), ledger.receipt())[0]['cost_microusd'] == 15895286


def test_capture_replay_and_policy_use_saved_authority_without_external_read(tmp_path, monkeypatch):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=20000000, max_tokens=20000000), scope_limits_microusd={})
    with f.open_store(tmp_path/'run', create=True) as store:
        loop, policy, transport, *_ = _setup(store, binding, monkeypatch)
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            _reserve(ledger, 'old-unrelated', 998)
            projection = capture(store, ledger)
            row = snapshot(store.view(), projection)
            assert projection['remaining_budget']['cost_microusd'] == 19999000
            policy_view, _ = policy_case()
            policy_view.update(source_state_ref=store.head().as_dict(), remaining_budget=deepcopy(projection['remaining_budget']), effective_budget=projection)
            validate_agent_policy_view_v3(policy_view)
            validate_policy_binding(store.view(), policy_view)
            wrong = deepcopy(policy_view); wrong['remaining_budget']['cost_microusd'] += 1
            with pytest.raises(Exception, match='captured campaign authority'):
                validate_agent_policy_view_v3(wrong)
            _reserve(ledger, 'later-review', 998)
            assert snapshot(store.view(), projection) == row
        monkeypatch.setattr(CampaignLedger, 'budget_evidence', lambda *_: (_ for _ in ()).throw(AssertionError('Replay read live budget')))
        assert store.verify()['verdict'] == 'passed'


def test_pending_policy_reuses_captured_snapshot_after_store_reopen(tmp_path, monkeypatch):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=20000000, max_tokens=20000000), scope_limits_microusd={})
    with f.open_store(tmp_path/'run', create=True) as store:
        loop, policy, transport, *_ = _setup(store, binding, monkeypatch)
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            transport.ledger = ledger
            transport.pause_next = True
            def interrupt(call_id):
                raise InterruptedError('Exit after request preparation')
            transport.obtain = interrupt
            with pytest.raises(InterruptedError):
                loop.select_next(created_at=f.NOW, policy_model=policy)
            before = policy.pending_view()
            assert before['effective_budget']
            count = len(store.view().references('effective_budgets'))
    with f.open_store(tmp_path/'run') as store:
        loop, policy, transport, *_ = f.setup(store)
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            transport.ledger = ledger
            transport.pause_next = True
            _reserve(ledger, 'cost-after-interruption', 1000)
            loop.select_next(created_at=f.NOW, policy_model=policy)
            assert len(store.view().references('effective_budgets')) == count
            turns = [store.read_object(ref) for _, ref in store.view().references('turn_decisions')]
            actual = store.read_object(ObjectRef.parse(turns[-1]['policy_view_ref']))
            assert actual == before
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('dimension', ['money', 'calls', 'inputs', 'outputs', 'total_tokens', 'allocation_spent'])
def test_whole_remaining_plan_rejected_before_first_subject_for_each_authority(dimension):
    projection = dict(remaining_budget=_task_budget(cost=1000, calls=10, inputs=1000, outputs=1000),
                      campaign_remaining=dict(cost_microusd=1000, model_calls=10, total_tokens=2000))
    preflight = dict(new_request_count=2, estimated_new_cost_microusd=100,
                     ports=[dict(new_request_count=2, input_token_assumption=20, output_token_limit=10)])
    commitment = grant(collection_cost_limit_microusd=300, collection_call_limit=4, analysis_review_reserve_microusd=50)
    spent = dict(model_calls=0, cost_microusd=0)
    assert admission_issues(preflight, projection, commitment, spent) == []
    if dimension == 'money': projection['remaining_budget']['cost_microusd'] = 149
    elif dimension == 'calls': projection['remaining_budget']['model_calls'] = 1
    elif dimension == 'inputs': projection['remaining_budget']['input_tokens'] = 39
    elif dimension == 'outputs': projection['remaining_budget']['output_tokens'] = 19
    elif dimension == 'total_tokens': projection['campaign_remaining']['total_tokens'] = 59
    else: spent.update(model_calls=3, cost_microusd=201)
    assert admission_issues(preflight, projection, commitment, spent)


def test_resume_funds_only_remaining_requests_but_keeps_unknown_experiment_charge():
    projection = dict(remaining_budget=_task_budget(cost=75, calls=1, inputs=30, outputs=10),
                      campaign_remaining=dict(cost_microusd=75, model_calls=1, total_tokens=40))
    plan = dict(new_request_count=1, estimated_new_cost_microusd=25,
                ports=[dict(new_request_count=1, input_token_assumption=20, output_token_limit=10)])
    allocation = grant(collection_cost_limit_microusd=100, collection_call_limit=3)
    assert admission_issues(plan, projection, allocation, dict(model_calls=2, cost_microusd=75)) == []
    assert 'remaining_plan_exceeds_experiment_allocation' in admission_issues(plan, projection, allocation, dict(model_calls=2, cost_microusd=76))


def test_native_collection_rechecks_later_campaign_spend_before_any_subject(tmp_path, monkeypatch):
    import api_research_fixture as api
    import native_proposal_fixture as native
    from test_experiment_commitment import commitment
    from test_agent_native_proposal import advance_to
    from edara.agent.proposal_skills import MinimumExperimentDesignSkill
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=1000000, max_calls=1000, max_tokens=20000000), scope_limits_microusd={})
    original = api.initialize_task
    def initialize(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        config['campaign'] = binding
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes(config)).as_dict()
        spec = MinimumExperimentDesignSkill(None, native.p.FakeProposer(), composite='v2').skill_spec
        root['skill_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_json_bytes([spec])).as_dict()
        original(store, root)
    monkeypatch.setattr(api, 'initialize_task', initialize)
    compiler, _ = api.fake_compiler(monkeypatch, tmp_path)
    with api.open_store(tmp_path/'run') as store:
        loop, policy, subject, _ = api.setup(store, compiler, topic='concentration')
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            policy.transport.ledger = ledger
            subject.ledger = ledger
            subject.bind_request = lambda *a, **k: None
            policy.transport.decision_transform = lambda view, action, value: (
                value | {'experiment_commitment': commitment(collection_cost_limit_microusd=100000,
                    analysis_review_reserve_microusd=10000, collection_call_limit=20)}
                if action.get('experiment_commitment_schema') else value)
            advance_to(loop, policy, 'experiment.subject_api.run')
            assert subject.calls == []
            _reserve(ledger, 'later-review-and-shadow', 989999)
            loop.step(created_at=api.NOW, policy_model=policy)
            assert loop.status()['reason_code'] == 'experiment_plan_unaffordable'
            assert subject.calls == []
            assert not store.view().references('subject_calls')
            saved = store.view().references('collection_admissions')
            assert len(saved) == 1
            admission = json.loads(store.read_blob(saved[0][1]))
            assert 'remaining_plan_and_review_reserve_exceed_effective_budget' in admission['issues']
            # The full native replay consumes only the saved receipt evidence.
        assert store.verify()['verdict'] == 'passed'


@pytest.mark.parametrize('field', ['policy', 'pricing', 'campaign', 'manifest', 'config_policy', 'source', 'ancestry'])
def test_tampered_authority_or_source_is_rejected_before_commit(tmp_path, monkeypatch, field):
    from edara.llm.budget import policy_sha256
    from edara.agent.effective_budget import EVIDENCE, SCHEMA
    from edara.agent.store_v2 import CommitBatch, StateUpdate, canonical_bytes, digest
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=20000000, max_tokens=20000000), scope_limits_microusd={})
    with f.open_store(tmp_path/'run', create=True) as store:
        _setup(store, binding, monkeypatch)
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            evidence = ledger.budget_evidence()
        view = store.view()
        if field in {'policy', 'pricing'}:
            if field == 'policy': evidence['receipt']['policy']['max_cost_microusd'] = 50000000
            else: evidence['receipt']['policy']['pricing'][0]['input_microusd_per_million_tokens'] = 1
            evidence['receipt']['policy_sha256'] = policy_sha256(evidence['receipt']['policy'])
        elif field == 'campaign': evidence['campaign']['directory'] += '-other'
        elif field == 'ancestry': evidence['ancestor_scopes'] = ['unrelated-generation']
        elif field == 'manifest':
            manifest = json.loads(evidence['manifest_utf8']); manifest['policy']['max_cost_microusd'] = 50000000
            evidence['manifest_utf8'] = json.dumps(manifest)
        elif field == 'config_policy':
            # A legitimate campaign policy still cannot validate against an unrelated frozen pricing table.
            from edara.agent.effective_budget import validate_authority
            config = dict(campaign=binding, billing_policy=deepcopy(evidence['receipt']['policy']))
            config['billing_policy']['pricing'][0]['model'] += '-other'
            with pytest.raises(StateStoreError, match='frozen billing'):
                validate_authority(evidence, config)
            return
        ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(evidence))
        from edara.agent.task_state import read_task_root
        task = {k:v for k,v in remaining_budget(view).items() if k in {'cost_microusd','model_calls','input_tokens','output_tokens','steps'}}
        remaining, campaign = calculate(task, evidence['receipt'])
        body = dict(schema_version=SCHEMA, source_state_ref=view.state_ref.as_dict(),
            config_ref=read_task_root(view)['config_capsule'], evidence_ref=ref.as_dict(), task_remaining=task,
            remaining_budget=remaining, campaign_remaining=campaign)
        if field == 'source': body['source_state_ref']['sequence'] -= 1
        body['snapshot_id'] = 'budget-' + digest(body)
        row = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(body))
        with pytest.raises(StateStoreError):
            store.commit(view.state_ref, CommitBatch((StateUpdate('budget_evidence',ref.sha256,ref),
                StateUpdate('effective_budgets',body['snapshot_id'],row)), reason='effective_budget_captured'))


def test_pricing_amendment_proof_replays_without_campaign_files(tmp_path, monkeypatch):
    import hashlib
    from edara.agent.campaign_pricing import amend_usd_campaign_pricing
    from edara.agent.effective_budget import validate_authority
    policy = _policy(max_cost=20000000, max_tokens=20000000)
    binding = create_usd_campaign(tmp_path/'campaign', policy=policy, scope_limits_microusd={})
    price = deepcopy(policy['pricing'][0]); price['model'] += '-extra'; price['response_model_aliases'] = [price['model']]
    amend_usd_campaign_pricing(binding, price=price,
        expected_receipt_sha256=hashlib.sha256((tmp_path/'campaign'/'research.json').read_bytes()).hexdigest(), reason='Explicit fake test price addition')
    with CampaignLedger(binding, scope_id='test') as ledger:
        evidence = ledger.budget_evidence()
    assert len(evidence['policy_files']) == 2
    config = dict(campaign=binding, billing_policy=policy)
    validate_authority(evidence,config)
    corrupt = deepcopy(evidence)
    key = next(k for k in corrupt['policy_files'] if k.endswith('.receipt.json'))
    corrupt['policy_files'][key] += ' '
    with pytest.raises(StateStoreError,match='Previous USD receipt changed'):
        validate_authority(corrupt,config)
    corrupt = deepcopy(evidence)
    key = next(k for k in corrupt['policy_files'] if not k.endswith('.receipt.json'))
    value=json.loads(corrupt['policy_files'][key]); value['binding']['directory'] += '-other'
    corrupt['policy_files'][key]=json.dumps(value)
    with pytest.raises(StateStoreError,match='explicit bound amendment'):
        validate_authority(corrupt,config)


def test_scope_allocation_and_unknown_spend_reduce_shared_authority(tmp_path):
    from edara.agent.effective_budget import scope_remaining
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=20000000, max_tokens=20000000),
        scope_limits_microusd={'production':2000})
    with CampaignLedger(binding,scope_id='production') as ledger:
        _reserve(ledger,'owned',998)
        evidence=ledger.budget_evidence()
        assert scope_remaining(evidence)==1000
        value=calculate(_task_budget(),evidence['receipt'],scope_remaining=scope_remaining(evidence))[0]
        assert value['cost_microusd']==1000
        # Missing binding after a crash remains charged conservatively.
        evidence['scope_bindings'].clear()
        assert scope_remaining(evidence)==1000


def test_prepared_subject_uses_existing_task_reservation_once_without_campaign_credit(monkeypatch):
    from edara.agent import effective_budget as budgets
    from edara.agent.store_v2 import ObjectRef
    from types import SimpleNamespace
    ref=ObjectRef('run-fixture', 'run_capsule', CAPSULE_SCHEMA, 'a'*64, 1)
    card={'test':'exact current card'}
    call=dict(phase='prepared',request_ref=ref.as_dict())
    request=dict(execution_card_sha256=budgets.canonical_card(card))
    evidence=dict(manifest_utf8=json.dumps({'scope_limits_microusd':{}}),scope_id='scope',
        receipt={'fixture':'receipt'})
    row=dict(task_remaining=dict(model_calls=0,cost_microusd=50,input_tokens=0,output_tokens=0,steps=2),
        evidence_ref=ref.as_dict())
    records={'saved-call':call,ref:request}
    view=SimpleNamespace(references=lambda _: [('request','saved-call')],read_object=lambda r:records[r],
        read_blob=lambda _:json.dumps(evidence).encode())
    monkeypatch.setattr(budgets,'snapshot',lambda *_:row)
    monkeypatch.setattr('edara.agent.run_control.subject_request_reservation',lambda *_:
        dict(calls=1,cost_microusd=25,input_tokens=20,output_tokens=10))
    receipt=_policy(max_calls=1,max_cost=75,max_tokens=30)
    monkeypatch.setattr(budgets,'validate_budget_receipt',lambda _:None)
    evidence['receipt']=dict(policy=receipt,totals=dict(charged_cost_microusd=0,attempted_calls=0,charged_tokens=0))
    credit, remaining=budgets.collection_authority(view,card,{})
    assert credit==dict(model_calls=1,cost_microusd=25,input_tokens=20,output_tokens=10,steps=0)
    assert remaining==dict(model_calls=1,cost_microusd=75,input_tokens=20,output_tokens=10,steps=2)
    # A campaign charge is never credited simply because the task request is prepared.
    evidence['receipt']['totals']['charged_cost_microusd']=60
    assert budgets.collection_authority(view,card,{})[1]['cost_microusd']==15
    # Dispatched, captured and failed attempts receive no task credit.
    call['phase']='dispatched'
    assert budgets.collection_authority(view,card,{})[0]['model_calls']==0
