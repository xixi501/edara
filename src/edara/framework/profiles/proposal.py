"""Visible offline research requirements, never model-visible expected routes."""
from __future__ import annotations

from ..domain.contracts import FrameworkError
from .literature import profile as literature_profile

PROPOSAL_PROFILES = (
    "proposal_supported", "proposal_second_candidate", "proposal_unknown",
    "proposal_composition_conflict", "proposal_candidate_revision",
    "proposal_linked_repair", "proposal_backtracking", "proposal_insufficient",
    "proposal_budget", "proposal_no_progress",
)


def profile(name: str) -> dict:
    if name not in PROPOSAL_PROFILES:
        raise FrameworkError("invalid_profile", "Unknown offline proposal profile")
    literature_name = "literature_insufficient" if name == "proposal_insufficient" else "literature_supported"
    if name == "proposal_no_progress":
        literature_name = "literature_empty"
    settings = literature_profile(literature_name)
    scope = ["Synthetic observations with condition C established."]
    success = ["Compare the adaptive selection mechanism with an unchanged control.",
               "Report only the explicitly eligible population."]
    briefs = ["Preserve the reported mechanism and source conditions in the target population.",
              "Adapt by restricting eligibility to observations satisfying condition C; compare with the unchanged control."]
    if name in {"proposal_second_candidate", "proposal_candidate_revision"}:
        scope = ["The intended population violates condition C; eligible subsets may be selected and reported separately."]
    if name == "proposal_candidate_revision":
        briefs = ["Preserve the mechanism for the intended population without an eligibility filter.",
                  "Preserve the mechanism for the intended population and measure its uncertainty without an eligibility filter."]
    if name == "proposal_unknown":
        scope = ["Condition C is unknown in the target population and is observable before intervention."]
        briefs = ["Preserve the source mechanism and explicitly test the unknown target condition.",
                  "Adapt the measurement schedule while explicitly testing the unknown target condition."]
    if name == "proposal_composition_conflict":
        briefs = ["Combine cross-sample shared information with analysis requiring independent samples.",
                  "Keep information within each independent sample; avoid cross-sample sharing."]
        for raw, text in settings["fixtures"]["parsed_documents"].items():
            settings["fixtures"]["parsed_documents"][raw] = (text + "\n\n"
                "Method N uses independent-sample analysis. Analysis requires independent samples. "
                "Samples are independent before any cross-sample sharing. "
                "Method M may pool information across samples while condition C remains satisfied; "
                "pooling creates dependencies that invalidate N's independent-sample premise.")
    if name == "proposal_linked_repair":
        success.append("The available pilot protocol fits preprocessing on all observations; the final information boundary must exclude test outcomes.")
    if name == "proposal_backtracking":
        scope = ["Condition C is established in the original measured setting; samples are independent."]
        briefs = ["Preserve method M's adaptive selection and its condition C; seek its predicted efficiency within the stated scope.",
                  "Use method N's independent-sample analysis as a separate conservative mechanism with its own source conditions."]
        success.extend(["Prefer the predicted efficiency of adaptive selection while its applicability remains supported.",
                        "For a candidate using condition C, obtain an independent replication of condition C before accepting the complete proposal."])
        initial_query = "adaptive selection and independent sample analysis"
        supplement_query = "method M condition C replication"
        reports = (
            ("method-m", "Original adaptive selection under condition C",
             "Method M uses adaptive selection. Applicability requires condition C.\n\n"
             "The original experiment satisfies condition C. Method M improves the score from 0.50 to 0.70.\n\n"
             "Limitations: independent replication of condition C has not been examined."),
            ("method-n", "Independent-sample analysis and its information boundary",
             "Method N uses independent-sample analysis. Analysis requires independent samples.\n\n"
             "The samples are independent. Method N improves the estimate under its reported conditions.\n\n"
             "Limitations: cross-sample sharing invalidates the independent-sample premise."),
            ("method-m-replication", "Independent replication of method M under condition C",
             "Method M uses adaptive selection. Applicability requires condition C.\n\n"
             "An independent replication of condition C finds that the target experiment violates condition C. "
             "Method M does not improve the measured score in this target setting.\n\n"
             "Limitations: this finding concerns condition C and method M; it makes no claim about independent-sample analysis."),
        )
        candidates, documents, parsed = [], {}, {}
        for key, title, text in reports:
            url = f"https://fixtures.invalid/{key}.pdf"
            raw = f"%PDF-1.7\nOffline source fixture: {key}\n%%EOF".encode()
            candidates.append({"DOI": f"10.1234/{key}", "title": [title],
                               "link": [{"URL": url, "content-type": "application/pdf"}]})
            documents[url], parsed[raw] = raw, text
        settings.update(query_terms=[initial_query], supplement_query_terms=[supplement_query],
                        fixtures={"searches": {
                            ("crossref", initial_query): {"status": "ok", "message": {"items": candidates[:2]}},
                            ("crossref", supplement_query): {"status": "ok", "message": {"items": candidates[2:]}}},
                            "documents": documents, "parsed_documents": parsed})
    settings.update(
        literature_profile=literature_name,
        goal="Produce a reviewed, evidence-bounded research proposal with experiments not run.",
        problem={"question": "Can adaptive selection improve the eligible population's score under a fair test?",
                 "research_object": "Adaptive selection and its applicability conditions",
                 "scope": scope, "research_type": "controlled synthetic method comparison",
                 "success_conditions": success,
                 "non_goals": ["No experiments are executed and no hypothesis is declared proven."]},
        design_briefs=briefs,
        input_token_limit=180000, output_token_limit=12000,
        summary_trigger=16, summary_keep=4,
    )
    if name == "proposal_budget":
        settings["scope_limit_microusd"] = 850
    if name == "proposal_backtracking":
        settings["problem"].update(question="Which condition-bounded scoring mechanism is suitable for the target population?",
                                   research_object="Adaptive selection and independent-sample analysis")
    return settings
