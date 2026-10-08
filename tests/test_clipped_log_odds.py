"""Numerical prerequisites only; these fixtures do not authorize a research plan."""
import pytest
from edara.agent import probability_statistics as primary
from edara.agent import probability_reference as reference


@pytest.mark.parametrize('values,epsilon,expected', [
    ([.2,.5],1e-6,1/3),  # odds .25 and 1 have geometric mean .5
    ([.1,.5,.9],1e-6,.5),
    ([0,1],1e-6,.5),
    ([0,0],.1,.1),
    ([1,1],.1,.9),
    ([.25,.25,.25],1e-6,.25),
    ([0,1],1e-300,.5),
    ([0],1e-300,1e-300),
])
def test_fixed_geometric_odds_values(values,epsilon,expected):
    for implementation in (primary,reference):
        result=implementation.clipped_log_odds_mean(values,epsilon=epsilon)
        assert result['value']==pytest.approx(expected,rel=1e-12,abs=0)
        assert result['n']==len(values) and result['missing_reason'] is None


@pytest.mark.parametrize('values', [[.01,.2,.7],[0,.1,1],[.25,.5,.75,.99]])
def test_permutation_replication_and_complement(values):
    expected=reference.clipped_log_odds_mean(values,epsilon=1e-6)['value']
    for sample in (values,list(reversed(values)),values*3):
        assert primary.clipped_log_odds_mean(sample,epsilon=1e-6)['value']==pytest.approx(expected,abs=1e-12)
    complement=primary.clipped_log_odds_mean([1-q for q in values],epsilon=1e-6)['value']
    assert complement==pytest.approx(1-expected,abs=1e-12)


def test_pooling_precedes_loss_and_differs_from_probability_mean():
    pooled=primary.clipped_log_odds_mean([.2,.5],epsilon=1e-6)['value']
    assert pooled!=pytest.approx(.35)
    parameters=dict(threshold=.5,false_negative_cost=10,false_positive_cost=1,
        log_clip_lower=1e-6,log_clip_upper=1-1e-6)
    assert primary.probability_losses([pooled],[0],**parameters)['brier']==pytest.approx([1/9])


@pytest.mark.parametrize('epsilon',[0,-.1,.5,1,None,True,float('nan'),float('inf')])
def test_invalid_clipping_is_not_defaulted(epsilon):
    for implementation in (primary,reference):
        with pytest.raises(ValueError):implementation.clipped_log_odds_mean([.2],epsilon=epsilon)


@pytest.mark.parametrize('value',[-.1,1.1,None,True,float('nan'),float('inf')])
def test_invalid_observations_are_not_dropped(value):
    for implementation in (primary,reference):
        with pytest.raises(ValueError):implementation.clipped_log_odds_mean([.2,value],epsilon=1e-6)


def test_empty_is_undefined_and_reference_is_independent(monkeypatch):
    assert primary.clipped_log_odds_mean([],epsilon=1e-6)==dict(value=None,n=0,missing_reason='empty_probability_set')
    def unavailable(*args,**kwargs):raise AssertionError('Reference must not call primary')
    monkeypatch.setattr(primary,'clipped_log_odds_mean',unavailable)
    monkeypatch.setattr(primary,'_probabilities',unavailable)
    assert reference.clipped_log_odds_mean([.2,.5],epsilon=1e-6)['value']==pytest.approx(1/3)
    assert reference.clipped_log_odds_mean([],epsilon=1e-6)==dict(value=None,n=0,missing_reason='empty_probability_set')
