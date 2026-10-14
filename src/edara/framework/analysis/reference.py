"""Independent raw-data selection and Decimal arithmetic reference implementation.

This module does not import primary calculations or their intermediate results.
Only the declared supported-definition check and immutable DTOs are shared.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
from math import isfinite

from ..domain.analysis import AnalysisResult, AnalysisSpec, UnitEstimate
from .rules import check_supported


def calculate(spec: AnalysisSpec, observations: list[dict], truth: dict[str, float]) -> AnalysisResult:
    check_supported(spec)

    def invalid(*reasons):
        return AnalysisResult(data_status="invalid", included_units=(), excluded_units={},
                              units=(), n=0, scientific_observation="not_assessable",
                              diagnostics=tuple(sorted(set(reasons))))

    def numeric(value):
        if type(value) not in (int, float):
            return False
        try:
            return isfinite(value)
        except OverflowError:
            return False

    if type(truth) is not dict:
        return invalid("invalid_truth")
    for identifier, actual in truth.items():
        if type(identifier) is not str or not identifier or not numeric(actual):
            return invalid("invalid_truth")
        if spec.metric == "brier" and actual != 0 and actual != 1:
            return invalid("invalid_truth")
    if type(observations) not in (list, tuple):
        return invalid("invalid_records")
    problems = set()
    accepted = []
    identities = set()
    for record in observations:
        if type(record) is not dict:
            problems.add("invalid_record")
            continue
        if type(record.get("unit_id")) is not str or record["unit_id"] not in truth:
            problems.add("unknown_unit")
            continue
        if record.get("group") not in [spec.candidate_group, spec.baseline_group]:
            problems.add("unknown_group")
            continue
        if record.get("value_unit") != spec.value_unit:
            problems.add("value_unit_mismatch")
            continue
        if not numeric(record.get("value")) or (spec.metric == "brier" and
                                                (record["value"] < 0 or record["value"] > 1)):
            problems.add("invalid_value")
            continue
        if type(record.get("repetition")) is not int or record["repetition"] < 0:
            problems.add("invalid_repetition")
            continue
        if any(type(record.get(column)) not in [str, int] for column in spec.pairing_keys):
            problems.add("invalid_pairing_key")
            continue
        identity = (record["group"], *(record[column] for column in spec.pairing_keys))
        if identity in identities:
            problems.add("duplicate_observation")
        identities.add(identity)
        accepted.append(record)
    if problems:
        return invalid(*problems)
    excluded = {}
    calculated = []
    with localcontext() as arithmetic:
        arithmetic.prec = 50
        for identifier in sorted(truth):
            left = [row for row in accepted if row["unit_id"] == identifier
                    and row["group"] == spec.baseline_group]
            right = [row for row in accepted if row["unit_id"] == identifier
                     and row["group"] == spec.candidate_group]
            left_pairs = {tuple(row[column] for column in spec.pairing_keys) for row in left}
            right_pairs = {tuple(row[column] for column in spec.pairing_keys) for row in right}
            if not left_pairs or left_pairs != right_pairs:
                excluded[identifier] = "missing_paired_group"
                continue
            actual = Decimal(str(truth[identifier]))
            try:
                left_loss = sum((Decimal(str(row["value"])) - actual) ** 2 for row in left) / len(left)
                right_loss = sum((Decimal(str(row["value"])) - actual) ** 2 for row in right) / len(right)
                delta = left_loss - right_loss
                if spec.direction == "higher":
                    delta = -delta
                if not all(isfinite(float(value)) for value in (left_loss, right_loss, delta)):
                    return invalid("nonfinite_loss")
            except (InvalidOperation, OverflowError):
                return invalid("nonfinite_loss")
            calculated.append((identifier, left_loss, right_loss, delta))
        if excluded and spec.missing_rule == "error":
            return invalid("missing_paired_group")
        units = tuple(UnitEstimate(unit_id=row[0], baseline=float(row[1]),
                                   candidate=float(row[2]), improvement=float(row[3]))
                      for row in calculated)
        selected = tuple(row[0] for row in calculated)
        count = len(calculated)
        if count < spec.minimum_units:
            return AnalysisResult(data_status="insufficient", included_units=selected,
                                  excluded_units=excluded, units=units, n=count,
                                  scientific_observation="not_assessable",
                                  diagnostics=("minimum_units_not_met",))
        center = sum(row[3] for row in calculated) / count
        variance = sum((row[3] - center) ** 2 for row in calculated) / (count - 1)
        radius = Decimal("1.959963984540054") * (variance / count).sqrt()
        low, high = center - radius, center + radius
        if not all(isfinite(float(value)) for value in (center, low, high)):
            return invalid("nonfinite_summary")
        threshold = Decimal(str(spec.meaningful_effect))
        finding = "inconclusive"
        if low > threshold:
            finding = "positive"
        elif high < -threshold:
            finding = "negative"
        return AnalysisResult(data_status="valid", included_units=selected, excluded_units=excluded,
                              units=units, n=count, estimate=float(center),
                              interval=(float(low), float(high)), scientific_observation=finding,
                              diagnostics=())
