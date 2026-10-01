from copy import deepcopy

import pytest

from edara.agent.experiment_commitment import SCHEMA, validate_commitment
from edara.agent.policy import validate_policy_decision_v2
from edara.agent.campaign_budget import CampaignLedger, create_usd_campaign
from edara.agent.store_v2 import StateStoreError, StateRef
from edara.errors import ArtifactValidationError
from edara.llm.budget import LLMBudgetError
from budget_fixture import _policy, BASE_URL, MODEL
from test_agent_policy_adapter import _native_view


def commitment(**changes):
    return dict(schema_version=SCHEMA, key_uncertainty='Does the intervention change the declared measurement?',
        scope_reason='Resolve feasibility before increasing investment.', collection_cost_limit_microusd=120,
        collection_call_limit=2, analysis_review_reserve_microusd=50,
        continue_conditions=['The declared measurement is identifiable.'],
        upgrade_conditions=['The exploratory uncertainty is resolved.'],
        revise_conditions=['Measurement assumptions are unsupported.'],
        shelve_conditions=['Remaining information gain does not justify the resources.']) | changes


def grant(**changes):
    return dict(commitment=commitment(**changes), turn_id='turn-allocation',
        source_state_ref=StateRef('test-run', 5, 'a'*64).as_dict(),
        policy_view_sha256='b'*64, experiment_scope='exploratory',
        materials=dict(candidate_sha256='c'*64, method_sha256='d'*64))


def policy_case():
    view = _native_view()
    view['legal_actions'] = [dict(action_id='experiment', action_type='execute_skill',
        capability_id='proposal.experiment.design', description='Design the selected experiment.',
        plan_node_id='design', experiment_scope='exploratory', scope_reason='Explore the declared uncertainty.',
        experiment_commitment_schema=SCHEMA, commitment_materials=grant()['materials'])]
    value = dict(schema_version='edara.agent-policy-decision/v2', decision_type='execute_action',
        selected_action_id='experiment', reason_code='resolve_uncertainty', add_nodes=[], research_intent=None,
        experiment_commitment=commitment())
    return view, value


def test_policy_requires_bounded_commitment_only_for_versioned_action():
    view, value = policy_case()
    assert validate_policy_decision_v2(value, view=view)['experiment_commitment'] == commitment()
    for bad in (None, commitment(collection_call_limit=True), commitment(continue_conditions=[]),
                commitment(collection_cost_limit_microusd=5000)):
        with pytest.raises(ArtifactValidationError):
            validate_policy_decision_v2(value | {'experiment_commitment': bad}, view=view)
    action = view['legal_actions'][0]
    del action['experiment_commitment_schema'], action['commitment_materials']
    old = {k:v for k,v in value.items() if k != 'experiment_commitment'}
    assert 'experiment_commitment' not in validate_policy_decision_v2(old, view=view)
    with pytest.raises(ArtifactValidationError):
        validate_policy_decision_v2(value, view=view)


def test_parameterized_policy_preserves_allocation():
    view, value = policy_case()
    view.update(schema_version='edara.agent-policy-view/v4', materials=[])
    decision = dict(schema_version='edara.agent-skill-selection/v1', capability_id='proposal.experiment.design',
        reason_code=value['reason_code'], material_ids=[], research_intent=None,
        experiment_commitment=commitment())
    assert validate_policy_decision_v2(decision, view=view)['experiment_commitment'] == commitment()


def reserve(ledger, name, allocation):
    ledger.bind_request(name, 'e'*64, experiment_commitment=allocation)
    return ledger.reserve(base_url=BASE_URL, model=MODEL, input_token_upper_bound=40, output_token_limit=10)


@pytest.mark.parametrize('limit', ['cost', 'calls'])
def test_allocation_survives_unknown_response_and_successor_scope(tmp_path, limit):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=1000), scope_limits_microusd={})
    allocation = grant(**({'collection_cost_limit_microusd':90} if limit == 'cost' else {'collection_call_limit':1}))
    with CampaignLedger(binding, scope_id='old') as ledger:
        first = reserve(ledger, 'first', allocation)
    with CampaignLedger(binding, scope_id='successor', ancestor_scopes=('old',)) as ledger:
        assert ledger.attempt_record(first)['status'] == 'billing_uncertain'
        with pytest.raises(LLMBudgetError, match='allocation is exhausted'):
            reserve(ledger, 'second', allocation)
        assert ledger.receipt()['totals']['attempted_calls'] == 1
        ledger.bind_request('first', 'e'*64, experiment_commitment=allocation)
        ledger.check_request(ledger.attempt_record(first), request_id='first', request_sha256='e'*64)
        altered = deepcopy(allocation)
        altered['commitment']['collection_cost_limit_microusd'] += 100
        with pytest.raises(StateStoreError, match='cannot be changed'):
            ledger.bind_request('changed', 'f'*64, experiment_commitment=altered)


def test_collection_cannot_spend_followup_reserve(tmp_path):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=100), scope_limits_microusd={})
    with CampaignLedger(binding, scope_id='current') as ledger:
        with pytest.raises(LLMBudgetError, match='analysis/review reserve'):
            reserve(ledger, 'first', grant())
        assert ledger.receipt()['totals']['attempted_calls'] == 0


def test_unbound_reservation_cannot_reset_experiment_allowance(tmp_path):
    binding = create_usd_campaign(tmp_path/'campaign', policy=_policy(max_cost=1000), scope_limits_microusd={})
    from edara.llm.budget import LLMBudgetLedger
    with CampaignLedger(binding, scope_id='old') as ledger:
        LLMBudgetLedger.reserve(ledger, base_url=BASE_URL, model=MODEL,
                               input_token_upper_bound=40, output_token_limit=10)
    with CampaignLedger(binding, scope_id='new') as ledger:
        with pytest.raises(LLMBudgetError, match='call allocation'):
            reserve(ledger, 'next', grant(collection_call_limit=1))



def test_budget_stop_saves_progress_and_does_not_attempt_remaining_grid(tmp_path):
    from test_subject_api import _store, _collection_fixture, _collection_plan, CollectionPort
    from edara.agent.subject_api import SubjectCallFailure
    class BoundedPort(CollectionPort):
        attempts = 0
        def invoke(self, **kwargs):
            self.attempts += 1
            if self.attempts == 2:
                raise SubjectCallFailure('Reserved input would exceed allocation.', status='failed',
                    usage=dict(input_tokens=0, output_tokens=0, cost_microusd=0, model_calls=0),
                    receipt=dict(status='failed', budget_stop='experiment_budget_exhausted'))
            return super().invoke(**kwargs)
    port = BoundedPort()
    with _store(tmp_path) as store:
        workspace, skill, call = _collection_fixture(store, _collection_plan(repetitions=4), port)
        for _ in range(2):
            with pytest.raises(LLMBudgetError, match='Reserved input'):
                skill.execute(call)
            assert port.attempts == 2
            calls = [store.read_object(ref) for _, ref in store.view().references('subject_calls')]
            assert len(calls) == 2 and all(row['phase'] == 'received' for row in calls)
        store.verify()


def test_subject_port_preserves_classified_budget_stop():
    from edara.agent.subject_api import LLMSubjectModelPort, SubjectCallFailure
    class Client:
        def chat(self, *args, **kwargs):
            raise LLMBudgetError('experiment_reserve_protected', 'Protect followup analysis.')
    port = LLMSubjectModelPort(Client(), identity=dict(adapter_id='fake', model_id=MODEL, provider_endpoint_id='offline'))
    with pytest.raises(SubjectCallFailure) as caught:
        port.invoke(request_id='stopped', model=MODEL, messages=[], parameters={})
    assert caught.value.receipt['budget_stop'] == 'experiment_reserve_protected'
    assert caught.value.usage['model_calls'] == 0
