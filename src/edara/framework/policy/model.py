"""DeepSeek policy decisions and GLM high-risk audit calls."""
from __future__ import annotations

import json
from pydantic import ValidationError

from ..provider_compat import normalise_policy_decision
from .intent import ActionIntent, INTENT_SYSTEM
from .models import AuditDecision, PolicyDecision
from .offers import OfferSelection, PolicyOffer


DECISION_SYSTEM = """You are the research Policy planner. Propose exactly one authorized next action.
Return a JSON object matching these fields:
{"action":"inspect|seek_evidence|admit_evidence|assess_evidence|author_artifact|review_version|select_candidate|conclude|request_user_input",
"mandate_version":"copy mandate.version_id","observation_id":"copy observation_id",
"contract_version":"copy research.topic_contract.version_id","expected_selection_revision":0,
"target":null,"target_version":null,"expected_head":null,"parent_versions":[],"artifact_kind":null,
"family_id":null,"problem_ids":[],"evidence_refs":[],"strategy":{"kind":"...","mechanism":"..."},
"proposed_change":"...","expected_information_or_resolution":"...","parameters":{},
"budget_microusd":0,"reason":"..."}.
Use exact stored identities. Only use legal_actions and the frozen authorization. Metadata search hits
are not admitted scientific evidence; paper counts and metadata coverage are search targets, not Gates.
Prioritize information value, discriminating predictions and falsifiability, then feasibility/cost.
Compare a small number of distinct candidates before focusing. Do not manufacture alternatives to fill a quota.
Only R1 grants qualification. A focus may be unqualified; promotion requires a qualified exact Idea.
For selection, parameters.comparison must give actual compared versions, criterion-based reasons,
remaining uncertainty and exclusions. A sole eligible option and ties must be described honestly.
To withdraw the current selection, use select_candidate with parameters.operation="withdraw",
target_version=null and budget_microusd=0. This requires an audited R2 maintenance boundary, preserves
all previous promotions and reviews, and grants no new scientific qualification or refund.
For authors, specify exactly one scientific object, exact stage parents, concrete issues/materials and
substantive changes. Do not repeat the same work with renamed IDs or new runs. Budget and progress
control revisions; there is no default low revision cap. Respect closed stagnation routes.
Do not turn unknown delivery, missing reviews or provider failure into scientific rejection or a new draft.
Technical recovery reuses the original operation. Independent reviewer opinions are not resampled.
Describe expected information, counterevidence or problem resolution, never merely 'pass the Gate'.
A new version, wording, higher score or flipped vote alone is not verified scientific progress.
Inspect may retrieve exact version, review_bundle, source/section, evidence or literature_hit IDs.
seek_evidence uses parameters.queries (a bounded string list) and parameters.max_results per query.
admit_evidence uses target=one literature_hit ID, or parameters={"source":"uploads","document_sha256":"copy staged_documents hash"}.
Do not supply a filesystem path. assess_evidence uses exact admitted evidence_refs and stable problem_ids.
For a new Idea, author parameters include gap_id or motivation={"claim":"...","reason":"...","rq_ids":[]}.
For a revision use target_version/expected_head; parameters.fork=true creates a distinct Idea in the same family.
Optional mechanism_ids must refer to supplied material. Do not invent sources or results.
Selection comparison entries use version_id, reason and criteria=[{"criterion":"...","assessment":"...","evidence_refs":[]}].
request_user_input parameters include status, question, options and independent_work_remaining.
Conclude parameters include status, scope, evidence_refs, unresolved, alternatives and reopen_conditions.
design_ready requires an eligible exact Idea->Method->Proposal chain and R5 handoff, not empirical proof.
The default mandate ends at Proposal. Experimental work requires explicit allowed actions and artifact kinds.
When authorized, author_artifact may create experiment_plan from an exact qualified Proposal, or
result_assessment from an exact qualified Plan and parameters.result_ids. Use the observed resource catalog;
the Plan binds mandate_version and target RQ IDs, predeclared analysis, resources and stopping conditions.
prepare_resources, implement_experiment, verify_implementation and execute_experiment each delegate one
operation for an exact Plan. analyze_result uses parameters.result_id and never substitutes for result review.
review_result reviews an exact ResultAssessment; synthesize_study authors artifact_kind=study_synthesis
from exact independently qualified ResultAssessments. Review that synthesis before handoff_writing.
Use only observed implementation_id/result_id/analysis_id values; no filesystem paths or invented results.
An executed job, repaired program or completed analysis alone is not scientific progress or support.
Negative, bounded and inconclusive audited results may justify revision, alternative work or synthesis.
Technical retries retain the original operation and do not reset the scientific family or budget.
Negative findings and inconclusive conclusions are legitimate. Missing necessary resources and genuine
user direction ambiguity become durable requests. Continue authorized independent work when possible.
Keep the action allowance within observed remaining budget. Never claim a proposed action already happened.
"""


AUDIT_SYSTEM_V1 = """Independently audit one proposed research action using its frozen offer and observation.
R1 determines scientific qualification; you cannot change a vote, waive a required question, invent evidence,
close an obligation, or grant budget.
Return one JSON object matching the supplied output_schema. Preserve prerequisites, output_requirements,
carried_limits and progress_assessments when relevant; use empty lists when none are warranted.
Reference only the packet's aliases, never storage IDs or guessed prefixes. Prerequisites use the allowed
semantic condition and reference alias. Output conditions use text, target_ref=action_output or a supplied
problem/target alias, and a legal semantic deadline. The program maps actual objects and milestones.
For nonartifact work, conditions address research problems and action completion, never an implicit Idea Gate.
Carried artifact limits must be due at a later stage. New conditions on an existing reviewed object require a
new bound version and independent review; you cannot mark them satisfied on the old version.
Progress assessments reference an existing outcome, its problem and independently inspectable evidence.
A rewritten sentence, new version or changed vote alone is not verified scientific progress. required_changes
is advisory feedback, not an executable prerequisite. Check scope, useful information, cheaper alternatives,
repeated work and stopping rationale. Never execute tools or claim an experiment happened."""

AUDIT_SYSTEM = AUDIT_SYSTEM_V1 + """
Use reference_kinds and reference_rules as the exact allowed bindings for this action.
A source is search metadata, evidence is admitted source content, and a problem is a research issue.
They are not interchangeable. The action's target_ref identifies the actual source, upload or version.
Do not require the evidence that this admission action is meant to produce as an existing prerequisite.
Prerequisites may only use aliases listed for that condition. Output requirements and carried limits
must use the listed output/problem target and a listed deadline, never a source alias as a problem.
If no prerequisite is needed or available, return an empty list. Keep the scientific reason and
conditions explicit; the program will not delete or reinterpret an invalid condition for you.
"""


AUDIT_DELIVERY_SYSTEM = """
Use deadline_semantics derived by the program for this exact action. For author_artifact only,
output_requirements targeting action_output may use action_completion for content that the new
artifact must deliver. This binds delivery_deadline=action_completion and independent verification
at the current artifact's Review gate. A saved draft is not fulfillment or scientific acceptance.
Do not defer such content to a later artifact, apply this deadline to carried_limits or an existing
review target, or invent verification. Preserve every requirement, limitation and required change.
"""


def audit_system(protocol):
    from .audit import COMPILER, V6_COMPILER, V5_COMPILER, V4_COMPILER, V3_COMPILER, V2_COMPILER, LEGACY_COMPILER
    if protocol == COMPILER:
        return audit_system(V6_COMPILER) + "\nFor review actions, action_output means the independent Review deliverable, never a new scientific artifact. Bind review-output duties to this Review; name the exact version alias only for a genuine artifact-content obligation."
    if protocol == V6_COMPILER:
        return audit_system(V5_COMPILER) + AUDIT_DELIVERY_SYSTEM
    if protocol == LEGACY_COMPILER:
        return AUDIT_SYSTEM_V1
    if protocol in {V5_COMPILER, V4_COMPILER}:
        return AUDIT_SYSTEM + """
Use stopping_context to judge whether stopping is appropriate for the authorized target stage.
Absence of empirical results or directly matching literature alone is not a reason to stop a design mandate.
Distinguish an evidence-grounded hypothesis/design from an established empirical claim. Consider the actual
remaining reading, assessment, evidence and design actions; explain their expected value or lack of value.
Selected-scope processing is not whole-paper reading, and completed search is not exhaustive coverage.
Do not force an Idea, positive result or a minimum count of attempts. A justified inconclusive result remains valid.
For conclude, audit the exact proposed_report. Output requirements bind the report, not an invented Idea.
If an output requirement is already fulfilled, provide fulfillment with judgment=confirmed, nonempty report_refs
pointing to the relevant report fields, and an independent reason. Otherwise use unresolved or omit fulfillment;
approval alone cannot close that requirement. Future carried_limits remain pending and must be disclosed.
For prior_report_conditions, use prior_fulfillment to check the supplied output obligations against this report.
Do not repeat or paraphrase them as new requirements. The program carries their original text and deadlines;
omitting a fulfillment leaves the requirement open, even when output_requirements is empty.
"""
    if protocol in {V3_COMPILER, V2_COMPILER}:
        return AUDIT_SYSTEM
    from ..domain.contracts import FrameworkError
    raise FrameworkError("audit_protocol_invalid", "Unsupported saved audit protocol")


class PolicyModel:
    def __init__(self, client, *, model_name: str = "policy"):
        self.client = client
        self.model_name = model_name

    def select(self, offers: list[dict], observation: dict, *, repair_error: str | None = None,
               job_id: str | None = None) -> OfferSelection:
        frozen = [PolicyOffer.model_validate(item) for item in offers]
        from .selection_packet import selection_packet, saved_selection_request, verify_saved_selection
        from .offers import offer_to_decision
        from ..domain.contracts import FrameworkError
        from ..execution.correction import complete_validated

        saved = saved_selection_request(self.client, job_id or "policy")
        if saved:
            try:
                frozen = verify_saved_selection(saved, frozen, observation, repair_error)
            except FrameworkError as error:
                if error.code != 'operation_identity_conflict':
                    raise
                captured = self._captured_selection(saved,frozen,observation,repair_error,job_id or 'policy')
                if captured is None:
                    raise
                return captured
            visible = json.loads(saved["user"])
        else:
            visible = selection_packet(frozen, observation, repair_error)
        offered_ids = {item["offer_id"] for item in visible["offers"] if item["enabled"]}

        def validate(payload):
            selection = OfferSelection.model_validate(payload)
            chosen = next((item for item in frozen if item.offer_id == selection.offer_id), None)
            if chosen is None or selection.offer_id not in offered_ids:
                raise FrameworkError("invalid_offer", "Selected offer is absent from the exact delivered menu")
            from .research_scope import validate_decision_queries
            validate_decision_queries(offer_to_decision(chosen, selection), observation)
            return selection

        if saved:
            return complete_validated(self.client, saved["system"], saved["user"], job_id=job_id or "policy",
                                      kind="policy_selection", validator=validate)
        user = json.dumps(visible,
                          ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return complete_validated(self.client,
            "Choose one enabled Offer and write its scientific task in this same response. Return only "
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
               if observation.get("completion_target") == "proposal_reviewed" else ""),
            user, job_id=job_id or "policy", kind="policy_selection", validator=validate)

    def _captured_selection(self, saved, frozen, observation, repair_error, job_id):
        """Only consume a complete original reply whose selected action is unchanged."""
        from ..execution.store import rows
        from ..execution.operations import OperationService
        from ..execution.correction import consumed_output_receipt
        from ..execution.context import require_job
        from .selection_packet import verify_selected_packet
        from .offers import offer_to_decision
        conn = self.client.db.conn
        matches = rows(conn,"SELECT o.operation_id FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id "
            "WHERE c.kind='policy_selection' AND (o.job_id=? OR EXISTS "
            "(SELECT 1 FROM execution_continuations x WHERE x.operation_id=o.operation_id AND x.job_id=?))",(job_id,job_id))
        if len(matches) != 1:
            return None
        identity = matches[0]['operation_id']
        operations = OperationService(conn)
        operation = operations.get(identity)
        if operation['request'] != saved or not operation.get('raw'):
            return None
        captured = operations.captured_response(identity,request=saved)
        if captured['finish_reason'] != 'stop' or captured['billing_status'] != 'settled':
            return None
        receipt = consumed_output_receipt(conn,identity,job_id=job_id)
        selection = OfferSelection.model_validate(receipt['result'])
        chosen = next((item for item in frozen if item.offer_id == selection.offer_id and item.enabled),None)
        if chosen is None:
            return None
        verify_selected_packet(saved,chosen,observation,repair_error)
        offer_to_decision(chosen,selection)
        require_job(conn,job_id,publish=True)
        self.client.last_call_id = identity
        self.client.last_output_receipt = receipt
        self.client.last_raw_result = receipt.get('raw_result',receipt['result'])
        return selection

    def decide(self, observation: dict, *, repair_error: str | None = None,
               job_id: str | None = None) -> ActionIntent:
        user = json.dumps({"observation": observation, "repair_error": repair_error},
                          ensure_ascii=False, sort_keys=True)
        raw = self.client.complete_json(INTENT_SYSTEM, user, job_id=job_id or "policy", kind="policy_decision")
        return ActionIntent.model_validate(raw)

    def audit(self, decision: PolicyDecision, observation: dict, *, job_id: str | None = None,
              intent: dict | None = None) -> AuditDecision:
        from .audit import COMPILER, build_audit_packet, compile_processed_audit
        from ..execution.output_catalog import contract_for_call
        from ..execution.output_contract import decode_output
        protocol = observation.get("audit_protocol", COMPILER)
        packet = build_audit_packet(decision, observation, protocol=protocol)
        user = json.dumps(packet, ensure_ascii=False, sort_keys=True)
        self.last_audit_raw = None
        if getattr(self.client, "db", None):
            from .audit_recovery import verified_contract_audit
            from ..execution.store import rows, has_table
            conn = self.client.db.conn
            if has_table(conn, "execution_operations"):
                predicate, bindings = "o.job_id=?", (job_id,)
                if has_table(conn, "execution_continuations"):
                    predicate += " OR EXISTS(SELECT 1 FROM execution_continuations c WHERE c.operation_id=o.operation_id AND c.job_id=?)"
                    bindings += (job_id,)
                for saved in rows(conn, "SELECT o.operation_id FROM execution_operations o WHERE " + predicate, bindings):
                    recovered = verified_contract_audit(conn, saved["operation_id"], decision=decision, observation=observation, job_id=job_id)
                    if recovered is not None:
                        from ..execution.operations import OperationService
                        self.last_audit_raw = OperationService(conn).saved_result(saved["operation_id"])["result"]
                        return recovered
        try:
            raw = self.client.complete_json(audit_system(protocol), user, job_id=job_id or "policy-audit", kind="policy_audit")
        finally:
            self.last_audit_raw = getattr(self.client, "last_raw_result", None)
        receipt = getattr(self.client, "last_output_receipt", None)
        if receipt is None:
            self.last_audit_raw = raw
            contract = contract_for_call("policy_audit", user)
            decoded = decode_output(raw, contract)
            receipt = {**decoded, "result": decoded["payload"], "raw_result": raw, "contract": contract,
                       "processing_id": None}
        self.last_audit_raw = receipt.get("raw_result", self.last_audit_raw)
        try:
            return compile_processed_audit(receipt, decision, observation, protocol=protocol)
        except (ValidationError, RuntimeError) as error:
            from ..execution.output_contract import OutputIssue
            blocked = OutputIssue(str(error), classification="semantic",
                                  original_error=receipt.get("diagnostics") or receipt.get("original_error") or str(error),
                                  recovery_attempts=[{"kind": "local", "changes": receipt["changes"]}] if receipt.get("changes") else [],
                                  final_reason="Scientific audit bindings need correction: " + str(error))
            if receipt.get("operation_id") and getattr(self.client, "db", None):
                from ..execution.output import record_semantic_failure
                blocked = record_semantic_failure(self.client.db.conn, receipt["operation_id"], blocked, protocol)
            raise blocked from error
