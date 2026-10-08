"""Independent numeric checks use explicit fixtures, not run18 scientific decisions."""
import itertools
import math
import pytest
from edara.agent import probability_statistics as primary
from edara.agent import probability_reference as reference


def test_independent_decimal_reference_agrees_across_losses_tail_and_boundary_cases():
    values=[0,1e-6,.0625,.125,.25,.5,.75,1-1e-6,1]
    labels=[0,1]*len(values)
    q=values+list(reversed(values))
    for threshold in (0,.125,.5,1):
        parameters=dict(threshold=threshold,false_negative_cost=7,false_positive_cost=2,
            log_clip_lower=1e-6,log_clip_upper=1-1e-6)
        actual=primary.probability_losses(q,labels,**parameters)
        expected=reference.losses(q,labels,**parameters)
        for metric in expected:assert actual[metric]==pytest.approx(expected[metric],rel=1e-10,abs=1e-11)
    truth=[i/16 for i in range(len(values))]
    for cutoff in (0,.125,.5,1):
        a=primary.tail_probability_error(values,truth,cutoff=cutoff)
        b=reference.tail_error(values,truth,cutoff=cutoff)
        assert a==pytest.approx(b) if b['value'] is not None else a==b


@pytest.mark.parametrize('before,after,membership',[
    ([.125,.25,.5],[.25,.5,.625],[.25,.125,.5]),
    ([.25,.125,.75],[.5,.25,.625],[.375,.125,.75]),
    ([.5],[.625],[.5]),([.25],[.5],[.25]),
    ([.25,.125],[.5,.125],[.25,.125])])
def test_reference_concentration_keeps_membership_and_undefined_cases(before,after,membership):
    kwargs=dict(membership_probabilities=membership,threshold=.5,width=.25)
    assert primary.shift_concentration(before,after,**kwargs)==reference.concentration(before,after,**kwargs)


def test_independent_interval_uses_identical_frozen_draws_and_preserves_pairing():
    values=[-.5,.125,1]
    draws=list(itertools.product(range(3),repeat=3))
    params=dict(confidence_level=.95,quantile_method='linear')
    a=primary.mean_bootstrap_interval(values,draws,**params)
    b=reference.interval(values,draws,**params)
    assert a==pytest.approx(b)
    negative=reference.interval([-x for x in values],draws,**params)
    assert negative['lower']==pytest.approx(-b['upper'])
    assert negative['upper']==pytest.approx(-b['lower'])
    with pytest.raises(ValueError):reference.interval(values,[[0,1]],**params)


@pytest.mark.parametrize('rule',['complete_pairs','frozen_penalties'])
def test_reference_pairing_matches_frozen_missingness_and_reordering(rule):
    left={'a':.1,'b':None,'c':.8};right={'c':None,'b':.2,'a':.3}
    kwargs=dict(item_ids=['a','b','c'],missing_rule=rule,
        left_penalties={'b':1} if rule=='frozen_penalties' else None,
        right_penalties={'c':1} if rule=='frozen_penalties' else None)
    a=primary.paired_metric_comparison(left,right,**kwargs)
    b=reference.paired_comparison(left,right,**kwargs)
    assert a.pop('differences')==pytest.approx(b.pop('differences'))
    assert a.pop('estimate')==pytest.approx(b.pop('estimate'))
    assert a==b


def test_reference_remains_independent_of_primary_helpers(monkeypatch):
    def unavailable(*args,**kwargs):raise AssertionError('Primary implementation must not be used by the reference.')
    for name in ('probability_losses','tail_probability_error','shift_concentration','paired_metric_comparison','mean_bootstrap_interval'):
        monkeypatch.setattr(primary,name,unavailable)
    assert reference.losses([.25],[1],threshold=.5,false_negative_cost=4,false_positive_cost=2,
        log_clip_lower=.01,log_clip_upper=.99)['brier']==[.5625]
    assert reference.tail_error([.25],[.125],cutoff=.25)['value']==.015625
    assert reference.concentration([.25,.125],[.5,.25],membership_probabilities=[.25,.125],threshold=.5,width=.25)['absolute']['value']==2
    assert reference.paired_comparison({'a':1},{'a':0},item_ids=['a'],missing_rule='complete_pairs',left_penalties=None,right_penalties=None)['estimate']==1
    assert reference.interval([1],[[0]],confidence_level=.95,quantile_method='linear')['lower']==1


def test_decimal_band_endpoints_and_exact_cancellation_are_not_float_artifacts():
    before=[.2,.1,.3];after=[.3,.2,.2]
    parameters=dict(membership_probabilities=[.4,.1,.8],threshold=.5,width=.2)
    result=primary.shift_concentration(before,after,**parameters)
    assert result==reference.concentration(before,after,**parameters)
    assert result['signed']['value'] is None and result['signed']['missing_reason']=='zero_denominator'
    endpoint=dict(membership_probabilities=[.7,.8],threshold=.8,width=.1)
    result=primary.shift_concentration([.2,.3],[.3,.5],**endpoint)
    assert result==reference.concentration([.2,.3],[.3,.5],**endpoint)
    assert result['n_inside']==1 and result['n_outside']==1
    assert result['absolute']['value']==.5
