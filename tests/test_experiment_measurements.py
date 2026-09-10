from edara.agent.experiment_measurements import recompute_metric


def spec(**changes):
    return dict(metric='root_mean_squared_error', raw_file='raw.csv', column='prediction',
        reference_column='reference', reduction='rmse', unit='state_units', expected_count=2,
        where={'condition':'candidate'}, absolute_tolerance=1e-12, relative_tolerance=1e-9) | changes


RAW = b'condition,prediction,reference\ncandidate,4,1\ncandidate,5,1\nbaseline,90,1\n'


def reported(value):
    return {'metric':'root_mean_squared_error','value':value,'unit':'state_units'}


def test_independent_recompute_uses_original_samples_and_condition():
    checked = recompute_metric(spec(), RAW, reported((12.5)**.5))
    assert checked['status'] == 'verified'
    assert checked['sample_count'] == 2
    assert checked['recomputed'] == (12.5)**.5


def test_zero_reference_is_explicit_and_missing_reference_is_not_guessed():
    import pytest
    from edara.errors import ArtifactValidationError
    raw = b'condition,prediction,reference\ncandidate,3,0\ncandidate,4,0\n'
    assert recompute_metric(spec(), raw, reported((12.5)**.5))['status'] == 'verified'
    with pytest.raises(ArtifactValidationError, match='rmse requires.*reference_column'):
        recompute_metric(spec(reference_column=None), raw, reported((12.5)**.5))


def test_wrong_reported_aggregate_is_not_a_scientific_negative_result():
    result = recompute_metric(spec(), RAW, reported(0))
    assert result['status'] == 'mismatch'


def test_missing_samples_units_and_nonfinite_values_are_invalid():
    assert recompute_metric(spec(expected_count=3), RAW, reported(0))['status'] == 'invalid'
    assert recompute_metric(spec(), RAW, reported(1) | {'unit':'seconds'})['status'] == 'invalid'
    assert recompute_metric(spec(), RAW.replace(b'4,1',b'nan,1'), reported(0))['status'] == 'invalid'
    assert recompute_metric(spec(), RAW, reported(float('inf')))['status'] == 'invalid'
