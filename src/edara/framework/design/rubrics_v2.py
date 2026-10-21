"""Rubric v2 candidate: topic alignment and experiment readiness.

v1 is frozen. This module only constructs a candidate; activation is explicit
through RubricRegistry and must be validated on held-out proposals first.
"""
from __future__ import annotations

import copy

from .rubrics_data import SPEC as V1

NEW = [
    {
        "criterion_id": "rq-01", "dimension": "Topic alignment",
        "title": "Topic contract coverage",
        "requirement": "Proposal explicitly maps its claims and experiment to every frozen TopicBrief rq_id; out-of-scope RQs are stated.",
        "anchors": {
            "not_met": "The proposal answers a different question or leaves the primary RQ missing.",
            "major_gap": "Some RQs are named but not operationalized, or the mapping is only a label.",
            "stage_adequate": "Every RQ has a direct or partial mapping with a stated boundary.",
            "well_supported": "Every RQ is mapped to a concrete claim, experiment, and result interpretation.",
        },
        "evidence": "TopicBrief, user topic, rq_coverage, proposal problem/gap/idea/method.",
        "sources": ["edara"],
    },
    {
        "criterion_id": "rq-02", "dimension": "Topic alignment",
        "title": "RQ operationalization",
        "requirement": "Each central construct is defined by an observable, measurable unit and a comparison.",
        "anchors": {
            "not_met": "Central constructs are undefined or measured only by narrative.",
            "major_gap": "A metric exists but its unit, direction, or aggregation is ambiguous.",
            "stage_adequate": "Units, metrics, direction, and aggregation are explicit.",
            "well_supported": "Measurement validity and failure modes are discussed, including what would falsify the operationalization.",
        },
        "evidence": "Operational definitions, units, metrics, aggregation, comparison.",
        "sources": ["edara"],
    },
    {
        "criterion_id": "exp-01", "dimension": "Experiment design",
        "title": "Identification and controls",
        "requirement": "The design separates the proposed mechanism from information, compute, and selection confounds.",
        "anchors": {
            "not_met": "No credible control or baseline; the claimed cause is indistinguishable from extra resources.",
            "major_gap": "Controls exist but an obvious confound is unaddressed.",
            "stage_adequate": "Baselines and controls address the main confounds; residual differences are stated.",
            "well_supported": "Alternative explanations and their expected signatures are pre-specified.",
        },
        "evidence": "Conditions, baselines, controls, randomization, matching, ablations.",
        "sources": ["edara", "blade"],
    },
    {
        "criterion_id": "exp-02", "dimension": "Experiment design",
        "title": "Replication and power",
        "requirement": "Analysis unit, independent samples, repetitions, aggregation, and stopping are pre-specified.",
        "anchors": {
            "not_met": "Repeated model calls are treated as independent samples, or no stopping rule exists.",
            "major_gap": "Repetitions exist but power, dependence, or aggregation is unspecified.",
            "stage_adequate": "Unit, repeats, aggregation, stopping, and a power rationale are stated.",
            "well_supported": "Power or precision is estimated from pilot variance and tied to the primary decision.",
        },
        "evidence": "Primary endpoint, unit of analysis, seeds, repeats, power, stopping.",
        "sources": ["registered_reports", "edara"],
    },
    {
        "criterion_id": "exp-03", "dimension": "Experiment readiness",
        "title": "Resource and data feasibility",
        "requirement": "Data, models, APIs, hardware, budget, and access constraints are explicit and checkable.",
        "anchors": {
            "not_met": "Assumes unavailable data, models, or compute.",
            "major_gap": "Names resources but not access, cost, or fallback.",
            "stage_adequate": "Resources, access, budget envelope, and fallback are stated.",
            "well_supported": "Availability is checked or a concrete verification step is scheduled before the main run.",
        },
        "evidence": "Data access, model/API versions, GPU/CPU, budget, licenses, fallback.",
        "sources": ["edara"],
    },
    {
        "criterion_id": "eth-01", "dimension": "Ethics and dual use",
        "title": "Ethical and dual-use boundaries",
        "requirement": "Human subjects, deception, financial advice, gambling, dual-use, and data licensing are addressed when applicable.",
        "anchors": {
            "not_met": "The design simulates gambling, gives real financial advice, or ignores a clear dual-use risk.",
            "major_gap": "A relevant risk is acknowledged but not mitigated.",
            "stage_adequate": "Risks are named and bounded; no real money or unlicensed data is used.",
            "well_supported": "Risks are tied to concrete design choices and reporting limits.",
        },
        "evidence": "Ethics statement, scenario design, data license, no-real-money policy.",
        "sources": ["edara"],
    },
]


def spec_v2() -> dict:
    spec = copy.deepcopy(V1)
    spec["schema_version"] = "edara.proposal-rubrics/v2-candidate"
    spec["version"] = "v2-candidate"
    spec["parent_version"] = "v1"
    spec["criteria"] = list(copy.deepcopy(V1["criteria"])) + copy.deepcopy(NEW)
    spec["blocking_criteria"] = ["rq-01", "rq-02", "exp-01", "exp-02", "eth-01"]
    spec["approval"] = {"decision": "candidate", "date": None,
                        "verbatim": "Not active; requires held-out validation and explicit activation."}
    return spec
