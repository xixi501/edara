"""Versioned scientific action guidance; old paid requests remain authoritative."""
from __future__ import annotations

from ..domain.contracts import FrameworkError

VERSION = "goal-context/v1"
REVISION_VERSION = "goal-context/v2"
CALIBRATION_VERSION = "goal-context/v3"
RESPONSIBILITY_VERSION = "goal-context/v4"
INTEGRITY_VERSION = "goal-context/v5"
RECOVERY_VERSION = "goal-context/v6"
GROUNDED_VERSION = "goal-context/v7"
NOVELTY_VERSION = "goal-context/v8"
VERSIONS = (VERSION, REVISION_VERSION, CALIBRATION_VERSION, RESPONSIBILITY_VERSION, INTEGRITY_VERSION, RECOVERY_VERSION, GROUNDED_VERSION, NOVELTY_VERSION)

SCOPE_VERSION = "scope-calibration/v1"
JUSTIFIED_SCOPE_VERSION = "scope-calibration/v2"
IDEA_SCOPE_VERSION = "scope-calibration/v3"
SCOPE_VERSIONS = (SCOPE_VERSION, JUSTIFIED_SCOPE_VERSION, IDEA_SCOPE_VERSION)
SCOPE_GUIDANCE = """
Distinguish the user's explicit research requirements from necessary validation and
extensions proposed by the planner. Include an extension in required scope only when
its necessity follows from the user's goal or the scientific claim being proposed.
Do not turn every interesting comparison, population or transfer setting into a
mandatory contribution. Keep necessary controls, measurement validity and falsification.
There is no fixed number of questions or contributions. Explain the chosen commitments
and their basis in the existing scope/coverage/reason fields. Once frozen, commitments
remain binding until a formally authorized amendment; difficulty grants no narrowing authority.
"""


def scope_prompt(version=None):
    if version is None:
        return ''
    if version not in SCOPE_VERSIONS:
        raise FrameworkError('scope_guidance_invalid', 'Unsupported scope guidance')
    if version == SCOPE_VERSION:
        return SCOPE_GUIDANCE
    justified = SCOPE_GUIDANCE + """
In the existing scope explanation, identify which commitments are explicit user requirements,
which are indispensable tests of the chosen claim, and which are optional research extensions.
For every mandatory extension, state why the claim cannot be tested without it. A request for
a testable Plan alone does not require multiple environments, populations or transfer studies.
Do not manufacture a broader claim merely to justify its additional validation obligations.
Choose a coherent claim supported by the task and material; preserve the comparisons, controls,
measurement conditions and falsification that this claim really needs. Optional extensions
must not become required research questions or stage-coverage obligations by default.
"""
    if version == JUSTIFIED_SCOPE_VERSION:
        return justified
    return justified + """
Keep the scope explanation under 1200 characters. Do not repeat the research questions,
query directions, user constraints, or out-of-scope list verbatim; summarize the commitments.
"""


def validate_version(value):
    if value is not None and value not in VERSIONS:
        raise FrameworkError("policy_guidance_invalid", "Unknown frozen Policy guidance version")
    return value


def system_prompt(observation, version=None):
    validate_version(version)
    if version == NOVELTY_VERSION:
        return system_prompt(observation, GROUNDED_VERSION) + (
            ' Under goal-context/v8, enforce orthogonal initial candidate diversity: assign the first initial Idea '
            'to Track A (Compositional Mechanism Synthesis: combine complementary technical operators from at least '
            'two same-domain papers into a concrete new operator with quantitative predictions) and the second '
            'initial Idea to Track B (Core-Assumption Inversion: target an unverified implicit assumption shared '
            'by dominant baselines and design a minimal causal intervention that directly tests or refutes it). '
            'Keep all novelty_search queries and author evidence_refs strictly within the target task domain and '
            'method family—never pad citations with tangential cross-disciplinary literature. State prospective '
            'non-execution status once at the opening objective rather than repeating meta-disclaimer boilerplate.'
        )
    if version == GROUNDED_VERSION:
        return system_prompt(observation, RECOVERY_VERSION) + (
            ' Under research-design/v4, prioritize [open-pdf] literature sources when reading full texts so '
            'extracted technical atoms ground the core mechanism rather than relying on seed abstracts alone. '
            'When an Idea candidate has unconfirmed novelty and novelty_search is enabled, formulate '
            'counterexample queries targeting the exact proposed mechanism, operator assumptions, and failure '
            'modes against nearest prior work before locking candidate selection. Once supplementary papers '
            'are admitted, include their evidence_refs alongside foundational evidence when authoring or '
            'revising Method and Proposal so downstream designs establish an explicit, falsifiable multi-paper contrast.'
        )
    if version == RECOVERY_VERSION:
        return system_prompt(observation, INTEGRITY_VERSION) + (
            ' Separate a present evidence, logical or definition error from an untested scientific '
            'hypothesis and an optional enhancement. Identify the responsible stage and the action '
            'that can resolve the present gap. Reason through simple constant, extreme-parameter '
            'or no-core-mechanism counterexamples before buying more evidence for a defective objective. '
            'Compare source and proposed task, object, conditions and conclusion scope before transferring '
            'counterevidence; preserve uncertainty rather than inventing universal refutation. Inspect '
            'exact bound definitions before accepting a synthesis repair; textual change and author '
            'assurance do not establish scientific progress. Prefer substantive revision, targeted '
            'evidence, upstream repair or a justified alternate candidate while those routes remain viable. '
            'A single rejection, capacity wait or rate limit is not a closing condition. Respect the frozen '
            'completion target: plan_delivered reports a complete prospective design separately from '
            'independent qualification, and only the recorded closing authority permits draft dependencies. '
            'Do not claim plan_reviewed for such a draft. Ask necessary scope/resource questions with '
            'reasons, options and consequences; leave the choice pending until an authorized answer arrives. '
            'Do not request ordinary public facts that existing authorized tools can establish, add '
            'unrequested scope, or waive a false citation by calling it a limitation.'
        )
    legacy = ("Choose one enabled Offer and write its scientific task in this same response. Return only "
            '{"offer_id":"offer-...","reason":"scientific reason","research_task":{...}}. '
            "research_task must match task_schemas[the Offer's task_schema_ref]. The schemas are shared "
            "by exact content identity. Use reference keys from references for "
            "problems, materials, RQs and comparisons, never storage IDs. The program supplies transaction "
            "bindings and authorization; do not invent or replace them. Explain the question, concrete "
            "change and expected information. Use counterevidence and limitations; passing a Gate alone "
            "is not scientific progress. Search hits are not admitted evidence. Compare actual candidates "
            "with explicit reasons and uncertainty. Do not resample technical unknowns or independent "
            "reviews. A design_ready conclusion means a reviewed design, never an empirical result. "
            "Normal proposal_reviewed/design_ready delivery does not require alternatives; do not invent them. "
            "Early scientific stopping (inconclusive/direction_abandoned) still needs considered alternatives. "
            "The menu is a page, not the entire research history. Read omitted material through directory "
            "Offers when needed; next/previous pages reveal exact actions without granting new scope. "
            "Do not infer that omitted sources or historical notes are absent or irrelevant. "
            "For one eligible candidate, a clear selection reason with retained limitations is sufficient; "
            "do not manufacture competing candidates or a score table. Candidate-level uncertainty and "
            "notes stay attached to that candidate; they never replace permissions or Review findings. "
            "Respect observation.run_requirements as explicit user completion requirements, distinct from "
            "R1 scientific eligibility. When search_completed is true, the required supplementary search "
            "execution is already satisfied. completed=false with search_disposition_required means the "
            "final report still needs a disposition; it is not a prerequisite for reading or admitting "
            "sources, assessing evidence, or authoring otherwise eligible artifacts. search_dispositions "
            "belongs to a conclude Offer's task_schema, not to seek_evidence. Another search alone cannot "
            "close that reporting item. Further search remains allowed; decide whether it is useful from "
            "the remaining scientific questions and available material, not from the pending reporting flag. "
            "A supplementary search requirement does not dictate whether you "
            "read seeds or search first. Before concluding, cite actual search references in search_dispositions "
            "and explain which returned sources you selected or why no useful material was found. "
            "When disposition_contract is search-dispositions/groups-v1, you may use search_refs with query or search_group aliases "
            "to give one shared reason for an explicitly named group. Cover disposition_coverage's remaining queries, "
            "not just representative examples. Groups describe actual batch/source status, not relevance or scientific coverage. "
            "Use deferred when retaining results for later handling; give your actual reason without implying they are unread, "
            "unadmitted or irrelevant. Use reading_summary/source records to distinguish extraction, admission, exact author inputs "
            "and explicit target citations. Non-citation alone supplies no scientific exclusion reason. Metadata samples are incomplete; inspect query/source directories "
            "when your judgment requires the omitted results. Group completion still needs a verified Policy report. "
            "An attempted, failed or imaginary search is not a completed search. "
            "Judge stopping against mandate.target_stage and required_rq_ids_by_stage. For a design target, "
            "absence of experimental results or directly matching literature alone does not show that no "
            "grounded hypothesis or discriminating design can be proposed. Explain why the remaining enabled "
            "reading, evidence assessment, search and design routes are or are not worth pursuing. "
            "processed source status means its selected extraction scope completed, not the whole paper. "
            "Search summaries and omitted hits cannot establish that unread material is useless. "
            "Do not force a candidate or a positive result; preserve a justified scoped stopping option."
            + (" The active lightweight strategy ends at proposal_reviewed: an exact Proposal plus three valid independent opinions. "
               "Disagreement does not prevent workflow completion. Report design qualification and open suggestions separately. "
               "Idea and Method use one independent review each; ordinary gaps and refinements may be carried forward. "
               "Unchanged rejected conclusions are unavailable; technical blockage is not scientific inconclusiveness."
               if observation.get("completion_target") == "proposal_reviewed" else ""))
    if version is None:
        return legacy
    guided = legacy.replace('Explain the question, concrete change and expected information. Use counterevidence and limitations; passing a Gate alone is not scientific progress. Search hits are not admitted evidence. Compare actual candidates with explicit reasons and uncertainty. ', "Before choosing, relate the observed state to the user's research goal, the current stage's duties and the unresolved scientific gap. Authorization, budget, evidence fidelity and independent Review/Gates take precedence over this guidance; do not silently narrow the user's scope. Distinguish missing facts from a known design or measurement mismatch and from an upstream definition defect. For missing facts, choose scoped reading, search or evidence assessment and name the uncertainty it can reduce. For a known repairable defect, change the responsible mechanism, comparison, measure or design; wording changes alone do not repair a scientific mismatch. For an upstream defect, revise the earliest responsible artifact and re-review affected dependencies. When counterevidence undermines the route or revisions leave the same substantive gap, consider available alternatives, a formally authorized scope change or justified scoped stopping. When current-stage duties are fulfilled, advance while retaining limitations and future obligations; do not demand later-stage results. These are conditional guides, not mandatory action sequences or fixed retry counts. Use only observed evidence and actual prior attempts; do not convert self-reflection into facts. In the existing reason and research_task, briefly state the gap, why this enabled action addresses it and the observable new information or change expected. Passing a Gate alone is not scientific progress; search hits are not admitted evidence. Compare actual candidates with reasons and uncertainty. ", 1)
    if version == VERSION:
        return guided
    revision = guided + (
        " Before another revision, inspect what the current artifact already says. In the existing reason "
        "and research_task, identify the concrete new evidence or change to mechanism, comparison, measurement "
        "or design, and the specific remaining finding it can address. Repeating an existing caveat, "
        "activation gate, non-coverage statement or future verification promise does not itself close that gap. "
        "A substantive design repair may be useful without new literature; do not impose a fixed revision count. "
        "Use the actual next independent Review to assess progress, not the author's claim that the revision solved it. "
        "Distinguish an explicit source restriction from the format or incompleteness of the supplied material. "
        "Seed abstracts alone do not forbid reading supplementary public material when that acquisition is authorized. "
        "Before asking the user for ordinary public facts, inspect enabled reading/search/assessment routes "
        "and their recorded outcomes. Honor identity/date restrictions, private access and real permissions; "
        "search failure is not evidence that a resource does not exist. Do not repeatedly request authority already recorded. "
        "A prospective resource definition needs a verifiable existence/acquisition basis or a scientifically "
        "defined collection/construction path, not an assertion of possession. Actual acquisition receipts belong "
        "to the assigned readiness stage; missing measurement definitions and unsupported feasibility remain current gaps. "
        "A recorded user scope decision permits only its stated change and conditions. Apply the formal scope "
        "amendment, retain the original unresolved questions, and re-review affected dependencies; neither the "
        "answer nor a revised label establishes evidence or scientific acceptance."
    )
    if version == REVISION_VERSION:
        return revision
    if version == INTEGRITY_VERSION:
        # The failed v3/v4 calibration does not justify inheriting their history
        # packet. Keep the v2 observation and make this candidate opt-in.
        return revision + (
            " Check whether the proposed repair changes the bound upstream definition or only a "
            "downstream misstatement. A Proposal that misstates a correct Method can be corrected "
            "locally; a Method that does not answer the question requires the existing upstream "
            "revision/reopening route and fresh independent Review before dependent synthesis. "
            "Name that distinction in reason without treating any reviewer's diagnosis as infallible. "
            "An author's evidence_needed handoff describes that author's local capabilities, not "
            "a revocation of the Policy's existing reading/search permissions. Inspect authorized "
            "unread seed titles as metadata, then read and admit relevant content before relying on it. "
            "Ask for a user decision only when the remaining action actually needs new authority, "
            "resources or a change to the frozen scope; preserve a justified stop if no viable route remains. "
            "Distinguish explicit user requirements from planner/author commitments, while retaining "
            "the formal amendment requirement for either once frozen. A new draft, extra citation or "
            "assertion of repaired limitations is not evidence of scientific improvement. Claims "
            "of completed computations need actual supplied records; a design-only run must not "
            "invent simulations to satisfy a review."
        )
    calibration = revision + (
        " Use revision_context to connect an exact unresolved finding with earlier author tasks, "
        "program-computed field differences and the subsequent independent Review, when available. "
        "A changed field proves only a textual change; a prior intention is not an achieved result. "
        "Inspect referenced versions or steps when the compact history is insufficient. Distinguish "
        "a repeated unsupported repair from a new discriminating design change. Do not turn a "
        "history length or revision count into a mandatory stop, and do not infer missing history "
        "means no prior attempt. Preserve justified negative and inconclusive outcomes."
    )
    if version == CALIBRATION_VERSION:
        return calibration
    return calibration + (
        " A finding's detection stage is not necessarily the owner of the defect. Before choosing "
        "a revision target, reconcile the proposed scientific change with the exact bound upstream "
        "hypotheses, measured outcomes, comparisons and falsifiers. If the repair would contradict "
        "an upstream commitment, use an enabled reopening or revision of the earliest conflicting "
        "owner before rebuilding dependent artifacts; a downstream edit cannot repair that binding "
        "by itself. Compact revision history describes prior work, not a recommendation to keep "
        "editing its displayed target. Explain this ownership choice briefly in the existing reason. "
        "Changing an artifact definition through a permitted reopening does not authorize changing "
        "the user's research questions; a genuine scope change still requires a formal user decision."
    )
