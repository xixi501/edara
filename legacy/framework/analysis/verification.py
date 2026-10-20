"""Compare full selection and computations with an independently derived result."""
from __future__ import annotations

import math

from ..domain.analysis import AnalysisResult, AnalysisSpec, VerificationReport
from .reference import calculate
from .rules import UnsupportedAnalysis


VERSION = "decimal-reference-v1"
COVERAGE = ("data_status", "included_units", "excluded_units", "n", "units",
            "estimate", "interval", "scientific_observation", "diagnostics")


def verify(spec: AnalysisSpec, raw: list[dict], truth: dict[str, float],
           primary: AnalysisResult) -> VerificationReport:
    try:
        expected = calculate(spec, raw, truth)
    except UnsupportedAnalysis as error:
        return VerificationReport(status="unsupported", reference=None, coverage=(),
                                  mismatches=(str(error),), implementation_version=VERSION)
    if not isinstance(primary, AnalysisResult):
        return VerificationReport(status="incomplete", reference=expected, coverage=(),
                                  mismatches=("primary_result_missing",), implementation_version=VERSION)
    mismatches = []

    def compare(path, actual, reference):
        if isinstance(reference, float):
            equal = (isinstance(actual, (int, float)) and not isinstance(actual, bool)
                     and math.isfinite(actual) and math.isclose(actual, reference, rel_tol=1e-12, abs_tol=1e-12))
        elif isinstance(reference, dict):
            equal = isinstance(actual, dict) and actual.keys() == reference.keys()
            if equal:
                for key, value in reference.items():
                    compare(f"{path}.{key}", actual[key], value)
                return
        elif isinstance(reference, (list, tuple)):
            equal = isinstance(actual, (list, tuple)) and len(actual) == len(reference)
            if equal:
                for index, value in enumerate(reference):
                    compare(f"{path}[{index}]", actual[index], value)
                return
        else:
            equal = actual == reference
        if not equal:
            mismatches.append(path)

    compare("analysis", primary.model_dump(), expected.model_dump())
    return VerificationReport(status="mismatch" if mismatches else "verified",
                              reference=expected, coverage=COVERAGE, mismatches=tuple(mismatches),
                              implementation_version=VERSION)
