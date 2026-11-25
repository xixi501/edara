"""One scientific delegation per Policy action, using the R1/R2 authorities."""
from __future__ import annotations

from .search_obligations import source_repair_progress

import json
import hashlib
import os
from pathlib import Path

from pydantic import Field

from ..domain.contracts import Contract, FrameworkError
from ..domain.review_packet import _filter_artifact
from ..execution.context import current_context, job_scope, require_job
from ..execution.output_catalog import semantic_failure
from ..execution.read_scope import read_scope, scoped_read
from ..p1a.db import now
from ..p2.models import MethodDraft, P2IdeaDraft
from ..p3.models import ProposalDraft
from ..research.reviews import evaluate_bundle, run_bundle
from ..research.service import ResearchService
from ..research.store import digest
from .entrypoints import finish_job, raise_if_control, start_job
from .authoring import AUTHOR_SYSTEM, author_payload, author_system_for_packet
from .author_contract import IDEA_AUTHOR_CONTRACT, idea_output_schema, idea_evidence_ids, validate_idea_evidence
from .science_models import ACTIONS as AVAILABLE_ACTIONS, EXPERIMENT_ACTIONS, EXPERIMENT_KINDS

ACTIONS = set(AVAILABLE_ACTIONS)


ASSESS_SYSTEM = """Assess only the supplied evidence against the specified research problems.
Return exactly {"assessments":[{"problem_ref":"p1","verdict":"supports|contradicts|mixed|insufficient",
"evidence_refs":["e1"],"reason":"...","limitations":[]}]}.
Use the short problem_ref and evidence_ref aliases supplied in the packet; never copy or invent long internal IDs.
Place the distinction between source observations, inference and missing evidence in reason and limitations.
Do not add any other fields. Cover every supplied problem exactly once and cite only supplied evidence aliases.
This assessment neither grants stage qualification nor closes a problem."""


class EvidenceAssessmentItem(Contract):
    problem_id: str
    verdict: str
    evidence_refs: tuple[str, ...] = ()
    reason: str = Field(min_length=3)
    limitations: tuple[str, ...] = ()


class EvidenceAssessment(Contract):
    assessments: tuple[EvidenceAssessmentItem, ...]


class EvidenceAssessmentWireItem(Contract):
    problem_ref: str
    verdict: str
    evidence_refs: tuple[str, ...] = ()
    reason: str = Field(min_length=3)
    limitations: tuple[str, ...] = ()


class EvidenceAssessmentWire(Contract):
    assessments: tuple[EvidenceAssessmentWireItem, ...]


def _assessment_aliases(packet: dict) -> tuple[dict[str, str], dict[str, str]]:
    problems = packet.get("problems") or []
    evidence = packet.get("evidence") or []
    if not problems:
        problems = [
            {"problem_id": identity}
            for identity in (packet.get("task") or {}).get("problem_ids", [])
        ]
    problem_refs = {
        f"p{index}": item["problem_id"]
        for index, item in enumerate(problems, 1)
    }
    evidence_refs = {
        f"e{index}": item["evidence_id"]
        for index, item in enumerate(evidence, 1)
    }
    return problem_refs, evidence_refs


def _assessment_wire_packet(packet: dict, problem_refs: dict[str, str], evidence_refs: dict[str, str]) -> dict:
    """Project long internal identities to stable short aliases for model output."""
    value = json.loads(json.dumps(packet, ensure_ascii=False))
    for index, item in enumerate(value.get("problems") or [], 1):
        item["problem_ref"] = f"p{index}"
        item.pop("problem_id", None)
    for index, item in enumerate(value.get("evidence") or [], 1):
        item["evidence_ref"] = f"e{index}"
        item.pop("evidence_id", None)
    task = value.get("task")
    if isinstance(task, dict):
        task.pop("problem_ids", None)
        task["problem_refs"] = list(problem_refs)
    return value


def _normalize_assessment_aliases(raw, problem_refs: dict[str, str], evidence_refs: dict[str, str]):
    """Accept historical full-ID fixtures while freezing short aliases for new calls."""
    if not isinstance(raw, dict):
        return raw
    value = json.loads(json.dumps(raw, ensure_ascii=False))
    reverse_problems = {identity: ref for ref, identity in problem_refs.items()}
    reverse_evidence = {identity: ref for ref, identity in evidence_refs.items()}
    assessments = value.get("assessments")
    if not isinstance(assessments, list):
        return value
    for item in assessments:
        if not isinstance(item, dict):
            continue
        problem_id = item.get("problem_id")
        if "problem_ref" not in item and problem_id in reverse_problems:
            item["problem_ref"] = reverse_problems[problem_id]
            item.pop("problem_id", None)
        refs = item.get("evidence_refs")
        if isinstance(refs, list):
            item["evidence_refs"] = [reverse_evidence.get(ref, ref) for ref in refs]
    return value


class ResearchActions:
    def __init__(self, dispatcher, db):
        from .science import PolicyScienceService
        self.dispatcher, self.db = dispatcher, db
        self.conn = db.conn
        self.research = ResearchService(db.conn)
        self.science = PolicyScienceService(db.conn)

    def _context(self, job_id, actor):
        context = current_context(self.db.conn)
        return {**self.dispatcher.execution_context, "execution_id": context["execution_id"],
                "job_id": job_id, "actor": actor}

    @scoped_read
    def _check(self, decision):
        from . import research_tree as tree
        tree.check_action(self.db.conn, decision)
        view = {}
        if decision.get("action_contract_version"):
            from .action_contract import require_decision
            if decision.get('action') == 'author_artifact' and decision.get('artifact_kind') == 'experiment_plan':
                require_decision(decision, self._plan_action_view(decision))
            else:
                from .research_observation import snapshot
                view = snapshot(self.db.conn, budget_microusd=decision.get("budget_microusd", 0))
                if (decision.get('parameters') or {}).get('reopen_basis'):
                    from .reopening import candidates
                    # The owning action may already have admitted this fact.
                    # verify_reopen below checks its exact job ancestry; menus
                    # continue excluding facts consumed by another action.
                    view['plan_reopen_candidates'] = candidates(self.db.conn, decision.get('target_version'),
                        (current_context(self.db.conn) or {}).get('execution_id'), include_consumed=True)
                require_decision(decision, view)
        from .reopening import verify_reopen, PROTOCOLS as REOPEN_PROTOCOLS
        if (decision.get('parameters') or {}).get('reopen_contract') in REOPEN_PROTOCOLS:
            verify_reopen(self.db.conn, decision)
        contract = self.research.current_contract()
        if not contract or contract["version_id"] != decision.get("contract_version"):
            raise FrameworkError("stale_snapshot", "The action must name the current research contract")
        if not tree.in_execution(self.db.conn) and decision.get("expected_selection_revision") is not None and self.research.selection_revision() != decision["expected_selection_revision"]:
            raise FrameworkError("stale_snapshot", "The research selection changed after this action was proposed")
        version = None
        if decision.get("target_version"):
            version = self.research.get_version(decision["target_version"])
            if not version or (self.research.head(version["artifact_id"]) or {}).get("version_id") != version["version_id"]:
                raise FrameworkError("stale_snapshot", "The delegated target is no longer current")
            if decision.get("expected_head") != version["version_id"]:
                raise FrameworkError("stale_snapshot", "An exact target head is required")
        for identity in decision.get("parent_versions", []):
            parent = self.research.get_version(identity)
            if not parent or (self.research.head(parent["artifact_id"]) or {}).get("version_id") != identity:
                raise FrameworkError("dependency_stale", "A delegated parent is no longer current")
        mandate = self.science.mandate() or {}
        if mandate.get('idea_portfolio', {}).get('protocol') == 'candidate-comparison/v2' and not decision.get('action_contract_version'):
            from .research_observation import snapshot
            from .action_contract import binding_errors, decision_operation
            view = snapshot(self.db.conn, budget_microusd=decision.get('budget_microusd', 0))
            errors = binding_errors(decision['action'], decision.get('artifact_kind'), decision_operation(decision),
                                    decision.get('target_version'), decision.get('parent_versions', []), view)
            if errors:
                raise FrameworkError(errors[0], 'The frozen candidate-comparison protocol must hold at dispatch')
        from .reopening import upstream_reopen
        reopening_upstream = upstream_reopen(view, decision.get('action'), decision.get('artifact_kind'),
            'reopen' if (decision.get('parameters') or {}).get('reopen_basis') else '', decision.get('target_version'))
        if mandate.get("plan_proposal_version_id") and not reopening_upstream and decision.get("action") in {"author_artifact", "review_version"}:
            proposal_id = mandate["plan_proposal_version_id"]
            if decision.get("mandate_version") != mandate["mandate_version"]:
                raise FrameworkError("stale_snapshot", "The Plan-only mandate changed")
            if decision["action"] == "author_artifact":
                if decision.get("artifact_kind") != "experiment_plan" or decision.get("parent_versions") != [proposal_id]:
                    raise FrameworkError("plan_proposal_mismatch", "Plan authoring cannot change its authorized Proposal")
                proposal = self.research.get_version(proposal_id)
                selected = set(decision.get("parameters", {}).get("target_rq_ids", []))
                if not proposal or not selected or not selected <= set(proposal["payload"].get("rq_coverage", {})):
                    raise FrameworkError("invalid_scope", "Choose a nonempty question subset of the authorized Proposal")
            if version and (version["kind"] != "experiment_plan" or version["payload"]["proposal_version_id"] != proposal_id):
                raise FrameworkError("plan_proposal_mismatch", "Review or revision must bind the authorized Plan chain")
        return contract, version

    def _plan_action_view(self, decision):
        """Recheck live author bindings without regenerating the historical Policy menu."""
        from ..execution.store import row
        from ..research.policy import active_policy
        from ..experiments.responsibility import enabled, POLICY
        from .reopening import candidates
        mandate = self.science.mandate() or {}
        contract = self.research.current_contract()
        identities = set(decision.get('parent_versions', [])) | {decision.get('target_version'), mandate.get('plan_proposal_version_id')}
        from .plan_completion import closing, current_chain
        if closing(self.db.conn):
            identities.update(v['version_id'] for v in current_chain(self.db.conn).values())
        versions, pending, technical = [], [], []
        for identity in sorted(i for i in identities if i):
            version = self.research.get_version(identity)
            if not version or (self.research.head(version['artifact_id']) or {}).get('version_id') != identity:
                continue
            qualification = self.research.eligibility(identity)
            versions.append({**version, 'eligibility':qualification})
            if identity != decision.get('target_version') or qualification.get('review_completed'):
                continue
            if qualification.get('review_bundle_id'):
                technical.append({'version_id':identity})
            authored = row(self.db.conn, "SELECT step_id FROM policy_steps WHERE action='author_artifact' AND status IN ('done','done_recovered') "
                "AND json_extract(result_json,'$.version_id')=? LIMIT 1", (identity,))
            if authored and version.get('provenance',{}).get('execution_context',{}).get('source') != 'human':
                pending.append({'version_id':identity})
        problems = []
        for identity in decision.get('problem_ids', []):
            value = row(self.db.conn, 'SELECT problem_id,data_json FROM policy_science_problems WHERE problem_id=?', (identity,))
            if value: problems.append({**json.loads(value['data_json']), 'problem_id':identity})
        requests, responses = [], []
        owned = enabled(self.db.conn)
        if mandate.get('preparation_plan_version_id') and not owned:
            requests = self.science._values('policy_science_requests')
            responses = self.science._values('policy_science_responses')
        from .research_tree import view as tree_view, in_execution
        return {'research':{'topic_contract':contract,'artifacts':versions},'mandate':mandate,
                'research_tree':tree_view(self.db.conn) if in_execution(self.db.conn) else {},
                'problems':problems,'evidence':[self.research._evidence(i) for i in decision.get('evidence_refs',[])],
                'pending_author_reviews':pending,'technical_pending':technical,'requests':requests,'responses':responses,
                'review_policy_version':active_policy(self.db.conn),'preparation_responsibility':POLICY if owned else None,
                'plan_reopen_candidates':candidates(self.db.conn,decision.get('target_version'),
                    (current_context(self.db.conn) or {}).get('execution_id'),include_consumed=True) if decision.get('target_version') else []}

    def dispatch(self, decision):
        value = decision.model_dump(mode="json") if hasattr(decision, "model_dump") else dict(decision)
        action = value["action"]
        if action not in ACTIONS:
            raise FrameworkError("invalid_policy_action", action)
        context = current_context(self.db.conn)
        if not context or not context.get("parent_job_id"):
            raise FrameworkError("execution_context_missing", "Research actions require a persisted Policy action job")
        parent_job = context["parent_job_id"]
        require_job(self.db.conn, parent_job)
        from .requirements import initialize as initialize_requirements
        initialize_requirements(self.db.conn)
        if action not in {"inspect", "request_user_input"}:
            self._check(value)
        self._preflight_resources(value)
        withdrawing = action == "select_candidate" and value.get("parameters", {}).get("operation") == "withdraw"
        phase = "research" if withdrawing else (("p3" if value.get("artifact_kind") == "proposal" else "p2") if action in {"author_artifact", "synthesize_study"} else
                 "p2" if action == "select_candidate" else "policy_actions")
        parent_bindings = {p["kind"] + "_version_id": p["version_id"] for p in
                           (self.research.get_version(identity) for identity in value.get("parent_versions", []))}
        job_kind = "policy_selection_maintenance" if withdrawing else "policy_author_" + value["artifact_kind"] if action == "author_artifact" else "policy_" + action
        from ..experiments.responsibility import enabled
        reuse_dispatch = action == 'implement_experiment' and enabled(self.db.conn)
        job = parent_job if reuse_dispatch else start_job(self.db, kind=job_kind, phase=phase,
                        payload={"decision": value, "step_id": self.dispatcher.execution_context.get("policy_step_id"),
                                 "target_version_id": value.get("target_version"), **parent_bindings},
                        reuse_terminal=True)
        saved = self.db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (job,))
        if saved["status"] == "done" and saved["result"]:
            prior = json.loads(saved["result"])
            from ..experiments.responsibility import enabled
            from .review_output_recovery import unfinished_review
            if not unfinished_review(prior) and not (action == 'implement_experiment' and prior.get('status') in {'needs_resources','needs_design'} and enabled(self.db.conn)):
                return prior
        try:
            with job_scope(self.db, job):
                self._bind_requirements(value, job)
                self._preflight_cost(value, job)
                self.science.admit({**value, "step_id": self.dispatcher.execution_context.get("policy_step_id")}, parent_job)
                result = getattr(self, "_" + action)(value, job)
                focus_version = result.get("version_id") or value.get("target_version")
                from . import research_tree as tree
                if tree.in_execution(self.db.conn) and focus_version not in tree.view(self.db.conn)['active_version_ids']:
                    focus_version = None
                if action in {"author_artifact", "review_version", "select_candidate", "review_result", "synthesize_study"} and focus_version:
                    current = self.science.focus()
                    if current.get("version_id") != focus_version:
                        result["focus"] = self.science.focus(focus_version,
                            expected_focus_revision=current["revision"], idempotency_key=job + ":focus",
                            reason=value["reason"])
                finish_job(self.db, job, status='blocked' if action == 'implement_experiment' and result.get('status') == 'needs_resources' else 'done', result=result)
                return result
        except Exception as error:
            raise_if_control(error)
            recoverable_atom = action == 'seek_evidence' and bool(value.get('parameters', {}).get('evidence_target') or value.get('parameters', {}).get('members'))
            finish_job(self.db, job, status="blocked" if recoverable_atom or getattr(error, "code", None) == "output_contract_blocked" else "failed",
                       error=error, result={"diagnostics": error.diagnostics} if hasattr(error, "diagnostics") else None)
            raise

    def _preflight_resources(self, decision):
        """Missing configuration has not authorized or attempted scientific work."""
        action = decision["action"]
        if action in EXPERIMENT_ACTIONS:
            from .experiment_actions import preflight
            preflight(self, decision)
        if action == 'organize_evidence':
            from . import topic_core
            params = decision.get('parameters') or {}
            operation = params.get('core_operation')
            if operation == 'process_core_sources':
                if not topic_core.approved_sources(self.db.conn, round_id=params.get('round_id')):
                    raise FrameworkError('topic_core_sources_review_required',
                        'Core source processing requires an accepted source list')
                return
            packet = topic_core.action_packet(self.db.conn,operation,params.get('core_target'))
            if topic_core.saved_output(self.db.conn,operation,packet) or topic_core.unpublished_output(self.db.conn,operation,packet):
                return
            self._credential_available(self._core_client(operation), decision=decision)
        if action in {"author_artifact", "synthesize_study"}:
            client = {"idea": self.dispatcher.p2_clients.get("idea"),
                      "method": self.dispatcher.p2_clients.get("method"),
                       "proposal": self.dispatcher.p3_editor,
                       **self.dispatcher.experiment_clients}.get(decision.get("artifact_kind"))
            if client is None:
                raise FrameworkError("author_not_configured", "Configure the author for the exact requested artifact kind")
            self._credential_available(client, decision=decision)
        elif action in {"review_version", "review_result"}:
            version = self.research.get_version(decision.get("target_version"))
            reviewers, arbiter = self._review_suite(version)
            from ..research.reviews import get_bundle
            qualification = self.research.eligibility(decision.get("target_version"))
            bundle = get_bundle(self.db.conn, qualification["review_bundle_id"]) if qualification.get("review_bundle_id") else None
            attempted = {a["reviewer_id"] for a in bundle["attempts"]} if bundle else set()
            for reviewer in reviewers:
                if reviewer.reviewer_id not in attempted:
                    self._credential_available(reviewer.client)
            # Saved slots recover under their original operations. An arbiter is
            # sent only if the recovered opinions actually have a dispute.
            if arbiter and not attempted:
                self._credential_available(arbiter.client)
        elif action == "compare_candidates":
            return  # Availability failures are recorded by the owned comparison job.
        elif action == "review_portfolio":
            client = self.dispatcher.portfolio_reviewer
            if client is None:
                raise FrameworkError(
                    "idea_portfolio_reviewer_required",
                    "Configure the independent Idea comparison reviewer",
                )
            context = current_context(self.db.conn) or {}
            existing = self._existing_portfolio(decision, context.get("job_id"))
            if existing is None:
                self._credential_available(client, decision=decision)
        elif action == "seek_evidence":
            params = decision.get('parameters') or {}
            members = params.get('members') or []
            probes = ([{**decision, 'parameters': member} for member in members] if members else [decision])
            for probe in probes:
                self._search_configuration(probe)
                target = (probe.get('parameters') or {}).get('evidence_target')
                if not target:
                    continue
                from .atom_evidence import validate_target
                validate_target(self.db.conn, target)
            if any((probe.get('parameters') or {}).get('evidence_target') for probe in probes):
                for client in (self.dispatcher.evidence_assessor or self.dispatcher.p2_clients.get('cross'),
                               self.dispatcher.p2_clients.get('critic')):
                    if client is None:
                        raise FrameworkError('atom_evidence_review_required', 'Configure relationship author and independent Critic')
                    self._credential_available(client, decision=decision)
        elif action == "assess_evidence":
            if self.dispatcher.evidence_assessor is None and getattr(self.dispatcher.coverage_judge, "client", None) is None:
                raise FrameworkError("evidence_assessment_required", "Configure the evidence relationship assessor")
            self._credential_available(self.dispatcher.evidence_assessor or self.dispatcher.coverage_judge.client, decision=decision)
        elif action == "admit_evidence":
            from ..scout.admission import preflight_admission, source_state, _pdf_url
            params = decision.get("parameters") or {}
            if params.get("source") == "sections":
                if decision.get("target") != params.get("paper_id"):
                    raise FrameworkError("source_binding_mismatch", "The section request must bind its exact source")
                preflight_admission(self.db.conn, mode=self.dispatcher.mode,
                    model_config=self.dispatcher.admission_model_config, budget_microusd=decision["budget_microusd"],
                    paper_id=params.get("paper_id"), section_ids=params.get("section_ids"))
                return
            if params.get("source") == "uploads":
                from .materials import select_upload
                selected = select_upload(self.db.conn, decision)
                preflight_admission(self.db.conn, mode=self.dispatcher.mode,
                    model_config=self.dispatcher.admission_model_config, parser_config=self.dispatcher.parser_config,
                    budget_microusd=decision["budget_microusd"], document=selected["path"],
                    paper_id=selected.get("paper_id"), section_ids=params.get("section_ids"),
                    document_sha256=selected["document_sha256"])
                return
            if self.dispatcher.mode == "live" and self.dispatcher.admission_mode != "live":
                raise FrameworkError("resource_mode_mismatch", "Live research requires live source admission, not fixture generation")
            hit_id = decision.get("target") or params.get("hit_id")
            hit = self.db.fetchone("SELECT * FROM scout_hits WHERE hit_id=?", (hit_id,))
            if not hit:
                raise FrameworkError("scout_hit_missing", "Source admission requires one existing reference")
            state = source_state(self.db.conn, source_ref=hit_id, mode=self.dispatcher.admission_mode)
            if not state['processed'] and self.dispatcher.supplement_document is None:
                from .source_reading import require_source_access
                require_source_access(self.db.conn,hit_id)
            if self.dispatcher.supplement_document is None and not state["parsed"]:
                _pdf_url(hit["url"])
            preflight_admission(self.db.conn, mode=self.dispatcher.admission_mode,
                model_config=self.dispatcher.admission_model_config, parser_config=self.dispatcher.parser_config,
                budget_microusd=decision["budget_microusd"], document=self.dispatcher.supplement_document,
                paper_id=state.get("paper_id"), section_ids=params.get("section_ids"), source_ref=hit_id)

    def _credential_available(self, client, *, decision=None):
        profile = getattr(client, "profile", None)
        if self.dispatcher.mode == "live" and profile and not os.environ.get(profile.credential_env):
            # Credential absence cannot invalidate an already captured response.
            # This permits only local preparation; LiveModelClient still checks
            # the exact frozen wire/profile and requires credentials for any send.
            from ..research.store import has_table
            parent = (current_context(self.db.conn) or {}).get("parent_job_id")
            if decision and has_table(self.db.conn, "execution_raw_responses"):
                for child in self.db.fetchall("SELECT job_id,payload FROM jobs WHERE parent_job_id=?", (parent,)):
                    if json.loads(child["payload"]).get("decision") != decision:
                        continue
                    if self.db.fetchone("SELECT 1 FROM execution_operations o JOIN execution_raw_responses r "
                                        "ON r.operation_id=o.operation_id WHERE o.job_id=?", (child["job_id"],)):
                        return
            raise FrameworkError("credential_missing", "The explicitly configured model credential is unavailable")

    def _admission_credential(self):
        from .runtime import load_profile
        profile = load_profile(self.dispatcher.admission_model_config)
        if not os.environ.get(profile.credential_env):
            raise FrameworkError("credential_missing", "The explicitly configured source-admission credential is unavailable")

    def _bind_requirements(self, decision, job):
        from .requirements import applicable, record
        version = self.research.get_version(decision.get("target_version"))
        kind = decision.get("artifact_kind") or (version or {}).get("kind")
        artifact = (version or {}).get("artifact_id")
        if version and self.dispatcher.review_output_duties:
            from .requirements import record_review_outputs
            record_review_outputs(self.db.conn, version=version, job_id=job,
                                  step_id=self.dispatcher.execution_context["policy_step_id"])
        if kind and (not artifact or (decision.get("parameters") or {}).get("fork")):
            artifact = "research-" + kind + "-" + digest([job, decision.get("family_id")])[:24]
        supplied = self.dispatcher.requirements
        if supplied and (not artifact or not kind):
            raise FrameworkError("audit_requirement_unbound", "Output requirements must name a scientific object")
        if supplied:
            record(self.db.conn, supplied, artifact_id=artifact, kind=kind, job_id=job,
                   step_id=self.dispatcher.execution_context.get("policy_step_id"))
        inherited = applicable(self.db.conn, {"artifact_id": artifact, "kind": kind}) if artifact else []
        values = {r.requirement_id: r.model_dump(mode="json") for r in inherited}
        values.update({r["requirement_id"]: r for r in supplied})
        self.dispatcher.requirements = list(values.values())

    def _inspect(self, decision, job):
        params = decision.get("parameters") or {}
        from .supervision import enabled as supervised
        if supervised({'mandate': self.science.mandate() or {}}) and (
                decision.get('target_version') or params.get('collection') in {'evidence', 'sources', 'literature_hits', 'sections'}):
            current = self.db.fetchone('SELECT observation_sha256 FROM policy_steps WHERE step_id=?',
                (self.dispatcher.execution_context.get('policy_step_id'),))
            if current:
                saved = self.db.fetchall("SELECT step_id,decision_json,result_json FROM policy_steps WHERE action='inspect' "
                    "AND status IN ('done','done_recovered') AND observation_sha256=? ORDER BY rowid DESC",
                    (current['observation_sha256'],))
                for item in saved:
                    prior = json.loads(item['decision_json'])
                    if all(prior.get(key) == decision.get(key) for key in ('target', 'target_version', 'parameters')):
                        self.db.event('policy', 'inspection_reused', job, {'original_step_id': item['step_id'],
                            'observation_sha256': current['observation_sha256']})
                        return {key: value for key, value in json.loads(item['result_json']).items() if key != 'outcome'}
        identity = decision.get("target") or params.get("identity")
        query = self.db.fetchone("SELECT job_id,payload,result,status FROM jobs WHERE job_id=? AND kind='scout_query' AND phase='scout'", (identity,))
        if query and query["result"]:
            request, result = json.loads(query["payload"]), json.loads(query["result"])
            return {"status": "done", "kind": "search_results", "search_job_id": query["job_id"],
                    "query_result": {"job_id": query["job_id"], "query": request.get("search_input", {}).get("query"), "status": query["status"],
                        "works": result.get("works", []), "hit_ids": result.get("hit_ids", []),
                        "source_statuses": [{k: v for k, v in source.items() if k in {"source", "status", "error_code", "error"}}
                                            for source in result.get("source_results", [])],
                        "errors": result.get("errors", []), "response_hash": digest(result)},
                    "inspected_source_ids": result.get("hit_ids", []), "raw_detail_ref": {"job_id": query["job_id"]}}
        if params.get("collection"):
            from .research_observation import material_page
            if decision.get("target") != "collection:" + params["collection"]:
                raise FrameworkError("inspection_target_missing", "A collection read must bind its advertised collection")
            return {"status": "done", "page": material_page(self.db.conn, params["collection"],
                cursor=params.get("cursor"), limit=params.get("limit", 50)), "scientific_acceptance": False}
        if params.get("section_ids"):
            from ..scout.admission import read_sections
            if decision.get("target") != params.get("paper_id"):
                raise FrameworkError("source_binding_mismatch", "Section inspection must name the exact registered source")
            return {"status": "done", **read_sections(self.db.conn, params["paper_id"], params["section_ids"])}
        if decision.get("target_version"):
            identity = decision["target_version"]
            return {"status": "done", "packet": self.research.review_packet(identity),
                    "eligibility": self.research.eligibility(identity)}
        identity = decision.get("target")
        if identity:
            if self.db.fetchone("SELECT 1 FROM evidence WHERE evidence_id=?", (identity,)):
                return {"status": "done", "evidence": self.research._evidence(identity)}
            section = self.db.fetchone("SELECT paper_id FROM sections WHERE section_id=?", (identity,))
            if section:
                from ..scout.admission import read_sections
                return {"status": "done", **read_sections(self.db.conn, section["paper_id"], [identity])}
            if self.db.fetchone("SELECT 1 FROM papers WHERE paper_id=?", (identity,)):
                from .source_reading import sources
                return {"status": "done", "source": sources(self.db.conn, paper_id=identity)[0], "scientific_acceptance": False}
            view = self.science.observation()
            for key, field in (("problems", "problem_id"), ("families", "family_id"), ("requests", "request_id")):
                matches = [item for item in view.get(key, []) if item.get(field) == identity]
                if matches:
                    return {"status": "done", key: matches}
            from .materials import staged_documents
            staged = [item for item in staged_documents(self.db.conn)
                      if item.get("document_sha256") == identity]
            if staged:
                return {"status": "done", "staged_document": staged[0], "scientific_acceptance": False}
            if self.db.fetchone("SELECT 1 FROM sqlite_master WHERE name='scout_hits'"):
                hit = self.db.fetchone("SELECT hit_id,title,abstract,url,source,status,relevance FROM scout_hits WHERE hit_id=?", (identity,))
                if hit:
                    return {"status": "done", "reference": dict(hit), "scientific_acceptance": False}
            from .research_observation import detail
            resolved = detail(self.db.conn, identity)
            if resolved["kind"] != "unknown":
                return {"status": "done", **resolved}
            raise FrameworkError("inspection_target_missing", "No allowed stored target matches the requested identity")
        raise FrameworkError("inspection_target_missing", "Inspection requires an exact stored identity")

    def _search_configuration(self, decision):
        client = self.dispatcher.scout_search or self.dispatcher.supplement_search
        params = decision.get("parameters") or {}
        queries = params.get("queries") or ([decision["target"]] if decision.get("target") else [])
        if client is None or not isinstance(queries, (list, tuple)) or not queries or not all(isinstance(q, str) and q.strip() for q in queries):
            raise FrameworkError("search_configuration_required", "A configured search client and explicit queries are required")
        from ..execution.service import RuntimeService
        runtime = RuntimeService(self.db.conn).get_execution(current_context(self.db.conn)["execution_id"])
        from .search_contract import limits, validate, availability
        from . import research_scope
        from ..scout.runner import search_history
        bounds = limits(runtime["config"])
        scope = research_scope.from_config(runtime["config"])
        if scope is not None and not params.get("evidence_target"):
            round_id = runtime["config"].get("round_id")
            used = research_scope.topic_query_usage(self.db.conn, round_id,
                action_job_id=current_context(self.db.conn).get('parent_job_id'))
            research_scope.require_queries(queries, research_scope.topic_query_contract(scope, used))
        if params.get('evidence_target'):
            from .atom_evidence import limits as atom_limits
            configured = runtime['config'].get('atom_evidence_limits')
            if not configured or params['evidence_target']['limits'] != atom_limits(configured):
                raise FrameworkError('atom_evidence_bounds_invalid', 'Atom evidence limits must match this frozen execution')
        if params.get("search_limits") and params["search_limits"] != bounds:
            raise FrameworkError("search_bounds_invalid", "The selected Offer differs from the frozen execution limits")
        if params.get('evidence_target'):
            bounds = limits({**runtime['config'], 'evidence_target': params['evidence_target']})
        validate({**params, "queries": queries}, bounds)
        source = availability(search_history(self.db.conn), sources=runtime["config"].get("supplement_source"))
        if hasattr(client, "clone"):
            client = client.clone(disabled_sources=source["blocked_sources"])
        elif hasattr(client, "disabled_sources"):
            client.disabled_sources = set(source["blocked_sources"])
        if not source["available"]:
            raise FrameworkError("resource_unavailable", "Search source is rate limited until " + str(source["retry_at"]),
                                 classification='source_unavailable')
        requested_results = params.get("max_results", 4)
        return client, queries, requested_results

    def _seek_evidence(self, decision, job):
        from ..research.design_oversight import GROUNDED, protocol as oversight_protocol, require_novelty_search
        params = decision.get('parameters') or {}
        require_novelty_search(self.research, params, job)
        if params.get('members'):
            from .atom_evidence import run_batch
            return run_batch(self, decision, job)
        if params.get('evidence_target'):
            from .atom_evidence import run
            return run(self, decision, job)
        from ..scout.runner import ScoutRunner, search_history
        client, queries, requested_results = self._search_configuration(decision)
        topic = self.research.current_contract()["payload"]["topic"]
        runner = ScoutRunner(self.dispatcher.workspace, client, mode=self.dispatcher.mode,
                             max_results=requested_results, max_queries=len(queries))
        try:
            result = runner.run(topic, queries, directions=params.get("directions"))
            from .search_obligations import enabled as search_required, metadata_disposition
            initial = {'topic_search_disposition': metadata_disposition(self.db.conn, job)} if search_required(self.db.conn) else {}
            auto_admitted = {}
            if (params.get("novelty_version_id")
                    and oversight_protocol(self.db.conn) == GROUNDED
                    and self.dispatcher.admission_mode == "live"
                    and self.dispatcher.supplement_document is None):
                auto_admitted = self._auto_admit_novelty_sources(decision, job, result)
            return {**result, **initial, **auto_admitted, "problem_ids": decision.get("problem_ids", []),
                    "search_history": search_history(self.db.conn, topic),
                    "scientific_acceptance": False}
        finally:
            runner.close()

    def _auto_admit_novelty_sources(self, decision, job, search_result, *, max_papers: int = 2) -> dict:
        """Boundedly admit up to 2 nearest open-PDF papers during research-design/v4 novelty_search."""
        import re as _re
        from ..execution.service import RuntimeService
        from ..scout.admission import AdmissionRunner, is_open_pdf_candidate, record_source_receipt
        from ..scout.runner import relevance as scout_relevance
        from .atom_evidence import source_keys
        from .budget_stage import search_allowance
        from . import research_rounds
        from .source_reading import public_source_waits, source_wait_for

        params = decision.get("parameters") or {}
        novelty_vid = params.get("novelty_version_id")
        version = self.research.get_version(novelty_vid) if novelty_vid else None
        if not version or not self.db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scout_hits'"):
            return {"auto_admitted_papers": [], "auto_admission_failures": []}
        payload = version.get("payload") or {}
        target_text = " ".join(
            str(payload.get(k) or "") for k in ("title", "research_question", "mechanism", "prediction", "falsifier")
        ) + " " + " ".join(str(q) for q in (params.get("queries") or ()))
        stop = {"with", "from", "that", "this", "into", "over", "under", "through", "using", "model", "models", "method", "methods"}
        target_tokens = {tok for tok in _re.findall(r"[a-z0-9]{4,}", target_text.lower()) if tok not in stop}

        raw_hits = [dict(r) for r in self.db.fetchall("SELECT * FROM scout_hits ORDER BY rowid DESC")]
        scoped_hits = research_rounds.filter_collection(self.db.conn, "literature_hits", raw_hits)
        waits = public_source_waits(self.db.conn)
        current_hit_ids = {
            h.get("hit_id") for h in (search_result.get("literature_hits") or ())
            if isinstance(h, dict) and h.get("hit_id")
        }
        ranked = []
        seen_keys = set()
        for hit in scoped_hits:
            if hit.get("status") == "rejected" or hit.get("admission_status") or hit.get("admitted_paper_id"):
                continue
            if not is_open_pdf_candidate(hit.get("url", ""), hit.get("source", "")):
                continue
            if source_wait_for(waits, hit["hit_id"], url=hit.get("url")):
                continue
            s_key = source_keys(hit)[0]
            if s_key in seen_keys:
                continue
            seen_keys.add(s_key)
            blob = f"{hit.get('title') or ''} {hit.get('abstract') or ''}"
            hit_tokens = set(_re.findall(r"[a-z0-9]{4,}", blob.lower()))
            overlap = len(target_tokens & hit_tokens)
            rel = scout_relevance(target_text, hit.get("title") or "", hit.get("abstract") or "")
            if overlap < 1 and rel <= 0:
                continue
            in_current = 0 if hit["hit_id"] in current_hit_ids else 1
            ranked.append((-(overlap * 2 + int(rel > 0)), in_current, -float(rel), hit["hit_id"], hit))
        ranked.sort()

        action_budget = int(decision.get("budget_microusd") or 0)
        if action_budget < 250_000:
            return {"auto_admitted_papers": [], "auto_admission_failures": []}
        from ..research.design_oversight import supplementary_admitted_paper_ids
        existing_supp = len(supplementary_admitted_paper_ids(self.db.conn))
        effective_max = min(max_papers, 1) if existing_supp >= 3 else max_papers
        mandate = self.science.mandate() or {}
        max_supp_cap = (mandate.get("idea_portfolio") or {}).get("max_supplementary_papers")
        if isinstance(max_supp_cap, int):
            effective_max = min(effective_max, max(0, max_supp_cap - existing_supp))
        if effective_max <= 0:
            return {"auto_admitted_papers": [], "auto_admission_failures": []}

        admitted_papers = []
        failures = []
        attempts = 0
        for _, _, _, _, hit in ranked:
            if len(admitted_papers) >= effective_max or attempts >= effective_max + 2:
                break
            try:
                budget = RuntimeService(self.db.conn).budget()
                spendable = search_allowance(budget) if budget.get("initialized") else action_budget
            except Exception:
                spendable = action_budget
            if spendable < 250_000:
                break
            attempts += 1
            child = start_job(
                self.db,
                kind="novelty_evidence_source",
                phase="policy_actions",
                payload={"novelty_version_id": novelty_vid, "hit_id": hit["hit_id"]},
                reuse_terminal=True,
            )
            saved = self.db.fetchone("SELECT status,result FROM jobs WHERE job_id=?", (child,))
            if saved and saved["status"] == "done" and saved["result"]:
                recorded = json.loads(saved["result"])
                if recorded.get("status") == "admitted" and recorded.get("paper_id"):
                    admitted_papers.append({
                        "hit_id": hit["hit_id"],
                        "paper_id": recorded["paper_id"],
                        "title": hit.get("title"),
                        "evidence": recorded.get("evidence", 0),
                        "reused": True,
                    })
                continue
            with job_scope(self.db, child):
                adm_runner = AdmissionRunner(self.dispatcher.workspace)
                try:
                    adm_budget = min(action_budget, max(250_000, spendable))
                    adm_res = adm_runner.run(
                        hit["hit_id"],
                        document=None,
                        mode="live",
                        model_config=self.dispatcher.admission_model_config,
                        parser_config=self.dispatcher.parser_config,
                        budget_microusd=adm_budget,
                        max_sections=2,
                    )
                except Exception as error:
                    if getattr(error, "code", None) == "budget_exceeded":
                        finish_job(self.db, child, status="failed", error=error)
                        failures.append({"hit_id": hit["hit_id"], "error_code": "budget_exceeded"})
                        break
                    raise_if_control(error)
                    if getattr(error, "code", None) in {"outcome_unknown", "operation_work_pending"}:
                        finish_job(self.db, child, status="blocked", error=error)
                        raise
                    finish_job(self.db, child, status="failed", error=error)
                    failures.append({"hit_id": hit["hit_id"], "error_code": getattr(error, "code", type(error).__name__)})
                    continue
                finally:
                    adm_runner.close()
                recorded = record_source_receipt(self.db, child, {**adm_res, "scientific_acceptance": False})
                finish_job(self.db, child, result=recorded)
                if recorded.get("status") == "admitted" and recorded.get("paper_id"):
                    paper = self.db.fetchone("SELECT * FROM papers WHERE paper_id=?", (recorded["paper_id"],))
                    if paper:
                        self.db.execute(
                            "INSERT OR IGNORE INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,status,created_at) VALUES(?,?,?,?,?,?,?)",
                            ("scout-" + hit["hit_id"], paper["paper_id"], paper["title"], paper["raw_sha256"], paper["source_path"], "admitted", now()),
                        )
                        self.db.conn.commit()
                    admitted_papers.append({
                        "hit_id": hit["hit_id"],
                        "paper_id": recorded["paper_id"],
                        "title": hit.get("title"),
                        "evidence": recorded.get("evidence", 0),
                    })
        return {"auto_admitted_papers": admitted_papers, "auto_admission_failures": failures}

    def _admit_evidence(self, decision, job):
        from ..scout.admission import AdmissionRunner, record_source_receipt
        params = decision.get("parameters") or {}
        if params.get("source") == "sections":
            runner = AdmissionRunner(self.dispatcher.workspace)
            try:
                result = runner.run_sections(params["paper_id"], params["section_ids"], mode=self.dispatcher.mode,
                    model_config=self.dispatcher.admission_model_config, budget_microusd=decision["budget_microusd"])
                return record_source_receipt(self.db, job, result)
            finally:
                runner.close()
        if params.get("source") == "uploads":
            from .materials import admit_upload
            return admit_upload(self.dispatcher, decision, self.db, job)
        hit_id = decision.get("target") or params.get("hit_id")
        hit = self.db.fetchone("SELECT * FROM scout_hits WHERE hit_id=?", (hit_id,))
        if not hit:
            raise FrameworkError("scout_hit_missing", "Admission requires one existing search candidate")
        if params.get("document") and str(Path(params["document"]).resolve()) != str(Path(self.dispatcher.supplement_document or "").resolve()):
            raise FrameworkError("document_not_authorized", "The model cannot choose a local document path")
        runner = AdmissionRunner(self.dispatcher.workspace)
        try:
            result = runner.run(hit_id, document=self.dispatcher.supplement_document,
                mode=self.dispatcher.admission_mode, model_config=self.dispatcher.admission_model_config,
                parser_config=self.dispatcher.parser_config, budget_microusd=decision["budget_microusd"],
                metadata_step_id=(self.dispatcher.execution_context or {}).get("policy_step_id"), section_ids=params.get("section_ids"))
        finally:
            runner.close()
        if result["status"] == "admitted":
            paper = self.db.fetchone("SELECT * FROM papers WHERE paper_id=?", (result["paper_id"],))
            self.db.execute("INSERT OR IGNORE INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,status,created_at) VALUES(?,?,?,?,?,?,?)",
                ("scout-" + hit_id, paper["paper_id"], paper["title"], paper["raw_sha256"], paper["source_path"], "admitted", now()))
            self.db.conn.commit()
        return record_source_receipt(self.db, job, {**result, "scientific_acceptance": False})

    def _topic(self, contract, kind):
        from ..topic.models import project_constraints
        from ..topic.scope_audit import CLAIM_BOUND_PROTOCOL
        topic = contract["payload"]
        allowed = set(topic["scope_rq_ids"])
        return {"version_id": contract["version_id"], "topic": topic["topic"],
                **({'problem_scope': topic['problem_scope']} if topic.get('scope_audit_protocol') == CLAIM_BOUND_PROTOCOL else {}),
                "scope_rq_ids": topic["scope_rq_ids"],
                "questions": [q for q in topic["questions"] if q["rq_id"] in allowed],
                "required_rq_ids": topic["required_rq_ids_by_stage"].get(kind, []),
                **project_constraints(topic, kind)}

    @scoped_read
    def _packet(self, decision, *, kind=None):
        contract, version = self._check(decision)
        scope = set(contract["payload"]["scope_rq_ids"])
        parents = [self.research.get_version(identity) for identity in decision.get("parent_versions", [])]
        evidence_ids = set(decision.get("evidence_refs", []))
        if kind in EXPERIMENT_KINDS:
            from .experiment_actions import service, stored_fact
            experiments = service(self)
            evidence_ids = {identity for identity in evidence_ids if not stored_fact(experiments, identity)}
        for item in [*parents, *([version] if version else [])]:
            evidence_ids.update(e["evidence_id"] for e in item["evidence"])
        research = self.science.observation()
        problems = research.get("problems", [])
        try:
            evidence = [self.research._evidence(identity) for identity in sorted(evidence_ids)]
        except FrameworkError as error:
            if error.code == "evidence_not_admissible":
                raise FrameworkError("evidence_reference_invalid", str(error)) from error
            raise
        return {"topic": self._topic(contract, kind),
                "mandate_version": decision.get("mandate_version"),
                "task": {key: decision.get(key) for key in ("proposed_change", "problem_ids", "expected_information_or_resolution", "strategy")},
                "target": _filter_artifact(version.get('source_payload',version['payload']), scope) if version else None,
                "upstream": [{"version_id": p["version_id"], "kind": p["kind"], "payload": _filter_artifact(p["payload"], scope)} for p in parents],
                "evidence": evidence,
                "materials": [], "requirements": self.dispatcher.requirements,
                "authoring_guidance": "Revise actual design content, preserving valid parts. Historical feedback names its original version; awaiting_review is not a current rejection. Advisory findings may remain limitations. Do not substitute a promise of future audit for the requested concrete design change.",
                "problems": [item for item in problems if item.get("problem_id") in decision.get("problem_ids", [])]}

    def _core_client(self, operation):
        client = self.dispatcher.p2_clients.get('critic' if operation in {'core_sources_review','core_review','core_exploration'} else 'idea')
        if client is None:
            raise FrameworkError('topic_core_model_required','Configure separate author and independent evidence Critic roles')
        return client

    def _organize_evidence(self, decision, job):
        from . import topic_core
        params = decision.get('parameters') or {}
        operation = params.get('core_operation')
        if operation == 'process_core_sources':
            return self._process_core_sources(decision, job)
        if params.get('round_id') != __import__('edara.framework.policy.research_rounds',fromlist=['active_id']).active_id(self.db.conn):
            raise FrameworkError('research_round_inactive','The exact round owns this core task')
        from .research_rounds import execution_round
        owned = require_job(self.db.conn,job,publish=True)
        if execution_round(self.db.conn,owned['execution_id']) != params.get('round_id'):
            raise FrameworkError('research_round_inactive','An older execution cannot purchase this round core decisions')
        packet = topic_core.action_packet(self.db.conn,operation,params.get('core_target'))
        saved = topic_core.saved_output(self.db.conn, operation, packet)
        if saved:
            return {'record_id':saved['record_id'], 'status':saved['status'], 'round_id':saved['round_id'],
                    'reused_from':saved['job_id'], 'replayed':True, 'scientific_acceptance':False}
        def publish(raw, call_id, client=None):
            # New calls and paid pending results use the same consumer boundary.
            # Replaying a raw response must not turn its typed output failure
            # back into an unrelated program error or a new scientific action.
            try:
                return topic_core.record_output(self.db.conn, operation=operation, packet=packet,
                    result=raw, job_id=job, call_id=call_id)
            except (FrameworkError, ValueError) as error:
                raise_if_control(error)
                from ..execution.output import record_semantic_failure
                issue = record_semantic_failure(self.db.conn, call_id, error, 'topic-core-consumer/v1') if call_id else error
                if operation == 'core_review' and call_id:
                    from ..execution.correction import core_completion_authority
                    try:
                        authority = core_completion_authority(self.db.conn, owned['execution_id'], call_id)
                    except (FrameworkError, ValueError):
                        raise issue from error
                    if authority.get('automatic'):
                        from .core_review_completion import recover_review
                        return recover_review(self.db, call_id, job, client=client)
                raise issue from error

        pending = topic_core.unpublished_output(self.db.conn,operation,packet)
        if pending:
            if pending.get('schema_recovery_required'):
                from ..execution.operations import OperationService
                original = OperationService(self.db.conn).get(pending['call_id'])
                client = self._core_client(operation)
                raw = client.complete_json(original['request']['system'], original['request']['user'],
                    job_id=job, kind=topic_core.ROLES[operation], operation_id=original['operation_id'])
                return publish(raw, original['operation_id'], client)
            if pending.get('review_completion_required'):
                from .core_review_completion import recover_review
                return recover_review(self.db,pending['call_id'],job)
            from ..execution.operations import OperationService
            from ..execution.store import transaction
            operations = OperationService(self.db.conn)
            with transaction(self.db.conn):
                operations._binding(operations.get(pending['call_id']),job,publish=True)
            if pending.get('local_recovery_required'):
                from ..execution.output import process_captured
                process_captured(self.db.conn, pending['call_id'], job_id=job)
            return publish(pending['result'], pending['call_id'])
        client = self._core_client(operation)
        self._credential_available(client,decision=decision)
        raw = client.complete_json(topic_core.SYSTEMS[operation],json.dumps(packet,ensure_ascii=False,sort_keys=True),
                                   job_id=job,kind=topic_core.ROLES[operation])
        return publish(raw, getattr(client, 'last_call_id', None), client)

    def _process_core_sources(self, decision, job):
        from . import research_rounds, topic_core
        from .topic_core_materials import core_source_batch
        from ..execution.context import current_context, job_scope
        from ..execution.parallel import ParallelTask, run_bounded
        from ..execution.service import RuntimeService
        from ..scout.admission import AdmissionRunner, record_source_receipt
        from .entrypoints import finish_job, raise_if_control, start_job

        params = decision.get('parameters') or {}
        round_id = params.get('round_id')
        if round_id != research_rounds.active_id(self.db.conn):
            raise FrameworkError('research_round_inactive', 'The exact round owns this core source batch')
        accepted = topic_core.approved_sources(self.db.conn, round_id=round_id)
        if not accepted:
            raise FrameworkError('topic_core_sources_review_required',
                                 'Core source processing requires the independently accepted source list')
        tasks = core_source_batch(self.db.conn, round_id, accepted)
        if not tasks:
            return {'status':'done','sources':[],'reused':True,'scientific_acceptance':False}
        context = current_context(self.db.conn)
        runtime = RuntimeService(self.db.conn).get_execution(context['execution_id'])
        from . import research_scope
        max_workers = research_scope.parallel_workers(runtime['config'])
        max_sections = 2

        def worker(db, task):
            child = start_job(db, kind='core_source_batch_item', phase='policy_actions',
                              payload={'round_id':round_id, 'candidate_id':task['candidate_id'],
                                       'hit_id':task['hit_id']}, reuse_terminal=True)
            saved = db.fetchone('SELECT status,result FROM jobs WHERE job_id=?', (child,))
            if saved['status'] == 'done' and saved['result']:
                return json.loads(saved['result'])
            with job_scope(db, child):
                runner = AdmissionRunner(self.dispatcher.workspace)
                try:
                    result = runner.run(task['hit_id'], document=self.dispatcher.supplement_document,
                        mode=self.dispatcher.admission_mode,
                        model_config=self.dispatcher.admission_model_config,
                        parser_config=self.dispatcher.parser_config,
                        budget_microusd=decision['budget_microusd'], max_sections=max_sections,
                        metadata_step_id=(self.dispatcher.execution_context or {}).get('policy_step_id'))
                except Exception as error:
                    raise_if_control(error)
                    finish_job(db, child, status='failed', error=error)
                    raise
                finally:
                    runner.close()
                recorded = record_source_receipt(db, child, result)
                finish_job(db, child, result=recorded)
                if recorded.get('status') == 'admitted':
                    paper = db.fetchone('SELECT * FROM papers WHERE paper_id=?', (recorded['paper_id'],))
                    db.execute("INSERT OR IGNORE INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        ('scout-' + task['hit_id'], paper['paper_id'], paper['title'], paper['raw_sha256'],
                         paper['source_path'], 'admitted', now()))
                    db.conn.commit()
                return recorded

        bundle = run_bounded(self.db.conn,
            [ParallelTask(item['candidate_id'], lambda db, item=item: worker(db, item)) for item in tasks],
            max_workers=max_workers)
        sources = []
        for identity, outcome in bundle['results'].items():
            if outcome['status'] == 'done':
                result = outcome['result']
                sources.append({'candidate_id':identity, 'status':result.get('status'),
                                'paper_id':result.get('paper_id'), 'reused':result.get('reused', False)})
            else:
                sources.append({'candidate_id':identity, 'status':'failed',
                                'error_code':outcome.get('code'), 'diagnostics':outcome.get('diagnostics', {})})
                if outcome.get('code') == 'outcome_unknown':
                    raise FrameworkError('outcome_unknown',
                        'Core source batch has an unresolved original operation')
        return {'status':'done' if all(item['status'] != 'failed' for item in sources) else 'partial',
                'core_operation':'process_core_sources', 'sources':sources,
                'parallel': {'max_workers':bundle['max_workers'], 'tasks':len(tasks)},
                'scientific_acceptance':False}

    def _assess_evidence(self, decision, job):
        client = self.dispatcher.evidence_assessor or getattr(self.dispatcher.coverage_judge, "client", None)
        if client is None or not decision.get("problem_ids"):
            raise FrameworkError("evidence_assessment_required", "Evidence assessment requires a configured assessor and explicit problems")
        packet = self._packet(decision)
        problem_refs, evidence_refs = _assessment_aliases(packet)
        wire_packet = _assessment_wire_packet(packet, problem_refs, evidence_refs)
        raw = client.complete_json(ASSESS_SYSTEM, json.dumps(wire_packet, ensure_ascii=False, sort_keys=True),
                                   job_id=job, kind="policy_evidence_assessment")
        try:
            draft = EvidenceAssessmentWire.model_validate(
                _normalize_assessment_aliases(raw, problem_refs, evidence_refs))
        except ValueError as error:
            raise semantic_failure(self.db, client, error, "evidence-assessment/v1") from error
        try:
            result = EvidenceAssessment.model_validate({
                "assessments": [
                    {
                        "problem_id": problem_refs[item.problem_ref],
                        "verdict": item.verdict,
                        "evidence_refs": [evidence_refs[ref] for ref in item.evidence_refs],
                        "reason": item.reason,
                        "limitations": item.limitations,
                    }
                    for item in draft.assessments
                ]
            })
        except (KeyError, ValueError) as error:
            raise semantic_failure(
                self.db,
                client,
                FrameworkError("invalid_assessment", "Assessment contains an unknown short reference"),
                "evidence-assessment/v1",
            ) from error
        ids = [item.problem_id for item in result.assessments]
        visible = {item["evidence_id"] for item in packet["evidence"]}
        if len(ids) != len(set(ids)) or set(ids) != set(decision["problem_ids"]):
            raise semantic_failure(self.db, client, FrameworkError("invalid_assessment", "Every delegated problem needs exactly one assessment"), "evidence-assessment/v1")
        if any(item.verdict not in {"supports", "contradicts", "mixed", "insufficient"} or not set(item.evidence_refs) <= visible for item in result.assessments):
            raise semantic_failure(self.db, client, FrameworkError("invalid_assessment", "Assessment contains an unsupported verdict or evidence reference"), "evidence-assessment/v1")
        if any(item.verdict != "insufficient" and not item.evidence_refs for item in result.assessments):
            raise semantic_failure(self.db, client, FrameworkError("invalid_assessment", "A substantive evidence relationship requires actual cited source content"), "evidence-assessment/v1")
        return {"status": "done", **result.model_dump(mode="json"), "scientific_acceptance": False,
                "binding": {"contract_version": decision["contract_version"],
                            "target_version": decision.get("target_version"),
                            "evidence": {e["evidence_id"]: digest(e) for e in packet["evidence"]}}}

    def _motivation(self, decision, packet, *, persist=True):
        params = decision.get("parameters") or {}
        identity = params.get("gap_id") or (packet.get("target") or {}).get("gap_id")
        motivation = params.get("motivation") or {}
        if identity and not motivation:
            return self.research._material("gap", identity)
        if not motivation.get("claim") or not motivation.get("reason"):
            raise FrameworkError("motivation_required", "An existing gap or explicit proposed research motivation is required")
        rq_ids = motivation.get("rq_ids", [])
        if not set(rq_ids) <= set(packet["topic"]["scope_rq_ids"]):
            raise FrameworkError("invalid_scope", "Research motivation refers outside the contract scope")
        # Target/parent evidence remains context in the packet. An explicit
        # motivation binds the Policy-selected basis, not every historical
        # reference that the author can read while revising the draft.
        selected = sorted(set(decision.get("evidence_refs", [])))
        if not selected or not set(selected) <= {e["evidence_id"] for e in packet["evidence"]}:
            raise FrameworkError("evidence_reference_invalid", "An explicit motivation requires delegated evidence references")
        payload = {"claim": motivation["claim"], "reason": motivation["reason"], "rq_ids": rq_ids,
                   "motif": motivation.get("motif", "proposed_research_motivation"),
                   "evidence_ids": selected}
        from .research_rounds import active_id
        if active_id(self.db.conn):
            payload['round_id'] = active_id(self.db.conn)
        identity = "gap-" + digest(payload)[:24]
        if not persist:
            from ..research.service import _normalize
            material = {**payload, "mechanism_ids": [], "conditions": [],
                        "reason": "Proposed research motivation; not independently established. " + payload["reason"]}
            material = _normalize(material)
            return {"kind": "gap", "id": identity, "payload": material, "content_hash": digest(material)}
        self.db.execute("INSERT OR IGNORE INTO p2_gaps(gap_id,motif,claim,evidence_ids,mechanism_ids,conditions,reason,rq_ids,status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (identity, payload["motif"], payload["claim"], json.dumps(payload["evidence_ids"]), "[]", "[]",
             "Proposed research motivation; not independently established. " + payload["reason"], json.dumps(rq_ids), "proposed", now()))
        self.db.conn.commit()
        context = current_context(self.db.conn) or {}
        self.db.event("policy", "research_motivation_proposed", identity,
                      {**payload, "decision": decision, 'execution_id':context.get('execution_id'),
                       'previous_gap_id':params.get('gap_id') or (packet.get('target') or {}).get('gap_id'),
                       'job_id':context.get('parent_job_id'),
                       'material_sha256':self.research._material('gap', identity)['content_hash']})
        return self.research._material("gap", identity)

    def _author_packet(self, decision, *, persist=False):
        # Creating an Idea motivation can write and commit. Other author packet
        # assembly is pure: share its existing proof reads until it returns,
        # before packet persistence, quoting or any model call.
        if decision['artifact_kind'] == 'idea' and persist:
            return self._build_author_packet(decision, persist=persist)
        with read_scope(self.db.conn):
            return self._build_author_packet(decision, persist=persist)

    def _build_author_packet(self, decision, *, persist=False):
        kind = decision["artifact_kind"]
        packet = self._packet(decision, kind=kind)
        if kind == "idea":
            if decision.get("command_protocol") == "research/offers-v2" and not packet["evidence"]:
                raise FrameworkError("body_evidence_required", "A formal Idea requires admitted body evidence")
            packet["materials"] = [self._motivation(decision, packet, persist=persist)]
            mechanisms = set((decision.get("parameters") or {}).get("mechanism_ids", []))
            mechanisms.update(packet["materials"][0]["payload"].get("mechanism_ids", []))
            packet["materials"].extend(self.research._material("mechanism", identity) for identity in sorted(mechanisms))
            packet["materials"] = _filter_artifact(packet["materials"], set(packet["topic"]["scope_rq_ids"]))
            portfolio = self.science.observation(include_history=False).get("idea_portfolio")
            if portfolio and portfolio.get("protocol") == "idea-portfolio/v1":
                previous = self.research.get_version(decision["target_version"]) if decision.get("target_version") else None
                if previous:
                    allowed_operators = [previous["payload"].get("operator")]
                else:
                    allowed_operators = list(portfolio.get("remaining_operators", []))
                if not allowed_operators:
                    raise FrameworkError(
                        "idea_portfolio_direction_limit",
                        "The three Idea direction slots already have distinct operators",
                    )
                packet["idea_portfolio"] = {
                    "protocol": portfolio["protocol"],
                    "allowed_operators": allowed_operators,
                    "repairs_used": (
                        max(0, int(previous["revision_number"]) - 1) if previous else 0
                    ),
                    "repair_limit": portfolio["config"]["repair_limit_per_lineage"],
                }
                packet["authoring_guidance"] += (
                    " This run uses idea-portfolio/v1. Preserve the delegated lineage and operator. "
                    "A repair must resolve evidence, falsifiability or actionability defects without "
                    "renaming the same mechanism to imitate a new research direction."
                )
            elif portfolio and portfolio.get("protocol") == "candidate-comparison/v2":
                existing = []
                for item in portfolio.get("candidates", []):
                    version = self.research.get_version(item["version_id"])
                    if version:
                        payload = version["payload"]
                        existing.append({key: payload.get(key) for key in (
                            "title", "research_question", "mechanism", "prediction", "falsifier")})
                packet["candidate_comparison"] = {
                    "protocol": "candidate-comparison/v2",
                    "candidate_count": len(existing),
                    "existing_candidates": existing,
                }
                packet["authoring_guidance"] += (
                    " Candidate comparison uses substantive research differences: research question, mechanism, "
                    "prediction and decisive test. An operator label does not establish a distinct direction. "
                    "Preserve a real conceptual difference from the existing candidate cards when creating another candidate."
                )
        validations = (packet.get("topic") or {}).get("validation_requirements") or []
        from ..topic.scope_audit import CLAIM_BOUND_PROTOCOL
        if kind in {'method', 'proposal', 'experiment_plan'} and packet['topic'].get('scope_audit_protocol') == CLAIM_BOUND_PROTOCOL:
            packet['authoring_guidance'] += (' Derive the necessary comparisons, controls and measurements from '
                'the bound mechanism, prediction and user requirements. A fixed condition does not require studying '
                'variation in that condition unless the prediction or the user calls for it.')
        if validations:
            packet["validation_requirements"] = validations
            packet["authoring_guidance"] += (
                " Generic validation duties any eventual claim must satisfy: " +
                "; ".join(item.get("text", "") for item in validations) +
                ". Idea content need not define the final controls; Method and Proposal must commit to them.")
        from .search_obligations import current_policy, CORE_PROTOCOL
        if current_policy(self.db.conn)==CORE_PROTOCOL:
            from .topic_core import author_context
            packet['topic_core'] = author_context(self.db.conn)
        from ..experiments.models import PAYLOAD_TYPES
        schema = {"idea": P2IdeaDraft, "method": MethodDraft, "proposal": ProposalDraft, **PAYLOAD_TYPES}[kind]
        if kind in EXPERIMENT_KINDS:
            from .experiment_actions import author_materials
            packet["experimental_materials"] = author_materials(self, decision, kind)
        packet["output_schema"] = schema.model_json_schema()
        from ..research.rubrics import (author_packet, STAGED_PROTOCOLS, EXPLAINED_PROTOCOLS,
                                         INTEGRITY_PROTOCOLS, RECOVERY_PROTOCOLS, PREFLIGHT_PROTOCOL)
        rubric = author_packet(self.db.conn, kind)
        if rubric:
            packet['authoring_rubrics'] = rubric
            packet['authoring_guidance'] += (
                (' Use only the assigned authoring_rubrics and acceptance questions for this stage. '
                 if rubric['protocol'] in STAGED_PROTOCOLS else
                 ' Use the complete canonical authoring_rubrics as stage-relative design duties. ') +
                'Keep current scientific definitions separate from future validation or resource acquisition. '
                'Address upstream responsibility explicitly; independent Review decides adequacy.')
            if rubric['protocol'] in EXPLAINED_PROTOCOLS and kind in {'proposal', 'experiment_plan'}:
                packet['authoring_guidance'] += (
                    ' Integrate the exact bound Idea, Method and authorized research questions without adding '
                    'unsupported contributions, extra populations or mandatory success promises. Preserve necessary '
                    'controls, measurement conditions and unresolved limitations. A Plan hypothesis is a concise, '
                    'self-contained mechanism and main testable prediction; keep detailed statistical rules and '
                    'operational obligations in their authoritative Plan fields. A negative result can be valid '
                    'research. Short wording does not authorize changing scope or deleting necessary validation.')
            if rubric['protocol'] in INTEGRITY_PROTOCOLS:
                packet['authoring_guidance'] += rubric['spec']['stage_policy']['authoring_guidance'][kind]
            if rubric['protocol'] in RECOVERY_PROTOCOLS:
                from ..research.review_ancestry import requirement_ancestors
                from ..research.design_comparison import projection as comparison
                parents = [self.research.get_version(v) for v in decision.get('parent_versions', [])]
                bound = {'version_id':decision.get('target_version'), 'topic_contract_version':decision['contract_version'],
                    'dependencies':[{k:v[k] for k in ('version_id','kind','content_hash')} for v in parents], 'requirements':[]}
                ancestors, _ = requirement_ancestors(bound, self.research.get_version,
                    include_definitions=kind in {'proposal','experiment_plan'})
                allowed = set(packet['topic']['scope_rq_ids'])
                packet['upstream'] = [{k:v[k] for k in ('version_id','kind','content_hash')} |
                    {'payload':_filter_artifact(v['payload'], allowed)} for v in [*parents, *ancestors]]
                packet['design_comparison'] = comparison({'version_id':decision.get('target_version'),
                    'payload':packet.get('target')}, packet['upstream'], allowed, target_ref='packet:/target')
            if rubric['protocol'] == PREFLIGHT_PROTOCOL and packet.get('target') is not None:
                from ..research.preflight import audit_artifact_payload
                from ..research.review_changes import PRESERVATION_PROTOCOL, recommended_revision_fields
                packet['preflight_diagnostics'] = audit_artifact_payload(
                    kind,
                    packet['target'],
                    topic=packet.get('topic'),
                    evidence=packet.get('evidence') or (),
                    materials=packet.get('materials') or (),
                    upstream=packet.get('upstream') or (),
                    requirements=packet.get('plan_requirements') or (),
                )
                packet['design_preservation_protocol'] = PRESERVATION_PROTOCOL
                coupled = recommended_revision_fields(kind, packet.get('problems') or (), packet['preflight_diagnostics'])
                if coupled:
                    packet['coupled_revision_fields'] = coupled
        if (decision.get('parameters') or {}).get('reopen_basis'):
            from .reopening import source_for_basis
            packet['reopen_source'] = source_for_basis(self.db.conn, decision['parameters']['reopen_basis'],
                (current_context(self.db.conn) or {}).get('execution_id'))
        if kind == "experiment_plan":
            from .author_contract import configure_plan_packet
            from .author_review import author_task_strategy
            packet['task']['strategy'] = author_task_strategy(self.db.conn, decision)
            target_record = self.research.get_version(decision['target_version']) if decision.get('target_version') else None
            packet['plan_requirements'] = target_record['requirements'] if target_record else list(self.dispatcher.requirements or [])
            if decision.get('target_version') and any(t.get('proposed_analysis') for t in packet.get('experimental_materials',{}).get('design_tasks',[])):
                packet['retain_plan_version']=decision['target_version']
            qualification = self.research.eligibility(target_record['version_id']) if target_record else {}
            if target_record:
                from .current_state import author_feedback, current_review_items
                qualified_target = {**target_record, 'eligibility':qualification}
                packet.update(author_feedback(qualified_target, packet['problems'],
                    review_items=current_review_items(self.db.conn, qualified_target)))
            else:
                from .review_feedback import current_packet
                packet.update(current_packet(packet['problems']))
            packet['revision_review_refs'] = list(dict.fromkeys(f['source_review'] for p in packet['problems']
                for f in p.get('feedback', []) if f.get('source_review')))
            target = decision.get('target_version')
            configure_plan_packet(packet, base_version_id=target,
                retain_plan_eligible=qualification.get('qualification')=='eligible')
        if kind == "idea":
            packet["author_contract_version"] = IDEA_AUTHOR_CONTRACT
            packet["output_schema"] = idea_output_schema(packet)
        if kind == "experiment_plan":
            packet["authoring_guidance"] += (
                " This is a prospective design, not an execution commitment. Define model roles/selection requirements, "
                "conditions, planned sample or call-count rules, prompt drafts and unresolved resource needs. "
                "Do not invent registered model profile versions or authorized call limits. Omit unbound profile_version/max_calls "
                "(legacy zero means unbound, not permission). Exact per-node profiles and positive call limits are separately "
                "bound to the saved Plan before execution; a design Review grants no execution authority.")
            if (decision.get('parameters') or {}).get(
                    'external_limit_confirmation_protocol') == 'external-limit-confirmation/v1':
                packet['external_limit_confirmation'] = {
                    'protocol': 'external-limit-confirmation/v1',
                    'review_bundle_id': decision['parameters']['confirmation_review_bundle_id'],
                    'routing_sha256': decision['parameters']['confirmation_routing_sha256'],
                }
                packet['authoring_guidance'] += (
                    ' This is the final external-limit confirmation, not a new scientific strategy. '
                    'Bind the exact reviewed external limits if the supplied evidence now permits. '
                    'Otherwise return the base_version_id/needs_policy/evidence_needed handoff without '
                    'changing the Plan. Do not remove scientific requirements or relabel a local design '
                    'gap as an external limit.')
        from .search_obligations import require_basis, enabled as search_required
        from .plan_completion import draft_authority, current_chain
        closing_authority = draft_authority(self.db.conn, kind, decision.get('parent_versions', []))
        if closing_authority:
            from .search_obligations import basis_projection
            packet['search_obligations'] = basis_projection(self.db.conn, packet)
            packet['plan_completion'] = {**closing_authority, 'upstream_qualifications':{k:self.research.eligibility(v['version_id']) for k,v in current_chain(self.db.conn).items()}}
            packet['authoring_guidance'] += (' Complete the missing prospective design from the exact bound draft dependencies. '
                'Keep all unresolved findings, unverified assumptions and source limitations explicit. Do not invent evidence or results. '
                'Include research questions, method, experimental conditions and controls, metrics and analysis, possible outcomes and '
                'their interpretation, resource needs and unresolved issues. This draft is not independently qualified. '
                'No new source search or stage Review is required to save this closing draft.')
        elif search_required(self.db.conn):
            packet['search_obligations'] = require_basis(self.db.conn, packet, draft=True)
        recovery = (decision.get('parameters') or {}).get('source_recovery')
        if recovery:
            packet['source_recovery'] = recovery
            from .search_obligations import require_repairable_owners
            require_repairable_owners(self.db.conn, packet, recovery)
            packet['authoring_guidance'] += (
                ' The listed source dependencies cannot proceed under their recorded bindings or search allowance. Revise the actual '
                'candidate to use a feasible evidence basis, or explain why no defensible change exists. '
                'Do not invent a missing source relation; a directly cited statement without a verified '
                'technical binding remains unresolved until independently bound or genuinely removed from the candidate. '
                'The searched evidence IDs identify already fulfilled search duties, not scientific support. '
                'Keep the Topic, necessary research questions, hard constraints, relevant counterevidence '
                'and limitations explicit. Do not relabel unsupported observations as established facts, '
                'hide an actual dependency, or claim that an exhausted search was completed. A revised '
                'draft still requires its full dependency checks and independent scientific Review.')
        from ..research.design_oversight import GROUNDED, is_exploratory, protocol
        if oversight := protocol(self.db.conn):
            packet['design_oversight_protocol'] = oversight
            if is_exploratory(oversight):
                packet['authoring_guidance'] += (
                    ' Separate the distinctive test or prediction from established prior work. '
                    'Keep unconfirmed differences explicit and preserve unresolved limitations. '
                    'Define the comparison and how it could refute the proposed contribution. '
                    'Leave acquisition receipts and actual results to their later stages.')
            if oversight == GROUNDED:
                if kind == 'idea' and not decision.get('target_version'):
                    existing_count = len((packet.get('candidate_comparison') or {}).get('existing_candidates') or ())
                    if existing_count == 0:
                        packet['authoring_guidance'] += (
                            ' Track A Assignment (Compositional Mechanism Synthesis): Identify a specific failure mode '
                            'of the nearest prior method in this task domain, synthesize complementary technical '
                            'mechanisms from at least two same-domain papers into one concrete mathematical/algorithmic '
                            'operator, and state a sharp quantitative prediction and falsifier. Restrict citations '
                            'strictly to same-domain technical literature—never pad with tangential cross-disciplinary papers.')
                    elif existing_count == 1:
                        packet['authoring_guidance'] += (
                            ' Track B Assignment (Core-Assumption Inversion): Do not produce a minor variant of Track A. '
                            'Locate one unverified implicit assumption shared by dominant baselines in this task domain '
                            'and design a minimal, decisive causal intervention that directly inverts or refutes that '
                            'assumption under matched compute/resource budgets, with explicit quantitative falsification '
                            'bounds. Restrict citations strictly to same-domain technical literature.')
                    else:
                        packet['authoring_guidance'] += (
                            ' Orthogonal Candidate Assignment: Propose a mechanism structurally distinct from every '
                            'existing candidate card, targeting a documented failure regime in same-domain literature '
                            'with concrete operator math and quantitative falsification bounds.')
                if kind in {'method', 'proposal'} or (kind == 'idea' and decision.get('target_version')):
                    packet['authoring_guidance'] += (
                        ' Same-Domain Nearest-Work 3-Part Contrast: Contrast this design against the closest technical '
                        'baseline in the same task domain with three explicit elements: (1) the closest prior mechanism '
                        'and exact operator it uses, (2) the exact mathematical or structural delta introduced here '
                        '(never renamed modules or ad-hoc stacking), and (3) an honest failure boundary specifying '
                        'conditions under which this design also degrades or yields no gain. Cite only same-domain '
                        'technical evidence; never pad citations with unrelated cross-disciplinary papers.')
                packet['authoring_guidance'] += (
                    ' Concise Scientific Prose (No Repeated Disclaimers): State the prospective unexecuted status at '
                    'most once in the opening objective or problem statement. Never append repetitive meta-disclaimer '
                    'sentences (such as "This is a prospective design, not a validity claim" or "No experiments have '
                    'been executed") at the end of subsequent paragraphs, steps, claims, or analysis fields—ground '
                    'scientific honesty in exact equations, matched compute/confound controls, and quantitative '
                    'falsification thresholds.')
            if kind == 'method':
                from ..research.design_oversight import require_contrast
                for parent in packet.get('upstream', []):
                    if parent.get('kind') == 'idea':
                        require_contrast(self.research, parent['version_id'])
            if kind in {'idea', 'method', 'proposal'} and decision.get('target_version'):
                target_record = self.research.get_version(decision['target_version'])
                packet['base_version_id'] = target_record['version_id']
                branch = {'type':'object', 'properties':{
                    'base_version_id':{'const':target_record['version_id']},
                    'needs_policy':{'enum':['evidence_needed','scope_change','scientific_choice','declined']},
                    'reason':{'type':'string','minLength':3}},
                    'required':['base_version_id','needs_policy','reason'], 'additionalProperties':False}
                from ..execution.output_catalog import _union
                packet['output_schema'] = _union([packet['output_schema'], branch])
                packet['authoring_guidance'] += (' Return base_version_id/needs_policy/reason when missing '
                    'inputs prevent substantive repair. Do not invent public resource facts or rewrite caveats '
                    'as if they supplied the missing input.')
        return packet

    def _author_packet_for_job(self, decision, job):
        """Freeze once for quote/send; sent requests always retain their original packet."""
        from ..execution.store import has_table, row, rows, transaction
        from .author_contract import original_author_request
        from copy import deepcopy
        kind = decision['artifact_kind']
        if has_table(self.db.conn, 'execution_operations'):
            continuation = (' OR EXISTS (SELECT 1 FROM execution_continuations x WHERE x.operation_id=o.operation_id AND x.job_id=?)'
                            if has_table(self.db.conn, 'execution_continuations') else '')
            params = ('policy_author_' + kind, job, job) if continuation else ('policy_author_' + kind, job)
            operations = rows(self.db.conn, 'SELECT o.request_json FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id '
                'WHERE c.kind=? AND (o.job_id=?' + continuation + ')', params)
            if len(operations)>1: raise FrameworkError('operation_identity_conflict','One author slot has multiple original operations')
            if operations:
                stored = row(self.db.conn, 'SELECT payload FROM jobs WHERE job_id=?', (job,))
                if not stored or json.loads(stored['payload']).get('decision') != decision:
                    raise FrameworkError('operation_identity_conflict','The original author job belongs to another decision')
                packet = json.loads(json.loads(operations[0]['request_json'])['user'])
                original_author_request(self.db.conn, job_id=job, kind=kind, system=author_system_for_packet(packet), packet=packet)
                return packet
        request = {'protocol':'author-packet/v1','job_id':job,'decision_sha256':digest(decision)}
        key = 'author-packet:' + job
        prior = self.science._replay(key, request)
        if prior is not None: return deepcopy(prior['packet'])
        packet = self._author_packet(decision, persist=True)
        with transaction(self.db.conn):
            require_job(self.db.conn, job, publish=True)
            prior = self.science._replay(key, request)
            value = prior if prior is not None else self.science._receipt(key, request, {'packet':packet,'packet_sha256':digest(packet)})
        return deepcopy(value['packet'])

    def _portfolio_packet_for_job(self, decision, job):
        from ..research import idea_portfolio
        from ..execution.store import transaction

        candidates = list((decision.get("parameters") or {}).get("candidate_version_ids", []))
        status = (self.science.observation(include_history=False).get("idea_portfolio") or {})
        expected = set(status.get("review_candidate_ids") or {
            item["version_id"] for item in status.get("candidates", [])})
        if not candidates or len(candidates) != len(set(candidates)) or set(candidates) != expected:
            raise FrameworkError(
                "idea_portfolio_candidate_set_mismatch",
                "Portfolio review must bind the exact current candidate set",
            )
        packet = idea_portfolio.build_packet(
            self.db.conn,
            self.research,
            self.science.mandate() or {},
            self.research.snapshot()["artifacts"],
        )
        request = {
            "kind": "idea-portfolio-packet",
            "decision_sha256": digest(decision),
            "candidate_version_ids": candidates,
            "packet_sha256": packet["packet_sha256"],
        }
        key = "idea-portfolio-packet:" + job
        prior = self.science._replay(key, request)
        if prior is not None:
            return prior["packet"]
        with transaction(self.db.conn):
            prior = self.science._replay(key, request)
            value = (
                prior
                if prior is not None
                else self.science._receipt(
                    key,
                    request,
                    {"packet": packet, "packet_sha256": packet["packet_sha256"]},
                )
            )
        return value["packet"]

    def _existing_portfolio(self, decision, job=None):
        from ..research.idea_portfolio import latest_for_candidates

        candidates = list((decision.get("parameters") or {}).get("candidate_version_ids", []))
        existing = latest_for_candidates(self.db.conn, candidates)
        if existing is None:
            return None
        reviewer = self.dispatcher.portfolio_reviewer_descriptor
        if existing["receipt"].get("reviewer") != reviewer:
            return None
        packet_job = job or current_context(self.db.conn)["parent_job_id"]
        packet = self._portfolio_packet_for_job(decision, packet_job)
        if existing["packet"].get("packet_sha256") != packet.get("packet_sha256"):
            return None
        return existing

    def _comparison_packet_for_decision(self, decision):
        from ..research import candidate_comparison

        status = self.science.observation(include_history=False).get("idea_portfolio") or {}
        candidate_ids = list((decision.get("parameters") or {}).get("candidate_version_ids", []))
        if (status.get("protocol") != candidate_comparison.PROTOCOL
                or set(candidate_ids) != set(status.get("candidate_version_ids", []))
                or len(candidate_ids) != len(set(candidate_ids))):
            raise FrameworkError("candidate_comparison_candidate_set_mismatch",
                                 "Comparison must bind the exact current Idea heads")
        candidates = [self.research.get_version(identity) for identity in status["candidate_version_ids"]]
        if any(not item or item.get("kind") != "idea" for item in candidates):
            raise FrameworkError("candidate_comparison_candidate_set_mismatch", "Comparison candidates must be current Ideas")
        return candidate_comparison.build_packet(self.research, candidates)

    def _comparison_packet_for_job(self, decision, job):
        from ..execution.store import transaction
        from copy import deepcopy
        request = {'kind': 'candidate-comparison-packet/v2', 'decision_sha256': digest(decision)}
        key = 'candidate-comparison-packet:' + job
        prior = self.science._replay(key, request)
        if prior is not None:
            return deepcopy(prior['packet'])
        packet = self._comparison_packet_for_decision(decision)
        with transaction(self.db.conn):
            require_job(self.db.conn, job, publish=True)
            value = self.science._receipt(key, request, {'packet': packet})
        return deepcopy(value['packet'])

    def _existing_comparison(self, decision):
        from ..research import candidate_comparison

        packet = self._comparison_packet_for_decision(decision)
        existing = candidate_comparison.latest_for_candidates(self.db.conn, list(packet["candidate_mapping"].values()))
        if existing is None or existing["receipt"].get("reviewer") != self.dispatcher.portfolio_reviewer_descriptor:
            return None
        return existing if existing["packet"].get("packet_sha256") == packet.get("packet_sha256") else None

    def _preflight_cost(self, decision, job):
        """Check complete known inputs after audit conditions, without reserving a workflow."""
        from ..p1a.client import LiveModelClient
        from ..execution.service import RuntimeService
        from ..research.store import has_table
        if has_table(self.db.conn, "execution_operations") and self.db.fetchone(
                "SELECT 1 FROM execution_operations WHERE job_id=?", (job,)):
            # Original-operation recovery owns its quote/hold and may be free raw replay.
            return
        action, cost = decision["action"], 0
        if action == 'organize_evidence':
            from . import topic_core
            params = decision.get('parameters') or {}
            operation = params.get('core_operation')
            if operation == 'process_core_sources':
                if not topic_core.approved_sources(self.db.conn, round_id=params.get('round_id')):
                    raise FrameworkError('topic_core_sources_review_required',
                        'Core source processing requires an accepted source list')
                return
            packet = topic_core.action_packet(self.db.conn, operation, params.get('core_target'))
            if (not topic_core.saved_output(self.db.conn, operation, packet)
                    and not topic_core.unpublished_output(self.db.conn,operation,packet)):
                client = self._core_client(operation)
                if isinstance(client, LiveModelClient):
                    prepared = client.prepare_json(topic_core.SYSTEMS[operation], json.dumps(packet, ensure_ascii=False, sort_keys=True),
                                                   kind=topic_core.ROLES[operation])
                    cost = prepared.quote.cost_bound_microusd
        elif action == "author_artifact":
            client = {"idea": self.dispatcher.p2_clients.get("idea"), "method": self.dispatcher.p2_clients.get("method"),
                      "proposal": self.dispatcher.p3_editor, **self.dispatcher.experiment_clients}.get(decision["artifact_kind"])
            packet = self._author_packet_for_job(decision, job)
            from .author_review import reject_repeated_author
            reject_repeated_author(self.db.conn, packet, job)
            if isinstance(client, LiveModelClient):
                prepared = client.prepare_json(author_system_for_packet(packet), json.dumps(packet, ensure_ascii=False, sort_keys=True),
                                               kind="policy_author_" + decision["artifact_kind"])
                cost = prepared.quote.cost_bound_microusd
        elif action in {"review_version", "review_result"}:
            from ..research.reviews import get_bundle, _freeze_prompts
            version = self.research.get_version(decision["target_version"])
            self._require_audit_conditions(version)
            qualification = self.research.eligibility(version["version_id"])
            bundle = get_bundle(self.db.conn, qualification["review_bundle_id"]) if qualification.get("review_bundle_id") else None
            if bundle is None:
                reviewers, arbiter = self._review_suite(version)
                author_family = self._author_family(version.get("kind"))
                panel_resilience, standby = self._review_resilience_policy(version, reviewers)
                policy = self.research.review_policy(
                    version["version_id"],
                    reviewers=[r.descriptor() for r in reviewers],
                    arbiter=arbiter.descriptor() if arbiter else None,
                    author_model_family=author_family,
                    require_cross_family=self._review_cross_family_required(author_family),
                    panel_resilience=panel_resilience,
                    standby_reviewers=[r.descriptor() for r in standby] if standby else None,
                )
                bundle = {"stage": version["kind"], "packet": self.research.review_packet(version["version_id"]),
                          "policy": _freeze_prompts(policy), "attempts": []}
            self._review_cost(bundle, self._review_suite(version)[0], job)
        elif action == "review_portfolio":
            from ..p1a.client import LiveModelClient
            from ..execution.service import RuntimeService
            from ..research.idea_portfolio import REVIEW_SYSTEM

            existing = self._existing_portfolio(decision, job)
            if existing is None:
                client = self.dispatcher.portfolio_reviewer
                if client is None:
                    raise FrameworkError(
                        "idea_portfolio_reviewer_required",
                        "Configure the independent Idea portfolio reviewer",
                    )
                packet = self._portfolio_packet_for_job(decision, job)
                review_input = {
                    key: value for key, value in packet.items()
                    if key != "candidate_mapping"
                }
                if isinstance(client, LiveModelClient):
                    prepared = client.prepare_json(
                        REVIEW_SYSTEM,
                        json.dumps(review_input, ensure_ascii=False, sort_keys=True),
                        kind="research_idea_portfolio_reviewer",
                    )
                    cost = prepared.quote.cost_bound_microusd
        elif action == "assess_evidence":
            client = self.dispatcher.evidence_assessor or getattr(self.dispatcher.coverage_judge, "client", None)
            if isinstance(client, LiveModelClient):
                prepared = client.prepare_json(ASSESS_SYSTEM, json.dumps(self._packet(decision), ensure_ascii=False, sort_keys=True),
                                               kind="policy_evidence_assessment")
                cost = prepared.quote.cost_bound_microusd
        if cost:
            context = require_job(self.db.conn, job)
            RuntimeService(self.db.conn).check_budget(context["execution_id"], context["action_scope_id"], cost)

    def _author_artifact(self, decision, job):
        kind = decision.get("artifact_kind")
        clients = {"idea": self.dispatcher.p2_clients.get("idea"), "method": self.dispatcher.p2_clients.get("method"),
                   "proposal": self.dispatcher.p3_editor, **self.dispatcher.experiment_clients}
        if kind not in clients or clients[kind] is None:
            raise FrameworkError("author_not_configured", "Configure the author for the exact requested artifact kind")
        with read_scope(self.db.conn):
            _, previous = self._check(decision)
            if previous:
                qualification = self.research.eligibility(previous["version_id"])
                if (qualification.get("review_bundle_id") and not qualification.get("review_completed")
                        and evaluate_bundle(self.db.conn, qualification["review_bundle_id"])["status"] in {"pending", "unavailable"}):
                    raise FrameworkError("review_unavailable", "Recover the existing review operation before revising its target")
                if previous["kind"] != kind:
                    raise FrameworkError("invalid_artifact", "Revision cannot change the artifact kind")
        packet = self._author_packet_for_job(decision, job)
        from .author_review import reject_repeated_author, bind_author_task, author_result
        reject_repeated_author(self.db.conn, packet, job)
        bind_author_task(self.db.conn, packet, job, decision.get("target_version"))
        client = clients[kind]
        payload = author_payload(self.db, client, packet, job_id=job, kind=kind)
        self._check(decision)
        if payload.get('needs_policy') and previous:
            return {'status':'needs_policy','version_id':previous['version_id'],'artifact_id':previous['artifact_id'],
                    'kind':kind,'author_result':'unchanged','scientific_content_changed':False,
                    **author_result(self.db.conn, job, previous['version_id']),
                    'handoff':payload,'eligibility':self.research.eligibility(previous['version_id'])}
        if kind == 'experiment_plan' and previous and payload == previous['payload']:
            return {'status':'done','version_id':previous['version_id'],'artifact_id':previous['artifact_id'],
                    'kind':kind,'unchanged':True,'scientific_content_changed':False,
                    **author_result(self.db.conn, job, previous['version_id']),
                    'eligibility':self.research.eligibility(previous['version_id'])}
        if kind=='experiment_plan' and payload.get('keep_plan') is True:
            from .author_contract import keep_plan_payload
            from ..experiments import store as experiment_store
            keep_plan_payload(payload,packet)
            eligibility=self.research.eligibility(payload['plan_version_id'])
            if eligibility['qualification']!='eligible':raise FrameworkError('plan_ineligible','The retained Plan still requires its independent qualification')
            result={'status':'done','version_id':payload['plan_version_id'],'artifact_id':previous['artifact_id'],
                'kind':kind,'unchanged':True,'scientific_content_changed':False,'design_resolution':payload,'eligibility':eligibility}
            with experiment_store.transaction(self.db.conn):
                require_job(self.db.conn,job,publish=True)
                for task in packet['experimental_materials']['design_tasks']:
                    experiment_store.put(self.db.conn,'design_resolutions',task['plan_version_id'],job,
                        {'task_id':task['task_id'],'source_job_id':task['source_job_id'],'version_id':payload['plan_version_id'],
                         'disposition':'keep_plan','reason':payload['reason'],'result':result})
            return result
        if kind == "experiment_plan":
            parents = [p["version_id"] for p in packet["upstream"] if p["kind"] == "proposal"]
            if parents != [payload["proposal_version_id"]] or payload["mandate_version"] != decision["mandate_version"]:
                raise semantic_failure(self.db, client, FrameworkError("experiment_plan_binding_invalid", "Plan must bind the delegated Proposal and mandate"), "scientific-author/v1")
            requested = (decision.get("parameters") or {}).get("target_rq_ids", payload["rq_ids"])
            if set(payload["rq_ids"]) != set(requested):
                raise semantic_failure(self.db, client, FrameworkError("experiment_plan_binding_invalid", "Plan must cover exactly the delegated research questions"), "scientific-author/v1")
        if kind == "idea" and payload["gap_id"] != packet["materials"][0]["id"]:
            raise semantic_failure(self.db, client, FrameworkError("material_not_allowed", "The author must use the delegated motivation identity"), "scientific-author/v1")
        if kind == "idea" and not set(payload["mechanism_ids"]) <= {item["id"] for item in packet["materials"] if item["kind"] == "mechanism"}:
            raise semantic_failure(self.db, client, FrameworkError("material_not_allowed", "The author cited a mechanism outside the delegated material packet"), "scientific-author/v1")
        used = set(payload.get("evidence_ids", [])) | set(payload.get("required_evidence", []))
        for claim in payload.get("claims", []):
            used.update(claim.get("evidence_ids", []))
        permitted = set(idea_evidence_ids(packet)) if kind == "idea" else {e["evidence_id"] for e in packet["evidence"]}
        if not used <= permitted:
            raise semantic_failure(self.db, client, FrameworkError("evidence_not_allowed", "The author cited evidence outside the delegated packet"), "scientific-author/v1")
        if kind == "idea" and decision.get("command_protocol") == "research/offers-v2":
            try:
                validate_idea_evidence(payload, packet)
            except FrameworkError as error:
                raise semantic_failure(self.db, client, error, "scientific-author/v1") from error
        if kind == "idea" and packet.get("idea_portfolio"):
            allowed_operators = packet["idea_portfolio"]["allowed_operators"]
            if payload.get("operator") not in allowed_operators:
                raise semantic_failure(
                    self.db,
                    client,
                    FrameworkError(
                        "idea_portfolio_operator_invalid",
                        "The Idea operator must follow the frozen portfolio direction slot",
                    ),
                    "scientific-author/v1",
                )
        fork = bool((decision.get("parameters") or {}).get("fork"))
        from . import research_tree as tree
        fork_kinds = tree.ROUTE_KINDS if tree.in_execution(self.db.conn) else {'idea'}
        if fork and (kind not in fork_kinds or previous is None):
            raise FrameworkError("invalid_fork", "A scientific fork requires one exact originating idea version")
        artifact = previous["artifact_id"] if previous and not fork else "research-" + kind + "-" + digest([job, decision.get("family_id")])[:24]
        version = self.research.create_version({"artifact_id": artifact, "kind": kind, "payload": payload,
            "expected_head": None if fork else decision.get("expected_head"), "topic_contract_version": decision["contract_version"],
            "dependency_version_ids": decision.get("parent_versions", []), "idempotency_key": job + ":version",
            "reason": decision["reason"], "finding_ids": decision.get("problem_ids", []),
            "changed_locations": list(payload), "requirements": self.dispatcher.requirements,
            "execution_context": self._context(job, "policy-" + kind + "-author")})
        if fork:
            self.science.bind_family(version["version_id"], previous["version_id"], reason=decision["reason"])
        if tree.in_execution(self.db.conn):
            tree.register_version(self.db.conn, version, origin_version_id=previous['version_id'] if previous else None, fork=fork)
        self.science.sync_families()
        if kind=='experiment_plan':
            from ..experiments import store as experiment_store
            for task in packet.get('experimental_materials',{}).get('design_tasks',[]):
                changed=version['version_id']!=task['plan_version_id']
                if changed or task.get('proposed_analysis'):
                    with experiment_store.transaction(self.db.conn):
                        experiment_store.put(self.db.conn,'design_resolutions',task['plan_version_id'],job,
                            {'task_id':task['task_id'],'source_job_id':task['source_job_id'],
                             'version_id':version['version_id'],'disposition':'new_plan' if changed else 'keep_plan'})
        return {"status": "done", "version_id": version["version_id"], "artifact_id": version["artifact_id"],
                "kind": kind, "origin_version_id": previous["version_id"] if previous else None,
                **source_repair_progress(self.db.conn, packet, version),
                **author_result(self.db.conn, job, version["version_id"]),
                "eligibility": self.research.eligibility(version["version_id"])}

    def _author_client(self, kind):
        dispatcher = self.dispatcher
        if kind in {"idea", "method"}:
            return (getattr(dispatcher, "p2_clients", None) or {}).get(kind) or getattr(dispatcher, "p2", None)
        if kind == "proposal":
            return getattr(dispatcher, "p3_editor", None)
        return (getattr(dispatcher, "experiment_clients", None) or {}).get(kind)

    def _author_family(self, kind):
        client = self._author_client(kind)
        inner = getattr(client, "client", client)
        profile = getattr(inner, "profile", None)
        return getattr(profile, "model_family", None)

    def _review_cross_family_required(self, author_family):
        if self.dispatcher.mode != "live" or not author_family:
            return False
        from ..research.design_oversight import is_conditional, protocol as oversight_protocol
        return is_conditional(oversight_protocol(self.db.conn))

    def _review_suite(self, version):
        from ..research.policy import active_policy, reviewer_count, is_light, select_reviewers, stage_policy
        policy = stage_policy((version or {}).get("kind", "proposal"), active_policy(self.db.conn))["policy_version"]
        required = reviewer_count((version or {}).get("kind", "proposal"), policy)
        pool = list(self.dispatcher.reviewers or [])
        arbiter = self.dispatcher.arbiter if stage_policy(version["kind"], active_policy(self.db.conn))["auto_arbitrate"] else None
        if not version or len(pool) < required or (not is_light(policy) and self.dispatcher.mode == "live" and arbiter is None):
            raise FrameworkError("review_config_required", f"Configure {required} independent reviewer slots for this stage")
        author_family = self._author_family(version.get("kind"))
        require_cross = self._review_cross_family_required(author_family)
        reviewers = select_reviewers(pool, required, author_family=author_family, require_cross_family=require_cross)
        return reviewers, arbiter

    def _review_resilience_policy(self, version, selected_reviewers=None):
        from ..execution.context import current_context
        from ..execution.service import RuntimeService
        from ..research.policy import active_policy, reviewer_count, stage_policy
        stage = (version or {}).get("kind", "proposal")
        policy_ver = stage_policy(stage, active_policy(self.db.conn))["policy_version"]
        required = reviewer_count(stage, policy_ver)
        ctx = current_context(self.db.conn)
        config = {}
        if ctx and ctx.get("execution_id"):
            try:
                config = RuntimeService(self.db.conn).get_execution(ctx["execution_id"]).get("config") or {}
            except FrameworkError:
                config = {}
        resilience = config.get("review_panel_resilience")
        if not resilience:
            return None, []
        selected_ids = {r.reviewer_id for r in (selected_reviewers or ())}
        standby = []
        seen = set(selected_ids)
        for candidate in [*(getattr(self.dispatcher, "standby_reviewers", None) or ()),
                          *(self.dispatcher.reviewers or ())]:
            if candidate.reviewer_id not in seen:
                seen.add(candidate.reviewer_id)
                standby.append(candidate)
        if required < 3 and not standby:
            return None, []
        return resilience, standby

    def _review_version(self, decision, job):
        _, version = self._check(decision)
        from .requirements import missing
        from ..research.policy import active_policy, is_light
        if version and not is_light(active_policy(self.db.conn)) and missing(self.db.conn, version):
            raise FrameworkError("audit_requirements_unbound", "Bind pending output requirements before purchasing a new Review")
        reviewers, arbiter = self._review_suite(version)
        qualification = self.research.eligibility(version["version_id"])
        if qualification.get("review_completed"):
            return {"status": "done", "version_id": version["version_id"],
                    "bundle_id": qualification.get("review_bundle_id"), "eligibility": qualification,
                    "review_status": "reused", "reused": True}
        author_family = self._author_family(version.get("kind"))
        panel_resilience, standby = self._review_resilience_policy(version, reviewers)
        policy = self.research.review_policy(
            version["version_id"],
            reviewers=[r.descriptor() for r in reviewers],
            arbiter=arbiter.descriptor() if arbiter else None,
            author_model_family=author_family,
            require_cross_family=self._review_cross_family_required(author_family),
            panel_resilience=panel_resilience,
            standby_reviewers=[r.descriptor() for r in standby] if standby else None,
        )
        bundle = self.research.prepare_review({"version_id": version["version_id"], "expected_head": decision["expected_head"],
            "expected_topic_contract_version": decision["contract_version"], "idempotency_key": job + ":review",
            "mode": self.dispatcher.mode, "budget_microusd": decision["budget_microusd"],
            "execution_context": self._context(job, "policy-review-coordinator")}, policy)
        assessment = evaluate_bundle(self.db.conn, bundle["bundle_id"])
        self._review_cost(bundle, reviewers, job)
        if is_light(bundle["policy"].get("policy_version")):
            # The lightweight coordinator preserves the blocked slot and may
            # still dispatch the other independently frozen, unstarted slots.
            result = run_bundle(self.db, bundle["bundle_id"], reviewers, arbiter=arbiter, standby_reviewers=standby)
        elif assessment["status"] == "unavailable":
            from ..research.reviews import recover_bundle
            result = recover_bundle(self.db, bundle["bundle_id"], reviewers=[*reviewers, *standby], arbiter=arbiter)
            if result["status"] == "pending":
                result = run_bundle(self.db, bundle["bundle_id"], reviewers, arbiter=arbiter, standby_reviewers=standby)
        else:
            result = run_bundle(self.db, bundle["bundle_id"], reviewers, arbiter=arbiter, standby_reviewers=standby)
        if result["status"] == "unavailable":
            from ..research.reviews import get_bundle
            from ..execution.output_contract import OutputIssue
            blocked = next((attempt for attempt in get_bundle(self.db.conn, bundle["bundle_id"])["attempts"]
                            if attempt.get("error_code") == "output_contract_blocked"), None)
            if blocked:
                error = OutputIssue(blocked.get("error") or "An original review output needs contract handling",
                                    classification="review_contract")
                if blocked.get("call_ids"):
                    error.operation_id = blocked["call_ids"][0]
                raise error
        return {"status": "done", "review_status": result["status"], "bundle_id": bundle["bundle_id"],
                "version_id": version["version_id"], "eligibility": self.research.eligibility(version["version_id"])}

    def _review_portfolio(self, decision, job):
        from ..research.idea_portfolio import (
            REVIEW_SYSTEM,
            create_or_reuse,
            validate_output,
        )

        existing = self._existing_portfolio(decision, job)
        if existing is not None:
            return {
                "status": "done",
                "review_status": "reused",
                "portfolio_id": existing["portfolio_id"],
                "receipt": existing["receipt"],
                "reused": True,
            }
        client = self.dispatcher.portfolio_reviewer
        descriptor = self.dispatcher.portfolio_reviewer_descriptor
        if client is None or descriptor is None:
            raise FrameworkError(
                "idea_portfolio_reviewer_required",
                "Configure the independent Idea portfolio reviewer",
            )
        packet = self._portfolio_packet_for_job(decision, job)
        review_input = {
            key: value for key, value in packet.items()
            if key not in {"candidate_mapping", "portfolio_lineage"}
        }
        raw = client.complete_json(
            REVIEW_SYSTEM,
            json.dumps(review_input, ensure_ascii=False, sort_keys=True),
            job_id=job,
            kind="research_idea_portfolio_reviewer",
        )
        try:
            output = validate_output(packet, raw)
        except FrameworkError as error:
            raise semantic_failure(self.db, client, error, "idea-portfolio-review/v1") from error
        calls = self.db.fetchall(
            "SELECT call_id FROM calls WHERE job_id=? ORDER BY rowid",
            (job,),
        )
        call_ids = tuple(item["call_id"] for item in calls)
        cost = sum(
            int(item["cost_microusd"] or 0) + int(item["held_microusd"] or 0)
            for item in self.db.fetchall(
                "SELECT cost_microusd,held_microusd FROM calls WHERE job_id=?",
                (job,),
            )
        )
        record = create_or_reuse(
            self.db.conn,
            research=self.research,
            packet=packet,
            output=output,
            reviewer=descriptor,
            job_id=job,
            call_ids=call_ids,
            cost_microusd=cost,
        )
        return {
            "status": "done",
            "review_status": "complete",
            "portfolio_id": record["portfolio_id"],
            "receipt": record["receipt"],
            "reused": False,
        }

    def _compare_candidates(self, decision, job):
        try:
            return self._perform_comparison(decision, job)
        except Exception as error:
            # A closed unavailable service can leave novelty unconfirmed.
            # Uncertain transport/billing retains the original R2 wait.
            from ..execution.service import RuntimeService
            closed_unavailable = (getattr(error, 'code', None) in {'provider_http_error', 'model_retry_exhausted'}
                                  and not RuntimeService(self.db.conn).budget()['unknown_hold_microusd'])
            if not closed_unavailable:
                raise_if_control(error)
            if not isinstance(error, FrameworkError):
                raise
            from ..research.design_oversight import is_exploratory, protocol
            if is_exploratory(protocol(self.db.conn)):
                raise
            # Budget/control and stale bindings retain their owning recovery path.
            if error.code.startswith(('budget_', 'execution_', 'runtime_', 'candidate_comparison_stale',
                                      'candidate_comparison_candidate_set', 'stale_')):
                raise
            from ..research.candidate_comparison import recorded_calls
            calls = recorded_calls(self.db.conn, job)
            return {'status': 'done', 'comparison_status': 'unconfirmed', 'novelty_status': 'unconfirmed',
                    'comparison_error': {'code': error.code, 'message': str(error)},
                    'scientific_qualification': 'not_assessed',
                    'call_ids': [row['call_id'] for row in calls],
                    'cost_microusd': sum(int(row['cost_microusd'] or 0) + int(row['held_microusd'] or 0) for row in calls)}

    def _perform_comparison(self, decision, job):
        from ..research import candidate_comparison

        existing = self._existing_comparison(decision)
        if existing is not None:
            return {"status": "done", "comparison_status": "reused",
                    "comparison_id": existing["comparison_id"], "receipt": existing["receipt"], "reused": True}
        client = self.dispatcher.portfolio_reviewer
        descriptor = self.dispatcher.portfolio_reviewer_descriptor
        if client is None or descriptor is None:
            raise FrameworkError("idea_portfolio_reviewer_required", "Configure the independent Idea comparison reviewer")
        packet = self._comparison_packet_for_job(decision, job)
        model_packet = {key: value for key, value in packet.items() if key != "candidate_mapping"}
        from ..execution.correction import complete_validated
        self._credential_available(client, decision=decision)
        output = complete_validated(
            client, candidate_comparison.system(packet),
            json.dumps(model_packet, ensure_ascii=False, sort_keys=True),
            job_id=job, kind="research_candidate_comparator",
            validator=lambda raw: candidate_comparison.validate_output(packet, raw),
        )
        calls = candidate_comparison.recorded_calls(self.db.conn, job)
        call_ids = tuple(item["call_id"] for item in calls)
        cost = sum(int(item["cost_microusd"] or 0) + int(item["held_microusd"] or 0)
                   for item in calls)
        record = candidate_comparison.create_or_reuse(
            self.db.conn, research=self.research, packet=packet, output=output, reviewer=descriptor,
            job_id=job, call_ids=call_ids, cost_microusd=cost,
        )
        return {"status": "done", "comparison_status": "complete", "comparison_id": record["comparison_id"],
                "result": record["result"], "receipt": record["receipt"], "reused": False}

    def _review_cost(self, bundle, reviewers, job):
        from ..p1a.client import LiveModelClient
        from ..research.reviews import _frozen_system
        from ..execution.service import RuntimeService
        from ..execution.store import canonical
        # Completed and uncertain slots retain their original operations. Only
        # the still-unattempted independent slots need new sending allowance.
        attempted = {a["reviewer_id"] for a in bundle["attempts"]}
        request = canonical({"stage": bundle["stage"], "packet": bundle["packet"], "role": "reviewer"})
        costs = [r.client.prepare_json(_frozen_system(bundle, "reviewer"), request, kind="research_reviewer").quote.cost_bound_microusd
                 for r in reviewers if r.reviewer_id not in attempted and isinstance(r.client, LiveModelClient)]
        if costs:
            context = require_job(self.db.conn, job)
            RuntimeService(self.db.conn).check_budget(context["execution_id"], context["action_scope_id"], sum(costs))

    def _select_candidate(self, decision, job):
        _, version = self._check(decision)
        if (decision.get("parameters") or {}).get("operation") == "withdraw":
            from ..execution.context import selection_maintenance_scope
            with selection_maintenance_scope(self.db, job):
                preview = self.research.preview_rollback({"target_version_id": None,
                    "expected_selection_revision": decision["expected_selection_revision"],
                    "expected_topic_contract_version": decision["contract_version"], "reason": decision["reason"]})
                receipt = self.research.apply_rollback({"preview": preview, "idempotency_key": job + ":withdraw",
                    "execution_context": self._context(job, "policy-selection-maintenance")})
            return {"status": "done", "operation": "withdraw", "rollback": receipt,
                    "withdrawn_version_id": (preview["current_selection"] or {}).get("version_id"),
                    "affected_version_ids": preview["affected_version_ids"]}
        self._require_audit_conditions(version)
        comparison = (decision.get("parameters") or {}).get("comparison") or []
        from .action_contract import INPUT_CONTRACT
        concise = decision.get("input_contract_version") == INPUT_CONTRACT
        if not version or version["kind"] != "idea" or not comparison:
            raise FrameworkError("comparison_required", "Selection requires an idea and an explicit comparison record")
        ids = []
        for item in comparison:
            candidate = self.research.get_version(item.get("version_id"))
            if not candidate or candidate["kind"] != "idea" or not item.get("reason"):
                raise FrameworkError("invalid_comparison", "Every compared candidate needs an actual Idea version and a reason")
            if not concise and not item.get("criteria"):
                raise FrameworkError("invalid_comparison", "Historical comparison requires explicit criteria")
            if concise and (self.research.head(candidate["artifact_id"]) or {}).get("version_id") != candidate["version_id"]:
                raise FrameworkError("invalid_comparison", "Compared candidates must be their current versions")
            for criterion in item.get("criteria", []):
                if not criterion.get("criterion") or not criterion.get("assessment"):
                    raise FrameworkError("invalid_comparison", "Comparison criteria need explicit assessments")
                for reference in criterion.get("evidence_refs", []):
                    self.research._evidence(reference)
            ids.append(candidate["version_id"])
        if version["version_id"] not in ids or len(ids) != len(set(ids)):
            raise FrameworkError("invalid_comparison", "The selected candidate must occur exactly once in the comparison")
        qualification = self.research.eligibility(version["version_id"])
        if qualification["qualification"] != "eligible":
            raise FrameworkError("candidate_ineligible", "Scientific qualification is required before selection")
        portfolio = None
        mandate = self.science.mandate() or {}
        if mandate.get("idea_portfolio", {}).get("protocol") == "idea-portfolio/v1":
            from ..research.idea_portfolio import require_current

            portfolio_id = (decision.get("parameters") or {}).get("portfolio_id")
            if not portfolio_id:
                raise FrameworkError(
                    "idea_portfolio_review_required",
                    "Portfolio mode requires its deterministic review receipt",
                )
            portfolio = require_current(self.db.conn, self.research, portfolio_id)
            if version["version_id"] != portfolio["receipt"].get("winner_version_id"):
                raise FrameworkError(
                    "idea_portfolio_frontier_mismatch",
                    "Selection must use the deterministic trusted-frontier winner",
                )
        receipt = self.research.promote({"candidate_version_id": version["version_id"], "expected_candidate_head": decision["expected_head"],
            "expected_topic_contract_version": decision["contract_version"], "expected_selection_revision": decision["expected_selection_revision"],
            "review_bundle_id": qualification["review_bundle_id"], "binding_fingerprint": qualification["binding_fingerprint"],
            "idempotency_key": job + ":selection", "reason": decision["reason"], "comparison_refs": ids,
            "execution_context": self._context(job, "policy-selector")})
        from . import research_tree as tree
        if tree.in_execution(self.db.conn):
            # The portfolio winner may not be the route that explored last.
            # Point the exact active path at it before any Method is authored.
            tree.focus_selected_winner(self.db.conn, version["version_id"],
                step_id=self.dispatcher.execution_context.get("policy_step_id"))
        result = {"status": "done", "version_id": version["version_id"], "promotion": receipt, "comparison": comparison,
                  **({"idea_portfolio": portfolio["receipt"]} if portfolio else {})}
        from ..research.design_oversight import GROUNDED, novelty_grounding_status, protocol as oversight_protocol
        if oversight_protocol(self.db.conn) == GROUNDED:
            grounding = novelty_grounding_status(self.db.conn, version)
            result["novelty_grounding"] = grounding
            if grounding.get("degraded_after_exhaustion"):
                result["novelty_disclosure"] = "unconfirmed_novelty_after_bounded_search"
        if concise:
            result["selection_explanations"] = {key: decision["parameters"][key]
                for key in ("uncertainty", "limitations", "notes", "comparison_scope") if key in decision["parameters"]}
        return result

    def _focus_candidate(self, decision, job):
        _, version = self._check(decision)
        from . import research_tree as tree
        if tree.in_execution(self.db.conn):
            params = decision.get('parameters') or {}
            if params.get('tree_operation') == 'backtrack':
                result = tree.backtrack(self.db.conn, reason=decision['reason'], basis=params.get('scientific_basis') or {},
                    idempotency_key=job + ':tree')
            else:
                result = tree.activate(self.db.conn, version['version_id'], reason=decision['reason'],
                    priority=params.get('priority_version_ids', []), idempotency_key=job + ':tree')
            return {'status':'done', 'version_id':version['version_id'], 'research_tree':result}
        if not version or version["kind"] != "idea":
            raise FrameworkError("invalid_focus", "Focus requires an exact current Idea")
        current = self.science.focus()
        return {"status": "done", "version_id": version["version_id"],
                "focus": self.science.focus(version["version_id"], expected_focus_revision=current["revision"],
                    idempotency_key=job + ":focus", reason=decision["reason"])}

    def _conclude(self, decision, job):
        _, version = self._check(decision)
        self._require_audit_conditions(version)
        from .conclusions import proposed_report
        report = {**proposed_report(decision), "idempotency_key": job + ":conclusion"}
        from .plan_completion import enabled, begin
        from ..research.candidate_comparison import project_status
        comparison = project_status(self.db.conn, self.research, self.science.mandate(),
                                    self.research.snapshot()['artifacts'])
        comparison_exhausted = bool(comparison and comparison['exhausted'] and not comparison['selected_candidate_valid'])
        if enabled(self.db.conn) and report['status'] == 'inconclusive' and not comparison_exhausted:
            windows = [w for w in self.science.progress()['strategy_windows'] if w['closed']]
            if not windows:
                raise FrameworkError('plan_completion_basis_invalid', 'Use revision, evidence, backtracking or user input before scientific closing')
            receipt = begin(self.db.conn, trigger='scientific_stagnation', reason=decision['reason'],
                basis={'window_id':windows[-1]['window_id'], 'no_feasible_route':report.get('alternatives')},
                execution_id=current_context(self.db.conn)['execution_id'])
            return {'status':'closing', 'delivery':receipt}
        result = self.science.conclude(report, job_id=job)
        from . import research_tree as tree
        if tree.in_execution(self.db.conn) and result.get('status') in tree.TERMINAL_TARGETS:
            tree.complete(self.db.conn, result)
        return result

    def _require_audit_conditions(self, version):
        from ..research.policy import active_policy, is_light
        if is_light(active_policy(self.db.conn)):
            return  # R1 evaluates original obligations under the active policy; none are deleted.
        actual = {item["requirement_id"]: item for item in (version or {}).get("requirements", [])}
        if any(actual.get(item["requirement_id"]) != item for item in self.dispatcher.requirements):
            raise FrameworkError("audit_requirements_unbound", "Audit output conditions must be frozen into a new version and independently reviewed")

    def _request_user_input(self, decision, job):
        params = decision.get("parameters") or {}
        status = params.get("status", "needs_user_decision")
        if status not in {"needs_user_decision", "needs_resources"}:
            status = "needs_user_decision"
        options = []
        for item in params.get("options") or []:
            options.append(item if isinstance(item, str) else str(item.get("label") or item.get("id") or item))
        return self.science.request_user_input({"status": status,
            "question": params.get("question") or decision["reason"],
            "options": options, "reason": decision["reason"],
            "requirements": params.get("requirements", []), "task_id": params.get("task_id"),
            "plan_version_id": decision.get("target_version"),
            "expected_mandate_version": decision["mandate_version"],
            "idempotency_key": job + ":user-input", "job_id": job})

    def _prepare_resources(self, decision, job):
        from .experiment_actions import delegate
        return delegate(self, decision, job)

    _implement_experiment = _prepare_resources
    _verify_implementation = _prepare_resources
    _execute_experiment = _prepare_resources
    _analyze_result = _prepare_resources
    _handoff_writing = _prepare_resources

    def _review_result(self, decision, job):
        version = self.research.get_version(decision.get("target_version"))
        if not version or version["kind"] != "result_assessment":
            raise FrameworkError("invalid_artifact", "Result review requires one exact ResultAssessment version")
        return self._review_version(decision, job)

    def _synthesize_study(self, decision, job):
        if decision.get("artifact_kind") != "study_synthesis":
            raise FrameworkError("invalid_artifact", "Synthesis creates one exact StudySynthesis version")
        return self._author_artifact(decision, job)
