"""Explicit supported scientific definitions, without inferred defaults."""

from ..domain.analysis import AnalysisSpec


class UnsupportedAnalysis(ValueError):
    """The requested scientific calculation has no independent implementation."""


INTERPRETATION = {
    "positive": "ci_low_above_meaningful_effect",
    "negative": "ci_high_below_negative_meaningful_effect",
    "inconclusive": "otherwise",
}


def check_supported(spec: AnalysisSpec) -> None:
    requirements = {
        "metric": spec.metric in {"mse", "brier"},
        "groups": spec.baseline_group != spec.candidate_group,
        "independent_unit": spec.independent_unit == "unit_id",
        "pairing_keys": ("unit_id" in spec.pairing_keys
                         and "repetition" in spec.pairing_keys
                         and "group" not in spec.pairing_keys
                         and "value" not in spec.pairing_keys
                         and len(set(spec.pairing_keys)) == len(spec.pairing_keys)),
        "aggregation": spec.aggregation == "mean_loss_within_unit",
        "missing_rule": spec.missing_rule in {"error", "exclude_unit"},
        "exclusion_rules": not spec.exclusion_rules,
        "interval_method": spec.interval_method == "normal_95" and spec.confidence == .95,
        "interpretation_rules": spec.interpretation_rules == INTERPRETATION,
    }
    unsupported = [name for name, accepted in requirements.items() if not accepted]
    if unsupported:
        raise UnsupportedAnalysis("Unsupported analysis definition: " + ", ".join(unsupported))
