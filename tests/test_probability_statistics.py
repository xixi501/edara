"""Provisional primitive checks; not an accepted run18 analysis plan or oracle."""
import math
import pytest
from edara.agent import probability_statistics as statistics


def test_replicate_aggregation_keeps_missing_slots_and_requires_explicit_count():
    rows={'a':[.2,.7,.9],'b':[None,.4,.6]}
    median=statistics.aggregate_replicates(rows,expected_count=3,minimum_valid_count=2,method='median')
    assert median['a']['value']==.7 and median['b']['value']==.5
    assert median['b']['missing_replicates']==1
    mean=statistics.aggregate_replicates(rows,expected_count=3,minimum_valid_count=3,method='mean')
    assert mean['a']['value']==pytest.approx(.6)
    assert mean['b']['value'] is None and mean['b']['missing_reason']=='insufficient_valid_replicates'
    with pytest.raises(ValueError,match='slots'):
        statistics.aggregate_replicates({'a':[.2,.7]},expected_count=3,minimum_valid_count=2,method='mean')


def test_paired_complete_cases_and_frozen_penalty_sensitivity_are_separate():
    a={'a':.1,'b':None,'c':.7};b={'a':.3,'b':.4,'c':None}
    kwargs=dict(item_ids=['a','b','c'])
    complete=statistics.paired_metric_comparison(a,b,**kwargs,missing_rule='complete_pairs',left_penalties=None,right_penalties=None)
    assert complete['estimate']==pytest.approx(-.2) and complete['n']==1
    assert complete['excluded_items']==['b','c']
    assert complete['missing_items']==dict(left=['b'],right=['c'])
    sensitive=statistics.paired_metric_comparison(a,b,**kwargs,missing_rule='frozen_penalties',left_penalties={'b':1},right_penalties={'c':1})
    assert sensitive['differences']==pytest.approx(dict(a=-.2,b=.6,c=-.3))
    assert sensitive['n']==3 and sensitive['estimate']==pytest.approx(1/30)
    assert sensitive['missing_items']==complete['missing_items']
    with pytest.raises(ValueError,match='exact frozen'):
        statistics.paired_metric_comparison(a,b,**kwargs,missing_rule='frozen_penalties',left_penalties={},right_penalties={'c':1})


def test_pairing_rejects_unregistered_items_and_reports_empty_comparisons():
    with pytest.raises(ValueError,match='population'):
        statistics.paired_metric_comparison({'a':.1,'extra':.2},{'a':.3},item_ids=['a'],missing_rule='complete_pairs',left_penalties=None,right_penalties=None)
    empty=statistics.paired_metric_comparison({'a':None},{'a':.3},item_ids=['a'],missing_rule='complete_pairs',left_penalties=None,right_penalties=None)
    assert empty['n']==0 and empty['estimate'] is None
    assert empty['excluded_items']==['a'] and empty['missing_reason']=='no_complete_pairs'


def test_losses_match_hand_computable_values_and_clip_only_log_transform():
    r=statistics.probability_losses([0,1,.2],[1,0,1],threshold=.9999999,
        false_negative_cost=4,false_positive_cost=2,log_clip_lower=1e-6,log_clip_upper=1-1e-6)
    assert r['brier']==pytest.approx([1,1,.64])
    assert r['decision_loss']==[4,2,4]
    assert r['log_loss']==pytest.approx([-math.log(1e-6),-math.log(1e-6),-math.log(.2)])


def test_tail_subset_uses_true_probability_and_strict_cutoff():
    r=statistics.tail_probability_error([.1,.8,.6],[.05,.15,.2],cutoff=.2)
    assert r['value']==pytest.approx(.2125) and r['n']==2 and r['selected_indices']==[0,1]
    empty=statistics.tail_probability_error([.5],[.2],cutoff=.2)
    assert empty['value'] is None and empty['missing_reason']=='empty_tail_subset'


def test_membership_baseline_is_explicit_and_distinct_from_the_compared_arm():
    r=statistics.shift_concentration([.2,.4,.6],[.3,.6,.7],
        membership_probabilities=[.4,.2,.6],threshold=.5,width=.2)
    assert r['n_inside']==1 and r['n_outside']==2
    assert r['absolute']['value']==pytest.approx(2/3)
    assert r['signed']['value']==pytest.approx(2/3)


def test_signed_cancellation_and_empty_bands_remain_undefined():
    r=statistics.shift_concentration([.25,.125,.75],[.5,.25,.625],
        membership_probabilities=[.375,.125,.75],threshold=.5,width=.25)
    assert r['absolute']['value']==2
    assert r['signed']['value'] is None and r['signed']['missing_reason']=='zero_denominator'
    empty=statistics.shift_concentration([.2],[.3],membership_probabilities=[.6],threshold=.5,width=.1)
    assert empty['absolute']['missing_reason']=='empty_inside_subset'


def test_pairing_uses_identity_and_never_drops_an_unmatched_item():
    assert statistics.paired_differences({'b':2,'a':1},{'a':4,'b':3})=={'a':-3,'b':-1}
    with pytest.raises(ValueError,match='identities'):
        statistics.paired_differences({'a':1},{'b':1})


def test_fixed_item_draws_match_hand_computable_percentile_interval():
    r=statistics.mean_bootstrap_interval([1,-1,0],[[0,0,0],[1,1,1],[2,2,2],[0,1,2]],
        confidence_level=.95,quantile_method='linear')
    assert r['estimate']==0 and r['n']==3 and r['resamples']==4
    assert (r['lower'],r['upper'])==pytest.approx((-.925,.925))


@pytest.mark.parametrize('value',[float('nan'),float('inf'),None,True])
def test_invalid_observations_cannot_silently_become_valid_data(value):
    with pytest.raises(ValueError):
        statistics.tail_probability_error([value],[.1],cutoff=.2)


@pytest.mark.parametrize('draws', [[[0,1]],[[0,1,3]],[[0,1,True]],[]])
def test_resampling_preserves_the_declared_item_unit(draws):
    with pytest.raises(ValueError):
        statistics.mean_bootstrap_interval([1,-1,0],draws,confidence_level=.95,quantile_method='linear')



def arm(arm_id='treatment', **changes):
    return dict(dict(arm_id=arm_id,condition_id='condition',agent_id='respondent',round=1,
        replicates=[0,1,2],aggregation='mean',minimum_valid_count=2),**changes)


def observation(value, *, item='a', agent='respondent', round=1, replicate=0, status='completed'):
    import json
    return dict(item_id=item,condition_id='condition',agent_id=agent,round=round,
        replicate=replicate,status=status,model_content=json.dumps({'probability':value}))


def test_explicit_arm_selectors_exclude_critic_and_other_rounds():
    rows=[observation(.1),observation(.3,replicate=1),observation(.8,replicate=2),
        observation(.99,agent='critic'),observation(.99,round=0)]
    result=statistics.aggregate_probability_observations(rows,item_ids=['a'],arms=[arm()],probability_field='probability')
    value=result['treatment']['items']['a']
    assert value['value']==pytest.approx(.4) and value['valid_replicates']==3
    assert [row['identity']['replicate'] for row in result['treatment']['source_observations']['a']]==[0,1,2]


def test_probability_parse_failures_remain_source_bound_missing_slots():
    rows=[observation(.1),observation(True,replicate=1),observation(.8,replicate=2,status='failed')]
    result=statistics.aggregate_probability_observations(rows,item_ids=['a','b'],arms=[arm()],probability_field='probability')['treatment']
    assert result['items']['a']['value'] is None and result['items']['a']['missing_replicates']==2
    assert [row['missing_reason'] for row in result['source_observations']['a']]==[None,'invalid_probability_response','observation_failed']
    assert all(row['missing_reason']=='absent_observation' for row in result['source_observations']['b'])
    assert result['items']['b']['missing_replicates']==3


def test_registered_aggregation_sensitivity_reuses_exact_observation_identities():
    rows=[observation(.1),observation(.3,replicate=1),observation(.8,replicate=2)]
    result=statistics.aggregate_probability_observations(rows,item_ids=['a'],
        arms=[arm(),arm('median',aggregation='median')],probability_field='probability')
    assert result['treatment']['items']['a']['value']==pytest.approx(.4)
    assert result['median']['items']['a']['value']==.3
    assert result['treatment']['source_observations']==result['median']['source_observations']


@pytest.mark.parametrize('rows',[[observation(.1),observation(.2)],[observation(.1,item='other')]])
def test_wrong_or_duplicate_observation_identity_cannot_change_pairing(rows):
    with pytest.raises(ValueError,match='identities'):
        statistics.aggregate_probability_observations(rows,item_ids=['a'],arms=[arm()],probability_field='probability')
