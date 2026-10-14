"""Primary computation over raw records, pairing before within-unit aggregation."""
from __future__ import annotations

import math
import statistics
from collections import defaultdict

from ..domain.analysis import AnalysisResult, AnalysisSpec, UnitEstimate
from .rules import check_supported


def _invalid(*diagnostics: str) -> AnalysisResult:
    return AnalysisResult(data_status="invalid", included_units=(), excluded_units={},
                          units=(), n=0, scientific_observation="not_assessable",
                          diagnostics=tuple(sorted(set(diagnostics))))


def _number(value) -> bool:
    if type(value) not in (float, int):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def calculate(spec: AnalysisSpec, observations: list[dict], truth: dict[str, float]) -> AnalysisResult:
    """Compute losses using evaluator-only truth; repeats do not increase n.

    The frozen execution grid must also be checked by the caller: raw records
    alone cannot reveal a repetition missing from both comparison groups.
    """
    check_supported(spec)
    errors = []
    if not isinstance(truth, dict) or any(
            not isinstance(unit, str) or not unit or not _number(value)
            or (spec.metric == "brier" and value not in (0, 1))
            for unit, value in truth.items()):
        return _invalid("invalid_truth")
    if not isinstance(observations, (list, tuple)):
        return _invalid("invalid_records")
    groups = (spec.baseline_group, spec.candidate_group)
    indexed = defaultdict(dict)
    for row in observations:
        if not isinstance(row, dict):
            errors.append("invalid_record")
            continue
        unit = row.get("unit_id")
        group = row.get("group")
        if not isinstance(unit, str) or not unit or unit not in truth:
            errors.append("unknown_unit")
            continue
        if group not in groups:
            errors.append("unknown_group")
            continue
        if row.get("value_unit") != spec.value_unit:
            errors.append("value_unit_mismatch")
            continue
        value = row.get("value")
        if not _number(value) or (spec.metric == "brier" and not 0 <= value <= 1):
            errors.append("invalid_value")
            continue
        if type(row.get("repetition")) is not int or row["repetition"] < 0:
            errors.append("invalid_repetition")
            continue
        if any(key not in row or type(row[key]) not in (str, int)
               for key in spec.pairing_keys):
            errors.append("invalid_pairing_key")
            continue
        key = tuple(row[field] for field in spec.pairing_keys)
        if group in indexed[key]:
            errors.append("duplicate_observation")
        indexed[key][group] = value
    if errors:
        return _invalid(*errors)
    paired = defaultdict(list)
    missing = set(truth)
    for key, group_values in indexed.items():
        unit = key[spec.pairing_keys.index("unit_id")]
        if len(group_values) != 2:
            missing.add(unit)
        else:
            paired[unit].append(group_values)
    for unit in paired:
        if all(len(values) == 2 for key, values in indexed.items()
               if key[spec.pairing_keys.index("unit_id")] == unit):
            missing.discard(unit)
    if missing and spec.missing_rule == "error":
        return _invalid("missing_paired_group")
    excluded = {unit: "missing_paired_group" for unit in sorted(missing)}
    units = []
    for unit in sorted(set(paired) - missing):
        try:
            baseline = statistics.fmean((row[groups[0]] - truth[unit]) ** 2 for row in paired[unit])
            candidate = statistics.fmean((row[groups[1]] - truth[unit]) ** 2 for row in paired[unit])
            improvement = baseline - candidate if spec.direction == "lower" else candidate - baseline
            if not all(math.isfinite(x) for x in (baseline, candidate, improvement)):
                return _invalid("nonfinite_loss")
        except (OverflowError, ValueError):
            return _invalid("nonfinite_loss")
        units.append(UnitEstimate(unit_id=unit, baseline=baseline,
                                  candidate=candidate, improvement=improvement))
    included = tuple(unit.unit_id for unit in units)
    if len(units) < spec.minimum_units:
        return AnalysisResult(data_status="insufficient", included_units=included,
                              excluded_units=excluded, units=tuple(units), n=len(units),
                              scientific_observation="not_assessable",
                              diagnostics=("minimum_units_not_met",))
    improvements = [unit.improvement for unit in units]
    estimate = statistics.fmean(improvements)
    radius = 1.959963984540054 * statistics.stdev(improvements) / math.sqrt(len(units))
    interval = (estimate - radius, estimate + radius)
    if not all(math.isfinite(x) for x in (estimate, *interval)):
        return _invalid("nonfinite_summary")
    observation = ("positive" if interval[0] > spec.meaningful_effect else
                   "negative" if interval[1] < -spec.meaningful_effect else "inconclusive")
    return AnalysisResult(data_status="valid", included_units=included, excluded_units=excluded,
                          units=tuple(units), n=len(units), estimate=estimate,
                          interval=interval, scientific_observation=observation, diagnostics=())
