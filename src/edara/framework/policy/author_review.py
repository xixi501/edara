"""Deterministic routing over existing author steps, Review bindings and receipts."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, row, rows, transaction
from ..execution.read_scope import scoped_read

ROUTING = "author-review/v1"
V4_PORTFOLIO_ROUTING = "v4-portfolio-route/v1"
META_KEY = "author_review_routing"
REVISION_ROUTING = "review-designer/v1"
PREPARATION_ROUTING = 'review-preparation/v1'
MATERIAL_WAIT_PROTOCOL = 'author-material-wait/v1'


def active(conn, config=None):
    from ..research.policy import active_policy, is_light
    if not is_light(active_policy(conn)):
        return False
    from . import research_rounds
    if research_rounds.active_id(conn) is not None:
        selected=research_rounds.get(conn,research_rounds.scope_id(conn))
        return (selected.get('author_review_routing') if selected else
                research_rounds.list_rounds(conn)[0].get('previous_author_review_routing')) == ROUTING
    saved = row(conn, "SELECT value FROM meta WHERE key=?", (META_KEY,)) if has_table(conn, "meta") else None
    if saved:
        return saved["value"] == ROUTING
    if config is None and has_table(conn, "policy_runs"):
        saved = row(conn, "SELECT config_json FROM policy_runs ORDER BY rowid DESC LIMIT 1")
        config = json.loads(saved["config_json"]) if saved else {}
    return (config or {}).get(META_KEY) == ROUTING


@scoped_read
def pending(conn, research, *, run_id=None):
    """Only actual Policy-authored current heads; human saves never buy a Review."""
    if not has_table(conn, "policy_steps"):
        return []
    from ..research.policy import PLAN_POLICY, active_policy, stage_policy
    kinds = {"idea", "method", "proposal"}
    if stage_policy("experiment_plan", active_policy(conn))["policy_version"] == PLAN_POLICY:
        kinds.add("experiment_plan")
    found = {}
    from .research_tree import view as tree_view, in_execution, TERMINAL_TARGETS
    tree = tree_view(conn) if in_execution(conn) else {}
    active_versions = set(tree['active_version_ids']) if tree else None
    for step in rows(conn, "SELECT step_id,policy_run_id,result_json FROM policy_steps WHERE action='author_artifact' "
                     "AND status IN ('done','done_recovered') ORDER BY rowid DESC"):
        if run_id is not None and step["policy_run_id"] != run_id:
            continue
        result = json.loads(step["result_json"] or "{}")
        identity = result.get("version_id")
        if active_versions is not None and (identity not in active_versions or tree['status'] in TERMINAL_TARGETS):
            continue
        if not identity or identity in found:
            continue
        version = research.get_version(identity)
        from . import research_rounds
        if research_rounds.active_id(conn) is not None and research_rounds.version_round(version) != research_rounds.scope_id(conn):
            continue
        if not version or version["kind"] not in kinds:
            continue
        if version.get("provenance", {}).get("execution_context", {}).get("source") == "human":
            continue
        head = research.head(version["artifact_id"])
        if not head or head["version_id"] != identity or research._version_issues(version):
            continue
        qualification = research.eligibility(identity)
        if qualification.get("qualification") == "stale":
            # Changed inherited duties need a new, explicitly bound child.
            # Reviewing the immutable old draft cannot repair that dependency;
            # leave its required repair actions to the existing Policy menu.
            continue
        if qualification.get("review_completed"):
            continue
        if any(research.eligibility(dep['version_id'])['qualification'] != 'eligible'
               for dep in version['dependencies']):
            continue  # Requalify the earliest dependency before scheduling its descendants.
        # An unmet source duty is a pending action, not a constructible Review
        # packet. Keep its diagnostics visible so Policy can repair the draft.
        blocked_sources = qualification.get('search_obligations', {}).get('blocking_reasons')
        found[identity] = {"version_id": identity, "kind": version["kind"], "author_step_id": step["step_id"],
            "policy_run_id": step["policy_run_id"], "review_binding": None if blocked_sources else research.review_binding(identity),
            "qualification": qualification, "status": "review_pending"}
    return list(found.values())


def has_author_operation(conn, job_id):
    if not job_id or not row(conn, "SELECT job_id FROM jobs WHERE job_id=?", (job_id,)):
        return False
    children = rows(conn, "WITH RECURSIVE branch(job_id) AS (SELECT job_id FROM jobs WHERE job_id=? "
        "UNION SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) SELECT job_id FROM branch", (job_id,))
    for child in children:
        for table in ("calls", "execution_operations"):
            if has_table(conn, table) and row(conn, f"SELECT 1 AS present FROM {table} WHERE job_id=?", (child["job_id"],)):
                return True
    return False


def supersede_unstarted(loop, step):
    """A paid decision is retained; only an unsent obsolete author task is closed."""
    from .plan_completion import closing
    if closing(loop.db.conn):
        return False
    if not active(loop.db.conn, loop.config):
        return False
    decision = json.loads(step["decision_json"] or "{}")
    if decision.get("action") != "author_artifact" or not decision.get("target_version"):
        return False
    from ..research.service import ResearchService
    candidates = pending(loop.db.conn, ResearchService(loop.db.conn))
    if not any(p["version_id"] == decision["target_version"] for p in candidates):
        return False
    from .search_obligations import source_revision
    if source_revision(json.loads(step.get('observation_json') or '{}'), decision['target_version']):
        return False  # An unsent Review cannot require an exhausted search first.
    if has_author_operation(loop.db.conn, step.get("action_job_id")):
        return False
    from ..execution.context import current_context
    context = current_context(loop.db.conn)
    with transaction(loop.db.conn):
        receipts = []
        if step.get("action_job_id"):
            receipts.append(loop.runtime.supersede_scientific_work(step["action_job_id"], context["owner_token"],
                context["control_revision"], reason="author_review_required: scheduling policy changed; review the saved draft"))
        prior = json.loads(step.get("result_json") or "{}")
        result = {**prior, "status": "not_executed", "code": "author_review_required", "routing_policy": ROUTING,
            "reason": "Scheduling policy requires Review of the saved draft before another author task",
            "superseded_work": receipts, "original_decision_preserved": True}
        from .science import PolicyScienceService
        PolicyScienceService(loop.db.conn)._receipt("author-review-supersede:" + step["step_id"], decision, result)
        loop.db.conn.execute("UPDATE policy_steps SET status='stale',result_json=? WHERE step_id=?", (canonical(result), step["step_id"]))
    return True


def choose(loop, step, observation):
    """Freeze a program decision without inventing a model Selection or audit."""
    from .plan_completion import closing
    if closing(loop.db.conn):
        return None
    if not active(loop.db.conn, loop.config):
        return None
    from ..research.service import ResearchService
    from .offers import offers_from_view, PROTOCOL
    from .models import PolicyDecision
    from .action_contract import ACTION_CONTRACT
    from .science import PolicyScienceService
    allowed = observation.get("mandate", {}).get("allowed_artifact_kinds", ())
    targets = [target for target in pending(loop.db.conn, ResearchService(loop.db.conn))
               if not allowed or target["kind"] in allowed]
    if observation.get('idea_portfolio', {}).get('protocol') == 'candidate-comparison/v2':
        # v2 compares the immutable Ideas before independent scientific Review;
        # the original scheduler still owns all downstream stages.
        targets = [target for target in targets if target['kind'] != 'idea']
    if not targets:
        return _choose_v4_portfolio(loop, step, observation)
    target = targets[0]
    bundle_id = target["qualification"].get("review_bundle_id")
    if bundle_id:
        from ..research.reviews import get_bundle
        bundle = get_bundle(loop.db.conn, bundle_id)
        if bundle and any(a["status"] == "unknown" for a in bundle["attempts"]):
            raise FrameworkError("author_review_waiting", "The original Review slot has an unknown outcome; reconcile its receipt before continuing")
        if bundle and any(a['status'] in {'unavailable','invalid_output'} for a in bundle['attempts']):
            raise FrameworkError('author_review_waiting',
                'The original Review needs bounded technical recovery before scheduling its next action')
    offers = offers_from_view(observation)
    offer = next((o for o in offers if o.action == "review_version" and o.target_version == target["version_id"]), None)
    if offer is None or not offer.enabled:
        from .search_obligations import GATE_CODES
        # program_obligation_* is a menu-ordering reason, not a scientific gate.
        # It must never turn a saved draft's open Review into a hard stop.
        blocking = {reason for reason in (offer.blocking_reasons if offer else ())
                    if not reason.startswith("program_obligation_")}
        gate = blocking - {"task_isolated_after_recovery"}
        qualification_gate = {
            item.get("code") for item in target["qualification"].get("blocking_reasons", [])
            if isinstance(item, dict)} & GATE_CODES
        has_recovery_route = any(
            o.enabled and (
                (o.action == "author_artifact" and o.target_version == target["version_id"])
                or (o.action == "seek_evidence" and (o.parameters or {}).get("operation") in {"atom_evidence", "atom_evidence_batch"})
            )
            for o in offers
        )
        if not bundle_id and offer and (
                (gate and gate <= GATE_CODES)
                or (blocking == {"task_isolated_after_recovery"} and has_recovery_route)):
            # A previously failed Review may be task-isolated while the draft
            # still has mandatory searches or a valid revision route. Yield to
            # Policy only when such a recovery route exists; otherwise surface
            # the isolated failure cleanly instead of wandering into unrelated steps.
            return None
        raise FrameworkError("author_review_waiting", "Saved draft awaits its original Review: " +
            ", ".join(sorted(blocking) or ["review_action_unavailable"]))
    decision = PolicyDecision(action="review_version", command_protocol=PROTOCOL,
        action_contract_version=ACTION_CONTRACT, target=offer.target_version,
        reason="Program-scheduled independent Review of the saved author output",
        expected_information_or_resolution="Independent stage findings on the exact saved version",
        budget_microusd=offer.budget_microusd, target_version=offer.target_version, expected_head=offer.expected_head,
        family_id=offer.family_id, mandate_version=offer.mandate_version, observation_id=offer.observation_id,
        contract_version=offer.contract_version, expected_selection_revision=offer.expected_selection_revision,
        expected_active_path_revision=offer.expected_active_path_revision,
        review_policy_version=offer.review_policy_version, problem_ids=tuple(offer.scientific_route.get("problem_ids") or ()),
        strategy=offer.scientific_route.get("strategy") or {})
    from .validator import require_valid
    require_valid(decision, observation, allow_new_version=True, remaining_microusd=loop._budget()["available_microusd"])
    receipt = {"routing_policy": ROUTING, "origin": "program", "trigger": target, "decision": decision.model_dump(mode="json")}
    with transaction(loop.db.conn):
        PolicyScienceService(loop.db.conn)._receipt("author-review-route:" + step["step_id"], receipt, receipt)
        loop.db.conn.execute("UPDATE policy_steps SET decision_json=?,action='review_version',target=?,status='validated' WHERE step_id=?",
                             (canonical(receipt["decision"]), target["version_id"], step["step_id"]))
    return decision


def _route_request_matches(conn, step, saved, receipt):
    """Verify the writer's request separately from its added round stamp."""
    from . import research_rounds
    run = row(conn, 'SELECT execution_id FROM policy_runs WHERE policy_run_id=?',
              (step.get('policy_run_id'),)) if has_table(conn, 'policy_runs') else None
    expected_round = research_rounds.execution_round(conn, run['execution_id']) if run else None
    if receipt.get('round_id') != expected_round:
        return False
    if digest(receipt) == saved['request_hash']:
        return True
    # Historical _receipt stamped the result, after hashing the unstamped
    # request. Only that one known writer-added field may be projected away.
    return (expected_round is not None and digest({k: v for k, v in receipt.items()
             if k != 'round_id'}) == saved['request_hash'])


def _choose_v4_portfolio(loop, step, observation):
    """Deterministically compile unambiguous single-route Idea portfolio steps under research-design/v4."""
    oversight = (observation.get("mandate", {}).get("idea_portfolio") or {}).get("oversight_protocol")
    portfolio = observation.get("idea_portfolio") or {}
    if oversight != "research-design/v4" or portfolio.get("protocol") != "candidate-comparison/v2":
        return None
    if portfolio.get("selected_candidate_valid"):
        return None
    from .program_schedule import next_program_obligation
    obligation = next_program_obligation(observation)
    if not obligation:
        return None
    action = obligation.get("action")
    target = obligation.get("target")
    if action not in {"compare_candidates", "focus_candidate", "review_version", "select_candidate"}:
        return None

    from .action_contract import INPUT_CONTRACT
    from .offers import OfferSelection, offer_to_decision, offers_from_view
    from .science import PolicyScienceService
    from .validator import require_valid

    offers = offers_from_view(observation)
    offer = None
    selection = None

    if action == "compare_candidates":
        offer = next((o for o in offers if o.enabled and o.action == "compare_candidates"), None)
        if offer is None:
            return None
        aliases_by_id = {
            item["id"]: alias for alias, item in offer.catalog.items()
            if item.get("kind") == "version"
        }
        cand_refs = [aliases_by_id[vid] for vid in offer.parent_versions if vid in aliases_by_id]
        if len(cand_refs) != len(offer.parent_versions) or not cand_refs:
            return None
        selection = OfferSelection(
            offer_id=offer.offer_id,
            reason="Program-scheduled independent candidate comparison for the complete Idea portfolio.",
            research_task={
                "purpose": "Compare the substantive mechanisms, predictions, falsifiers, and related-work grounding of the current Idea candidates to establish an evidence-bound independent Review priority order.",
                "candidate_refs": cand_refs,
            },
        )
    elif action == "focus_candidate":
        offer = next(
            (o for o in offers if o.enabled and o.action == "focus_candidate"
             and o.operation == "activate_path" and o.target_version == target),
            None,
        )
        if offer is None:
            return None
        aliases_by_id = {
            item["id"]: alias for alias, item in offer.catalog.items()
            if item.get("kind") == "version"
        }
        priority_refs = [
            aliases_by_id[vid] for vid in (portfolio.get("priority_version_ids") or ())
            if vid in aliases_by_id
        ]
        selection = OfferSelection(
            offer_id=offer.offer_id,
            reason="Program-scheduled activation of the top-priority compared Idea candidate path.",
            research_task={
                "purpose": "Activate the top-priority candidate branch from the immutable candidate comparison order.",
                "candidate_refs": priority_refs,
            },
        )
    elif action == "review_version":
        cand = next((c for c in (portfolio.get("candidates") or ()) if c.get("version_id") == target), None)
        bundle_id = (cand or {}).get("review_bundle_id")
        if bundle_id:
            from ..research.reviews import get_bundle
            bundle = get_bundle(loop.db.conn, bundle_id)
            if bundle and any(a["status"] == "unknown" for a in bundle["attempts"]):
                raise FrameworkError("author_review_waiting", "The original Review slot has an unknown outcome; reconcile its receipt before continuing")
            if bundle and any(a["status"] in {"unavailable", "invalid_output"} for a in bundle["attempts"]):
                raise FrameworkError("author_review_waiting", "The original Review needs bounded technical recovery before scheduling its next action")
        offer = next((o for o in offers if o.enabled and o.action == "review_version" and o.target_version == target), None)
        if offer is None:
            return None
        selection = OfferSelection(
            offer_id=offer.offer_id,
            reason="Program-scheduled independent scientific Review of the prioritized Idea candidate.",
            research_task={
                "purpose": "Independently evaluate this prioritized Idea candidate against current stage rubrics and admitted evidence.",
            },
        )
    elif action == "select_candidate":
        offer = next(
            (o for o in offers if o.enabled and o.action == "select_candidate"
             and o.operation == "select" and o.target_version == target),
            None,
        )
        if offer is None or offer.input_contract_version != INPUT_CONTRACT:
            return None
        idea_aliases = {
            item["id"]: alias for alias, item in offer.catalog.items()
            if item.get("kind") == "version" and item.get("artifact_kind") == "idea"
        }
        if target not in idea_aliases:
            return None
        comp_alias_to_vid = {
            chr(ord("A") + idx): item["version_id"]
            for idx, item in enumerate(portfolio.get("candidates") or ())
            if isinstance(item, dict) and item.get("version_id")
        }
        rationale_by_vid = {}
        for entry in (portfolio.get("comparison") or {}).get("priority") or ():
            if isinstance(entry, dict) and entry.get("candidate_ref") in comp_alias_to_vid:
                rationale = str(entry.get("rationale") or "").strip()
                if len(rationale) >= 3:
                    rationale_by_vid[comp_alias_to_vid[entry["candidate_ref"]]] = rationale
        ordered_vids = [
            vid for vid in dict.fromkeys([*(portfolio.get("priority_version_ids") or ()), target])
            if vid in idea_aliases
        ]
        comparison_entries = [
            {
                "candidate_ref": idea_aliases[vid],
                "reason": rationale_by_vid.get(vid) or (
                    "Selected first independently eligible Idea candidate in the evidence-bound comparison priority order."
                    if vid == target
                    else "Compared non-selected Idea candidate retained in the immutable comparison receipt."
                ),
                "criteria": [],
            }
            for vid in ordered_vids
        ]
        selection = OfferSelection(
            offer_id=offer.offer_id,
            reason="Program-scheduled promotion of the first independently eligible candidate in the evidence-bound comparison order.",
            research_task={
                "comparison": comparison_entries,
                "uncertainty": [
                    "Prospective Idea selection only; downstream Method, Proposal, and ExperimentPlan remain subject to independent Review and empirical execution."
                ],
            },
        )

    if offer is None or selection is None:
        return None
    decision = offer_to_decision(offer, selection)
    require_valid(
        decision,
        observation,
        allow_new_version=True,
        remaining_microusd=max(0, loop._budget()["available_microusd"]),
    )
    receipt = {
        "routing_policy": V4_PORTFOLIO_ROUTING,
        "origin": "program",
        "trigger": {
            "step_id": step["step_id"],
            "action": decision.action,
            "target": decision.target,
            "obligation": obligation,
            "comparison_id": portfolio.get("comparison_id"),
        },
        "offer": offer.model_dump(mode="json"),
        "selection": selection.model_dump(mode="json"),
        "decision": decision.model_dump(mode="json"),
    }
    with transaction(loop.db.conn):
        PolicyScienceService(loop.db.conn)._receipt("v4-portfolio-route:" + step["step_id"], receipt, receipt)
        loop.db.conn.execute(
            "UPDATE policy_steps SET decision_json=?,selection_json=?,offer_json=?,action=?,target=?,status='validated' WHERE step_id=?",
            (
                canonical(receipt["decision"]),
                canonical(receipt["selection"]),
                canonical(receipt["offer"]),
                decision.action,
                decision.target,
                step["step_id"],
            ),
        )
    return decision


def verified_v4_portfolio_route(conn, step, decision):
    if not has_table(conn, "policy_science_commands"):
        return False
    saved = row(conn, "SELECT * FROM policy_science_commands WHERE idempotency_key=?", ("v4-portfolio-route:" + step["step_id"],))
    if saved is None:
        return False
    receipt = json.loads(saved["result_json"])
    trigger = receipt.get("trigger") or {}
    if (not _route_request_matches(conn, step, saved, receipt)
            or receipt.get("origin") != "program"
            or receipt.get("routing_policy") != V4_PORTFOLIO_ROUTING
            or receipt.get("decision") != decision
            or trigger.get("step_id") != step["step_id"]
            or decision.get("action") != trigger.get("action")
            or step.get("decision_job_id")
            or step.get("audit_job_id")):
        raise FrameworkError("stale_decision", "Program v4 portfolio route differs from its frozen receipt")
    return True


def verified_route(conn, step, decision):
    from ..experiments.tasks import verified_design_resume
    if verified_design_resume(conn,step,decision):
        return True
    if verified_preparation_route(conn, step, decision):
        return True
    if verified_revision_route(conn, step, decision):
        return True
    if verified_plan_routing_route(conn, step, decision):
        return True
    if verified_v4_portfolio_route(conn, step, decision):
        return True
    if not has_table(conn, "policy_science_commands"):
        return False
    saved = row(conn, "SELECT * FROM policy_science_commands WHERE idempotency_key=?", ("author-review-route:" + step["step_id"],))
    if saved is None:
        return False
    receipt = json.loads(saved["result_json"])
    if (not _route_request_matches(conn, step, saved, receipt) or receipt.get("decision") != decision or
            receipt.get("origin") != "program" or receipt.get("routing_policy") != ROUTING or
            decision.get("action") != "review_version" or step.get("decision_job_id") or step.get("audit_job_id")):
        raise FrameworkError("stale_decision", "Program review route differs from its frozen receipt")
    trigger = receipt["trigger"]
    source = row(conn, "SELECT result_json,policy_run_id FROM policy_steps WHERE step_id=?", (trigger["author_step_id"],))
    if not source or source["policy_run_id"] != trigger["policy_run_id"] or json.loads(source["result_json"] or "{}").get("version_id") != decision["target_version"]:
        raise FrameworkError("stale_decision", "Program review route has no matching author receipt")
    return True


def choose_revision(loop, step, observation):
    """Continue an authorized Plan revision from exact independent findings.

    This routes ordinary partial findings, not new scientific strategies. Branches,
    unchanged output and independently judged stagnation return to Policy.
    """
    if (observation.get('plan_revision_routing') or loop.config.get('plan_revision_routing')) != REVISION_ROUTING:
        return None
    from ..research.service import ResearchService
    from ..research.reviews import get_bundle, evaluate_bundle
    from .offers import offers_from_view
    from .models import PolicyDecision
    from .science import PolicyScienceService
    research = ResearchService(loop.db.conn)
    for review_step in rows(loop.db.conn, "SELECT * FROM policy_steps WHERE policy_run_id=? AND action='review_version' "
                            "AND status IN ('done','done_recovered') ORDER BY step DESC", (loop.run_id,)):
        reviewed = json.loads(review_step['result_json'] or '{}')
        identity = reviewed.get('version_id')
        if observation.get('research_tree') and identity not in observation['research_tree']['active_version_ids']:
            continue
        version = research.get_version(identity) if identity else None
        if not version or version['kind'] != 'experiment_plan':
            continue
        if (research.head(version['artifact_id']) or {}).get('version_id') != identity or research._version_issues(version):
            continue
        qualification = research.eligibility(identity)
        if not qualification.get('review_completed') or qualification.get('qualification') != 'ineligible':
            continue
        bundle_id = qualification.get('review_bundle_id')
        if reviewed.get('bundle_id') != bundle_id:
            continue
        bundle = get_bundle(loop.db.conn, bundle_id)
        assessment = evaluate_bundle(loop.db.conn, bundle_id)
        blockers = qualification.get('blocking_reasons', [])
        if assessment.get('review_routing_protocol'):
            from ..research.repair_routing import summary as routing_summary
            routing = routing_summary(assessment)
            if routing.get('priority_action') != 'plan_local':
                return None
            local = {route['criterion'] for route in routing['blockers']
                     if route.get('action') == 'plan_local'}
            blockers = [criterion for criterion in blockers if criterion in local]
        findings = []
        for criterion in blockers:
            item = assessment.get('items', {}).get(criterion, {}) if isinstance(criterion, str) else {}
            votes = [vote for vote in item.get('votes', []) if vote.get('verdict') != 'pass']
            if not votes or any(vote.get('verdict') != 'partial' or not vote.get('required_changes') for vote in votes):
                return None  # Insufficient evidence, contradiction or an unspecified branch needs Policy.
            findings.append({'criterion': criterion, 'votes': votes})
        if not findings:
            return None
        authors = rows(loop.db.conn, "SELECT * FROM policy_steps WHERE policy_run_id=? AND action='author_artifact' "
                       "AND status IN ('done','done_recovered') ORDER BY step DESC", (loop.run_id,))
        author = next((s for s in authors if json.loads(s['result_json'] or '{}').get('version_id') == identity), None)
        if not author:
            return None
        authored = json.loads(author['result_json'] or '{}')
        original = json.loads(author['decision_json'] or '{}')
        if authored.get('author_result') == 'unchanged' or authored.get('keep_plan'):
            return None
        # A recorded handoff/no-change from this exact Review must not reopen it.
        consumed = row(loop.db.conn, "SELECT 1 FROM policy_science_commands WHERE idempotency_key LIKE 'review-designer-route:%' "
                       "AND json_extract(result_json,'$.trigger.review_bundle_id')=? LIMIT 1", (bundle_id,))
        if consumed:
            return None
        science = PolicyScienceService(loop.db.conn)
        outcome = authored.get('outcome') or {}
        window = outcome.get('strategy_window_id')
        if window and science._window_progress(window).get('closed'):
            return None
        from .current_state import scoped_pending
        pending = scoped_pending(observation, target_version=identity, execution_id=loop.execution_id)
        if pending.get('output_pending') or pending.get('technical_pending'):
            raise FrameworkError('author_review_waiting', 'Consume the original technical result before another scientific revision')
        if not bundle or any(a.get('status') != 'complete' for a in bundle['attempts']):
            raise FrameworkError('author_review_waiting', 'The original independent Review is not fully settled')
        offer = next((o for o in offers_from_view(observation) if o.action == 'author_artifact'
                      and o.artifact_kind == 'experiment_plan' and o.target_version == identity), None)
        if offer is None or not offer.enabled:
            return None  # Existing menu/stagnation/authority checks decide the remaining legal route.
        if not original.get('strategy') or original.get('artifact_kind') != 'experiment_plan':
            return None
        from .current_state import problem_ids_for_criteria
        current_problems = problem_ids_for_criteria(observation, blockers, target_version=identity)
        if not current_problems:
            return None
        changes = list(dict.fromkeys(change for finding in findings for vote in finding['votes']
                                     for change in vote['required_changes']))
        values = {**original, 'target': identity, 'target_version': identity, 'expected_head': offer.expected_head,
            'parameters':{k:v for k,v in original.get('parameters',{}).items() if k not in {'reopen_basis','reopen_contract','reopen_source_sha256'}},
            'observation_id': offer.observation_id, 'contract_version': offer.contract_version,
            'expected_selection_revision': offer.expected_selection_revision, 'mandate_version': offer.mandate_version,
            **({'expected_active_path_revision': offer.expected_active_path_revision} if offer.expected_active_path_revision is not None else {}),
            'budget_microusd': offer.budget_microusd, 'problem_ids': current_problems,
            'reason': 'Program-scheduled Designer continuation of the exact independent Review; original scientific strategy retained',
            'proposed_change': '\n'.join(changes),
            'expected_information_or_resolution': 'Address the current independent findings under the original authorized design task',
            'review_policy_version': offer.review_policy_version}
        decision = PolicyDecision.model_validate(values)
        from .validator import require_valid
        require_valid(decision, observation, allow_new_version=True,
                      remaining_microusd=loop._budget()['available_microusd'])
        receipt = {'routing_policy': REVISION_ROUTING, 'origin': 'program',
            'trigger': {'review_step_id': review_step['step_id'], 'review_bundle_id': bundle_id,
                        'review_binding': bundle['binding'], 'author_step_id': author['step_id'],
                        'author_decision_sha256': digest(original), 'version_id': identity},
            'findings': findings, 'decision': decision.model_dump(mode='json')}
        with transaction(loop.db.conn):
            science._receipt('review-designer-route:' + step['step_id'], receipt, receipt)
            loop.db.conn.execute("UPDATE policy_steps SET decision_json=?,action='author_artifact',target=?,status='validated' WHERE step_id=?",
                                 (canonical(receipt['decision']), identity, step['step_id']))
        return decision
    return None


def _routing_receipt(step, kind, routing, decision):
    return {
        'routing_policy': 'plan-repair-routing/v1',
        'origin': 'program',
        'kind': kind,
        'trigger': {
            'step_id': step['step_id'],
            'plan_version_id': routing['plan_version_id'],
            'review_bundle_id': routing['review_bundle_id'],
            'priority_action': routing.get('priority_action'),
            'routing_sha256': digest(routing),
        },
        'routing': routing,
        'decision': decision.model_dump(mode='json'),
    }


def _store_routing_decision(loop, step, decision, receipt, key):
    from .science import PolicyScienceService
    science = PolicyScienceService(loop.db.conn)
    with transaction(loop.db.conn):
        science._receipt(key, receipt, receipt)
        loop.db.conn.execute(
            "UPDATE policy_steps SET decision_json=?,selection_json=?,offer_json=?,"
            "action='author_artifact',target=?,status='validated' WHERE step_id=?",
            (canonical(decision.model_dump(mode='json')),
             canonical(receipt.get('selection', {})),
             canonical(receipt.get('offer', {})),
             decision.target_version, step['step_id']),
        )
    return decision


def verified_plan_routing_route(conn, step, decision):
    """Recover only the exact deterministic route written by this step."""
    if not has_table(conn, 'policy_science_commands'):
        return False
    saved = row(conn, 'SELECT * FROM policy_science_commands WHERE idempotency_key=?',
                ('plan-routing:' + step['step_id'],))
    if not saved:
        return False
    receipt = json.loads(saved['result_json'])
    trigger = receipt.get('trigger') or {}
    routing = receipt.get('routing') or {}
    if trigger.get('priority_action') == 'upstream_change':
        expected_targets = {
            route.get('responsible_version') for route in routing.get('blockers', [])
            if route.get('action') == 'upstream_change'
        }
    else:
        expected_targets = {trigger.get('plan_version_id')}
    if (receipt.get('routing_policy') != 'plan-repair-routing/v1'
            or receipt.get('origin') != 'program'
            or receipt.get('decision') != decision
            or trigger.get('step_id') != step['step_id']
            or trigger.get('routing_sha256') != digest(routing)
            or decision.get('target_version') not in expected_targets):
        raise FrameworkError('stale_decision',
                             'Plan routing decision differs from its original frozen receipt')
    return True


def _route_aliases(offer, problem_ids):
    problems = [
        alias for alias, item in offer.catalog.items()
        if item.get('kind') == 'problem' and item.get('id') in problem_ids
    ]
    evidence = [
        alias for alias, item in offer.catalog.items()
        if item.get('kind') == 'evidence'
    ]
    return problems, evidence


def _choose_upstream_reopen(loop, step, observation, routing):
    from ..research.service import ResearchService
    from ..research.reviews import get_bundle
    from .current_state import problem_ids_for_criteria
    from .offers import OfferSelection, offer_to_decision, offers_from_view
    from .validator import require_valid

    routes = [route for route in routing.get('blockers', [])
              if route.get('action') == 'upstream_change']
    if not routes:
        return None
    bundle = get_bundle(loop.db.conn, routing['review_bundle_id'])
    order = [version['version_id'] for version in (bundle or {}).get('packet', {}).get('upstream', [])]
    routes = [route for route in routes if route.get('responsible_version') in order]
    if not routes:
        return None
    target = min(
        {route['responsible_version'] for route in routes},
        key=order.index,
    )
    routes = [route for route in routes if route['responsible_version'] == target]
    fields = sorted({field for route in routes for field in route.get('affected_fields', [])})
    criteria = sorted({route['criterion'] for route in routes})
    offer = next((item for item in offers_from_view(observation)
                  if item.enabled and item.action == 'author_artifact'
                  and item.operation == 'reopen' and item.target_version == target), None)
    if offer is None:
        return None
    trigger = next((alias for alias, item in offer.catalog.items()
                    if item.get('kind') == 'design_trigger'
                    and item.get('id') == routing['review_bundle_id']
                    and item.get('target_version') == target), None)
    if trigger is None:
        return None
    problem_ids = problem_ids_for_criteria(
        observation, criteria, target_version=routing['plan_version_id'])
    problem_refs, evidence_refs = _route_aliases(offer, problem_ids)
    if not evidence_refs:
        return None
    reason = '; '.join(dict.fromkeys(route['reason'] for route in routes))
    selection = OfferSelection(
        offer_id=offer.offer_id,
        reason='The independent Plan Review proves the nearest upstream responsibility must change.',
        research_task={
            'problem_refs': problem_refs,
            'evidence_refs': evidence_refs,
            'change': 'Revise only the certified upstream fields: ' + ', '.join(fields),
            'approach': reason,
            'expected_information': 'An independently reviewable upstream definition that removes the verified conflict.',
            'reopen_basis': {
                'target_version': target,
                'trigger_kind': 'review_finding',
                'trigger_ref': trigger,
                'affected_fields': fields,
                'reason': reason,
            },
        },
    )
    decision = offer_to_decision(offer, selection)
    require_valid(decision, observation, allow_new_version=True,
                  remaining_microusd=max(0, loop._budget()['available_microusd']))
    receipt = _routing_receipt(step, 'upstream_change', routing, decision)
    receipt['offer'] = offer.model_dump(mode='json')
    receipt['selection'] = selection.model_dump(mode='json')
    return _store_routing_decision(
        loop, step, decision, receipt, 'plan-routing:' + step['step_id'])


def _choose_external_limit(loop, step, observation, routing):
    from ..research.service import ResearchService
    from .current_state import problem_ids_for_criteria
    from ..research.repair_routing import CONFIRMATION_PROTOCOL, external_confirmation
    from .offers import OfferSelection, offer_to_decision, offers_from_view
    from .validator import require_valid

    plan_id = routing['plan_version_id']
    confirmation = external_confirmation(loop.db.conn, routing)
    if confirmation is not None:
        from .plan_completion import begin_external_limits, choose as choose_closing
        begin_external_limits(loop.db.conn, loop.execution_id)
        return choose_closing(loop, step, loop._research_snapshot())

    offer = next((item for item in offers_from_view(observation)
                  if item.enabled and item.action == 'author_artifact'
                  and item.artifact_kind == 'experiment_plan'
                  and item.target_version == plan_id), None)
    if offer is None:
        return None
    plan = ResearchService(loop.db.conn).get_version(plan_id)
    criteria = sorted({route['criterion'] for route in routing.get('blockers', [])})
    problem_ids = problem_ids_for_criteria(observation, criteria, target_version=plan_id)
    problem_refs, evidence_refs = _route_aliases(offer, problem_ids)
    rq_refs = [
        alias for alias, item in offer.catalog.items()
        if item.get('kind') == 'rq' and item.get('id') in set(plan['payload'].get('rq_ids', []))
    ]
    if not evidence_refs or not rq_refs:
        return None
    route_reason = '; '.join(dict.fromkeys(
        route['reason'] for route in routing.get('blockers', [])
        if route.get('action') == 'external_limit'))
    selection = OfferSelection(
        offer_id=offer.offer_id,
        reason='Confirm whether the reviewed Plan can bind the remaining external limits.',
        research_task={
            'problem_refs': problem_refs,
            'evidence_refs': evidence_refs,
            'target_rq_refs': rq_refs,
            'change': ('Bind the exact external resources if evidence now permits; otherwise '
                       'return needs_policy=evidence_needed without changing the Plan.'),
            'approach': route_reason,
            'expected_information': 'Either a materially revised Plan for new Review, or an unchanged authoritative Plan confirming external unavailability.',
        },
    )
    decision = offer_to_decision(offer, selection)
    decision.parameters.update({
        'external_limit_confirmation_protocol': CONFIRMATION_PROTOCOL,
        'confirmation_review_bundle_id': routing['review_bundle_id'],
        'confirmation_routing_sha256': digest(routing),
    })
    require_valid(decision, observation, allow_new_version=True,
                  remaining_microusd=max(0, loop._budget()['available_microusd']))
    receipt = _routing_receipt(step, 'external_limit_confirmation', routing, decision)
    receipt['offer'] = offer.model_dump(mode='json')
    receipt['selection'] = selection.model_dump(mode='json')
    return _store_routing_decision(
        loop, step, decision, receipt, 'plan-routing:' + step['step_id'])


def choose_routed_escalation(loop, step, observation):
    """Apply certified Plan routing before any unconstrained Policy decision."""
    routing = observation.get('plan_repair_routing')
    if not routing:
        return None
    action = routing.get('priority_action')
    if action == 'upstream_change':
        return _choose_upstream_reopen(loop, step, observation, routing)
    if action == 'external_limit' and routing.get('external_only'):
        return _choose_external_limit(loop, step, observation, routing)
    return None


def choose_preparation(loop, step, observation):
    """A qualified exact Plan advances under its existing preparation authority."""
    if observation.get('projection')!='current-task/v1': return None
    mandate=observation.get('mandate') or {}
    if not mandate.get('preparation_plan_version_id') or not mandate.get('active',True): return None
    from ..research.service import ResearchService
    from ..research.reviews import get_bundle
    from .current_state import scoped_pending
    from .offers import offers_from_view, PROTOCOL
    from .models import PolicyDecision
    from .action_contract import ACTION_CONTRACT
    from .science import PolicyScienceService
    research=ResearchService(loop.db.conn);origin=research.get_version(mandate['preparation_plan_version_id'])
    preferred=(observation.get('current_task') or {}).get('plan_version_id')
    plans=[v for v in observation.get('research',{}).get('artifacts',[]) if v['kind']=='experiment_plan'
           and (not preferred or v['version_id']==preferred)
           and (not observation.get('research_tree') or v['version_id'] in observation['research_tree']['active_version_ids'])]
    for projected in plans:
        version=research.get_version(projected['version_id']);identity=version['version_id']
        if (not origin or version['lineage_id']!=origin['lineage_id'] or
                (research.head(version['artifact_id']) or {}).get('version_id')!=identity or research._version_issues(version)): continue
        qualification=research.eligibility(identity)
        if qualification.get('qualification')!='eligible' or not qualification.get('review_completed'): continue
        # A new saved finding is a real scientific choice; do not repeatedly run
        # the implementation while that same exact task is waiting for design.
        if any(c.get('target_version')==identity for c in observation.get('plan_reopen_candidates',[])): return None
        if any(p.get('plan_version_id')==identity for p in observation.get('experiments',{}).get('preparations',[])): return None
        pending=scoped_pending(observation,target_version=identity,execution_id=loop.execution_id)
        if pending.get('output_pending') or pending.get('technical_pending'):
            raise FrameworkError('author_review_waiting','Consume this Plan task’s original technical result before preparation')
        budget=loop._budget()
        if budget.get('blocked') or budget.get('unknown_hold_microusd',0):
            raise FrameworkError('author_review_waiting','Original financial uncertainty prevents new preparation work')
        offer=next((o for o in offers_from_view(observation) if o.action=='implement_experiment' and o.target_version==identity),None)
        if offer is None or not offer.enabled:
            raise FrameworkError('author_review_waiting','Qualified Plan awaits authorized preparation: '+', '.join(offer.blocking_reasons if offer else ['preparation_unavailable']))
        bundle=get_bundle(loop.db.conn,qualification['review_bundle_id'])
        decision=PolicyDecision(action='implement_experiment',command_protocol=PROTOCOL,action_contract_version=ACTION_CONTRACT,
            target=identity,target_version=identity,expected_head=offer.expected_head,parent_versions=offer.parent_versions,
            family_id=offer.family_id,mandate_version=offer.mandate_version,observation_id=offer.observation_id,
            contract_version=offer.contract_version,expected_selection_revision=offer.expected_selection_revision,
            expected_active_path_revision=offer.expected_active_path_revision,
            review_policy_version=offer.review_policy_version,budget_microusd=offer.budget_microusd,parameters=offer.parameters,
            reason='Program-scheduled preparation of the exact independently eligible Plan under its existing mandate',
            proposed_change='Prepare the reviewed Plan; preserve existing task outputs and report real resource or design gaps',
            expected_information_or_resolution='Actual materials, environment, implementation and synthetic verification before experiment authorization',
            strategy={'kind':'implementation','mechanism':'Execute the authorized preparation workflow for the exact reviewed design'})
        from .validator import require_valid
        require_valid(decision,observation,allow_new_version=True,remaining_microusd=budget['available_microusd'])
        receipt={'routing_policy':PREPARATION_ROUTING,'origin':'program','trigger':{
            'version_id':identity,'review_bundle_id':bundle['bundle_id'],'review_binding':bundle['binding'],
            'mandate_version':offer.mandate_version,'origin_plan_version':origin['version_id']},'decision':decision.model_dump(mode='json')}
        with transaction(loop.db.conn):
            PolicyScienceService(loop.db.conn)._receipt('review-preparation-route:'+step['step_id'],receipt,receipt)
            loop.db.conn.execute("UPDATE policy_steps SET decision_json=?,action='implement_experiment',target=?,status='validated' WHERE step_id=?",
                                (canonical(receipt['decision']),identity,step['step_id']))
        return decision
    return None


def verified_preparation_route(conn, step, decision):
    if not has_table(conn,'policy_science_commands'): return False
    saved=row(conn,'SELECT * FROM policy_science_commands WHERE idempotency_key=?',('review-preparation-route:'+step['step_id'],))
    if not saved: return False
    receipt=json.loads(saved['result_json']);trigger=receipt.get('trigger',{})
    from ..research.reviews import get_bundle
    bundle=get_bundle(conn,trigger.get('review_bundle_id'))
    if (not _route_request_matches(conn, step, saved, receipt) or receipt.get('origin')!='program'
            or receipt.get('routing_policy')!=PREPARATION_ROUTING or receipt.get('decision')!=decision
            or decision.get('action')!='implement_experiment' or step.get('decision_job_id') or step.get('audit_job_id')
            or decision.get('target_version')!=trigger.get('version_id')
            or decision.get('mandate_version')!=trigger.get('mandate_version')
            or not bundle or bundle['binding']!=trigger.get('review_binding')):
        raise FrameworkError('stale_decision','Program preparation route differs from its original qualification and authority')
    return True


def verified_revision_route(conn, step, decision):
    if not has_table(conn, 'policy_science_commands'):
        return False
    stored = row(conn, 'SELECT * FROM policy_science_commands WHERE idempotency_key=?',
                 ('review-designer-route:' + step['step_id'],))
    if not stored:
        return False
    receipt = json.loads(stored['result_json']); trigger = receipt.get('trigger', {})
    author = row(conn, 'SELECT decision_json FROM policy_steps WHERE step_id=?', (trigger.get('author_step_id'),))
    review = row(conn, 'SELECT result_json FROM policy_steps WHERE step_id=?', (trigger.get('review_step_id'),))
    reviewed = json.loads(review['result_json'] or '{}') if review else {}
    if (not _route_request_matches(conn, step, stored, receipt) or receipt.get('origin') != 'program'
            or receipt.get('routing_policy') != REVISION_ROUTING or receipt.get('decision') != decision
            or decision.get('action') != 'author_artifact' or step.get('decision_job_id') or step.get('audit_job_id')
            or not author or digest(json.loads(author['decision_json'])) != trigger.get('author_decision_sha256')
            or reviewed.get('bundle_id') != trigger.get('review_bundle_id')
            or reviewed.get('version_id') != trigger.get('version_id')):
        raise FrameworkError('stale_decision', 'Program Designer route differs from its original author/Review evidence')
    from ..research.reviews import get_bundle
    bundle = get_bundle(conn, trigger['review_bundle_id'])
    if not bundle or bundle['binding'] != trigger.get('review_binding'):
        raise FrameworkError('stale_decision', 'Program Designer route lost its exact Review binding')
    return True


def author_task_strategy(conn, decision):
    """Project current Review work without changing the saved strategy/window."""
    if not has_table(conn, 'policy_science_commands'): return decision.get('strategy')
    for record in rows(conn, "SELECT idempotency_key,result_json FROM policy_science_commands "
                       "WHERE idempotency_key LIKE 'review-designer-route:%' "
                       "AND json_extract(result_json,'$.decision.target_version')=?", (decision.get('target_version'),)):
        receipt = json.loads(record['result_json'])
        if receipt.get('decision') != decision: continue
        step = row(conn, 'SELECT * FROM policy_steps WHERE step_id=?',
                   (record['idempotency_key'].removeprefix('review-designer-route:'),))
        if not step or not verified_revision_route(conn, step, decision):
            raise FrameworkError('stale_decision', 'Current author work lost its original program route')
        trigger = receipt['trigger']
        author = row(conn, 'SELECT result_json FROM policy_steps WHERE step_id=?', (trigger['author_step_id'],))
        outcome = (json.loads(author['result_json'] or '{}').get('outcome') or {})
        return {'kind':'current_review_revision',
                'mechanism':decision['proposed_change'],
                'review_source':{'version_id':trigger['version_id'], 'review_bundle_id':trigger['review_bundle_id'],
                                 'findings':receipt['findings']},
                'historical_route':{'author_step_id':trigger['author_step_id'],
                    'author_decision_sha256':trigger['author_decision_sha256'],
                    'strategy_window_id':outcome.get('strategy_window_id'),
                    'applicability':'identity_reference_only'}}
    return decision.get('strategy')


def author_work_fingerprint(packet):
    """Actual material and requested change, not strategy names or runtime IDs.

    This identifies exact repeated work, not semantic novelty of different prose.
    """
    from .science import _normalize, EVIDENCE_IDENTITIES
    evidence = {e["evidence_id"]: digest(_normalize(e, strip=EVIDENCE_IDENTITIES)) for e in packet.get("evidence", [])}
    return digest({"target": _normalize(packet.get("target"), evidence),
        "upstream": [_normalize(v.get("payload"), evidence) for v in packet.get("upstream", [])],
        "evidence": sorted(set(evidence.values())), "topic": packet.get("topic"),
        "requirements": packet.get("requirements", []), "materials": packet.get("materials", []),
        "external_limit_confirmation": packet.get("external_limit_confirmation"),
        **({'authoring_rubrics': packet['authoring_rubrics']} if packet.get('authoring_rubrics') else {}),
        "change": " ".join((packet.get("task", {}).get("proposed_change") or "").split())})


def author_material_fingerprint(packet):
    """A missing-input handoff cannot be cleared by rephrasing the same task."""
    from .science import _normalize
    material = {**packet, 'task': {**packet.get('task', {}), 'proposed_change': ''}}
    return digest({'protocol': MATERIAL_WAIT_PROTOCOL, 'material': author_work_fingerprint(material),
        'experimental_materials': _normalize(packet.get('experimental_materials')),
        'plan_requirements': _normalize(packet.get('plan_requirements')),
        'mandate_version': packet.get('mandate_version')})


def _evidence_handoff_packets(conn):
    """Verify existing author packet receipts; never synthesize a past input."""
    if not all(has_table(conn, table) for table in ('policy_steps', 'policy_science_commands', 'jobs')):
        return
    if 'parent_job_id' not in {column[1] for column in conn.execute('PRAGMA table_info(jobs)')}:
        return  # Legacy databases have no ownership proof; do not migrate on reads.
    for step in rows(conn, "SELECT step_id,action_job_id,decision_json,result_json,observation_json FROM policy_steps "
            "WHERE action='author_artifact' AND status IN ('done','done_recovered') "
            "AND json_extract(result_json,'$.status')='needs_policy' "
            "AND json_extract(result_json,'$.handoff.needs_policy')='evidence_needed' ORDER BY rowid"):
        result = json.loads(step['result_json'])
        handoff = result.get('handoff') or {}
        if (result.get('author_result') != 'unchanged' or not result.get('version_id')
                or handoff.get('base_version_id') != result['version_id']):
            continue
        records = rows(conn, 'WITH RECURSIVE branch(job_id) AS (SELECT ? UNION '
            'SELECT j.job_id FROM jobs j JOIN branch b ON j.parent_job_id=b.job_id) '
            "SELECT b.job_id,s.request_hash,s.result_json FROM branch b JOIN policy_science_commands s "
            "ON s.idempotency_key='author-packet:'||b.job_id", (step['action_job_id'],))
        if len(records) != 1:
            continue  # No exact historical packet proof: retain the ordinary work guard.
        saved = records[0]
        receipt = json.loads(saved['result_json'])
        packet = receipt.get('packet')
        request = {'protocol': 'author-packet/v1', 'job_id': saved['job_id'],
                   'decision_sha256': digest(json.loads(step['decision_json']))}
        if (not isinstance(packet, dict) or receipt.get('packet_sha256') != digest(packet)
                or saved['request_hash'] != digest(request)
                or packet.get('base_version_id') != result['version_id']
                or result.get('author_work_fingerprint') != author_work_fingerprint(packet)):
            raise FrameworkError('operation_identity_conflict', 'The saved author handoff has no matching frozen input')
        yield step, result, packet


def _material_observation_basis(view):
    from .research_observation import scientific_binding
    binding = scientific_binding(view)
    # Search counters, scheduling and budget changes do not supply material.
    return digest({key: binding.get(key) for key in ('research', 'mandate', 'evidence_bindings',
        'uploads', 'assessments', 'experimental_inputs', 'active_path_revision')})


def _non_evidence_research_basis(view):
    research = view.get('research') or {}
    if 'artifacts' not in research:
        return research.get('snapshot_token')
    artifacts = []
    for artifact in research.get('artifacts', []):
        eligibility = dict(artifact.get('eligibility') or {})
        if 'advisory_findings' in eligibility:
            eligibility['advisory_findings'] = [
                item for item in eligibility['advisory_findings']
                if item.get('code') != 'post_review_evidence_available'
            ]
        artifacts.append((artifact.get('version_id'), eligibility))
    return digest({
        'contract': (research.get('topic_contract') or {}).get('version_id'),
        'selection': research.get('current_selection'),
        'review_policy_version': research.get('review_policy_version'),
        **({'review_rubrics': research['review_rubrics']} if research.get('review_rubrics') else {}),
        'selection_revision': research.get('selection_revision'),
        'artifacts': artifacts,
    })


def _non_evidence_observation_basis(view):
    from .research_observation import scientific_binding
    binding = scientific_binding(view)
    return digest({'research': _non_evidence_research_basis(view), **{
        key: binding.get(key) for key in ('mandate', 'assessments', 'experimental_inputs', 'active_path_revision')}})


def _evidence_wait_unchanged(original, view, packet):
    if _material_observation_basis(original) == _material_observation_basis(view):
        return True
    if _non_evidence_observation_basis(original) != _non_evidence_observation_basis(view):
        return False
    basis = (view.get('search_obligations') or {}).get('author_basis') or {}
    if basis.get('protocol') != 'author-basis/v1':
        return False
    supplied = {item.get('evidence_id') for item in packet.get('evidence', []) if item.get('evidence_id')}
    if any(original.get('evidence_bindings', {}).get(identity) != view.get('evidence_bindings', {}).get(identity)
           for identity in supplied):
        return False
    return not (set(basis.get('ready_evidence_ids', [])) - supplied)


def author_material_waits(conn, view):
    """Disable unchanged current-head revisions using existing saved observations."""
    current = {v['version_id'] for v in view.get('research', {}).get('artifacts', [])}
    basis = _material_observation_basis(view)
    non_evidence_basis = _non_evidence_observation_basis(view)
    waits, cleared = {}, {}
    for step, result, packet in _evidence_handoff_packets(conn):
        identity = result['version_id']
        if identity not in current or not step.get('observation_json'):
            continue
        original = json.loads(step['observation_json'])
        if _evidence_wait_unchanged(original, view, packet):
            cleared.pop(identity, None)
            waits[identity] = {'version_id': identity, 'step_id': step['step_id'],
                'handoff': result['handoff'], 'material_fingerprint': author_material_fingerprint(packet),
                'observation_basis_sha256': basis}
        else:
            waits.pop(identity, None)
            cleared[identity] = {
                'version_id': identity,
                'step_id': step['step_id'],
                'material_fingerprint': author_material_fingerprint(packet),
                'supplied_evidence_ids': sorted({item.get('evidence_id') for item in packet.get('evidence', [])
                                                 if item.get('evidence_id')}),
                'problem_ids': sorted({item.get('problem_id') for item in packet.get('problems', [])
                                       if item.get('problem_id')}),
                'non_evidence_unchanged': _non_evidence_observation_basis(original) == non_evidence_basis,
            }
    result = {'protocol': MATERIAL_WAIT_PROTOCOL, 'items': list(waits.values()),
        'guidance': 'A saved evidence_needed handoff requires actual new inputs or a changed upstream design. '
            'Rephrasing the same author task cannot supply material. Use existing evidence actions or a recorded '
            'basis to revise upstream research; request a user decision when authorization or research scope requires it.'}
    if cleared:
        result['cleared_by_version'] = cleared
    return result


def reject_repeated_author(conn, packet, job):
    if has_author_operation(conn, job):
        return  # Original raw/unknown recovery always precedes new-work checks.
    key = author_work_fingerprint(packet)
    if not has_table(conn, 'policy_steps'):
        return key
    material = author_material_fingerprint(packet)
    for step, result, previous in _evidence_handoff_packets(conn):
        if (packet.get('base_version_id') == result['version_id']
                and author_material_fingerprint(previous) == material):
            prev_ids = sorted({item.get('evidence_id') for item in previous.get('evidence', [])
                               if item.get('evidence_id')})
            raise FrameworkError('revision_no_progress',
                'The author already requested missing evidence for these unchanged inputs (' + step['step_id'] +
                '; supplied evidence_ids=[' + ', '.join(prev_ids) + ']). If new sources were admitted, cite '
                'new evidence_refs in the author task; rewording alone cannot resolve the saved handoff: '
                + result['handoff']['reason'])
    for stored in rows(conn, "SELECT result_json FROM policy_steps WHERE action='author_artifact' AND status IN ('done','done_recovered')"):
        result = json.loads(stored["result_json"] or "{}")
        if result.get("author_work_fingerprint") == key and result.get("author_result") == "unchanged":
            raise FrameworkError("revision_no_progress", "This exact author task already returned unchanged content; use its Review or choose a different scientific task")
    return key


def bind_author_task(conn, packet, job, target):
    from .science import PolicyScienceService
    science = PolicyScienceService(conn)
    value = {"author_work_fingerprint": author_work_fingerprint(packet), "target_version": target}
    with transaction(conn):
        prior = science._replay("author-task:" + job, value)
        return prior if prior is not None else science._receipt("author-task:" + job, value, value)


def author_result(conn, job, version):
    stored = row(conn, "SELECT result_json FROM policy_science_commands WHERE idempotency_key=?", ("author-task:" + job,))
    if not stored:
        return {}
    task = json.loads(stored["result_json"])
    return {"author_work_fingerprint": task["author_work_fingerprint"],
            "author_result": "unchanged" if version == task["target_version"] else "saved"}
