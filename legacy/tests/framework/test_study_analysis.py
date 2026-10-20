"""Known raw examples, corruption, pseudoreplication and independent mismatches."""
import pytest

from edara.framework.analysis import primary, reference
from edara.framework.analysis.rules import INTERPRETATION, UnsupportedAnalysis
from edara.framework.analysis.verification import verify
from edara.framework.domain.analysis import AnalysisSpec


def specification(**updates):
    fields = dict(estimand="paired mean loss improvement across independent datasets",
                  metric="mse", value_unit="estimate", direction="lower", baseline_group="baseline", candidate_group="candidate",
                  pairing_keys=("unit_id", "repetition"), independent_unit="unit_id",
                  aggregation="mean_loss_within_unit", missing_rule="error", exclusion_rules=(),
                  interval_method="normal_95", confidence=.95, meaningful_effect=.1,
                  minimum_units=2, interpretation_rules=INTERPRETATION)
    fields.update(updates)
    return AnalysisSpec(**fields)


def records(baseline=(2., 4.), candidate=(1., 3.), repetitions=1, value_unit="estimate"):
    return [{"unit_id": f"u{index}", "group": group, "value": values[index], "repetition": repeat, "value_unit": value_unit}
            for index in range(len(baseline)) for repeat in range(repetitions)
            for group, values in (("baseline", baseline), ("candidate", candidate))]


def test_hand_calculated_mse_and_brier_are_independently_reproduced():
    raw = records()
    truth = {"u0": 0., "u1": 2.}
    for calculate in (primary.calculate, reference.calculate):
        result = calculate(specification(), raw, truth)
        assert result.estimate == 3
        assert result.interval == (3, 3)
        assert result.n == 2
        assert result.scientific_observation == "positive"
        assert [unit.baseline for unit in result.units] == [4, 4]
        assert [unit.candidate for unit in result.units] == [1, 1]
    probabilities = records((.5, .5), (.25, .75), value_unit="probability")
    brier_spec = specification(metric="brier", value_unit="probability")
    for calculate in (primary.calculate, reference.calculate):
        result = calculate(brier_spec, probabilities, {"u0": 0, "u1": 1})
        assert result.estimate == .1875
        assert result.units[0].candidate == .0625
        assert result.units[1].candidate == .0625
        assert result.scientific_observation == "positive"
    assert verify(brier_spec, probabilities, {"u0": 0, "u1": 1}, result).status == "verified"


@pytest.mark.parametrize("calculate", [primary.calculate, reference.calculate])
def test_paired_interval_uses_independent_units_and_not_repeated_rows(calculate):
    truth = {"u0": 0, "u1": 0}
    original = calculate(specification(), records((2, 3), (1, 1)), truth)
    repeated = calculate(specification(), records((2, 3), (1, 1), repetitions=7), truth)
    assert repeated == original
    assert repeated.n == 2
    assert repeated.estimate == 5.5
    assert repeated.interval == pytest.approx((.600090038649865, 10.399909961350135))
    assert repeated.scientific_observation == "positive"


@pytest.mark.parametrize("baseline,candidate,threshold,expected", [
    ((2, 2), (1, 1), .1, "positive"),
    ((1, 1), (2, 2), .1, "negative"),
    ((2, 2), (1, 1), 3, "inconclusive"),
    ((1, 3), (2, 2), .1, "inconclusive"),
])
def test_positive_negative_and_boundary_have_distinct_scientific_findings(baseline, candidate, threshold, expected):
    spec = specification(meaningful_effect=threshold)
    raw, truth = records(baseline, candidate), {"u0": 0, "u1": 0}
    result = primary.calculate(spec, raw, truth)
    assert result.data_status == "valid"
    assert result.scientific_observation == expected
    assert verify(spec, raw, truth, result).status == "verified"
    opposite = primary.calculate(spec.model_copy(update={"direction": "higher"}), raw, truth)
    assert opposite.estimate == -result.estimate


@pytest.mark.parametrize("corruption,diagnostic", [
    ("duplicate", "duplicate_observation"),
    ("missing", "missing_paired_group"),
    ("nan", "invalid_value"),
    ("infinite", "invalid_value"),
    ("numeric_string", "invalid_value"),
    ("unknown_unit", "unknown_unit"),
    ("unknown_group", "unknown_group"),
    ("negative_repetition", "invalid_repetition"),
    ("wrong_unit", "value_unit_mismatch"),
    ("missing_unit", "value_unit_mismatch"),
])
def test_invalid_raw_data_does_not_become_scientific_refutation(corruption, diagnostic):
    raw, truth = records(), {"u0": 0, "u1": 2}
    if corruption == "duplicate":
        raw.append(dict(raw[0]))
    elif corruption == "missing":
        raw.pop()
    elif corruption in {"nan", "infinite", "numeric_string"}:
        raw[0]["value"] = {"nan": float("nan"), "infinite": float("inf"), "numeric_string": "2"}[corruption]
    elif corruption == "unknown_unit":
        raw[0]["unit_id"] = "not-authorized"
    elif corruption == "unknown_group":
        raw[0]["group"] = "new-arm"
    elif corruption == "wrong_unit":
        raw[0]["value_unit"] = "centimeter"
    elif corruption == "missing_unit":
        del raw[0]["value_unit"]
    else:
        raw[0]["repetition"] = -1
    result = primary.calculate(specification(), raw, truth)
    assert result.data_status == "invalid"
    assert result.scientific_observation == "not_assessable"
    assert result.diagnostics == (diagnostic,)
    assert verify(specification(), raw, truth, result).status == "verified"


def test_explicit_missing_exclusion_is_whole_unit_and_can_be_insufficient():
    raw = records(repetitions=2)
    raw.pop()
    spec = specification(missing_rule="exclude_unit")
    truth = {"u0": 0, "u1": 2}
    result = primary.calculate(spec, raw, truth)
    assert result.data_status == "insufficient"
    assert result.n == 1
    assert result.included_units == ("u0",)
    assert result.excluded_units == {"u1": "missing_paired_group"}
    assert result.scientific_observation == "not_assessable"
    assert verify(spec, raw, truth, result).status == "verified"


def test_reference_does_not_trust_primary_selection_or_intermediates():
    raw, truth, spec = records(), {"u0": 0, "u1": 2}, specification()
    result = primary.calculate(spec, raw, truth)
    wrong_unit = result.units[0].model_copy(update={"baseline": 100})
    corrupt = result.model_copy(update={"n": 9, "included_units": ("not-real", "u1"),
                                        "excluded_units": {"u1": "invented"},
                                        "units": (wrong_unit, result.units[1]), "estimate": 50})
    report = verify(spec, raw, truth, corrupt)
    assert report.status == "mismatch"
    assert set(report.mismatches) >= {"analysis.n", "analysis.included_units[0]",
                                      "analysis.excluded_units", "analysis.units[0].baseline", "analysis.estimate"}
    assert report.reference == reference.calculate(spec, raw, truth)


@pytest.mark.parametrize("updates", [
    {"metric": "accuracy"}, {"aggregation": "mean_rows"}, {"interval_method": "bootstrap"},
    {"confidence": .9}, {"independent_unit": "row"}, {"exclusion_rules": ("outliers",)},
    {"pairing_keys": ("unit_id",)}, {"interpretation_rules": {"positive": "p<0.05"}},
])
def test_unsupported_scientific_definitions_never_get_silent_defaults(updates):
    spec = specification(**updates)
    raw, truth = records(), {"u0": 0, "u1": 2}
    for calculate in (primary.calculate, reference.calculate):
        with pytest.raises(UnsupportedAnalysis):
            calculate(spec, raw, truth)
    assert verify(spec, raw, truth, primary.calculate(specification(), raw, truth)).status == "unsupported"


def test_brier_enforces_probability_and_binary_truth_boundaries():
    spec = specification(metric="brier", value_unit="probability")
    invalid = primary.calculate(spec, records((1.1, .3), (.2, .4), value_unit="probability"), {"u0": 0, "u1": 1})
    assert invalid.diagnostics == ("invalid_value",)
    invalid = reference.calculate(spec, records((.1, .3), (.2, .4), value_unit="probability"), {"u0": 0, "u1": .5})
    assert invalid.diagnostics == ("invalid_truth",)


def test_input_order_does_not_change_pairing_or_selection():
    raw, truth, spec = records(repetitions=3), {"u0": 0, "u1": 2}, specification()
    assert primary.calculate(spec, list(reversed(raw)), truth) == reference.calculate(spec, raw, truth)


@pytest.mark.parametrize("too_large,reason", [(10 ** 400, "invalid_value"), (1e308, "nonfinite_loss")])
def test_numeric_overflow_is_invalid_data_not_an_unhandled_failure(too_large, reason):
    raw, truth, spec = records(), {"u0": 0, "u1": 2}, specification()
    raw[0]["value"] = too_large
    result = primary.calculate(spec, raw, truth)
    assert result.data_status == "invalid" and result.diagnostics == (reason,)
    assert verify(spec, raw, truth, result).status == "verified"
