from copy import deepcopy
import pytest
from edara.agent.evidence_pair_ranking import build_plan, select
from edara.agent.decisions import service_config, token_bound
from edara.agent.store_v2 import StateStoreError
from edara.agent.research_model_ports import GLMEvidenceReviewer


def fixture(count=35):
    technical = dict(atom_role='method', condition='rare outcome condition', mechanism='independent judgment', expected_effect='accurate estimates', source_clause='compare independent and discussion')
    atom = dict(atom_id='atom-one', technical_atom=technical)
    statements = [dict(artifact_sha256=f'{i:064x}', candidate_id=f'paper-{i}', statement=('rare outcome condition' if i % 3 else 'discussion'), exact_quote='Complete source quote.', qualifiers=['Only this setting.']) for i in range(count)]
    return dict(context_id='fixed-context', atom=atom, need=dict(atom_id='atom-one', need='boundary_condition'), statements=statements)


def test_full_pool_plan_is_stable_complete_and_capacity_bound():
    context = fixture(); setting = service_config()
    plan = build_plan([context], setting)
    reordered = deepcopy(context); reordered['statements'].reverse()
    other = build_plan([reordered], setting)
    assert plan['batches'] == other['batches']
    observed = [key for b in plan['batches'] for key in b['payload']['questions']]
    assert len(observed) == len(set(observed)) == 35
    assert set(observed) == {s['artifact_sha256'] for s in context['statements']}
    for batch in plan['batches']:
        assert token_bound(batch['payload']) <= setting['limits']['request_input_token_bound']
        assert len(batch['payload']['questions']) <= setting['max_questions']
        assert batch['payload']['state']['target_atom'] == context['atom']
        for key, statement in batch['payload']['state']['candidates'].items():
            assert statement == next(s for s in context['statements'] if s['artifact_sha256'] == key)


def test_equal_scores_match_original_lexical_top_three():
    c = fixture()
    old, _ = GLMEvidenceReviewer.relation_messages(evidence_plan={'needs':[c['need']]}, atom_set={'atoms':[c['atom']]}, statements=c['statements'])
    selected = select(c, {s['artifact_sha256']: 2 for s in c['statements']})
    assert selected == [p['statement']['statement_sha256'] for p in old]
    values = {s['artifact_sha256']: 0 for s in c['statements']}
    values[c['statements'][-1]['artifact_sha256']] = 4
    assert select(c, values)[0] == c['statements'][-1]['artifact_sha256']


@pytest.mark.parametrize('bad', [float('nan'), float('inf'), -1, 5, True])
def test_incomplete_or_invalid_scores_fail_closed(bad):
    c = fixture(3)
    values = {s['artifact_sha256']: 2 for s in c['statements']}
    with pytest.raises(StateStoreError):select(c, {})
    values[next(iter(values))] = bad
    with pytest.raises(StateStoreError):select(c, values)


def test_single_pair_capacity_failure_does_not_drop_fields():
    c = fixture(1);c['statements'][0]['exact_quote'] = 'x' * 30000
    with pytest.raises(StateStoreError, match='complete evidence pair'):
        build_plan([c], service_config())
