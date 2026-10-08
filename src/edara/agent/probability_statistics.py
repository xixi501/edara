"""Explicit probability statistics; scientific selection and missingness stay in the plan."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from numbers import Real


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(name + ' must be a finite number.')
    return float(value)


def _probability(value, name):
    value = _finite(value, name)
    if not 0 <= value <= 1:
        raise ValueError(name + ' must be in [0, 1].')
    return value


def _probabilities(values, name):
    return [_probability(value, name) for value in values]


def _same_length(*values):
    if len({len(value) for value in values}) != 1:
        raise ValueError('Paired vectors must have identical lengths.')


def _mean(values):
    return math.fsum(values) / len(values) if values else None


def clipped_log_odds_mean(probabilities: Sequence[float], *, epsilon: float) -> dict:
    """Pool an explicitly selected vector; no grouping or missingness is inferred."""
    values = _probabilities(probabilities, 'Stated probability')
    epsilon = _finite(epsilon, 'Log-odds clipping epsilon')
    if not 0 < epsilon < .5:
        raise ValueError('Log-odds clipping epsilon must lie strictly inside (0, .5).')
    if not values:
        return dict(value=None, n=0, missing_reason='empty_probability_set')
    lower = math.log(epsilon) - math.log1p(-epsilon)
    # Symmetric boundary logits avoid rounding 1-epsilon to one for tiny epsilon.
    logits = [lower if q <= epsilon else -lower if q >= 1-epsilon else
        math.log(q) - math.log1p(-q) for q in values]
    pooled = math.fsum(logits) / len(logits)
    exponential = math.exp(-abs(pooled))
    value = 1 / (1 + exponential) if pooled >= 0 else exponential / (1 + exponential)
    return dict(value=value, n=len(values), missing_reason=None)


def probability_losses(probabilities: Sequence[float], outcomes: Sequence[int], *,
        threshold: float, false_negative_cost: float, false_positive_cost: float,
        log_clip_lower: float, log_clip_upper: float) -> dict[str, list[float]]:
    """Per-observation losses; clipping applies only to the log transform."""
    values = _probabilities(probabilities, 'Stated probability')
    labels = [_probability(value, 'Binary outcome') for value in outcomes]
    if any(value not in {0, 1} for value in labels):
        raise ValueError('Outcomes must be 0 or 1.')
    _same_length(values, labels)
    threshold = _probability(threshold, 'Decision threshold')
    lower = _probability(log_clip_lower, 'Lower log clipping bound')
    upper = _probability(log_clip_upper, 'Upper log clipping bound')
    if not 0 < lower < upper < 1:
        raise ValueError('Log clipping bounds must lie strictly inside (0, 1).')
    fn = _finite(false_negative_cost, 'False-negative cost')
    fp = _finite(false_positive_cost, 'False-positive cost')
    if min(fn, fp) < 0:
        raise ValueError('Decision costs must be nonnegative.')
    result = dict(brier=[], log_loss=[], decision_loss=[])
    for q, y in zip(values, labels):
        clipped = min(upper, max(lower, q))
        decision = int(q >= threshold)
        result['brier'].append((q - y) ** 2)
        result['log_loss'].append(-y * math.log(clipped) - (1 - y) * math.log1p(-clipped))
        result['decision_loss'].append(fn * y * (1 - decision) + fp * (1 - y) * decision)
    return result


def tail_probability_error(probabilities: Sequence[float], generative_probabilities: Sequence[float], *,
        cutoff: float) -> dict:
    """Mean squared probability error for p < cutoff; an empty subset is undefined."""
    values = _probabilities(probabilities, 'Stated probability')
    truth = _probabilities(generative_probabilities, 'Generative probability')
    cutoff = _probability(cutoff, 'Tail cutoff')
    _same_length(values, truth)
    selected = [index for index, p in enumerate(truth) if p < cutoff]
    errors = [(values[index] - truth[index]) ** 2 for index in selected]
    return dict(value=_mean(errors), n=len(errors), selected_indices=selected,
        missing_reason=None if errors else 'empty_tail_subset')


def shift_concentration(before: Sequence[float], after: Sequence[float], *,
        membership_probabilities: Sequence[float], threshold: float, width: float) -> dict:
    """The caller explicitly chooses the baseline defining [threshold-width, threshold)."""
    left = _probabilities(before, 'Before probability')
    right = _probabilities(after, 'After probability')
    membership = _probabilities(membership_probabilities, 'Membership probability')
    threshold = _probability(threshold, 'Decision threshold')
    width = _finite(width, 'Near-threshold width')
    if width <= 0:
        raise ValueError('The near-threshold width must be positive.')
    _same_length(left, right, membership)
    # JSON probabilities denote decimal values. Binary subtraction can otherwise
    # move an inclusive band endpoint or turn exact cancellation into a huge ratio.
    # Use exact decimal differences here rather than choosing a scientific epsilon.
    from decimal import Decimal, localcontext
    with localcontext() as context:
        context.prec = 50
        decimal = lambda value: Decimal(str(value))
        threshold, width = decimal(threshold), decimal(width)
        inside, outside = [], []
        for a, b, p in zip(left, right, membership):
            (inside if threshold-width <= decimal(p) < threshold else outside).append(decimal(b)-decimal(a))
        result = dict(n_inside=len(inside), n_outside=len(outside))
        for name, transform in [('absolute', abs), ('signed', lambda value: value)]:
            numerator = sum(map(transform,inside),Decimal(0))/len(inside) if inside else None
            denominator = sum(map(transform,outside),Decimal(0))/len(outside) if outside else None
            reason = ('empty_inside_subset' if numerator is None else 'empty_outside_subset'
                if denominator is None else 'zero_denominator' if denominator == 0 else None)
            result[name] = dict(value=float(numerator/denominator) if reason is None else None,
                mean_inside=None if numerator is None else float(numerator),
                mean_outside=None if denominator is None else float(denominator),missing_reason=reason)
        return result


def paired_differences(left: Mapping[str, float], right: Mapping[str, float]) -> dict[str, float]:
    """Left minus right, paired by identity. The caller must apply its frozen missingness rule."""
    if set(left) != set(right) or any(not isinstance(key, str) or not key for key in left):
        raise ValueError('Paired item identities differ or are invalid.')
    return {key:_finite(left[key], 'Left value')-_finite(right[key], 'Right value') for key in sorted(left)}


def aggregate_replicates(values_by_item: Mapping[str, Sequence[float | None]], *,
        expected_count: int, minimum_valid_count: int, method: str) -> dict:
    """Aggregate frozen replicate slots; every absent observation remains explicit."""
    if (type(expected_count) is not int or type(minimum_valid_count) is not int
            or not 1 <= minimum_valid_count <= expected_count or method not in {'mean', 'median'}):
        raise ValueError('Replicate counts and aggregation must be explicitly frozen.')
    result = {}
    for item, rows in values_by_item.items():
        if not isinstance(item, str) or not item or len(rows) != expected_count:
            raise ValueError('Item identity or frozen replicate slots differ.')
        observed = sorted(_finite(value, 'Replicate value') for value in rows if value is not None)
        n = len(observed)
        if n < minimum_valid_count:
            value, reason = None, 'insufficient_valid_replicates'
        else:
            value = (_mean(observed) if method == 'mean' else observed[n//2]
                if n % 2 else math.fsum(observed[n//2-1:n//2+1])/2)
            reason = None
        result[item] = dict(value=value, valid_replicates=n, missing_replicates=expected_count-n,
            missing_reason=reason)
    return result


def paired_metric_comparison(left: Mapping[str, float | None], right: Mapping[str, float | None], *,
        item_ids: Sequence[str], missing_rule: str, left_penalties: Mapping[str, float] | None,
        right_penalties: Mapping[str, float] | None) -> dict:
    """Apply an explicit paired missingness rule and retain all exclusion identities.

    Penalties are supplied by the reviewed metric definition, never inferred
    from the observed values or selected to improve a result.
    """
    ids = list(item_ids)
    if (not ids or len(set(ids)) != len(ids) or any(not isinstance(key,str) or not key for key in ids)
            or not set(left) <= set(ids) or not set(right) <= set(ids)
            or missing_rule not in {'complete_pairs', 'frozen_penalties'}):
        raise ValueError('Frozen item population or missingness rule differs.')
    a = {key:None if left.get(key) is None else _finite(left[key],'Left metric') for key in ids}
    b = {key:None if right.get(key) is None else _finite(right[key],'Right metric') for key in ids}
    absent = dict(left=[key for key in ids if a[key] is None], right=[key for key in ids if b[key] is None])
    if missing_rule == 'frozen_penalties':
        for values, penalties, side in ((a,left_penalties,'left'),(b,right_penalties,'right')):
            if not isinstance(penalties,Mapping) or set(penalties) != set(absent[side]):
                raise ValueError('Each missing observation needs its exact frozen metric penalty.')
            values.update({key:_finite(value,'Missingness penalty') for key,value in penalties.items()})
    elif left_penalties is not None or right_penalties is not None:
        raise ValueError('Complete-pair handling cannot silently apply penalties.')
    included = [key for key in ids if a[key] is not None and b[key] is not None]
    differences = {key:a[key]-b[key] for key in included}
    return dict(differences=differences, estimate=_mean(list(differences.values())),
        included_items=included, excluded_items=[key for key in ids if key not in included],
        missing_items=absent, n=len(included), missing_rule=missing_rule,
        missing_reason=None if included else 'no_complete_pairs')


def mean_bootstrap_interval(item_values: Sequence[float], resample_indices: Sequence[Sequence[int]], *,
        confidence_level: float, quantile_method: str) -> dict:
    """Percentile interval from frozen item draws, with linear order-statistic interpolation.

    Draws are explicit inputs so both implementations use the same frozen randomness.
    This function does not choose a seed, resampling count or scientific interval method.
    """
    values = [_finite(value, 'Item value') for value in item_values]
    level = _finite(confidence_level, 'Confidence level')
    if not 0 < level < 1 or quantile_method != 'linear':
        raise ValueError('A confidence level in (0, 1) and explicit linear quantiles are required.')
    if not values or not resample_indices:
        raise ValueError('Bootstrap intervals require items and explicit resampling draws.')
    means = []
    for row in resample_indices:
        if len(row) != len(values) or any(type(index) is not int or not 0 <= index < len(values) for index in row):
            raise ValueError('Each bootstrap draw must resample the frozen number of whole items.')
        means.append(math.fsum(values[index] for index in row) / len(values))
    means.sort()
    def quantile(probability):
        position = (len(means)-1)*probability
        low, high = math.floor(position), math.ceil(position)
        return means[low] + (means[high]-means[low])*(position-low)
    tail = (1-level)/2
    return dict(estimate=_mean(values), lower=quantile(tail), upper=quantile(1-tail),
        n=len(values), resamples=len(means), confidence_level=level, quantile_method=quantile_method)


def aggregate_probability_observations(observations, *, item_ids, arms, probability_field):
    """Bind each arm to explicit condition/agent/round/replicate identities.

    Malformed and absent responses remain named missing observations. Critic
    turns or other unselected responses cannot silently enter an arm average.
    This function selects no arm, field, aggregation or missingness threshold.
    """
    import json
    ids = list(item_ids)
    if (not ids or len(set(ids)) != len(ids)
            or any(not isinstance(key, str) or not key for key in ids)
            or not isinstance(probability_field, str) or not probability_field):
        raise ValueError('Frozen item identities and probability field are required.')
    dimensions = ('item_id', 'condition_id', 'agent_id', 'round', 'replicate')
    index = {}
    for row in observations:
        try:
            identity = tuple(row[name] for name in dimensions)
        except (KeyError, TypeError) as error:
            raise ValueError('Observation identity is incomplete.') from error
        if (any(not isinstance(value, str) or not value for value in identity[:3])
                or any(type(value) is not int or value < 0 for value in identity[3:])
                or identity[0] not in ids or identity in index):
            raise ValueError('Observation identities are invalid, duplicated or outside the frozen population.')
        index[identity] = row
    result = {}
    fields = {'arm_id', 'condition_id', 'agent_id', 'round', 'replicates', 'aggregation', 'minimum_valid_count'}
    for arm in arms:
        if (not isinstance(arm, Mapping) or set(arm) != fields
                or any(not isinstance(arm[name], str) or not arm[name]
                    for name in ('arm_id', 'condition_id', 'agent_id'))
                or arm['arm_id'] in result or type(arm['round']) is not int or arm['round'] < 0
                or not isinstance(arm['replicates'], list) or not arm['replicates']
                or any(type(value) is not int or value < 0 for value in arm['replicates'])
                or len(set(arm['replicates'])) != len(arm['replicates'])):
            raise ValueError('Each distinct arm needs explicit frozen observation selectors.')
        slots, sources = {}, {}
        for item in ids:
            slots[item], sources[item] = [], []
            for replicate in arm['replicates']:
                identity = (item, arm['condition_id'], arm['agent_id'], arm['round'], replicate)
                row = index.get(identity)
                value = None
                if row is None:
                    reason = 'absent_observation'
                elif row.get('status') != 'completed':
                    reason = 'observation_' + str(row.get('status', 'status_missing'))
                else:
                    try:
                        content = json.loads(row['model_content'])
                        if not isinstance(content, dict):
                            raise ValueError('Response content must be an object.')
                        value = _probability(content[probability_field], 'Stated probability')
                        reason = None
                    except (KeyError, TypeError, ValueError):
                        reason = 'invalid_probability_response'
                slots[item].append(value)
                sources[item].append(dict(identity=dict(zip(dimensions, identity)),
                    value=value, missing_reason=reason))
        aggregated = aggregate_replicates(slots, expected_count=len(arm['replicates']),
            minimum_valid_count=arm['minimum_valid_count'], method=arm['aggregation'])
        result[arm['arm_id']] = dict(items=aggregated, source_observations=sources)
    if not result:
        raise ValueError('At least one frozen arm is required.')
    return result
