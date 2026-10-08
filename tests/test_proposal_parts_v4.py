"""The new contract keeps bounded recovery, scoped repairs and source failures."""
from copy import deepcopy
import inspect
import pytest
from edara.agent.proposal_composition import CompositeOutputExhausted
import test_proposal_local_drafts as legacy


@pytest.mark.parametrize('case', [
    legacy.test_v3_repair_has_full_candidate_source_and_error_history,
    legacy.test_v3_step_identifier_rejected_before_frozen_procedures,
    legacy.test_v3_assembly_routes_owner_and_preserves_unrelated_receipts,
    legacy.test_v3_reopening_never_resets_leaf_limit,
    legacy.test_v3_unowned_assembly_error_stops_without_guessing,
    legacy.test_v3_split_success_is_reused_through_later_assembly_repair,
    legacy.test_v3_assembly_repair_rejects_unreported_changes_on_every_retry,
    legacy.test_v3_indivisible_leaf_grows_only_with_confirmed_truncation,
], ids=lambda case: case.__name__.replace('test_v3_', ''))
def test_v4_preserves_bounded_recovery(case, monkeypatch):
    original = legacy.setup
    def setup(**kwargs):
        values = original(**kwargs)
        values[3].parts_version = 'v4'
        return values
    monkeypatch.setattr(legacy, 'setup', setup)
    case(**({'monkeypatch': monkeypatch} if 'monkeypatch' in inspect.signature(case).parameters else {}))


def test_v4_unowned_upstream_source_stops_after_one_received_response():
    _, _, model, port, args = legacy.setup()
    port.parts_version = 'v4'
    args = deepcopy(args)
    args['method']['formalism'] = []
    with pytest.raises(CompositeOutputExhausted, match='unowned contract'):
        port.design_experiment_parts(**args)
    assert len(model.requests) == len(model.drafts) == 1
    draft, receipt = model.drafts[0]
    assert draft['status'] == 'unvalidated'
    assert draft['candidate'] is not None
    assert draft['diagnostics'][0]['owner'] is None
    assert draft['contract_version'] == 'edara.proposal-part-contract/v2'
    assert receipt['cost_microusd'] == 1
