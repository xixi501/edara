"""Prospective capacity and monetary authority, with immutable past charges."""
from copy import deepcopy
import hashlib
import json
import pytest
from budget_fixture import _policy, BASE_URL, MODEL
from edara.llm.budget import LLMBudgetLedger, LLMBudgetError, COST_ONLY_POLICY_SCHEMA_VERSION, validate_budget_receipt
from edara.agent import model_capacity


def test_shared_cost_budget_tracks_calls_and_tokens_without_stopping(tmp_path):
    from edara.agent.campaign_budget import create_usd_campaign, CampaignLedger
    from edara.agent.campaign_pricing import amend_usd_quota_policy
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_calls=1, max_tokens=20, max_cost=100), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='first') as ledger:
        ledger.bind_request('first', 'a'*64)
        reservation = ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=10, output_token_limit=10)
        ledger.retain_uncertain(reservation, 'network_failure')
    path = tmp_path/'campaign'/'research.json'
    raw = path.read_bytes()
    before = json.loads(raw)
    assert before['totals']['charged_cost_microusd'] == 30
    amend_usd_quota_policy(binding, expected_receipt_sha256=hashlib.sha256(raw).hexdigest(), reason='Authorized development policy.')
    with CampaignLedger(binding, scope_id='second') as ledger:
        assert ledger.receipt()['attempts'] == before['attempts']
        for i in range(2):
            ledger.bind_request('next-'+str(i), str(i)*64)
            ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=10, output_token_limit=10)
        ledger.bind_request('over-budget', 'c'*64)
        with pytest.raises(LLMBudgetError) as error:
            ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=10, output_token_limit=10)
        assert error.value.limit == 'cost'
        assert ledger.receipt()['totals']['attempted_calls'] == 3
        assert ledger.receipt()['totals']['charged_tokens'] == 60
        assert ledger.receipt()['totals']['charged_cost_microusd'] == 90
    with CampaignLedger(binding, scope_id='third') as ledger:
        assert ledger.receipt()['totals']['charged_cost_microusd'] == 90
        assert ledger.receipt()['attempts'][0] == before['attempts'][0]
        validate_budget_receipt(ledger.receipt())
    validate_budget_receipt(before)


@pytest.mark.parametrize('window,maximum,initial', [(262144,65536,16384), (1048576,131072,32768)])
def test_generic_profiles_preserve_identity_and_history(window, maximum, initial):
    from runtime_fixture import configuration
    from edara.agent.runtime_config import model_authorization
    config = configuration('evidence-prefix')
    for name, setting in config['roles'].items():
        setting['identity']['model_id'] = name + '-fixture-' + str(window)
    original = model_authorization(config)
    saved = deepcopy(original)
    roles = {name: dict(identity=role['identity'], base_url=role['base_url'],
        initial_max_tokens=initial, max_output_tokens=maximum, model_context_window=window,
        safety_margin=512, reasoning_in_output=True, source_url='https://provider.test/capabilities',
        source_checked_on='2026-10-03', verification='documented_pending_endpoint')
        for name, role in original['roles'].items()}
    profile = dict(schema_version=model_capacity.PROFILE_V2, quota_policy=model_capacity.QUOTA_POLICY, roles=roles)
    result = model_capacity._after(original, profile)
    assert original == saved
    for name, role in result['roles'].items():
        assert role['identity'] == saved['roles'][name]['identity']
        assert role['request_input_token_bound'] + role['output_reserve'] + role['safety_margin'] == window
        assert role['request_output_token_bound'] == maximum
    roles['proposer']['identity'] = dict(roles['proposer']['identity'], model_id='unbound-model')
    with pytest.raises(Exception, match='identity'):
        model_capacity._after(original, profile)


def profile_for_authorization(authorization):
    return dict(schema_version=model_capacity.PROFILE_V2, quota_policy=model_capacity.QUOTA_POLICY,
        roles={name:dict(identity=row['identity'],base_url=row['base_url'],initial_max_tokens=32768,
            max_output_tokens=131072,model_context_window=1048576,safety_margin=512,
            reasoning_in_output=True,source_url='https://provider.test/capabilities',
            source_checked_on='2026-10-03',verification='documented_pending_endpoint')
            for name,row in authorization['roles'].items()})


@pytest.mark.parametrize('partial', [False, True])
def test_review_growth_and_no_progress_preserve_independent_judgment(partial):
    from test_proposal_review_v3 import ReviewModel, inputs
    from edara.agent.proposal_review_v3 import ReviewRunner
    from edara.agent.proposal_model_ports import ProposalModelReviewer
    from edara.agent.research_work_policy import POLICY
    from edara.agent.research_memory import ContextBudgetExceeded
    from edara.agent.proposal_composition import PartCapacityUnavailable
    import test_proposal_review_v3 as review_fixture
    fixture = review_fixture.f
    class GrowingModel(ReviewModel):
        def __init__(self, *, always=False):
            super().__init__(read_bytes=1000000)
            self.maximums = []
            self.always = always
        def research_work_policy(self):
            return POLICY
        def output_capacity(self):
            return dict(initial_max_tokens=32768, max_output_tokens=131072)
        def call_proposal_review(self, *, system, prompt, max_tokens):
            self.maximums.append(max_tokens)
            self.last_request_max_tokens = max_tokens
            result = super().call_proposal_review(system=system, prompt=prompt, max_tokens=32768)
            if self.always or len(self.maximums) == 1:
                self.partial_content = '{"checked_ids":[' if partial else ''
                raise ContextBudgetExceeded('Confirmed length stop', management={'cause':'output_truncated'})
            return result
    model = GrowingModel()
    port = ProposalModelReviewer(model, fixture.REVIEWER_IDENTITY, review_version='v4')
    runner = ReviewRunner(port, inputs())
    # Exercise one whole-source unit and its exact recovery before full assembly.
    result = runner.call('read', ['source'], {'sources':[], 'source_manifest':[]}, lambda value: None)
    assert model.maximums == [32768, 65536]
    assert runner.attempts[0]['status'] == 'truncated'
    assert runner.attempts[1]['work_progress']['action'] == 'expand_output/65536'
    assert not result.get('accepted')
    model = GrowingModel(always=True)
    runner = ReviewRunner(ProposalModelReviewer(model, fixture.REVIEWER_IDENTITY, review_version='v4'), inputs())
    with pytest.raises(PartCapacityUnavailable, match='no_progress'):
        runner.call('read', ['source'], {'sources':[], 'source_manifest':[]}, lambda value: None)
    assert model.maximums == [32768, 65536, 131072]


def test_light_queries_reuse_fixed_snapshot_and_integrity_scan_remains_independent(tmp_path, monkeypatch):
    from edara.agent.store_v2 import AgentStateStoreV2, CommitBatch, StateUpdate, canonical_bytes, StateStoreError
    from edara.agent.stage_checkpoints import execution_scope, effective_sources, continued_skill_specs
    from edara.agent.task_state import TASK_CODECS as CODECS, CAPSULE_SCHEMA
    with AgentStateStoreV2.create(tmp_path/'store', codecs=CODECS, validators={'fixture':_metadata_fixture_validator}, source_manifest={}) as store:
        refs = []
        for index in range(3):
            row = dict(schema_version='edara.checkpoint-continuation/v7', branch_id='branch-'+str(index),
                new_sources={'fixture.py':str(index)*64}, skill_specs=[{'fixture':index}],
                repair={'seed':{'large':'x'*10000}, 'work_policy':{'mode':'fixture'}})
            ref = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(row))
            store.commit(store.head(), CommitBatch((StateUpdate('checkpoint_continuations', row['branch_id'], ref),)))
            refs.append(ref)
        count = []
        original = store.read_blob
        def observed(ref):
            count.append(ref)
            return original(ref)
        monkeypatch.setattr(store, 'read_blob', observed)
        assert execution_scope(store.view()) == 'branch-2'
        assert effective_sources(store.view()) == {'fixture.py':'2'*64}
        specs = continued_skill_specs(store.view()); specs.clear()
        assert continued_skill_specs(store.view()) == [{'fixture':2}]
        assert count == [refs[-1]]
        assert 'seed' not in store.view().continuation_metadata(refs[-1])['repair']
        store._blob_path(refs[0].sha256).write_bytes(b'broken')
        with pytest.raises(StateStoreError):
            store.verify()


def _metadata_fixture_validator(view, batch):
    pass


def test_new_capacity_does_not_reprice_unknown_historical_input_reservation(tmp_path):
    from test_agent_model_budget_state import create, initialize, capsule
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.model_budget_state import model_budget_usage
    with create(tmp_path/'history') as store:
        original = initialize(store)
        context = capsule(store)
        journal = ModelCallJournal(store)
        call_id = journal.prepare('unknown-original', context, parameters={'max_tokens':20})
        journal.dispatch(call_id)
        before = model_budget_usage(store.view())
        enlarged = model_capacity._after(original, profile_for_authorization(original))
        assert enlarged['roles']['proposer']['request_input_token_bound'] > original['roles']['proposer']['request_input_token_bound']
        assert model_budget_usage(store.view(), enlarged) == before


def test_cost_only_snapshot_and_policy_replay_without_live_ledger(tmp_path, monkeypatch):
    from test_effective_budget import f, _setup, policy_case
    from edara.agent.campaign_budget import create_usd_campaign, CampaignLedger
    from edara.agent.effective_budget import capture, validate_policy_binding
    from edara.agent.policy import validate_agent_policy_view_v3
    from edara.agent.store_v2 import ObjectRef, canonical_bytes
    from edara.agent.task_state import CAPSULE_SCHEMA
    from edara.agent.research_work_policy import POLICY
    billing = dict(_policy(max_cost=20000000), schema_version=COST_ONLY_POLICY_SCHEMA_VERSION,
        max_calls=None, max_total_tokens=None)
    binding = create_usd_campaign(tmp_path/'campaign', policy=billing, scope_limits_microusd={})
    original = f.initialize_task
    def initialize(store, root):
        config = json.loads(store.read_blob(ObjectRef.parse(root['config_capsule'])))
        auth = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        config.update(work_policy=POLICY, model_capacity=profile_for_authorization(auth))
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(config)).as_dict()
        original(store, root)
    monkeypatch.setattr(f, 'initialize_task', initialize)
    with f.open_store(tmp_path/'run', create=True) as store:
        _setup(store, binding, monkeypatch)
        with CampaignLedger(binding, scope_id=store.run_id) as ledger:
            projection = capture(store, ledger)
            assert projection['schema_version'] == 'edara.effective-budget/v2'
            assert projection['remaining_budget']['model_calls'] is None
            assert projection['remaining_budget']['input_tokens'] is None
            assert projection['remaining_budget']['output_tokens'] is None
            policy_view, _ = policy_case()
            policy_view.update(source_state_ref=store.head().as_dict(), remaining_budget=deepcopy(projection['remaining_budget']), effective_budget=projection)
            validate_agent_policy_view_v3(policy_view)
            validate_policy_binding(store.view(), policy_view)
        monkeypatch.setattr(CampaignLedger, 'budget_evidence', lambda *_: (_ for _ in ()).throw(AssertionError('Replay read live budget')))
        assert store.verify()['verdict'] == 'passed'


def test_cost_only_task_call_count_survives_reopen(tmp_path):
    from test_agent_task_state import create, payload, capsule, CODECS, VALIDATORS
    from edara.agent.task_state import initialize_task, read_task_root, CAPSULE_SCHEMA
    from edara.agent.store_v2 import AgentStateStoreV2, ObjectRef, canonical_bytes
    from edara.agent.call_journal import ModelCallJournal
    from edara.agent.model_budget_state import model_budget_usage
    with create(tmp_path/'run') as store:
        root = payload(store, allow_models=True)
        authorization = json.loads(store.read_blob(ObjectRef.parse(root['budget_capsule'])))
        config = {'model_capacity': profile_for_authorization(authorization)}
        root['config_capsule'] = store.put_blob('run_capsule', CAPSULE_SCHEMA, canonical_bytes(config)).as_dict()
        initialize_task(store, root)
        frozen_root = read_task_root(store.view())
        first = ModelCallJournal(store).prepare('first', capsule(store), parameters={'max_tokens':20})
        head = store.head()
    with AgentStateStoreV2.open(tmp_path/'run', codecs=CODECS, validators=VALIDATORS,
            writable=True, expected_head=head) as store:
        journal = ModelCallJournal(store)
        second = journal.prepare('second', capsule(store), parameters={'max_tokens':20})
        assert first != second
        assert model_budget_usage(store.view())['proposer']['calls'] == 2
        assert read_task_root(store.view()) == frozen_root
        assert frozen_root['hard_budget']['max_model_calls'] == 1
        assert store.verify()['verdict'] == 'passed'
