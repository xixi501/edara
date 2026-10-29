from __future__ import annotations

import pytest

from edara.framework.domain.experiment import DataResource, LegacyExperimentPlan as ExperimentPlan, ExperimentResult


def test_pilot_plan_allows_no_baseline_but_requires_metrics_and_stop():
    plan = ExperimentPlan(plan_id="p1", proposal_id="prop1", purpose="pilot",
                          hypothesis="test hypothesis", metrics=("accuracy",),
                          stop_conditions=("budget exhausted",), decision_rules=("revise if no effect",))
    assert plan.repetitions == 1
    assert plan.seeds == (1,)


def test_plan_requires_unique_seed_per_repetition():
    with pytest.raises(ValueError):
        ExperimentPlan(plan_id="p1", proposal_id="prop1", purpose="pilot",
                       hypothesis="test hypothesis", metrics=("accuracy",), repetitions=2, seeds=(1,),
                       stop_conditions=("stop",), decision_rules=("rule",))


def test_experiment_result_carries_validity_and_audit():
    result = ExperimentResult(run_id="r1", plan_id="p1", execution_status="succeeded",
                              metrics={"acc": 0.8}, validity="valid", audit_reason="fixture")
    assert result.validity == "valid"
    assert result.metrics["acc"] == 0.8
