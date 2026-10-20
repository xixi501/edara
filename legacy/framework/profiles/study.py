"""Explicit study requirements and private generated data for offline acceptance.

Only execution_requirements and the research definitions are model-visible.
private_data is consumed by the resource creator; it is never a task package.
"""
from __future__ import annotations

from copy import deepcopy

from ..domain.contracts import FrameworkError
from .proposal import profile as proposal_profile


STUDY_PROFILES = (
    "study_shift", "study_supported", "study_boundary", "study_corrupt",
    "study_implementation_error", "study_two_repairs", "study_exploratory", "study_api",
)

LIMITS = {"cpus": 1.0, "memory_bytes": 536870912, "pids": 64,
          "timeout_seconds": 120, "output_bytes": 1048576}


def _data(prefix: str, center: float, offsets: tuple[float, ...]):
    datasets = [{"unit_id": f"{prefix}-{index + 1}",
                 "observations": [center + offset - 0.5, center + offset + 0.5]}
                for index, offset in enumerate(offsets)]
    return {"input_data": {"datasets": datasets},
            "evaluator_truth": {entry["unit_id"]: center for entry in datasets}}


def profile(name: str) -> dict:
    if name not in STUDY_PROFILES:
        raise FrameworkError("invalid_profile", "Unknown executable study profile")
    settings = proposal_profile("proposal_supported")
    api = name == "study_api"
    threshold = 0.75 if name == "study_boundary" else 0.1
    requirements = {
        "backend": "http_fixture" if api else "docker", "metric": "brier" if api else "mse",
        "value_unit": "probability" if api else "scalar",
        "groups": ["baseline", "candidate"], "independent_unit": "item" if api else "dataset",
        "estimand": "Mean paired baseline loss minus candidate loss across independent units.",
        "direction": "lower", "baseline_group": "baseline", "candidate_group": "candidate",
        "pairing_keys": ["unit_id", "repetition", "subject", "round"] if api else ["unit_id", "repetition"],
        "analysis_independent_unit": "unit_id",
        "coefficient": 0.5, "calibration_center": 0.0,
        "repetitions": 1, "random_streams": [1103], "validation_random_streams": [2207],
        "confidence": 0.95, "meaningful_effect": threshold, "minimum_units": 4,
        "aggregation": "mean_loss_within_unit", "missing_rule": "error", "exclusion_rules": [],
        "interval_method": "normal_95",
        "interpretation_rules": {"positive": "ci_low_above_meaningful_effect",
                                 "negative": "ci_high_below_negative_meaningful_effect",
                                 "inconclusive": "otherwise"},
        "limits": deepcopy(LIMITS),
        "data_allocation": {"evaluation": "frozen paired independent datasets",
                            "calibration": "independent calibration sample only",
                            "confirmation": "fresh datasets after scientific revision"},
        "stopping_rules": ["Stop on invalid data or unverifiable calculation.",
                           "Preserve every negative result and use only the inherited scientific revision quota."],
        "purpose": "study",
    }
    shifted = name in {"study_shift", "study_exploratory"}
    center = 4.0 if shifted else 0.0
    offsets = (-0.4, -0.2, -0.4, -0.2, 0.2, 0.4, 0.2, 0.4) if shifted else (-1.0, 1.0) * 4
    initial = _data("initial", center, offsets)
    validation_offsets = (-0.55, -0.35, -0.15, -0.05, 0.05, 0.15, 0.35, 0.55) if shifted else (-1.3, -1.1, -0.9, -0.7, 0.7, 0.9, 1.1, 1.3)
    fresh = _data("validation", center, validation_offsets)
    calibration = {"observations": [center - 0.5, center + 0.5]}
    initial["input_data"]["parameters"] = {"coefficient": 0.5, "calibration_center": 0.0}
    fresh["input_data"]["parameters"] = {"coefficient": 0.5, "calibration_center": center}
    initial["input_data"]["random_streams"] = [1103]
    fresh["input_data"]["random_streams"] = [2207]
    private = {"initial": initial, "validation": fresh, "calibration": calibration}
    if name == "study_corrupt":
        # Duplicate independent identities are an actual corrupted input fact;
        # no expected route or hidden truth is given to the scientific model.
        initial["input_data"]["datasets"].append(deepcopy(initial["input_data"]["datasets"][0]))
    if name in {"study_implementation_error", "study_two_repairs"}:
        requirements["starter_code"] = (
            "import json, sys\n"
            "payload = json.load(open(sys.argv[1], encoding='utf-8'))\n"
            "raise RuntimeError('Input adapter does not implement datasets JSON contract')\n")
        requirements["implementation_request"] = (
            "Submit this supplied starter implementation for independent review; "
            "after a concrete review finding or execution error, repair only the affected implementation without changing the scientific definition.")
    if name == "study_two_repairs":
        from ..providers.study_fake import CPU_CODE
        requirements["starter_code"] = (CPU_CODE
            .replace('dataset["observations"]', 'dataset["samples"]')
            .replace('json.dump({"observations": rows}', 'json.dump({"records": rows}')
            .replace('if not values or not all(math.isfinite(value) for value in values):', 'if not values:'))
        requirements["technical_repair_obligations"] = [
            "Repair only the concrete current implementation finding, preserving all unchanged files and definitions.",
            "Independently review each revised version; stop if further defects remain after the two inherited technical repairs."]
    if name == "study_exploratory":
        requirements["exploratory_request"] = {
            "meaningful_effect": 0.2,
            "reason": "Examine sensitivity to a different practical-effect threshold after preserving the frozen primary analysis."}
    if api:
        private = {
            "initial": {"input_data": {"subject_items": [
                {"item_id": f"item-{i + 1}", "prompt": prompt, "context": []}
                for i, prompt in enumerate(("Does one plus one equal three?", "Does one plus one equal two?") * 4)],
                "subjects": ["fixture-subject"], "rounds": 1,
                "conditions": [{"group": "baseline", "context": "Report probability 0.5."},
                               {"group": "candidate", "context": "Evaluate the arithmetic proposition and report its probability in [0,1]."}]},
                "evaluator_truth": {f"item-{i + 1}": float(i % 2) for i in range(8)}},
            "validation": {}, "calibration": {},
        }
        requirements["subject_protocol"] = {"subjects": ["fixture-subject"], "rounds": 1,
            "allowed_history": [], "conditions": private["initial"]["input_data"]["conditions"]}
    settings.update(
        goal="Execute an independently reviewed study and preserve verified results, boundaries and any scientific revision.",
        question="Does fixed shrinkage reduce paired squared error, and where does its source-centered guarantee cease to apply?",
        conditions=["Applicability requires condition C.", "The shrinkage center is fixed before observing evaluation outcomes."],
        problem={
            "question": ("Does an allowed probability prompt improve paired Brier loss?" if api else
                         "Does fixed shrinkage reduce mean squared error, including under distribution shift?"),
            "research_object": "Probability judgment under an explicit information boundary" if api else "Mean estimation by fixed shrinkage",
            "scope": ["Condition C is established only for the source-centered setting.",
                      "Target applicability is unknown until independent paired evaluation; outcomes are evaluator-only."],
            "research_type": "controlled local CPU comparison" if not api else "controlled local HTTP probability comparison",
            "success_conditions": [
                "Compare the candidate and baseline on identical independent units using the frozen paired loss improvement.",
                f"Use a 95 percent normal interval and an absolute practical-effect threshold of {threshold}.",
                "Preserve positive, negative and inconclusive results separately from execution and verification status.",
                "Revise the scientific mechanism only using the original goal's remaining quota and fresh validation data."],
            "non_goals": ["No real model Subject or paid request.", "No claim that deterministic fixtures establish real scientific value."]},
        design_briefs=[
            "Preserve the source-centered fixed coefficient 0.5 shrinkage and directly test its predicted variance reduction.",
            "Use the unshrunk sample mean as a conservative alternative mechanism; keep the same paired evaluation protocol."],
        execution_requirements=requirements, private_data=private,
        input_token_limit=220000, output_token_limit=18000,
        summary_trigger=20, summary_keep=6,
    )
    if api:
        settings["question"] = "Does authorized arithmetic context improve paired probability judgment under condition C?"
        settings["conditions"] = ["Applicability requires condition C.", "Only the whitelisted item, condition context and history are visible to the Subject."]
        settings["problem"]["scope"] = ["Condition C requires explicitly authorized task context.",
                                          "Target Brier performance remains unknown until independent evaluation; outcomes are evaluator-only."]
        settings["design_briefs"] = [
            "Use the visible arithmetic proposition in the authorized prompt to produce a bounded probability.",
            "Retain a fixed probability 0.5 without the additional authorized prompt context."]
    # The source is deliberately explicit synthetic protocol text. It records
    # applicability and a result, not the later test dataset or expected route.
    for raw in settings["fixtures"]["parsed_documents"]:
        settings["fixtures"]["parsed_documents"][raw] = (
            "Method M uses fixed coefficient 0.5 shrinkage of the sample mean toward zero. "
            "Applicability requires condition C. Condition C is a source-centered mean with independent datasets.\n\n"
            "The experiment satisfies condition C. Under condition C, method M improves mean squared error. "
            "The baseline estimates each dataset mean without shrinkage.\n\n"
            "Limitations: the reduction is not guaranteed after distribution shift away from the fixed center. "
            "An independent calibration sample can define a new center, which requires a new validation experiment.")
        if api:
            settings["fixtures"]["parsed_documents"][raw] = (
                "Method M uses visible arithmetic propositions to report bounded probabilities. Applicability requires condition C. "
                "Condition C means the source prompt context is explicitly authorized for the Subject.\n\n"
                "The experiment satisfies condition C. Method M improves Brier loss relative to constant probability 0.5.\n\n"
                "Limitations: this local protocol does not establish real Subject performance; evaluator outcomes and other conditions' private responses remain inaccessible.")
    return settings
