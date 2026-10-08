"""Independent decimal reference for explicitly frozen probability calculations.

This module never imports the primary statistics implementation. Parameters,
membership, missingness and resampling draws are supplied by the caller.
Decimal conversion uses the JSON-style decimal spelling of each finite number.
"""
from collections import Counter
from decimal import Decimal, localcontext, ROUND_FLOOR
import math


def number(value):
    if type(value) not in {int,float} or not math.isfinite(value):
        raise ValueError('Reference inputs must be finite numeric values.')
    return Decimal(str(value))


def probabilities(values):
    result=[number(value) for value in values]
    if any(value<0 or value>1 for value in result):
        raise ValueError('Reference probabilities must lie in [0,1].')
    return result


def mean(values):
    return sum(values,Decimal(0))/Decimal(len(values)) if values else None


def clipped_log_odds_mean(probability, *, epsilon):
    """Independent Decimal geometric-odds reference; inputs are already selected."""
    with localcontext() as context:
        context.prec=50
        values=probabilities(probability);eps=number(epsilon)
        if not 0<eps<Decimal('.5'):
            raise ValueError('Reference clipping epsilon must lie strictly inside (0, .5).')
        if not values:
            return dict(value=None,n=0,missing_reason='empty_probability_set')
        # Form each odds ratio directly rather than sharing primary logits/sigmoid.
        odds=Decimal(1)
        for value in values:
            numerator=max(eps,min(1-eps,value))
            denominator=max(eps,min(1-eps,1-value))
            odds*=numerator/denominator
        geometric=context.power(odds,Decimal(1)/len(values))
        return dict(value=float(geometric/(1+geometric)),n=len(values),missing_reason=None)


def losses(probability,outcome,*,threshold,false_negative_cost,false_positive_cost,
        log_clip_lower,log_clip_upper):
    with localcontext() as context:
        context.prec=50
        q=probabilities(probability);y=probabilities(outcome)
        threshold=probabilities([threshold])[0]
        lower,upper=probabilities([log_clip_lower,log_clip_upper])
        fn,fp=number(false_negative_cost),number(false_positive_cost)
        if len(q)!=len(y) or any(value not in {0,1} for value in y) or not 0<lower<upper<1 or min(fn,fp)<0:
            raise ValueError('Reference loss definitions or paired observations differ.')
        result=dict(brier=[],log_loss=[],decision_loss=[])
        for probability,label in zip(q,y):
            clipped=max(lower,min(upper,probability))
            # Branch by the observed binary outcome, independent of the primary expression.
            result['brier'].append(float(probability*probability if label==0 else (1-probability)*(1-probability)))
            result['log_loss'].append(float(-(clipped if label==1 else 1-clipped).ln()))
            result['decision_loss'].append(float(fp if label==0 and probability>=threshold else fn
                if label==1 and probability<threshold else 0))
        return result


def tail_error(probability,truth,*,cutoff):
    with localcontext() as context:
        context.prec=50
        q=probabilities(probability);p=probabilities(truth);cutoff=probabilities([cutoff])[0]
        if len(q)!=len(p):raise ValueError('Reference tail pairs differ.')
        selected=[i for i in range(len(p)) if p[i]<cutoff]
        terms=[q[i]*q[i]-2*q[i]*p[i]+p[i]*p[i] for i in selected]
        return dict(value=float(mean(terms)) if terms else None,n=len(terms),selected_indices=selected,
            missing_reason=None if terms else 'empty_tail_subset')


def concentration(before,after,*,membership_probabilities,threshold,width):
    with localcontext() as context:
        context.prec=50
        a,b,m=map(probabilities,(before,after,membership_probabilities))
        threshold=probabilities([threshold])[0];width=number(width)
        if len({len(a),len(b),len(m)})!=1 or width<=0:
            raise ValueError('Reference concentration pairs or band differ.')
        groups={True:[],False:[]}
        for i in range(len(a)):groups[threshold-width<=m[i]<threshold].append(b[i]-a[i])
        result=dict(n_inside=len(groups[True]),n_outside=len(groups[False]))
        for name in ('absolute','signed'):
            left=mean([abs(x) if name=='absolute' else x for x in groups[True]])
            right=mean([abs(x) if name=='absolute' else x for x in groups[False]])
            reason=('empty_inside_subset' if left is None else 'empty_outside_subset' if right is None
                else 'zero_denominator' if right==0 else None)
            result[name]=dict(value=float(left/right) if reason is None else None,
                mean_inside=None if left is None else float(left),mean_outside=None if right is None else float(right),
                missing_reason=reason)
        return result


def paired_comparison(left,right,*,item_ids,missing_rule,left_penalties,right_penalties):
    with localcontext() as context:
        context.prec=50
        ids=list(item_ids)
        if (not ids or len(set(ids))!=len(ids) or any(type(key) is not str or not key for key in ids)
                or not set(left)<=set(ids) or not set(right)<=set(ids)
                or missing_rule not in {'complete_pairs','frozen_penalties'}):
            raise ValueError('Reference population or missingness definition differs.')
        values=[];missing={}
        for side,source,penalties in [('left',left,left_penalties),('right',right,right_penalties)]:
            absent=[key for key in ids if source.get(key) is None];missing[side]=absent
            if missing_rule=='frozen_penalties':
                if not isinstance(penalties,dict) or set(penalties)!=set(absent):
                    raise ValueError('Reference penalties must cover exactly the missing items.')
            elif penalties is not None:raise ValueError('Reference complete pairs cannot apply penalties.')
            values.append({key:number(source[key]) if key not in absent else
                number(penalties[key]) if missing_rule=='frozen_penalties' else None for key in ids})
        included=[key for key in ids if all(row[key] is not None for row in values)]
        differences={key:values[0][key]-values[1][key] for key in included}
        return dict(differences={key:float(value) for key,value in differences.items()},
            estimate=float(mean(list(differences.values()))) if differences else None,
            included_items=included,excluded_items=[key for key in ids if key not in included],
            missing_items=missing,n=len(included),missing_rule=missing_rule,
            missing_reason=None if included else 'no_complete_pairs')


def interval(item_values,resample_indices,*,confidence_level,quantile_method):
    with localcontext() as context:
        context.prec=50
        values=[number(value) for value in item_values];level=number(confidence_level)
        if not values or not resample_indices or not 0<level<1 or quantile_method!='linear':
            raise ValueError('Reference interval requires explicit items, draws and quantiles.')
        distribution=[]
        for draw in resample_indices:
            if len(draw)!=len(values) or any(type(index) is not int or not 0<=index<len(values) for index in draw):
                raise ValueError('Reference draws must preserve the frozen whole-item sample size.')
            # Count weighted values rather than replaying the primary index summation.
            counts=Counter(draw)
            distribution.append(sum((values[i]*count for i,count in counts.items()),Decimal(0))/len(values))
        distribution.sort()
        def quantile(tail):
            position=tail*(len(distribution)-1)
            low=int(position.to_integral_value(rounding=ROUND_FLOOR))
            high=min(low+1,len(distribution)-1)
            fraction=position-low
            return distribution[low]*(1-fraction)+distribution[high]*fraction
        alpha=(1-level)/2
        return dict(estimate=float(mean(values)),lower=float(quantile(alpha)),upper=float(quantile(1-alpha)),
            n=len(values),resamples=len(distribution),confidence_level=float(level),quantile_method=quantile_method)
