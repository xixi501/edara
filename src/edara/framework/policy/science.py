"""Persistent scientific work admission over R1 versions and R2 execution facts.

Content projection, lineage-scoped fingerprints and atomic duplicate admission
adapt archive 104ed402 storage/research_progress.py. No legacy repository, run
controller or financial ledger is revived. Constructors and views never write.
"""
from __future__ import annotations

from ..execution.read_scope import scoped_read, memoized_read, read_scope

import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..research.service import ResearchService
from ..research.store import require_research_job
from . import research_rounds
from .science_models import MandatePolicy, ResearchConclusion, UserResearchRequest, design_actions, DESIGN_ACTIONS, EXPERIMENT_ACTIONS, EXPERIMENT_KINDS


TABLES = {
    "policy_science_mandates": "mandate_version TEXT PRIMARY KEY, previous_version TEXT, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_families": "family_id TEXT PRIMARY KEY, origin_version_id TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL",
    "policy_science_family_bindings": "version_id TEXT PRIMARY KEY, family_id TEXT NOT NULL, origin_version_id TEXT, reason TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_problems": "problem_id TEXT PRIMARY KEY, family_id TEXT NOT NULL, fingerprint TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(family_id,fingerprint)",
    "policy_science_windows": "window_id TEXT PRIMARY KEY, family_id TEXT NOT NULL, problem_key TEXT NOT NULL, strategy_hash TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(family_id,problem_key,strategy_hash)",
    "policy_science_admissions": "admission_id TEXT PRIMARY KEY, job_id TEXT NOT NULL UNIQUE, step_id TEXT NOT NULL, family_id TEXT NOT NULL, window_id TEXT, fingerprint TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_outcomes": "step_id TEXT PRIMARY KEY, admission_id TEXT NOT NULL UNIQUE, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_assessments": "assessment_id TEXT PRIMARY KEY, outcome_step_id TEXT NOT NULL, audit_job_id TEXT NOT NULL, problem_id TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(outcome_step_id,problem_id)",
    "policy_science_requests": "request_id TEXT PRIMARY KEY, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_responses": "response_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_conclusions": "conclusion_id TEXT PRIMARY KEY, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_focus": "revision INTEGER PRIMARY KEY, version_id TEXT, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_execution_windows": "window_id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, predecessor_window_id TEXT UNIQUE, data_json TEXT NOT NULL, created_at TEXT NOT NULL",
    "policy_science_commands": "idempotency_key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL",
}
SCIENTIFIC_ACTIONS = {"organize_evidence", "author_artifact", "seek_evidence", "admit_evidence", "assess_evidence", "review_version",
                      "execute_experiment", "review_result", "synthesize_study"}
EVIDENCE_IDENTITIES = {"evidence_id", "paper_id", "section_id", "content_hash"}
UNORDERED = {"evidence_ids", "required_evidence", "mechanism_ids", "rq_ids", "baseline", "scope", "limitations"}


def _plain(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else dict(value)


def _changed_paths(before, after, path=""):
    if isinstance(before, dict) and isinstance(after, dict):
        return [location for key in sorted(set(before) | set(after)) for location in
                _changed_paths(before.get(key), after.get(key), path + "/" + str(key))]
    return [path or "/"] if before != after else []


def _normalize(value, references=None, key="", *, strip=()):
    references = references or {}
    if isinstance(value, dict):
        return {name: _normalize(child, references, name) for name, child in value.items() if name not in strip}
    if isinstance(value, (tuple, list)):
        projected = [_normalize(child, references, key) for child in value]
        distinct = {digest(item): item for item in projected}
        return [distinct[key] for key in sorted(distinct)] if key in UNORDERED else projected
    if isinstance(value, str):
        return references.get(value, value.strip())
    return value


class PolicyScienceService:
    def __init__(self, conn):
        self.conn = conn
        self.research = ResearchService(conn)

    def initialize(self):
        with transaction(self.conn):
            for table, columns in TABLES.items():
                self.conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
                for action in ("UPDATE", "DELETE"):
                    self.conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action.lower()} "
                        f"BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'immutable scientific history'); END")
            self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS policy_science_unique_admission "
                              "ON policy_science_admissions(family_id,fingerprint)")

    def _require(self):
        if research_rounds.scope_id(self.conn) != research_rounds.active_id(self.conn):
            raise FrameworkError("research_round_read_only", "Historical scientific projections cannot mutate records")
        if not has_table(self.conn, "policy_science_mandates"):
            raise FrameworkError("science_schema_missing", "Explicitly initialize scientific policy before writing")

    def _values(self, table):
        if not has_table(self.conn, table):
            return []
        result = []
        for item in rows(self.conn, f"SELECT * FROM {table} ORDER BY rowid"):
            data = json.loads(item.pop("data_json"))
            if table == 'policy_science_outcomes':
                from .review_output_recovery import project_review_outcome
                data = project_review_outcome(self.conn, data)
            value = {**item, **data}
            if table != "policy_science_mandates" and research_rounds.active_id(self.conn) is not None and value.get("round_id") != research_rounds.scope_id(self.conn):
                continue
            result.append(value)
        return result

    def _activation_facts(self):
        """Candidate liveness needs ancestry receipts, never whole outcome bodies."""
        if not has_table(self.conn, 'policy_science_outcomes'):
            return []
        result = []
        for item in rows(self.conn, "SELECT json_extract(data_json,'$.candidate_activation') AS activation, "
                         "COALESCE(json_extract(data_json,'$.created_at'),created_at) AS created_at "
                         "FROM policy_science_outcomes ORDER BY rowid"):
            value = item['activation']
            result.append({'candidate_activation': json.loads(value) if isinstance(value, str) else value,
                           'created_at': item['created_at']})
        return result

    def _latest_outcome_hint(self):
        """A UI hint, with its full immutable outcome reachable by step identity."""
        if not has_table(self.conn, 'policy_science_outcomes'):
            return []
        item = row(self.conn, "SELECT step_id,admission_id,json_extract(data_json,'$.family_id') AS family_id, "
            "COALESCE(json_extract(data_json,'$.created_at'),created_at) AS created_at, "
            "json_extract(data_json,'$.result.author_result') AS author_result, "
            "json_extract(data_json,'$.result.status') AS result_status "
            "FROM policy_science_outcomes ORDER BY rowid DESC LIMIT 1")
        if item is None:
            return []
        return [{**{key: item[key] for key in ('step_id', 'admission_id', 'family_id', 'created_at')},
                 'result': {key: value for key, value in (('author_result', item['author_result']),
                            ('status', item['result_status'])) if value is not None}}]

    def _replay(self, key, request):
        saved = row(self.conn, "SELECT * FROM policy_science_commands WHERE idempotency_key=?", (key,))
        if saved:
            if saved["request_hash"] != digest(request):
                raise FrameworkError("idempotency_conflict", "The command key belongs to another scientific action")
            return json.loads(saved["result_json"])

    def _receipt(self, key, request, result):
        result = research_rounds.stamp(self.conn, result)
        self.conn.execute("INSERT INTO policy_science_commands VALUES(?,?,?,?)", (key, digest(request), canonical(result), now()))
        return result

    def mandate(self):
        values = self._values("policy_science_mandates")
        if research_rounds.active_id(self.conn) is not None:
            values = [v for v in values if v.get("round_id") == research_rounds.scope_id(self.conn)]
        return {**values[-1], "version_id": values[-1]["mandate_version"]} if values else None

    def _mandate(self, expected, *, require_active=True):
        mandate = self.mandate()
        if not mandate or mandate["mandate_version"] != expected:
            raise FrameworkError("stale_snapshot", "The research mandate changed")
        contract = self.research.current_contract()
        if not contract or contract["version_id"] != mandate["topic_contract_version"]:
            raise FrameworkError("mandate_contract_stale", "Explicitly authorize the changed research contract")
        if require_active and not mandate["active"]:
            raise FrameworkError("mandate_inactive", "The mandate no longer authorizes automatic work")
        return mandate

    def ensure_mandate(self, contract_version, *, require_supplementary_search=None, evidence_search_policy=None,
                       idea_portfolio=None):
        self._require()
        if hasattr(idea_portfolio, 'model_dump'):
            idea_portfolio = idea_portfolio.model_dump(mode='json')
        with transaction(self.conn):
            existing = self.mandate()
            if (self.research.current_contract() or {}).get("version_id") != contract_version:
                raise FrameworkError("stale_snapshot", "No current R1 contract matches the mandate")
            if existing:
                if evidence_search_policy is not None and existing.get("evidence_search_policy") != evidence_search_policy:
                    raise FrameworkError("mandate_requirement_conflict", "Startup cannot replace the frozen search policy")
                if (require_supplementary_search is not None and
                        existing.get("require_supplementary_search", False) != require_supplementary_search):
                    raise FrameworkError("mandate_requirement_conflict", "Startup cannot replace an existing run requirement")
                if idea_portfolio is not None and existing.get("idea_portfolio") != idea_portfolio:
                    raise FrameworkError("mandate_requirement_conflict", "Startup cannot replace an existing Idea portfolio policy")
                if existing["topic_contract_version"] != contract_version:
                    policy = MandatePolicy.model_validate({key: existing[key] for key in MandatePolicy.model_fields if key in existing}).model_dump(mode="json")
                    return self._save_mandate({**policy, "topic_contract_version": contract_version,
                        "contract_change": {"previous_contract_version": existing["topic_contract_version"],
                                            "authorized_current_contract_version": contract_version}}, existing["mandate_version"])
                return existing
            is_comparison = isinstance(idea_portfolio, dict) and idea_portfolio.get('protocol') == 'candidate-comparison/v2'
            policy = MandatePolicy(
                candidate_target=2 if is_comparison else 3 if idea_portfolio else 2,
                candidate_max=3,
                allowed_actions=design_actions(idea_portfolio),
                require_supplementary_search=bool(require_supplementary_search),
                evidence_search_policy=evidence_search_policy,
                idea_portfolio=idea_portfolio,
            )
            return self._save_mandate({
                **policy.model_dump(mode="json"),
                "topic_contract_version": contract_version,
            }, None)

    def _save_mandate(self, body, previous):
        body = research_rounds.stamp(self.conn, body)
        identity = "mandate-" + digest([previous, body])
        stamp = now()
        result = {**body, "mandate_version": identity, "version_id": identity, "previous_version": previous, "created_at": stamp}
        self.conn.execute("INSERT INTO policy_science_mandates VALUES(?,?,?,?)", (identity, previous, canonical(body), stamp))
        return result

    def configure_research_tree(self, config, execution_id=None):
        """Adopt only the explicit frozen research route scope; never infer it from old runs."""
        from . import research_tree as tree
        if not tree.validate_config(config):
            return None
        from ..execution.context import current_context
        execution_id = execution_id or (current_context(self.conn) or {}).get('execution_id')
        if not execution_id:
            raise FrameworkError('research_tree_authorization_invalid', 'Research route authority must come from an actual frozen execution')
        scope = config['authorization_scope']
        if scope == tree.PLAN_SCOPE:
            context = current_context(self.conn)
            if not context or context['execution_id'] != execution_id:
                raise FrameworkError('research_tree_authorization_invalid', 'Research Plan adoption requires its actual execution owner')
        preview = None
        if scope == tree.PLAN_SCOPE:
            from ..research.policy import PLAN_POLICY, active_policy
            from .author_review import ROUTING, active
            if active_policy(self.conn) != PLAN_POLICY or not active(self.conn):
                preview = self.research.review_policy_preview(PLAN_POLICY, author_review_routing=ROUTING)
                if not preview['applicable']:
                    raise FrameworkError('review_policy_change_blocked', canonical(preview['blocking_reasons']))
        tree.configure(self.conn, config, execution_id)
        if preview is not None:
            self.research.apply_review_policy(preview,
                idempotency_key='research-plan-review-policy:' + execution_id,
                execution_context={'source': 'system', 'actor': 'frozen-research-plan-authority',
                                   'execution_id': execution_id})
        current = self.mandate()
        if not current:
            current = self.ensure_mandate(self.research.current_contract()['version_id'])
        if current.get('authorization_scope') != scope:
            if 'execute_experiment' in current['allowed_actions']:
                raise FrameworkError('research_tree_authorization_invalid', 'Explicitly narrow existing experimental authority before DFS')
            policy = {k: current[k] for k in MandatePolicy.model_fields if k in current}
            policy.update(authorization_scope=scope, research_tree=config['research_tree'], target_stage='experiment_plan',
                allowed_actions=list(design_actions(config.get('idea_portfolio') or current.get('idea_portfolio'))) + (['prepare_resources', 'implement_experiment', 'verify_implementation'] if scope == tree.SCOPE else []),
                allowed_artifact_kinds=['idea', 'method', 'proposal', 'experiment_plan'], active=True)
            # Configuring the route must not silently erase the Idea portfolio
            # protocol the startup mandate froze. Only an absent portfolio is
            # removed; an explicit one keeps its protocol slots and action.
            requested_portfolio = config.get('idea_portfolio') or current.get('idea_portfolio')
            keep_portfolio = bool(
                requested_portfolio
                and scope in {'research_plan', 'full_research', 'idea_only', 'research_preparation'}
                and 'idea' in policy.get('allowed_artifact_kinds', ()))
            if keep_portfolio:
                from ..research.idea_portfolio import parse_config
                policy['idea_portfolio'] = parse_config(requested_portfolio).model_dump(mode='json')
                is_comparison = (requested_portfolio or {}).get('protocol') == 'candidate-comparison/v2'
                policy['candidate_target'] = 2 if is_comparison else 3
                policy['candidate_max'] = 3
            else:
                policy.pop('idea_portfolio', None)
                policy['allowed_actions'] = [item for item in policy['allowed_actions'] if item not in {'review_portfolio', 'compare_candidates'}]
            policy.pop('plan_proposal_version_id', None)
            policy.pop('preparation_plan_version_id', None)
            with transaction(self.conn):
                current = self._save_mandate({**policy, 'topic_contract_version': current['topic_contract_version'],
                    'authorization': {'source': 'frozen_execution', 'scope': scope, 'execution_id': execution_id,
                                      'budget_granted': False, 'execution_authorized': False}}, current['mandate_version'])
        # Same-scope adoption must validate too; it cannot conceal a stale
        # protocol mandate or silently grant new authority to historical work.
        if config.get('idea_portfolio'):
            from ..research.idea_portfolio import parse_config
            expected = parse_config(config['idea_portfolio']).model_dump(mode='json')
            if current.get('idea_portfolio') != expected:
                raise FrameworkError('mandate_requirement_conflict', 'Frozen portfolio differs from the active mandate')
        try:
            MandatePolicy.model_validate({k: current[k] for k in MandatePolicy.model_fields if k in current})
        except ValueError as error:
            raise FrameworkError('mandate_requirement_conflict', 'Active mandate violates its portfolio protocol') from error
        tree.sync(self.conn)
        return current

    def advance_research_tree(self):
        """Bind deterministic stage handoffs inside the already frozen authority."""
        from . import research_tree as tree
        if not tree.in_execution(self.conn):
            return None
        tree.sync(self.conn)
        state = tree.view(self.conn)
        if state['status'] in tree.TERMINAL_TARGETS | {'inconclusive'}:
            return state
        if state.get('pending_repair'):
            tree.repair_path(self.conn, state['pending_repair'])
            state = tree.view(self.conn)
        # A single existing forward stage is an exact program continuation;
        # two scientific alternatives still require Policy to choose.
        while state['active_branch_id']:
            children = tree.forward_candidates(self.conn, state)
            if len(children) != 1:
                break
            child = children[0]
            tree.activate(self.conn, child['branch_id'], reason='Continue the only exact forward stage',
                idempotency_key='continue-stage:' + digest([child['branch_id'], child['route_version_ids'], state['active_path_revision']]), program=True)
            state = tree.view(self.conn)
        current = self.mandate()
        if current.get('authorization_scope') != state['authorization_scope']:
            raise FrameworkError('research_tree_authorization_invalid', 'The active mandate does not match the frozen research route scope')
        versions = [self.research.get_version(v) for v in state['active_version_ids']]
        proposal = next((v for v in versions if v['kind'] == 'proposal' and (state.get('delivery') or self.research.eligibility(v['version_id'])['qualification'] == 'eligible')), None)
        if state.get('delivery'):
            from .plan_completion import current_chain
            proposal = current_chain(self.conn).get('proposal')
        plan = next((v for v in versions if v['kind'] == 'experiment_plan' and self.research.eligibility(v['version_id'])['qualification'] == 'eligible'), None)
        desired = {'plan_proposal_version_id': proposal['version_id'] if proposal else None,
                   'preparation_plan_version_id': plan['version_id'] if plan and state['authorization_scope'] == tree.SCOPE else None}
        if any(current.get(k) != v for k, v in desired.items()):
            body = {k: v for k, v in current.items() if k not in {'version_id', 'mandate_version', 'previous_version', 'created_at', *desired}}
            body.update({k: v for k, v in desired.items() if v})
            body['program_handoff'] = {'active_path_revision': state['revision'], 'previous_mandate_version': current['mandate_version'],
                                      'budget_granted': False, 'execution_authorized': False}
            # Each new stage binding has one immediate, receipted parent.
            # Do not carry a former stage edge as if it described this mandate.
            body.pop('stage_handoff', None)
            with transaction(self.conn):
                from ..execution.context import current_context
                from ..execution.service import RuntimeService
                context = current_context(self.conn) or {}
                execution = RuntimeService(self.conn).get_execution(context.get('execution_id'))
                scope = state['authorization_scope']
                if not execution or not tree.validate_config(execution['config']) or execution['config']['authorization_scope'] != scope:
                    raise FrameworkError('research_tree_authorization_invalid', 'Stage handoff requires its frozen current execution')
                request = {'scope': scope, 'execution_id': execution['execution_id'],
                    'config_sha256': digest(execution['config']), 'previous_mandate_version': current['mandate_version'],
                    'topic_contract_version': current['topic_contract_version'], 'active_path_revision': state['revision'],
                    'desired': desired}
                protocol = 'research-plan-handoff/v1' if scope == tree.PLAN_SCOPE else 'research-stage-handoff/v2'
                key = ('research-plan-handoff:' if scope == tree.PLAN_SCOPE else 'research-stage-handoff:') + digest(request)
                body['program_handoff'].update(protocol=protocol,
                    command_idempotency_key=key, execution_id=execution['execution_id'],
                    config_sha256=request['config_sha256'])
                created = self._save_mandate(body, current['mandate_version'])
                self._receipt(key, request, {**request, 'mandate_version': created['mandate_version'],
                    'budget_granted': False, 'execution_authorized': False})
        return tree.view(self.conn)

    def plan_authorization_preview(self, *, expected_mandate_version, expected_proposal_version):
        """Read-only exact scope and review transition; no grant, run or model send."""
        from ..research.policy import PLAN_POLICY
        from .author_review import ROUTING
        from .run_requirements import completion
        from ..execution.service import RuntimeService
        current = self._mandate(expected_mandate_version, require_active=False)
        proposal = self.research.get_version(expected_proposal_version)
        if (not proposal or proposal["kind"] != "proposal" or self.research._version_issues(proposal)
                or self.research.eligibility(expected_proposal_version)["qualification"] != "eligible"):
            raise FrameworkError("proposal_not_ready", "Plan-only authorization requires the exact current eligible Proposal")
        if "execute_experiment" in current["allowed_actions"]:
            raise FrameworkError("plan_scope_conflict", "Existing execution authority requires explicit scope revision, not implicit narrowing")
        prior_requirement = completion(self.conn, current)
        transition = self.research.review_policy_preview(PLAN_POLICY, author_review_routing=ROUTING)
        blockers = list(transition["blocking_reasons"])
        if current.get("plan_proposal_version_id"):
            blockers.append("plan_scope_already_authorized")
        if not prior_requirement["completed"]:
            blockers.append("prior_search_requirement_incomplete")
        policy = MandatePolicy.model_validate({key: current[key] for key in MandatePolicy.model_fields if key in current}).model_dump(mode="json")
        policy.update(target_stage="experiment_plan", active=True,
            allowed_actions=["inspect", "author_artifact", "review_version", "conclude", "request_user_input"],
            allowed_artifact_kinds=["experiment_plan"], plan_proposal_version_id=expected_proposal_version)
        policy.pop("idea_portfolio", None)
        body = {"schema_version": "plan-only-authorization/v1", "scope": "plan",
            "expected_mandate_version": expected_mandate_version, "expected_proposal_version": expected_proposal_version,
            "topic_contract_version": current["topic_contract_version"], "proposal_content_hash": proposal["content_hash"],
            "proposed_policy": policy, "review_transition": transition,
            "search_requirement_reuse": {"mandate_version": expected_mandate_version,
                "topic_contract_version": current["topic_contract_version"], "proposal_version_id": expected_proposal_version},
            "prior_run_requirements": {key: prior_requirement.get(key) for key in
                ("required", "completed", "search_completed", "status", "blocking_reasons", "disposition_coverage")},
            "budget": RuntimeService(self.conn).budget(), "budget_granted": False,
            "model_calls_required_for_authorization": 0, "execution_authorized": False,
            "new_execution_required": True, "blocking_reasons": blockers, "applicable": not blockers}
        if current.get("idea_portfolio"):
            # The Plan-only policy narrows artifact scope; the frozen portfolio
            # provenance still belongs to the returned authorization preview.
            body["idea_portfolio"] = current["idea_portfolio"]
        return {**body, "preview_id": digest(body)}

    @scoped_read
    def preparation_authorization_preview(self, *, expected_mandate_version, expected_plan_version):
        """Preparation is a distinct human authority, not permission for subjects."""
        from ..execution.service import RuntimeService
        current = self._mandate(expected_mandate_version, require_active=False)
        plan = self.research.get_version(expected_plan_version)
        if (not plan or plan["kind"] != "experiment_plan" or self.research._version_issues(plan)
                or self.research.eligibility(expected_plan_version)["qualification"] != "eligible"):
            raise FrameworkError("plan_ineligible", "Preparation requires the exact current reviewed Plan")
        if "execute_experiment" in current["allowed_actions"]:
            raise FrameworkError("preparation_scope_conflict", "Narrow existing execution authority explicitly")
        blockers = []
        try:
            RuntimeService(self.conn).assert_quiescent([expected_plan_version])
        except FrameworkError as error:
            blockers.append(error.code)
        policy = MandatePolicy.model_validate({k: current[k] for k in MandatePolicy.model_fields if k in current}).model_dump(mode="json")
        policy.update(active=True, target_stage="experiment_plan", preparation_plan_version_id=expected_plan_version,
            plan_proposal_version_id=plan["payload"]["proposal_version_id"],
            allowed_actions=["inspect", "author_artifact", "review_version", "prepare_resources", "implement_experiment",
                             "verify_implementation", "conclude", "request_user_input"], allowed_artifact_kinds=["experiment_plan"])
        policy.pop("idea_portfolio", None)
        body = {"scope": "preparation", "expected_plan_version": expected_plan_version,
                "expected_mandate_version": expected_mandate_version, "proposed_policy": policy,
                "plan_content_hash": plan["content_hash"], "budget": RuntimeService(self.conn).budget(),
                "budget_granted": False, "execution_authorized": False, "new_execution_required": True,
                "blocking_reasons": blockers, "applicable": not blockers}
        return {**body, "preview_id": digest(body)}

    def authorize_experiments(self, *, expected_mandate_version, idempotency_key, reason, job_id,
                              scope="execution", expected_proposal_version=None, expected_plan_version=None):
        """A human local command extends scientific scope, never monetary authorization."""
        from ..execution.context import current_context, require_job
        from ..execution.service import RuntimeService
        self._require()
        request = {"expected_mandate_version": expected_mandate_version, "reason": reason, "job_id": job_id}
        if scope == "plan":
            request.update(scope=scope, expected_proposal_version=expected_proposal_version)
        elif scope == "preparation":
            request.update(scope=scope, expected_plan_version=expected_plan_version)
        elif scope != "execution":
            raise FrameworkError("authorization_scope_invalid", "Select plan or explicit experimental execution authority")
        with transaction(self.conn):
            replay = self._replay(idempotency_key, request)
            if replay is not None:
                return replay
            context = current_context(self.conn)
            execution = RuntimeService(self.conn).get_execution(context["execution_id"]) if context else None
            if not context or not context.get("local") or not execution or execution["source"] != "human":
                raise FrameworkError("human_authorization_required", "Only a current human local command can authorize R5")
            require_job(self.conn, job_id, publish=True)
            if not isinstance(reason, str) or len(reason.strip()) < 3:
                raise FrameworkError("authorization_reason_required", "Record the reason for extending research to experiments")
            current = self._mandate(expected_mandate_version, require_active=False)
            if scope == "preparation":
                preview = self.preparation_authorization_preview(expected_mandate_version=expected_mandate_version,
                    expected_plan_version=expected_plan_version)
                if not preview["applicable"]:
                    raise FrameworkError("preparation_authorization_blocked", canonical(preview["blocking_reasons"]))
                mandate = self._save_mandate({**preview["proposed_policy"], "topic_contract_version": current["topic_contract_version"],
                    "authorization": {"source": "human", "scope": scope, "actor": execution["actor"], "job_id": job_id,
                        "execution_id": execution["execution_id"], "reason": reason,
                        "command_idempotency_key": idempotency_key,
                        "search_requirement_reuse": {"mandate_version": expected_mandate_version,
                            "topic_contract_version": current["topic_contract_version"],
                            "proposal_version_id": preview["proposed_policy"]["plan_proposal_version_id"]}}}, expected_mandate_version)
                return self._receipt(idempotency_key, request, {"status": "authorized", "scope": scope,
                    "mandate": mandate, "mandate_version": mandate["mandate_version"], "job_id": job_id,
                    "budget_granted": False, "execution_authorized": False})
            if scope == "plan":
                preview = self.plan_authorization_preview(expected_mandate_version=expected_mandate_version,
                    expected_proposal_version=expected_proposal_version)
                if not preview["applicable"]:
                    raise FrameworkError("plan_authorization_blocked", canonical(preview["blocking_reasons"]))
                transition = self.research.apply_review_policy(preview["review_transition"],
                    idempotency_key=idempotency_key + ":review-policy", execution_context={"source": "human", "actor": execution["actor"]})
                mandate = self._save_mandate({**preview["proposed_policy"], "topic_contract_version": current["topic_contract_version"],
                    "authorization": {"source": "human", "scope": "plan", "actor": execution["actor"],
                        "job_id": job_id, "execution_id": execution["execution_id"], "reason": reason,
                        "command_idempotency_key": idempotency_key,
                        "search_requirement_reuse": preview["search_requirement_reuse"]}}, expected_mandate_version)
                return self._receipt(idempotency_key, request, {"status": "authorized", "scope": "plan",
                    "mandate": mandate, "mandate_version": mandate["mandate_version"], "job_id": job_id,
                    "review_transition": transition, "budget_granted": False, "execution_authorized": False})
            policy = MandatePolicy.model_validate({key: current[key] for key in MandatePolicy.model_fields if key in current}).model_dump(mode="json")
            policy.update(target_stage="writing_ready",
                allowed_actions=list(dict.fromkeys([*current["allowed_actions"], *EXPERIMENT_ACTIONS])),
                allowed_artifact_kinds=list(dict.fromkeys([*current["allowed_artifact_kinds"], *EXPERIMENT_KINDS])))
            policy.pop("preparation_plan_version_id", None)
            policy.pop("plan_proposal_version_id", None)
            authorized = MandatePolicy.model_validate(policy).model_dump(mode="json")
            mandate = self._save_mandate({**authorized, "topic_contract_version": current["topic_contract_version"],
                "authorization": {"source": "human", "scope": "execution", "actor": execution["actor"], "job_id": job_id,
                    "execution_id": execution["execution_id"], "reason": reason,
                    "command_idempotency_key": idempotency_key,
                    "search_requirement_reuse": {"mandate_version": expected_mandate_version,
                        "topic_contract_version": current["topic_contract_version"],
                        "proposal_version_id": current.get("plan_proposal_version_id")}}}, expected_mandate_version)
            result = {"status": "authorized", "scope": "execution", "mandate": mandate, "mandate_version": mandate["mandate_version"],
                      "job_id": job_id, "budget_granted": False}
            return self._receipt(idempotency_key, request, result)

    def _content(self, version_id, seen=None):
        seen = set() if seen is None else set(seen)
        if version_id in seen:
            raise FrameworkError("dependency_cycle", "Scientific content contains a dependency cycle")
        seen.add(version_id)
        version = self.research.get_version(version_id)
        if not version:
            raise FrameworkError("version_not_found", version_id)
        refs = {item["evidence_id"]: digest(_normalize(item, strip=EVIDENCE_IDENTITIES)) for item in version["evidence"]}
        refs.update({item["id"]: digest(_normalize(item["payload"], refs)) for item in version["materials"]})
        deps = [{"kind": item["kind"], "content": self._content(item["version_id"], seen)} for item in version["dependencies"]]
        return {**({"round_id": research_rounds.version_round(version)} if research_rounds.version_round(version) else {}), "kind": version["kind"], "payload": _normalize(version["payload"], refs, strip={"title"}),
                "evidence": sorted(set(refs[item["evidence_id"]] for item in version["evidence"])),
                "materials": sorted(refs[item["id"]] for item in version["materials"]),
                "dependencies": sorted(deps, key=digest), "requirements": [_normalize(item, refs, strip={"requirement_id", "source_ref"}) for item in version["requirements"]]}

    def family_for(self, version_id):
        if not has_table(self.conn, "policy_science_family_bindings"):
            return None
        binding = row(self.conn, "SELECT family_id FROM policy_science_family_bindings WHERE version_id=?", (version_id,))
        return binding["family_id"] if binding else None

    def bind_family(self, version_id, origin_version_id, *, reason, actor="policy"):
        self._require()
        with transaction(self.conn):
            family = self.family_for(origin_version_id)
            if not family or not self.research.get_version(version_id):
                raise FrameworkError("family_unbound", "Both scientific versions must exist and the origin must be bound")
            existing = self.family_for(version_id)
            if existing and existing != family:
                raise FrameworkError("family_conflict", "A version cannot discard its original family")
            if not existing:
                self.conn.execute("INSERT INTO policy_science_family_bindings VALUES(?,?,?,?,?)",
                                  (version_id, family, origin_version_id, actor + ": " + reason, now()))
            return family

    def _sync_family_bindings(self):
        self._require()
        if not has_table(self.conn, "research_versions"):
            return
        with transaction(self.conn):
            contract = self.research.current_contract()
            if contract:
                for question in contract["payload"]["questions"]:
                    if question["rq_id"] in contract["payload"]["scope_rq_ids"]:
                        self._problem("topic", {"criterion": "rq:" + question["rq_id"], "stage": "idea",
                                               "required_action": "investigate", "rq_id": question["rq_id"],
                                               "source_contract_version": contract["version_id"], "question": question["question"]})
            predicate, parameters = research_rounds.version_predicate(self.conn, "v")
            for item in rows(self.conn, "SELECT version_id FROM research_versions v WHERE " + predicate + " ORDER BY rowid", parameters):
                identity = item["version_id"]
                if self.family_for(identity):
                    continue
                version = self.research.get_version(identity)
                origins = [version["parent_version_id"]] if version["parent_version_id"] else [d["version_id"] for d in version["dependencies"]]
                families = {self.family_for(origin) for origin in origins} - {None}
                if len(families) > 1:
                    raise FrameworkError("family_conflict", "An exact scientific chain cannot merge unrelated families implicitly")
                if families:
                    family = next(iter(families))
                elif version["kind"] == "idea":
                    fingerprint = digest(self._content(identity))
                    old = row(self.conn, "SELECT family_id FROM policy_science_families WHERE fingerprint=?", (fingerprint,))
                    family = old["family_id"] if old else "family-" + fingerprint
                    if old is None:
                        self.conn.execute("INSERT INTO policy_science_families VALUES(?,?,?,?)", (family, identity, fingerprint, now()))
                else:
                    raise FrameworkError("family_unbound", "Stage parents must be bound before their descendants")
                self.conn.execute("INSERT INTO policy_science_family_bindings VALUES(?,?,?,?,?)",
                                  (identity, family, origins[0] if origins else None, "exact R1 ancestry", now()))

    def sync_families(self):
        self._sync_family_bindings()
        if not has_table(self.conn, "research_versions"):
            return
        # This is a derived problem index, not a scientific acceptance command.
        # Qualifying every head while holding SQLite's writer lock starves the
        # coordinator heartbeat on a large retained history. Keep the read in
        # its own snapshot; replaying the idempotent index fills any interruption.
        problems = []
        with read_scope(self.conn):
            for artifact in self.research.snapshot()["artifacts"]:
                family = self.family_for(artifact["version_id"])
                bundle_id = artifact["eligibility"].get("review_bundle_id")
                if bundle_id:
                    from ..research.reviews import evaluate_bundle
                    for criterion, finding in evaluate_bundle(self.conn, bundle_id).get("items", {}).items():
                        if not finding.get("passed", False):
                            problems.append((artifact, family, {"criterion": criterion, "stage": artifact["kind"], "required_action": "resolve"}))
        with transaction(self.conn):
            for artifact, family, descriptor in problems:
                # A concurrently superseded head is reconsidered by the next
                # sync; an older snapshot cannot create its current problem.
                if (research_rounds.belongs(self.conn, artifact) and
                        (self.research.head(artifact['artifact_id']) or {}).get('version_id') == artifact['version_id']):
                    self._problem(family, descriptor)

    def _problem(self, family, descriptor):
        descriptor = research_rounds.stamp(self.conn, descriptor)
        projection = {key: descriptor[key] for key in ("criterion", "stage", "locations", "required_action", "rq_id", "round_id") if key in descriptor}
        fingerprint = digest(_normalize(projection))
        identity = "problem-" + digest([family, fingerprint])
        self.conn.execute("INSERT OR IGNORE INTO policy_science_problems VALUES(?,?,?,?,?)",
                          (identity, family, fingerprint, canonical({**descriptor, **projection}), now()))
        return identity

    def register_problem(self, family_id, descriptor):
        self._require()
        with transaction(self.conn):
            return self._problem(family_id, descriptor)

    def _bind_observed_problem(self, identity, family, version_id):
        version = self.research.get_version(version_id) if version_id else None
        if not version:
            return False
        qualification = self.research.eligibility(version_id)
        for issue in [*qualification.get("blocking_reasons", []), *qualification.get("open_requirements", [])]:
            issue = issue if isinstance(issue, dict) else {"code": issue}
            criterion = issue.get("criterion") or issue.get("code")
            accepted = {"problem-" + digest([lineage, criterion, issue.get("requirement_id")])[:24]
                        for lineage in (family, version["lineage_id"])}
            if identity not in accepted:
                continue
            descriptor = {"criterion": criterion, "stage": version["kind"], "required_action": "resolve",
                          "requirement_id": issue.get("requirement_id")}
            # Root observations may use a shorter stable spelling; preserve that
            # reference without minting a new problem from caller prose.
            self.conn.execute("INSERT OR IGNORE INTO policy_science_problems VALUES(?,?,?,?,?)",
                (identity, family, digest(["observed", research_rounds.stamp(self.conn, descriptor)]), canonical(research_rounds.stamp(self.conn, descriptor)), now()))
            return bool(row(self.conn, "SELECT 1 FROM policy_science_problems WHERE problem_id=?", (identity,)))
        return False

    def focus(self, version_id=None, *, expected_focus_revision=None, idempotency_key=None, reason=None):
        values = self._values("policy_science_focus")
        current = values[-1] if values else {"revision": 0, "version_id": None}
        if idempotency_key is None:
            return current
        self._require()
        request = {"kind": "focus", "version_id": version_id, "expected_focus_revision": expected_focus_revision, "reason": reason}
        with transaction(self.conn):
            replay = self._replay(idempotency_key, request)
            if replay is not None:
                return replay
            current = self.focus()
            if current["revision"] != expected_focus_revision:
                raise FrameworkError("stale_snapshot", "Research focus changed")
            if version_id and not self.research.get_version(version_id):
                raise FrameworkError("version_not_found", version_id)
            if version_id and not research_rounds.belongs(self.conn, self.research.get_version(version_id)):
                raise FrameworkError("research_round_inactive", "Historical versions cannot become the new round focus")
            revision = self.conn.execute("SELECT COALESCE(MAX(revision),0)+1 FROM policy_science_focus").fetchone()[0]
            result = research_rounds.stamp(self.conn, {"revision": revision, "version_id": version_id, "reason": reason})
            self.conn.execute("INSERT INTO policy_science_focus VALUES(?,?,?,?)", (result["revision"], version_id, canonical(research_rounds.stamp(self.conn, {"reason": reason})), now()))
            return self._receipt(idempotency_key, request, result)

    def _input_snapshot(self, decision):
        identities = list(dict.fromkeys([*(decision.get("parent_versions") or []), *([decision["target_version"]] if decision.get("target_version") else [])]))
        versions = [{"version_id": identity, "content": self._content(identity),
                     "eligibility": self.research.eligibility(identity)} for identity in identities]
        evidence = []
        for identity in decision.get("evidence_refs") or []:
            key = identity.removeprefix("evidence:")
            try:
                evidence.append({"evidence_id": key, "content": _normalize(self.research._evidence(key), strip=EVIDENCE_IDENTITIES)})
            except FrameworkError:
                fact = self._fact(identity)
                if not fact and decision.get("action") in {"conclude", "request_user_input", "inspect"}:
                    fact = self._diagnostic_fact(identity)
                if not fact:
                    raise FrameworkError("evidence_reference_invalid", identity)
        known = []
        if has_table(self.conn, "evidence"):
            for item in rows(self.conn, "SELECT evidence_id FROM evidence WHERE status='admitted'"):
                fact = self._fact(item["evidence_id"])
                if fact:
                    known.append(fact["fingerprint"])
        assessments = []
        if has_table(self.conn, "jobs"):
            for job in rows(self.conn, "SELECT result FROM jobs WHERE status='done' AND result IS NOT NULL"):
                value = json.loads(job["result"])
                projected = self._assessment_content(value) if isinstance(value, dict) else None
                if projected:
                    assessments.append(digest(projected))
        experimental = []
        parameters = decision.get("parameters") or {}
        references = [parameters.get(key) for key in ("result_id", "analysis_id", "implementation_id")]
        references.extend(parameters.get("result_ids", []))
        references.extend(parameters.get("analysis_ids", []))
        if any(references):
            from ..experiments.service import ExperimentService
            experiments = ExperimentService(self.conn)
            for identity in sorted(set(filter(None, references))):
                fact = experiments.get(identity)
                if not fact:
                    raise FrameworkError("experiment_fact_missing", identity)
                experimental.append({"id": identity, "content_hash": digest(fact)})
        return {"versions": versions, "evidence": evidence, "known_evidence_fingerprints": sorted(set(known)),
                "known_assessment_fingerprints": sorted(set(assessments)), "experimental_facts": experimental}

    def _assessment_content(self, value):
        binding, items = value.get("binding"), value.get("assessments")
        if not isinstance(binding, dict) or not isinstance(items, list) or not items:
            return None
        if not binding.get("contract_version") or not isinstance(binding.get("evidence"), dict):
            return None
        try:
            contract = self.research._contract(binding["contract_version"])
            evidence = {identity: self.research._evidence(identity) for identity in binding["evidence"]}
            if any(digest(evidence[identity]) != bound for identity, bound in binding["evidence"].items()):
                return None
            projected = []
            for item in items:
                problem = row(self.conn, "SELECT fingerprint FROM policy_science_problems WHERE problem_id=?", (item.get("problem_id"),))
                refs = item.get("evidence_refs") or []
                if not problem or not refs or not set(refs) <= set(evidence) or item.get("verdict") not in {"supports", "contradicts", "mixed", "insufficient"}:
                    return None
                projected.append({"problem": problem["fingerprint"], "verdict": item["verdict"],
                    "evidence": sorted({digest(_normalize(evidence[identity], strip=EVIDENCE_IDENTITIES)) for identity in refs}),
                    "limitations": sorted(set(item.get("limitations") or []))})
            # Free review prose is not new scientific material. Changes to
            # relations/limitations still need independent scientific checking.
            return {"contract": contract["content_hash"], "relationships": sorted(projected, key=digest)}
        except (FrameworkError, TypeError, KeyError):
            return None

    def admit(self, decision, job_id):
        self._require()
        decision = _plain(decision)
        explicit_step = decision.pop("step_id", None)
        with transaction(self.conn), read_scope(self.conn, stable_transaction=True):
            existing = row(self.conn, "SELECT data_json FROM policy_science_admissions WHERE job_id=?", (job_id,))
            if existing:
                saved = json.loads(existing["data_json"])
                if saved["decision"] != decision:
                    raise FrameworkError("idempotency_conflict", "The action job already owns a different scientific decision")
                return saved
            from .research_tree import check_action
            check_action(self.conn, decision)
            action = decision.get("action")
            mandate = ({"mandate_version": None, "allowed_actions": ["inspect", "request_user_input"], "allowed_artifact_kinds": [],
                        "candidate_max": 3, "scientific_caps": {}} if action in {"inspect", "request_user_input"} and self.mandate() is None
                       else self._mandate(decision.get("mandate_version")))
            if action not in mandate["allowed_actions"] or (decision.get("artifact_kind") and decision["artifact_kind"] not in mandate["allowed_artifact_kinds"]):
                raise FrameworkError("action_not_authorized", "The research mandate does not authorize this action")
            target_version = self.research.get_version(decision.get("target_version"))
            if (action in {"review_version", "review_result", "handoff_writing"} and target_version and
                    target_version["kind"] not in mandate["allowed_artifact_kinds"]):
                raise FrameworkError("action_not_authorized", "The mandate does not authorize this target stage")
            if action in EXPERIMENT_ACTIONS and "experiment_plan" not in mandate["allowed_artifact_kinds"]:
                raise FrameworkError("action_not_authorized", "Experimental actions require explicit Plan authorization")
            job = row(self.conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,))
            if not job:
                raise FrameworkError("execution_job_missing", job_id)
            require_research_job(self.conn, job_id, publish=True)
            from ..research.policy import active_policy, is_light
            light = is_light(decision.get("review_policy_version"))
            if light:
                action_payload = json.loads(job.get("payload") or "{}")
                original = row(self.conn, "SELECT decision_json,action_job_id FROM policy_steps WHERE step_id=?",
                               (explicit_step or action_payload.get("step_id"),))
                if (decision["review_policy_version"] != active_policy(self.conn) or not original
                        or original["action_job_id"] != job_id or json.loads(original["decision_json"]) != decision
                        or action_payload.get("decision") != decision):
                    raise FrameworkError("decision_mismatch", "Lightweight work needs its actual frozen Policy action")
            target = decision.get("target_version")
            family = decision.get("family_id") or (self.family_for(target) if target else None)
            if family and not row(self.conn, "SELECT 1 FROM policy_science_families WHERE family_id=?", (family,)):
                head = self.research.head(family)
                mapped = self.family_for(head['version_id']) if head and research_rounds.belongs(self.conn, head) else None
                family = mapped or family
            parent_families = {self.family_for(v) for v in decision.get("parent_versions") or []} - {None}
            if action in {"review_portfolio", "compare_candidates"}:
                # A portfolio intentionally spans the independently reviewed
                # Idea families. It is an evaluation over those routes, not a
                # new scientific family or a merge of their ancestry.
                family, parent_families = "topic", set()
            if (not family and not target and not decision.get("parent_versions")
                    and action in {"seek_evidence", "admit_evidence", "assess_evidence"}):
                # Evidence offers have no artifact target. Their selected
                # current-round problems still retain exact candidate ancestry.
                selected = set(decision.get("problem_ids") or [])
                problem_families = {p["family_id"] for p in self._values("policy_science_problems")
                                    if p["problem_id"] in selected} - {"topic"}
                if len(problem_families) > 1:
                    raise FrameworkError("family_conflict", "Select problems from one candidate family for this evidence action")
                if problem_families:
                    family = next(iter(problem_families))
            if (action == "author_artifact" and decision.get("artifact_kind") == "idea" and not target
                    and not parent_families and family not in {None, "topic"}):
                raise FrameworkError("family_unbound", "A new Idea cannot claim a family without an exact originating fork")
            if family and (parent_families - {family} or target and self.family_for(target) != family):
                raise FrameworkError("family_conflict", "The decision cannot change its scientific ancestry")
            family = family or (next(iter(parent_families)) if len(parent_families) == 1 else "topic")
            if family != "topic" and not row(self.conn, "SELECT 1 FROM policy_science_families WHERE family_id=?", (family,)):
                raise FrameworkError("family_unbound", family)
            active_candidates = self._active_candidates()
            candidate = self._idea_candidate(target) if target else next(
                (self._idea_candidate(v) for v in decision.get("parent_versions") or []), None)
            fork = bool((decision.get("parameters") or {}).get("fork"))
            creates_candidate = action == "author_artifact" and decision.get("artifact_kind") == "idea" and (not target or fork)
            reopens_candidate = bool(candidate and candidate not in active_candidates and
                                     action in SCIENTIFIC_ACTIONS | {"select_candidate"})
            if (creates_candidate or reopens_candidate) and len(active_candidates) >= mandate["candidate_max"]:
                raise FrameworkError("candidate_capacity", "The simultaneous active Idea candidate limit is full")
            activation = None
            if reopens_candidate:
                step = explicit_step or json.loads(job.get("payload") or "{}").get("step_id")
                audit = self._audit_job(step)
                reason = decision.get("proposed_change") or (decision.get("parameters") or {}).get("reopen_reason")
                if (not reason or not light and (not audit or audit["result"].get("verdict") != "approve"
                        or json.loads(audit.get("payload") or "{}").get("decision") != decision)):
                    raise FrameworkError("candidate_reactivation_unverified", "Reopening requires its exact action and recorded substantive reason")
                origin = ({"policy_step_id": step, "authorization": "policy_program_checked", "decision_sha256": digest(decision)}
                          if light else {"audit_job_id": audit["job_id"]})
                activation = {"artifact_id": candidate, **origin, "reason": reason,
                              "abandonment_ids": [c["conclusion_id"] for c in self._candidate_abandonments(candidate)]}
            snapshot = self._input_snapshot(decision)
            source_refs = {item["evidence_id"]: digest(item["content"]) for item in snapshot["evidence"]}
            for item in snapshot["versions"]:
                source_refs.update({e["evidence_id"]: digest(_normalize(e, strip=EVIDENCE_IDENTITIES))
                                    for e in self.research.get_version(item["version_id"])["evidence"]})
            strategy = _normalize(decision.get("strategy") or {"kind": action, "mechanism": decision.get("proposed_change") or action},
                                  source_refs, strip={"name", "label", "title", "id", "strategy_id", "evidence_basis", "changes", "evidence_ids"})
            strategy["evidence_basis"] = sorted(set(source_refs.values()))
            strategy["research_goal"] = (self.research.current_contract() or {}).get("content_hash")
            problems = sorted(set(decision.get("problem_ids") or []))
            from .problem_scope import problem_scope
            bindings = ({item["version_id"]: item["family_id"] for item in rows(
                self.conn, "SELECT version_id,family_id FROM policy_science_family_bindings")}
                if has_table(self.conn, "policy_science_family_bindings") else {})
            families = {}
            for version_id, family_id in bindings.items():
                families.setdefault(family_id, []).append(version_id)
            observed_problems = ([{"problem_id": item["problem_id"], "family_id": item["family_id"]} for item in rows(
                self.conn, "SELECT problem_id,family_id FROM policy_science_problems")]
                if has_table(self.conn, "policy_science_problems") else [])
            scope_view = {
                "problems": observed_problems,
                "families": [{"family_id": key, "version_ids": sorted(value)} for key, value in families.items()],
                "family_id": family,
                "research_tree": {"active_version_ids": sorted(active_candidates)},
            }
            allowed = problem_scope(action, target, scope_view, creates_candidate=creates_candidate)
            outside = [identity for identity in problems if identity not in allowed]
            if outside and action in {"seek_evidence", "admit_evidence", "assess_evidence", "organize_evidence"}:
                # Evidence work is the one place where an out-of-scope problem
                # is a scientific ancestry error, not an administrative typo.
                raise FrameworkError("problem_unbound", outside[0])
            problems = [identity for identity in problems if identity in allowed]
            if not problems and action in SCIENTIFIC_ACTIONS:
                problems = [self._problem(family, {"criterion": "research_design", "stage": decision.get("artifact_kind") or "evidence", "required_action": action})]
            window_id = None
            if action in SCIENTIFIC_ACTIONS:
                window_id = "strategy-" + digest([family, problems, strategy])
                closed_routes = [w for w in self._values("policy_science_windows") if w["family_id"] == family
                                 and set(w["problem_ids"]) & set(problems) and w["window_id"] != window_id
                                 and self._window_progress(w["window_id"])["closed"]]
                if any(w["strategy_hash"] == digest(strategy) for w in closed_routes):
                    raise FrameworkError("strategy_stagnant", "Adding problems or labels cannot reopen the same closed route")
                if closed_routes:
                    step = explicit_step or json.loads(job.get("payload") or "{}").get("step_id")
                    audit = self._audit_job(step)
                    if (not decision.get("proposed_change") or not light and
                            (not audit or audit["result"].get("verdict") != "approve")):
                        raise FrameworkError("strategy_change_unverified", "Changing a closed route requires an explicit substantive distinction under its frozen policy")
                self.conn.execute("INSERT OR IGNORE INTO policy_science_windows VALUES(?,?,?,?,?,?)", (window_id, family,
                    digest(problems), digest(strategy), canonical(research_rounds.stamp(self.conn, {"problem_ids": problems, "strategy": strategy})), now()))
                if self._window_progress(window_id)["closed"]:
                    raise FrameworkError("strategy_stagnant", "This problem/strategy route exhausted its verified no-progress window")
            substantive = {"action": action, "kind": decision.get("artifact_kind"),
                "originals": [v["content"] for v in snapshot["versions"]], "evidence": [e["content"] for e in snapshot["evidence"]],
                "problems": problems, "strategy": strategy,
                "proposed_change": decision.get("proposed_change"),
                "strategy_changes": _normalize((decision.get("strategy") or {}).get("changes"), source_refs)}
            if research_rounds.active_id(self.conn):
                substantive['round_id'] = research_rounds.active_id(self.conn)
            parameters = decision.get("parameters") or {}
            if action == 'organize_evidence':
                if parameters.get('core_operation') == 'process_core_sources':
                    from .topic_core import approved_sources
                    accepted = approved_sources(self.conn, round_id=parameters.get('round_id'))
                    substantive['work_input'] = ({'kind':'process_core_sources','round_id':parameters.get('round_id'),
                        'record_id':accepted['record_id'],'review_id':accepted['review']['record_id'],
                        'candidate_ids':[item['candidate_id'] for item in accepted['result']['items']
                                         if item['role']=='core']} if accepted else None)
                else:
                    from .topic_core import action_packet
                    packet = action_packet(self.conn,parameters.get('core_operation'),parameters.get('core_target'))
                    substantive['work_input'] = {key:packet.get(key) for key in ('kind','round_id','core_set_id','target_sha256','packet_sha256')}
            if snapshot["experimental_facts"]:
                substantive["experimental_facts"] = [value["content_hash"] for value in snapshot["experimental_facts"]]
            if action == "seek_evidence":
                if parameters.get('members'):
                    substantive['work_input'] = {'members': sorted([
                        {'evidence_target': {key:item['evidence_target'][key] for key in
                            ('atom_id','atom_sha256','need_id','requested_need')},
                         'queries': sorted({' '.join(query.split()) for query in item['queries']}),
                         'max_results': item.get('max_results', 4)} for item in parameters['members']],
                        key=lambda item: item['evidence_target']['atom_id'])}
                else:
                    queries = parameters.get("queries") or ([decision["target"]] if decision.get("target") else [])
                    substantive["work_input"] = {"queries": sorted({" ".join(query.split()) for query in queries}),
                                                 "max_results": parameters.get("max_results", 4)}
                    if parameters.get("evidence_target"):
                        target = parameters["evidence_target"]
                        substantive["work_input"]["evidence_target"] = {key: target[key] for key in
                            ("atom_id", "atom_sha256", "need_id", "requested_need")}
            elif action == "admit_evidence":
                identity = decision.get("target") or parameters.get("hit_id")
                hit = row(self.conn, "SELECT * FROM scout_hits WHERE hit_id=?", (identity,)) if identity and has_table(self.conn, "scout_hits") else None
                substantive["work_input"] = ({key: hit.get(key) for key in ("source", "external_id", "url", "doi", "arxiv_id")} if hit
                                               else {"kind": parameters.get("source"), "identity": identity})
                if parameters.get("source") == "uploads":
                    from .materials import select_upload
                    selected = select_upload(self.conn, decision)
                    substantive["work_input"] = {"source": "uploads", "document_sha256": selected["document_sha256"]}
                elif hit:
                    from .source_reading import source_retry_basis
                    retry_basis = source_retry_basis(self.conn, identity)
                    if retry_basis is not None:
                        substantive["work_input"]["public_source_retry"] = retry_basis
            elif action in {"review_version", "review_result"} and target:
                substantive["work_input"] = self.research.review_binding(target)
            elif action == "execute_experiment":
                # New implementation IDs or renamed jobs cannot reset a scientific experiment.
                substantive["work_input"] = {"plan_versions": [v["content"] for v in snapshot["versions"]
                                                                  if v["content"]["kind"] == "experiment_plan"]}
            elif action == "author_artifact" and not snapshot["versions"]:
                substantive["proposed_design"] = {"change": decision.get("proposed_change"),
                    "motivation": _normalize(parameters.get("motivation", {}), strip={"title", "name", "label"})}
            fingerprint = digest(substantive if action in SCIENTIFIC_ACTIONS else {"job_id": job_id, "decision": decision})
            if row(self.conn, "SELECT 1 FROM policy_science_admissions WHERE family_id=? AND fingerprint=?", (family, fingerprint)):
                raise FrameworkError("revision_no_progress", "The same science, evidence, problem and strategy already own this action")
            caps = mandate["scientific_caps"]
            cap = caps.get(family, caps.get("topic")) if action == "author_artifact" else caps.get(action)
            assigned = {outcome["admission_id"]: outcome["family_id"] for outcome in self._values("policy_science_outcomes")}
            used = sum(a["decision"]["action"] == action and (family not in caps or assigned.get(a["admission_id"], a["family_id"]) == family)
                       for a in self._values("policy_science_admissions"))
            if action in SCIENTIFIC_ACTIONS and cap is not None and used >= cap:
                raise FrameworkError("scientific_cap_exhausted", "A new run does not extend an explicitly authorized scientific cap")
            payload = json.loads(job.get("payload") or "{}")
            step_id = explicit_step or payload.get("step_id") or job_id
            result = {"admission_id": "sadm-" + digest([job_id, decision]), "job_id": job_id, "step_id": step_id,
                      "mandate_version": mandate["mandate_version"], "family_id": family, "problem_ids": problems,
                      "strategy_window_id": window_id, "fingerprint": fingerprint, "decision": decision, "input_snapshot": snapshot,
                      "candidate_activation": activation}
            result = research_rounds.stamp(self.conn, result)
            self.conn.execute("INSERT INTO policy_science_admissions VALUES(?,?,?,?,?,?,?,?)", (result["admission_id"], job_id,
                step_id, family, window_id, fingerprint, canonical(result), now()))
            return result

    def _fact(self, reference):
        identity = reference.split(":", 1)[1] if ":" in reference and reference.split(":", 1)[0] in {"version", "evidence", "review", "job"} else reference
        version = self.research.get_version(identity)
        if version:
            return {"kind": "version", "id": identity, "fingerprint": digest(self._content(identity))}
        if has_table(self.conn, "evidence") and row(self.conn, "SELECT 1 FROM evidence WHERE evidence_id=?", (identity,)):
            try:
                return {"kind": "evidence", "id": identity, "fingerprint": digest(_normalize(self.research._evidence(identity), strip=EVIDENCE_IDENTITIES))}
            except FrameworkError:
                return None
        if has_table(self.conn, "research_review_bundles") and row(self.conn, "SELECT 1 FROM research_review_bundles WHERE bundle_id=?", (identity,)):
            from ..research.reviews import evaluate_bundle
            value = evaluate_bundle(self.conn, identity)
            if value["status"] not in {"pending", "unavailable"}:
                return {"kind": "review", "id": identity, "fingerprint": digest(value)}
        if has_table(self.conn, "jobs"):
            job = row(self.conn, "SELECT status,result FROM jobs WHERE job_id=?", (identity,))
            if job and job["status"] == "done" and job["result"]:
                return {"kind": "job", "id": identity, "fingerprint": digest(json.loads(job["result"]))}
        from ..experiments.service import ExperimentService
        from .experiment_actions import stored_fact
        experimental = stored_fact(ExperimentService(self.conn), identity)
        if experimental:
            return {"kind": "experiment_fact", "id": identity, "fingerprint": digest(experimental)}
        return None

    def _diagnostic_fact(self, reference):
        identity = reference.split(":", 1)[1] if reference.startswith(("job:", "operation:", "source:")) else reference
        for table, key, kind in (("jobs", "job_id", "job"), ("execution_operations", "operation_id", "operation"),
                                 ("papers", "paper_id", "source"), ("scout_hits", "hit_id", "search_metadata"),
                                 ("policy_science_outcomes", "step_id", "research_action_outcome")):
            item = row(self.conn, f"SELECT * FROM {table} WHERE {key}=?", (identity,)) if has_table(self.conn, table) else None
            if item:
                return {"kind": kind, "id": identity, "fingerprint": digest(item),
                        "observed_status": item.get("status", item.get("phase")), "role": "diagnostic_reference"}
        return None

    def _idea_candidate(self, version_id, seen=None):
        seen = set() if seen is None else seen
        if not version_id or version_id in seen:
            return None
        seen.add(version_id)
        version = self.research.get_version(version_id)
        if not version:
            return None
        if version["kind"] == "idea":
            return version["artifact_id"]
        candidates = {self._idea_candidate(d["version_id"], seen) for d in version["dependencies"]} - {None}
        return next(iter(candidates)) if len(candidates) == 1 else None

    def _abandonment_scope(self, conclusion):
        if conclusion.get("abandonment_scope"):
            return conclusion["abandonment_scope"]
        scope = conclusion.get("scope") if isinstance(conclusion.get("scope"), dict) else {}
        window = scope.get("strategy_window_id") or scope.get("route")
        level = scope.get("level") or ("route" if window else "candidate" if conclusion.get("version_id") else "family")
        return {"level": level, "candidate_artifact_id": self._idea_candidate(conclusion.get("version_id")),
                "family_id": conclusion.get("family_id") or self.family_for(conclusion.get("version_id")),
                "strategy_window_id": window}

    def _candidate_abandonments(self, artifact_id):
        head = self.research.head(artifact_id)
        if not head:
            return []
        first = row(self.conn, "SELECT created_at FROM research_versions WHERE artifact_id=? ORDER BY revision_number LIMIT 1", (artifact_id,))
        family = self.family_for(head["version_id"])
        origins, seen, pending = [], set(), [head["version_id"]]
        while pending:
            identity = pending.pop()
            if identity in seen:
                continue
            seen.add(identity)
            version = self.research.get_version(identity)
            if version and version["kind"] == "idea":
                if version["artifact_id"] not in origins:
                    origins.append(version["artifact_id"])
                if version["parent_version_id"]:
                    pending.append(version["parent_version_id"])
            binding = row(self.conn, "SELECT origin_version_id FROM policy_science_family_bindings WHERE version_id=?", (identity,)) if has_table(self.conn, "policy_science_family_bindings") else None
            if binding and binding["origin_version_id"]:
                pending.append(binding["origin_version_id"])
        applicable = []
        for conclusion in self._values("policy_science_conclusions"):
            if conclusion["status"] != "direction_abandoned":
                continue
            scope = self._abandonment_scope(conclusion)
            if scope["level"] == "family" and scope["family_id"] == family:
                applicable.append(conclusion)
            elif scope["level"] == "candidate":
                bound_source = scope.get("candidate_version_id")
                if not bound_source and scope["candidate_artifact_id"]:
                    saved = row(self.conn, "SELECT version_id FROM research_versions WHERE artifact_id=? AND created_at<=? ORDER BY revision_number DESC LIMIT 1",
                                (scope["candidate_artifact_id"], conclusion["created_at"]))
                    bound_source = saved["version_id"] if saved else None
                source = self.research.get_version(bound_source) if bound_source else None
                alias = bool(source and family == self.family_for(source["version_id"]) and
                             self._content(head["version_id"]) == self._content(source["version_id"]))
                inherits = first["created_at"] > conclusion["created_at"] and (scope["candidate_artifact_id"] in origins or alias)
                if inherits and scope["candidate_artifact_id"] in origins:
                    intermediates = origins[1:origins.index(scope["candidate_artifact_id"]) + 1]
                    for origin in intermediates:
                        born = row(self.conn, "SELECT created_at FROM research_versions WHERE artifact_id=? ORDER BY revision_number LIMIT 1", (origin,))
                        restored = any(o.get("candidate_activation") and o["candidate_activation"]["artifact_id"] == origin
                                       and conclusion["conclusion_id"] in o["candidate_activation"]["abandonment_ids"]
                                       and o["created_at"] <= first["created_at"] for o in self._activation_facts())
                        if (origin != scope["candidate_artifact_id"] and born["created_at"] <= conclusion["created_at"]) or restored:
                            inherits = False
                            break
                if scope["candidate_artifact_id"] == artifact_id or inherits:
                    applicable.append(conclusion)
        return applicable

    def _active_candidates(self):
        if not has_table(self.conn, "research_heads"):
            return set()
        predicate, parameters = research_rounds.version_predicate(self.conn, "v")
        candidates = rows(self.conn, "SELECT v.artifact_id FROM research_heads h JOIN research_versions v ON v.version_id=h.version_id WHERE v.kind='idea' AND " + predicate, parameters)
        outcomes = self._activation_facts()
        active = set()
        from .research_tree import in_execution
        closed = set()
        if in_execution(self.conn):
            from .research_tree import current_cursor, _branches
            cursor = current_cursor(self.conn)
            closed = {b['artifact_id'] for b in _branches(self.conn) if b['kind'] == 'idea'
                      if cursor['states'].get(b['branch_id']) in {'abandoned', 'exhausted'}}
        for item in candidates:
            identity = item["artifact_id"]
            if identity in closed:
                continue
            abandoned = {c["conclusion_id"] for c in self._candidate_abandonments(identity)}
            restored = any(o.get("candidate_activation") and o["candidate_activation"]["artifact_id"] == identity
                           and abandoned <= set(o["candidate_activation"]["abandonment_ids"])
                           for o in outcomes)
            if not abandoned or restored:
                active.add(identity)
        return active

    def _active_families(self):
        return {self.family_for(self.research.head(identity)["version_id"]) for identity in self._active_candidates()} - {None}

    def _resolved_problems(self, version, problem_ids):
        """A Gate flip is not progress; compare exact independent old/new criteria."""
        from ..research.reviews import evaluate_bundle
        previous = self.research.get_version(version["parent_version_id"]) if version["parent_version_id"] else None
        if not previous or self._content(previous["version_id"]) == self._content(version["version_id"]):
            return []
        old_bundle = next((value for value in reversed(rows(self.conn, "SELECT bundle_id,binding_json FROM research_review_bundles"))
                           if json.loads(value["binding_json"])["version_id"] == previous["version_id"]), None)
        current = self.research.eligibility(version["version_id"])
        if not old_bundle or not current.get("review_bundle_id"):
            return []
        old_items = evaluate_bundle(self.conn, old_bundle["bundle_id"]).get("items", {})
        new_items = evaluate_bundle(self.conn, current["review_bundle_id"]).get("items", {})
        resolved = []
        for identity in problem_ids:
            problem = row(self.conn, "SELECT data_json FROM policy_science_problems WHERE problem_id=?", (identity,))
            criterion = json.loads(problem["data_json"]).get("criterion") if problem else None
            if criterion in old_items and not old_items[criterion].get("passed") and new_items.get(criterion, {}).get("passed"):
                resolved.append(identity)
        return resolved

    def _atom_evidence_progress(self, job_id, target, result):
        """Use newly persisted reviewed facts, never a model's progress count alone."""
        if (result.get("protocol") != "atom-evidence/v1" or result.get("evidence_target") != target
                or not has_table(self.conn, "policy_evidence_rounds")
                or not has_table(self.conn, "policy_evidence_facts")):
            return []
        rounds = rows(self.conn, "WITH RECURSIVE descendants(job_id) AS (SELECT job_id FROM jobs WHERE job_id=? "
            "UNION SELECT j.job_id FROM jobs j JOIN descendants d ON j.parent_job_id=d.job_id) "
            "SELECT r.* FROM policy_evidence_rounds r WHERE r.need_id=? AND r.status='done' "
            "AND r.job_id IN (SELECT job_id FROM descendants)", (job_id, target["need_id"]))
        completed = [item for item in rounds if json.loads(item["result_json"] or "null") == result]
        if len(completed) != 1:
            return []
        facts = rows(self.conn, "SELECT fact_key,card_json FROM policy_evidence_facts WHERE need_id=? AND job_id=?",
                     (target["need_id"], completed[0]["job_id"]))
        fingerprints = []
        for fact in facts:
            card = json.loads(fact["card_json"])
            if (card not in result.get("cards", []) or card.get("actual_relation") not in
                    {"supports", "contradicts", "bounds", "extends"} or
                    card.get("review_verdict") not in {"accepted", "accepted_with_limits"} or
                    fact["fact_key"] != digest([card["source_identity"], card["quote"], card["actual_relation"]])):
                return []
            fingerprints.append(fact["fact_key"])
        return sorted(fingerprints) if type(result.get("new_fact_count")) is int and result["new_fact_count"] == len(facts) else []

    def record_outcome(self, step_id, decision, result):
        self._require()
        decision, result = _plain(decision), dict(result)
        decision.pop("step_id", None)
        with transaction(self.conn), read_scope(self.conn, stable_transaction=True):
            saved = row(self.conn, "SELECT data_json FROM policy_science_outcomes WHERE step_id=?", (step_id,))
            if saved:
                value = json.loads(saved["data_json"])
                if value["result"] != result:
                    raise FrameworkError("idempotency_conflict", "A recorded scientific outcome is immutable")
                return value
            # A recovered selection may have a new dispatch under the same
            # Policy step. Retain the old admission, but consume only the one
            # bound to the step's actual action job.
            active = (row(self.conn, 'SELECT action_job_id FROM policy_steps WHERE step_id=?', (step_id,))
                      if has_table(self.conn, 'policy_steps') else None)
            admission = (row(self.conn, 'SELECT * FROM policy_science_admissions WHERE step_id=? AND job_id=?',
                             (step_id, active['action_job_id'])) if active else
                         row(self.conn, 'SELECT * FROM policy_science_admissions WHERE step_id=?', (step_id,)))
            if not admission:
                raise FrameworkError("scientific_admission_missing", step_id)
            bound = json.loads(admission["data_json"])
            if bound["decision"] != decision:
                raise FrameworkError("decision_mismatch", "Outcome differs from its admitted decision")
            version_id = result.get("version_id") or (result.get("version") or {}).get("version_id") or decision.get("target_version")
            version = self.research.get_version(version_id) if version_id else None
            origin = decision.get("target_version") or next(iter(decision.get("parent_versions") or []), None)
            if version and origin and not self.family_for(version_id) and self.family_for(origin):
                self.bind_family(version_id, origin, reason="Admitted scientific revision")
            self._sync_family_bindings()
            family = self.family_for(version_id) if version else bound["family_id"]
            qualification = self.research.eligibility(version_id) if version else None
            new_content = self._content(version_id) if version else None
            originals = [item["content"] for item in bound["input_snapshot"]["versions"]]
            if version and decision["action"] in {"review_version", "review_result"} and version["parent_version_id"]:
                originals = [self._content(version["parent_version_id"])]
            evidence_before = {digest(e["content"]) for e in bound["input_snapshot"]["evidence"]}
            evidence_before.update(e for item in originals for e in item["evidence"])
            evidence_after = set(new_content["evidence"]) if new_content else set()
            if decision["action"] == "admit_evidence":
                evidence_before.update(bound["input_snapshot"].get("known_evidence_fingerprints", []))
                ids = [item["evidence_id"] for item in rows(self.conn, "SELECT evidence_id FROM evidence WHERE status='admitted'")] if has_table(self.conn, "evidence") else []
                evidence_after.update(fact["fingerprint"] for identity in ids if (fact := self._fact(identity)) and fact["kind"] == "evidence")
            action_job = row(self.conn, "SELECT status,result FROM jobs WHERE job_id=?", (bound["job_id"],))
            assessment = self._assessment_content(result) if decision["action"] == "assess_evidence" else None
            assessed = bool(assessment and digest(assessment) not in bound["input_snapshot"].get("known_assessment_fingerprints", []) and action_job
                            and action_job["status"] == "done" and json.loads(action_job["result"] or "null") == result)
            atom_target = (decision.get("parameters") or {}).get("evidence_target") if decision["action"] == "seek_evidence" else None
            atom_facts = self._atom_evidence_progress(bound["job_id"], atom_target, result) if atom_target else []
            assessed = assessed or bool(atom_facts)
            base = originals[0] if originals else None
            if decision["action"] == "author_artifact":
                base = next((item["content"] for item in bound["input_snapshot"]["versions"]
                             if item["version_id"] == decision.get("target_version")), None)
            changes = {"scientific_content_changed": bool(new_content and new_content != base),
                       "changed_paths": _changed_paths(base, new_content) if new_content and base is not None else [],
                       "change_kind": "created" if new_content and base is None else "unchanged" if new_content == base else "modified",
                       "baseline_version": decision.get("target_version") if decision["action"] == "author_artifact" else None,
                       "added_evidence_fingerprints": sorted(evidence_after - evidence_before),
                       "evidence_assessment_created": assessed, "action_job_id": bound["job_id"],
                       "new_assessment_fingerprints": atom_facts or ([digest(assessment)] if assessed else []),
                       "version_id": version_id, "dependency_versions": [d["version_id"] for d in version["dependencies"]] if version else []}
            if decision["action"] in {"prepare_resources", "implement_experiment", "verify_implementation", "analyze_result", "execute_experiment"}:
                changes["scientific_content_changed"] = False
                changes["changed_paths"] = []
                changes["experimental_fact_ids"] = {key: result[key] for key in
                    ("id", "result_id", "analysis_id", "implementation_id", "plan_version_id") if result.get(key)}
            technical = (result.get("status") in {"unknown", "waiting", "paused", "technical_pending", "unavailable", "failed", "budget_exceeded"}
                         or result.get("review_status") in {"pending", "unavailable"} or bool(result.get("error"))
                         or bool(atom_target and (result.get("acquisition_failures") or result.get("search_failures"))))
            activation = bound.get("candidate_activation")
            activated_candidate = self._idea_candidate(version_id) if version else None
            activation = ({**activation, "artifact_id": activated_candidate} if activation and activated_candidate
                          and not technical and result.get("status") in {"done", "success", "pass", "eligible"} else None)
            independent = bool(qualification and qualification.get("review_ids"))
            if decision["action"] == "author_artifact" and changes["change_kind"] == "unchanged":
                independent = False  # Reusing an old opinion does not review a new scientific attempt.
            if decision["action"] in {"prepare_resources", "implement_experiment", "verify_implementation", "analyze_result", "execute_experiment"}:
                # Qualification of the parent Plan is not independent review of
                # a new implementation, calculation or empirical observation.
                independent = False
            resolved_problems = self._resolved_problems(version, bound["problem_ids"]) if independent and version else []
            resolved = bool(resolved_problems and changes["scientific_content_changed"])
            round_id = "round-" + bound["admission_id"]
            if decision["action"] in {"review_version", "review_result"}:
                author_admissions = {a["admission_id"] for a in self._values("policy_science_admissions")
                                      if a["decision"]["action"] in {"author_artifact", "synthesize_study"}}
                authored = [o for o in self._values("policy_science_outcomes") if o["admission_id"] in author_admissions
                            and o["material_changes"].get("version_id") == version_id
                            and o["execution_result"] != "technical_pending"]
                round_id = (authored[-1].get("scientific_round_id", "round-" + authored[-1]["admission_id"]) if authored
                            else "round-version-" + str(version_id))
            value = {"step_id": step_id, "admission_id": bound["admission_id"], "family_id": family,
                     "scientific_round_id": round_id,
                     "problem_ids": bound["problem_ids"], "strategy_window_id": bound["strategy_window_id"],
                     "execution_result": "technical_pending" if technical else "success" if result.get("status") in {"done", "success", "pass", "eligible"} else "partial",
                     "material_changes": changes, "research_progress": "verified" if resolved else "proposed" if (
                         changes["scientific_content_changed"] or changes["added_evidence_fingerprints"] or assessed) else "none",
                     "stage_qualification": qualification, "independently_checked": independent and not technical,
                     "candidate_activation": activation,
                     "verified_evidence": [qualification["review_bundle_id"]] if resolved else [],
                     "resolved_problem_ids": resolved_problems,
                     "result": result}
            value = research_rounds.stamp(self.conn, value)
            self.conn.execute("INSERT INTO policy_science_outcomes VALUES(?,?,?,?)", (step_id, bound["admission_id"], canonical(value), now()))
        self.sync_families()
        return value

    def _audit_job(self, step_id, explicit_job=None):
        step = row(self.conn, "SELECT * FROM policy_steps WHERE step_id=?", (step_id,)) if has_table(self.conn, "policy_steps") else None
        job_id = (step or {}).get("audit_job_id") or explicit_job
        job = row(self.conn, "SELECT * FROM jobs WHERE job_id=?", (job_id,)) if job_id else None
        if (not job or job["status"] != "done" or job["kind"] != "policy_audit"
                or json.loads(job.get("payload") or "{}").get("step_id") != step_id or not job["result"]):
            return None
        return {**job, "result": json.loads(job["result"])}

    def apply_audit(self, audit, step_id):
        self._require()
        audit = _plain(audit)
        with transaction(self.conn):
            job = self._audit_job(step_id, audit.get("audit_job_id"))
            job_id = job["job_id"] if job else None
            actual = {key: value for key, value in audit.items() if key != "audit_job_id"}
            from .review_output_recovery import effective_audit
            authorized = effective_audit(self.conn, step_id, job["result"]) if job else None
            if not job or authorized != actual:
                raise FrameworkError("audit_unbound", "Progress needs a completed independent audit job with this exact result")
            written, rejected = [], []
            for assessment in audit.get("progress_assessments", []):
                outcome_row = row(self.conn, "SELECT data_json FROM policy_science_outcomes WHERE step_id=?", (assessment.get("outcome_step_id"),))
                if not outcome_row:
                    rejected.append({"assessment": assessment, "code": "progress_outcome_missing"})
                    continue
                outcome = json.loads(outcome_row["data_json"])
                if assessment.get("problem_id") not in outcome["problem_ids"] or assessment.get("judgment") not in {"confirmed", "rejected", "undetermined"}:
                    rejected.append({"assessment": assessment, "code": "progress_assessment_invalid"})
                    continue
                admission = row(self.conn, "SELECT job_id FROM policy_science_admissions WHERE admission_id=?", (outcome["admission_id"],))
                if admission["job_id"] == job_id:
                    rejected.append({"assessment": assessment, "code": "audit_not_independent"})
                    continue
                references = assessment.get("evidence_refs") or []
                facts = [self._fact(ref) for ref in references]
                if not references or not all(facts):
                    raise FrameworkError("progress_evidence_missing", "An assessment requires independently inspectable evidence")
                qualification = outcome.get("stage_qualification") or {}
                relevant = {outcome["material_changes"].get("version_id"), qualification.get("review_bundle_id")}
                if outcome["material_changes"].get("evidence_assessment_created"):
                    relevant.add(outcome["material_changes"]["action_job_id"])
                if not any(fact["id"] in relevant or fact["fingerprint"] in outcome["material_changes"]["added_evidence_fingerprints"] for fact in facts):
                    raise FrameworkError("progress_evidence_unrelated", "Audit evidence must substantiate this exact outcome")
                progressed = assessment["judgment"] == "confirmed" and bool(outcome["material_changes"]["scientific_content_changed"] or outcome["material_changes"]["added_evidence_fingerprints"] or outcome["material_changes"].get("evidence_assessment_created"))
                value = {**assessment, "verified_progress": progressed, "facts": facts, "audit_step_id": step_id}
                existing = row(self.conn, "SELECT data_json FROM policy_science_assessments WHERE outcome_step_id=? AND problem_id=?", (outcome["step_id"], assessment["problem_id"]))
                if existing:
                    if json.loads(existing["data_json"]) != value:
                        rejected.append({"assessment": assessment, "code": "progress_assessment_conflict"})
                        continue
                    continue
                identity = "progress-" + digest([job_id, value])
                value = research_rounds.stamp(self.conn, value)
                self.conn.execute("INSERT INTO policy_science_assessments VALUES(?,?,?,?,?,?)", (identity, outcome["step_id"], job_id, assessment["problem_id"], canonical(value), now()))
                written.append(value)
            return {"audit_job_id": job_id, "assessments": written, "rejected_annotations": rejected}

    def _window_progress(self, window_id, records=None):
        values = self._values if records is None else records.__getitem__
        windows = {w["window_id"]: w for w in values("policy_science_windows")}
        window = windows.get(window_id)
        if not window:
            return {"window_id": window_id, "completed_checked_rounds": 0, "no_progress_streak": 0, "closed": False, "problems": {}}
        # Count each stable problem independently; adding another problem to a
        # decision cannot reset the existing problem/strategy route.
        from ..research.design_oversight import is_oversight
        stable = is_oversight(((self.mandate() or {}).get("idea_portfolio") or {}).get("oversight_protocol"))
        outcomes = [value for value in values("policy_science_outcomes")
                    if (windows.get(value.get("strategy_window_id")) or {}).get("family_id") == window["family_id"]
                    and (stable or (windows.get(value.get("strategy_window_id")) or {}).get("strategy_hash") == window["strategy_hash"])]
        assessments = values("policy_science_assessments")
        limit = (self.mandate() or {}).get("stagnation_limit", 5) if records is None else records["stagnation_limit"]
        from ..research.reviews import evaluate_bundle
        eval_cache = {}
        changed_rounds = ({o.get("scientific_round_id", "round-" + o["admission_id"])
                           for o in values("policy_science_outcomes")
                           if (o.get("material_changes") or {}).get("scientific_content_changed")}
                          if records is None and hasattr(self, "conn") else set())
        problems = {}
        for problem in window["problem_ids"]:
            problem_row = (row(self.conn, "SELECT data_json FROM policy_science_problems WHERE problem_id=?", (problem,))
                           if records is None and hasattr(self, "conn") and has_table(self.conn, "policy_science_problems") else None)
            pdata = json.loads(problem_row["data_json"]) if problem_row else {}
            criterion = pdata.get("criterion")
            rounds = {}
            for outcome in outcomes:
                if problem not in outcome["problem_ids"] or outcome["execution_result"] == "technical_pending":
                    continue
                audit = [a for a in assessments if a["outcome_step_id"] == outcome["step_id"] and a["problem_id"] == problem]
                if not outcome["independently_checked"] and not audit:
                    continue
                identity = outcome.get("scientific_round_id", "round-" + outcome["admission_id"])
                verified = problem in outcome.get("resolved_problem_ids", []) or any(a["verified_progress"] for a in audit)
                if not verified and not audit and criterion and records is None and hasattr(self, "conn"):
                    bundle_id = (outcome.get("stage_qualification") or {}).get("review_bundle_id")
                    if bundle_id:
                        if bundle_id not in eval_cache:
                            eval_cache[bundle_id] = evaluate_bundle(self.conn, bundle_id).get("items", {})
                        eval_items = eval_cache[bundle_id]
                        if criterion in eval_items:
                            if eval_items[criterion].get("passed"):
                                if identity in changed_rounds:
                                    verified = True
                                else:
                                    continue
                        elif criterion == "research_design" and pdata.get("required_action") == "seek_evidence":
                            continue
                rounds[identity] = rounds.get(identity, False) or verified
            streak = 0
            for verified in rounds.values():
                streak = 0 if verified else streak + 1
            problems[problem] = {"completed_checked_rounds": len(rounds), "no_progress_streak": streak, "closed": streak >= limit,
                                 "scientific_round_ids": list(rounds)}
        abandoned = [c["conclusion_id"] for c in values("policy_science_conclusions")
                     if c["status"] == "direction_abandoned" and self._abandonment_scope(c)["level"] == "route"
                     and self._abandonment_scope(c)["strategy_window_id"] == window_id]
        return {"window_id": window_id, "completed_checked_rounds": max((p["completed_checked_rounds"] for p in problems.values()), default=0),
                "no_progress_streak": max((p["no_progress_streak"] for p in problems.values()), default=0),
                "closed": bool(abandoned) or any(p["closed"] for p in problems.values()), "problems": problems,
                "abandonment_ids": abandoned}

    @memoized_read
    def progress(self, family_id=None):
        from copy import deepcopy
        admissions = self._values("policy_science_admissions")
        outcomes = self._values("policy_science_outcomes")
        raw_outcomes = deepcopy(outcomes)
        by_admission = {a["admission_id"]: a for a in admissions}
        for outcome in outcomes:
            bound = by_admission.get(outcome["admission_id"], {})
            decision = bound.get("decision", {})
            if decision.get("action") != "author_artifact":
                continue
            base = next((v["content"] for v in bound["input_snapshot"]["versions"]
                         if v["version_id"] == decision.get("target_version")), None)
            identity = outcome["material_changes"].get("version_id")
            content = self._content(identity) if identity else None
            if content is not None:
                previous = outcome["material_changes"]
                outcome["material_changes"] = {**previous, "scientific_content_changed": content != base,
                    "changed_paths": _changed_paths(base, content) if base is not None else [],
                    "change_kind": "created" if base is None else "unchanged" if content == base else "modified",
                    "baseline_version": decision.get("target_version"), "projection_version": "target-diff/v1"}
                if previous.get("changed_paths") != outcome["material_changes"]["changed_paths"]:
                    outcome["material_changes"]["historical_diff_corrected"] = True
        assessments = self._values("policy_science_assessments")
        outcomes = [{**outcome, "progress_assessments": [a for a in assessments if a["outcome_step_id"] == outcome["step_id"]],
                     "effective_research_progress": "verified" if any(a["outcome_step_id"] == outcome["step_id"] and a["verified_progress"] for a in assessments)
                     else outcome["research_progress"]} for outcome in outcomes]
        assigned = {outcome["admission_id"]: outcome["family_id"] for outcome in outcomes}
        admissions = [{**admission, "effective_family_id": assigned.get(admission["admission_id"], admission["family_id"])} for admission in admissions]
        windows = self._values("policy_science_windows")
        window_records = {"policy_science_windows": windows, "policy_science_outcomes": raw_outcomes,
            "policy_science_assessments": assessments, "policy_science_conclusions": self._values("policy_science_conclusions"),
            "stagnation_limit": (self.mandate() or {}).get("stagnation_limit", 5)}
        if family_id:
            admissions = [a for a in admissions if a["effective_family_id"] == family_id]
            outcomes = [a for a in outcomes if a["family_id"] == family_id]
            windows = [w for w in windows if w["family_id"] == family_id]
        kinds = sorted({a["decision"]["action"] for a in admissions})
        version_ids = [item["version_id"] for item in rows(self.conn, "SELECT version_id,family_id FROM policy_science_family_bindings")
                       if family_id is None or item["family_id"] == family_id] if has_table(self.conn, "policy_science_family_bindings") else []
        versions = [self.research.get_version(identity) for identity in version_ids]
        manual = [v for v in versions if v["provenance"]["execution_context"]["source"] == "human"]
        authors = {a["admission_id"] for a in admissions if a["decision"]["action"] == "author_artifact"}
        created = {outcome["material_changes"].get("version_id") for outcome in outcomes if outcome["admission_id"] in authors}
        historical = any(v["version_id"] not in created and v not in manual for v in versions)
        return {"family_id": family_id, "admissions": admissions, "outcomes": outcomes,
                "auto_revision_count": sum(a["decision"]["action"] == "author_artifact" for a in admissions),
                "counts_by_action": {kind: sum(a["decision"]["action"] == kind for a in admissions) for kind in kinds},
                "manual_version_count": len(manual), "historical_admission_count": None if historical else 0,
                "accounting": self._accounting(admissions),
                "strategy_windows": [{**window, **self._window_progress(window["window_id"], window_records)} for window in windows],
                "historical_accounting": "partial_legacy_unbound" if historical else "bound" if has_table(self.conn, "policy_science_admissions") else "legacy_unbound"}

    def _accounting(self, admissions):
        from ..execution.service import RuntimeService
        topic = RuntimeService(self.conn).budget()
        jobs = []
        if has_table(self.conn, "jobs"):
            columns = {item[1] for item in self.conn.execute('PRAGMA table_info(jobs)')}
            parent = "NULLIF(parent_job_id,'')" if 'parent_job_id' in columns else 'NULL'
            jobs = rows(self.conn, "SELECT job_id,COALESCE(" + parent +
                ",json_extract(COALESCE(NULLIF(payload,''),'{}'),'$.parent_job_id')) AS parent_job_id FROM jobs")
        owned = {item["job_id"] for item in admissions}
        changed = True
        while changed:
            changed = False
            for job in jobs:
                parent = job["parent_job_id"]
                if parent in owned and job["job_id"] not in owned:
                    owned.add(job["job_id"])
                    changed = True
        attempts = [a for a in rows(self.conn, "SELECT job_id,cost_microusd,held_microusd,transport_status,billing_status FROM execution_attempts") if a["job_id"] in owned] if has_table(self.conn, "execution_attempts") else []
        operation_ids = {a["operation_id"] for a in rows(self.conn, "SELECT operation_id FROM execution_operations")} if has_table(self.conn, "execution_operations") else set()
        legacy = [c for c in rows(self.conn, "SELECT call_id,job_id,cost_microusd,held_microusd,phase FROM calls") if c["job_id"] in owned and c["call_id"] not in operation_ids] if has_table(self.conn, "calls") else []
        settled = sum(a["cost_microusd"] for a in [*attempts, *legacy])
        held = sum(a["held_microusd"] for a in [*attempts, *legacy])
        unknown = sum(a["held_microusd"] for a in attempts if a["transport_status"] == "outcome_unknown" or a["billing_status"] == "billing_unknown")
        unknown += sum(c["held_microusd"] for c in legacy if c["phase"] in {"unknown", "dispatching", "received_raw"})
        return {"settled_cost_microusd": settled, "outstanding_hold_microusd": held,
                "unknown_hold_microusd": unknown, "inflight_hold_microusd": held - unknown,
                "attempt_count": len(attempts), "legacy_call_count": len(legacy),
                "shared_or_other_settled_microusd": topic["settled_cost_microusd"] - settled,
                "shared_or_other_hold_microusd": topic["outstanding_hold_microusd"] - held,
                "authority": "execution_ledger"}

    def request_user_input(self, request):
        self._require()
        request = research_rounds.stamp(self.conn, UserResearchRequest.model_validate(_plain(request)).model_dump(mode="json"))
        with transaction(self.conn):
            replay = self._replay(request["idempotency_key"], request)
            if replay is not None:
                return replay
            if self.mandate() is not None or request["expected_mandate_version"] is not None:
                self._mandate(request["expected_mandate_version"], require_active=False)
            for prior in rows(self.conn, "SELECT request_id,data_json FROM policy_science_requests ORDER BY rowid"):
                value = json.loads(prior["data_json"])
                if research_rounds.active_id(self.conn) is not None and value.get("round_id") != research_rounds.active_id(self.conn):
                    continue
                answered = row(self.conn, "SELECT 1 FROM policy_science_responses WHERE request_id=?", (prior["request_id"],))
                bound = (value.get("task_id") == request.get("task_id")
                         and value.get("plan_version_id") == request.get("plan_version_id")
                         and value.get("requirements", []) == request.get("requirements", []))
                if (not answered and bound and value.get("status") == request["status"]
                        and value.get("question") == request["question"]
                        and list(value.get("options") or []) == list(request["options"])):
                    return {**value, "request_id": prior["request_id"], "answered": False, "already_pending": True}
            identity = "question-" + digest(request)
            value = {**request, "request_id": identity, "answered": False}
            self.conn.execute("INSERT INTO policy_science_requests VALUES(?,?,?)", (identity, canonical(request), now()))
            return self._receipt(request["idempotency_key"], request, value)

    def respond(self, request_id, *, expected_mandate_version, idempotency_key, answer, actor="user"):
        self._require()
        command = {"request_id": request_id, "expected_mandate_version": expected_mandate_version, "answer": answer, "actor": actor}
        with transaction(self.conn):
            replay = self._replay(idempotency_key, command)
            if replay is not None:
                return replay
            mandate = self._mandate(expected_mandate_version, require_active=False) if self.mandate() is not None else None
            request = row(self.conn, "SELECT data_json FROM policy_science_requests WHERE request_id=?", (request_id,))
            if not request or row(self.conn, "SELECT 1 FROM policy_science_responses WHERE request_id=?", (request_id,)):
                raise FrameworkError("request_not_pending", request_id)
            from .user_wait import require_answerable
            require_answerable(self.conn, json.loads(request["data_json"]))
            if json.loads(request["data_json"])["expected_mandate_version"] != expected_mandate_version:
                raise FrameworkError("stale_snapshot", "The pending request belongs to an earlier mandate")
            changes = answer.get("mandate_changes", {}) if isinstance(answer, dict) else {}
            if changes:
                if mandate is None:
                    raise FrameworkError("mandate_contract_missing", "A resource answer cannot invent scientific authorization")
                policy = MandatePolicy.model_validate({key: mandate[key] for key in MandatePolicy.model_fields if key in mandate}).model_dump(mode="json")
                policy = MandatePolicy.model_validate({**policy, **changes}).model_dump(mode="json")
                mandate = self._save_mandate({**policy, "topic_contract_version": mandate["topic_contract_version"]}, expected_mandate_version)
            identity = "answer-" + digest(command)
            value = {**command, "response_id": identity, "mandate_version": (mandate or {}).get("mandate_version"), "budget_granted": False}
            value = research_rounds.stamp(self.conn, value)
            self.conn.execute("INSERT INTO policy_science_responses VALUES(?,?,?,?)", (identity, request_id, canonical(value), now()))
            return self._receipt(idempotency_key, command, value)

    def conclude(self, report, *, job_id=None):
        self._require()
        report = ResearchConclusion.model_validate(_plain(report)).model_dump(mode="json")
        with transaction(self.conn), read_scope(self.conn, stable_transaction=True):
            replay = self._replay(report["idempotency_key"], report)
            if replay is not None:
                return replay
            from . import research_tree as tree
            if tree.in_execution(self.conn) and tree.view(self.conn).get('pending_repair'):
                raise FrameworkError('research_tree_repair_required', 'Repair the exact invalidated path before publishing a conclusion')
            if job_id:
                from .science_models import conclusion_field_errors
                errors = conclusion_field_errors(report["status"], report["scope"], report["alternatives"])
                if errors:
                    raise FrameworkError("conclusion_fields_invalid", "; ".join(errors))
            if self.mandate() is not None or report["status"] in {"design_ready", "proposal_reviewed"}:
                self._mandate(report["mandate_version"])
            from .conclusions import report_audit
            audit_conditions = report_audit(self.conn, report, job_id=job_id)
            from .run_requirements import completion
            run_requirements = completion(self.conn, self.mandate(), dispositions=report["search_dispositions"], job_id=job_id)
            if report["status"] in {"design_ready", "proposal_reviewed", "plan_reviewed", "preparation_ready", "inconclusive"} and not run_requirements["completed"]:
                raise FrameworkError("run_requirements_incomplete", "The required supplementary search and verified result disposition are incomplete")
            reference_bindings = []
            for reference in report["evidence_refs"]:
                fact = self._fact(reference) or self._diagnostic_fact(reference)
                if fact is None:
                    raise FrameworkError("conclusion_evidence_missing", "The conclusion cites an unavailable stored reference: " + reference)
                reference_bindings.append({"reference": reference, **fact})
            abandonment = None
            if report["status"] == "direction_abandoned":
                abandonment = self._abandonment_scope(report)
                level, family = abandonment["level"], abandonment["family_id"]
                if level == "candidate":
                    candidate = abandonment["candidate_artifact_id"]
                    if not candidate:
                        raise FrameworkError("abandonment_scope_invalid", "Candidate abandonment requires an exact Idea or its stage descendant")
                    actual_family = self.family_for(self.research.head(candidate)["version_id"])
                    if family and family != actual_family:
                        raise FrameworkError("family_conflict", "The abandoned candidate belongs to another family")
                    abandonment["family_id"] = actual_family
                    abandonment["candidate_version_id"] = self.research.head(candidate)["version_id"]
                elif level == "family":
                    if not family or not row(self.conn, "SELECT 1 FROM policy_science_families WHERE family_id=?", (family,)):
                        raise FrameworkError("abandonment_scope_invalid", "Family abandonment requires an explicit existing family")
                elif level == "route":
                    window = next((w for w in self._values("policy_science_windows")
                                   if w["window_id"] == abandonment["strategy_window_id"]), None)
                    if not window or family and window["family_id"] != family:
                        raise FrameworkError("abandonment_scope_invalid", "Route abandonment requires an exact bound strategy window")
                    abandonment["family_id"] = window["family_id"]
                else:
                    raise FrameworkError("abandonment_scope_invalid", "Abandonment scope must be candidate, family or route")
            qualification = None
            if report["status"] == "preparation_ready":
                from ..experiments.service import ExperimentService
                from ..experiments.preparation import readiness
                from ..experiments import store as experiment_store
                facts = [v for v in experiment_store.values(self.conn, "preparations")
                         if v["plan_version_id"] == report["version_id"]]
                if not facts:
                    raise FrameworkError("preparation_incomplete", "No exact preparation receipt exists")
                prepared = facts[-1]
                current = readiness(ExperimentService(self.conn), report["version_id"], prepared["implementation_id"], job_id=job_id)
                if current["binding_fingerprint"] != prepared["binding_fingerprint"]:
                    raise FrameworkError("preparation_stale", "Resource, environment or implementation bindings changed")
                qualification = self.research.eligibility(report["version_id"])
            if (self.mandate() or {}).get("plan_proposal_version_id") and report["status"] in {"design_ready", "proposal_reviewed"}:
                raise FrameworkError("completion_target_mismatch", "Plan-only work cannot finish by republishing the prior Proposal")
            if report['status'] in {'design_ready', 'proposal_reviewed', 'plan_reviewed', 'preparation_ready'}:
                from .search_obligations import require_version
                require_version(self.conn, report['version_id'])
            if report["status"] == "plan_delivered":
                from .plan_completion import enabled, closing, completeness
                delivery = completeness(self.conn, report["version_id"])
                qualification = self.research.eligibility(report["version_id"])
                if not enabled(self.conn) or not delivery["complete"] or (not closing(self.conn) and qualification["qualification"] != "eligible"):
                    raise FrameworkError("plan_delivery_incomplete", "Delivery requires a complete current chain and a valid closing or qualification basis")
                version = self.research.get_version(report["version_id"])
                if version["payload"]["mandate_version"] != self.mandate()["mandate_version"]:
                    raise FrameworkError("plan_delivery_stale", "Plan delivery must retain the current mandate")
            if report["status"] == "plan_reviewed":
                from ..research.policy import PLAN_POLICY
                from ..research.design_oversight import is_exploratory, protocol
                mandate = self.mandate() or {}
                version = self.research.get_version(report["version_id"])
                qualification = self.research.eligibility(report["version_id"])
                if (mandate.get("target_stage") != "experiment_plan" or not version or version["kind"] != "experiment_plan"
                        or self.research._version_issues(version)
                        or version["payload"]["proposal_version_id"] != mandate.get("plan_proposal_version_id")
                        or version["payload"]["mandate_version"] != mandate.get("mandate_version")
                        or qualification.get("review_policy_version") != PLAN_POLICY
                        or qualification.get("qualification") != "eligible" or not qualification.get("review_completed")
                        or (is_exploratory(protocol(self.conn)) and qualification.get("novelty_status") != "contrast_supported")
                        or qualification.get("required_reviewers") != 1 or qualification.get("completed_reviewers") != 1):
                    raise FrameworkError("plan_review_incomplete", "Plan-only completion requires the exact current qualified Plan and its one independent Review")
            if report["status"] == "proposal_reviewed":
                from ..research.policy import active_policy, is_light
                if not is_light(active_policy(self.conn)):
                    raise FrameworkError("completion_policy_invalid", "Reviewed-proposal completion requires the explicit lightweight policy")
                version = self.research.get_version(report["version_id"])
                qualification = self.research.eligibility(report["version_id"])
                if (not version or version["kind"] != "proposal" or self.research._version_issues(version)
                        or not qualification.get("review_completed")
                        or qualification.get("completed_reviewers") != 3):
                    raise FrameworkError("proposal_review_incomplete", "Workflow completion requires the exact current Proposal and three valid independent reviews")
                stages, pending = {"proposal"}, [d["version_id"] for d in version["dependencies"]]
                while pending:
                    parent = self.research.get_version(pending.pop())
                    if not parent or self.research._version_issues(parent) or self.research.eligibility(parent["version_id"])["qualification"] != "eligible":
                        raise FrameworkError("proposal_chain_stale", "The reviewed Proposal needs its exact current eligible parents")
                    stages.add(parent["kind"])
                    pending.extend(d["version_id"] for d in parent["dependencies"])
                if stages != {"idea", "method", "proposal"}:
                    raise FrameworkError("proposal_chain_stale", "The complete Idea, Method and Proposal chain is required")
            if report["status"] == "design_ready":
                version = self.research.get_version(report["version_id"])
                qualification = self.research.eligibility(report["version_id"])
                if not version or version["kind"] != "proposal" or qualification["qualification"] != "eligible" or qualification["open_requirements"]:
                    raise FrameworkError("design_not_ready", "A conclusion requires the exact independently qualified proposal chain")
                stages = {version["kind"]}
                pending = [d["version_id"] for d in version["dependencies"]]
                while pending:
                    parent = self.research.get_version(pending.pop())
                    if not parent or self.research.eligibility(parent["version_id"])["qualification"] != "eligible":
                        raise FrameworkError("design_not_ready", "An exact parent is not eligible")
                    stages.add(parent["kind"])
                    pending.extend(d["version_id"] for d in parent["dependencies"])
                if stages != {"idea", "method", "proposal"}:
                    raise FrameworkError("design_not_ready", "A complete R1 design chain is required")
            if job_id:
                require_research_job(self.conn, job_id, publish=True)
            identity = "conclusion-" + digest(report)
            value = {**report, "conclusion_id": identity, "job_id": job_id, "stage_qualification": qualification,
                     "run_requirements": run_requirements, "validation_complete": run_requirements["completed"],
                     "reference_bindings": reference_bindings,
                     "empirically_validated": False, "handoff": "plan_design" if report["status"] == "design_ready" else None}
            if report["status"] in {"proposal_reviewed", "plan_reviewed"}:
                value.update(workflow_status="completed", design_qualification=qualification["qualification"],
                    review_bundle_id=qualification.get("review_bundle_id"),
                    review_summary={key: qualification.get(key) for key in
                        ("required_reviewers", "completed_reviewers", "review_completed", "blocking_reasons", "advisory_findings", "open_requirements", "carried_limits")})
            if report["status"] == "plan_reviewed":
                value.update(handoff="implementation_requires_separate_authorization", execution_authorized=False)
            if report["status"] == "preparation_ready":
                value.update(workflow_status="completed", preparation_id=prepared["id"],
                    handoff="experiment_requires_separate_authorization", execution_authorized=False)
            if report["status"] == "plan_delivered":
                value.update(workflow_status="completed", delivery=delivery, delivery_verified=True,
                    unresolved=[*report["unresolved"], *delivery["unresolved"]],
                    design_qualification=qualification["qualification"], review_bundle_id=qualification.get("review_bundle_id"),
                    execution_authorized=False, handoff="review_and_implementation_require_separate_authorization")
            if audit_conditions is not None:
                value["audit_conditions"] = audit_conditions
            if abandonment:
                value["abandonment_scope"] = abandonment
            value = research_rounds.stamp(self.conn, value)
            self.conn.execute("INSERT INTO policy_science_conclusions VALUES(?,?,?)", (identity, canonical(value), now()))
            return self._receipt(report["idempotency_key"], report, value)

    def open_execution_window(self, execution_id, *, predecessor_window_id=None, expected_mandate_version, receipt=None):
        """Historical continuation interface; current Policy does not schedule windows.

Retain its mandate/control/budget validation and records without interpreting
historical step counts as authority to continue or a reason to block.
"""
        self._require()
        from ..execution.service import RuntimeService
        with transaction(self.conn):
            mandate = self._mandate(expected_mandate_version)
            execution = RuntimeService(self.conn).get_execution(execution_id)
            if not execution or execution["desired_control"] != "run" or execution["status"] in {"paused", "stopped", "failed", "draining", "completed"}:
                raise FrameworkError("execution_window_blocked", "Control state forbids automatic continuation")
            completed = self.conn.execute("SELECT COUNT(*) FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id "
                "WHERE r.execution_id=? AND s.status IN ('done','done_recovered','audit_revise','audit_reject','stale','dry_run') "
                "AND s.decision_json<>'{}'", (execution_id,)).fetchone()[0] if has_table(self.conn, "policy_steps") else 0
            if predecessor_window_id:
                predecessor = row(self.conn, "SELECT * FROM policy_science_execution_windows WHERE window_id=?", (predecessor_window_id,))
                if (not predecessor or not receipt or not receipt.get("next_action_legal")
                        or receipt.get("window_id") != predecessor_window_id
                        or receipt.get("execution_id") != predecessor["execution_id"]):
                    raise FrameworkError("window_receipt_missing", "A bound predecessor and legal next action need an explicit receipt")
                previous = RuntimeService(self.conn).get_execution(predecessor["execution_id"])
                if not previous or previous["desired_control"] != "run" or previous["status"] in {"paused", "stopped", "draining", "failed"}:
                    raise FrameworkError("execution_window_blocked", "A paused or stopped predecessor cannot spawn automatic work")
            existing = row(self.conn, "SELECT * FROM policy_science_execution_windows WHERE execution_id=? "
                           "AND predecessor_window_id IS ?", (execution_id, predecessor_window_id))
            if existing:
                return {**json.loads(existing["data_json"]), "window_id": existing["window_id"]}
            for scope in ("topic", "run:" + execution_id):
                budget = RuntimeService(self.conn).budget(scope)
                if not budget["initialized"] or budget["blocked"] or budget["available_microusd"] is None or budget["available_microusd"] <= 0:
                    raise FrameworkError("budget_exceeded", "Continuation does not grant money: " + scope)
            body = {"execution_id": execution_id, "predecessor_window_id": predecessor_window_id,
                    "mandate_version": expected_mandate_version, "scheduling_policy": "continuous/v1",
                    "completed_before": completed, "receipt": receipt}
            identity = "execution-window-" + digest(body)
            self.conn.execute("INSERT OR IGNORE INTO policy_science_execution_windows VALUES(?,?,?,?,?)",
                              (identity, execution_id, predecessor_window_id, canonical(body), now()))
            return {**body, "window_id": identity}

    def _conclusion_applicable(self, report):
        if report["status"] == "plan_delivered":
            from .plan_completion import completeness
            value = completeness(self.conn, report.get("version_id"))
            return value["complete"] and value.get("chain") == report.get("delivery", {}).get("chain")
        if report["status"] == "preparation_ready":
            from ..experiments.service import ExperimentService
            from ..experiments.preparation import readiness
            from ..experiments import store as experiment_store
            prepared = experiment_store.get(self.conn, report.get("preparation_id"))
            if not prepared:
                return False
            try:
                value = readiness(ExperimentService(self.conn), report["version_id"], prepared["implementation_id"], job_id=prepared["job_id"])
                return value["binding_fingerprint"] == prepared["binding_fingerprint"]
            except FrameworkError:
                return False
        if report["status"] == "plan_reviewed":
            from ..research.design_oversight import is_exploratory, protocol
            qualification = self.research.eligibility(report.get("version_id"))
            return (qualification["qualification"] == "eligible"
                    and (not is_exploratory(protocol(self.conn))
                         or qualification.get('novelty_status') == 'contrast_supported'))
        if report["status"] == "design_ready":
            return self.research.eligibility(report.get("version_id"))["qualification"] == "eligible"
        if report["status"] == "proposal_reviewed":
            version = self.research.get_version(report.get("version_id"))
            if not version or self.research._version_issues(version):
                return False
            current = self.research.eligibility(version["version_id"])
            return bool(current.get("review_completed") and current.get("completed_reviewers") == 3
                        and current.get("review_bundle_id") == report.get("review_bundle_id"))
        return None

    @scoped_read
    def observation(self, *, include_history=True):
        owns = not self.conn.in_transaction
        if owns:
            self.conn.execute("BEGIN")
        try:
            bindings = rows(self.conn, "SELECT * FROM policy_science_family_bindings") if has_table(self.conn, "policy_science_family_bindings") else []
            if research_rounds.active_id(self.conn) is not None:
                bindings = [b for b in bindings if research_rounds.version_round(self.research.get_version(b["version_id"])) == research_rounds.scope_id(self.conn)]
            family_ids = sorted({b["family_id"] for b in bindings})
            responses = self._values("policy_science_responses")
            requests = [{**request, "answered": any(r["request_id"] == request["request_id"] for r in responses)} for request in self._values("policy_science_requests")]
            for request in requests:
                if request.get("requirements") and request.get("job_id"):
                    origin = row(self.conn, "SELECT execution_id FROM jobs WHERE job_id=?", (request["job_id"],))
                    request["execution_id"] = (origin or {}).get("execution_id")
            active = self._active_families()
            current = self.research.snapshot()["artifacts"]
            problems = []
            from .review_feedback import index as feedback_index, current_index, project as project_feedback
            stored_problems = self._values('policy_science_problems')
            findings = feedback_index(self) if include_history else current_index(self, current, stored_problems)
            conclusions = self._values("policy_science_conclusions")
            for problem in stored_problems:
                relevant = [v for v in current if self.family_for(v["version_id"]) == problem["family_id"] and v["kind"] == problem.get("stage")]
                resolved = bool(relevant) and all(v["eligibility"]["qualification"] == "eligible" for v in relevant)
                from ..research.policy import active_policy, is_light
                if is_light(active_policy(self.conn)):
                    from ..research.reviews import evaluate_bundle
                    # Permission to advance with an advisory is not resolution of it.
                    criterion = problem.get("criterion")
                    resolved = bool(relevant) and all(v["eligibility"].get("review_bundle_id") and
                        evaluate_bundle(self.conn, v["eligibility"]["review_bundle_id"]).get("items", {}).get(criterion, {}).get("passed") is True
                        for v in relevant)
                if problem.get("target_type") == "conclusion":
                    resolved = problem.get("condition_kind") == "output" and any(
                        report.get("mandate_version") == problem.get("mandate_version") and any(
                            item.get("status") == "verified" and item.get("text") == problem["text"] and
                            item.get("deadline") == problem.get("deadline")
                            for item in report.get("audit_conditions", {}).get("requirements", [])) for report in conclusions)
                problems.append(project_feedback({**problem, "status": "resolved" if resolved else "unresolved"}, relevant, findings))
            current_mandate = self.mandate()
            if current_mandate:
                current_mandate = {key: value for key, value in current_mandate.items() if key != "execution_window_steps"}
            value = {"mandate": current_mandate, "families": [{"family_id": identity, "active": identity in active,
                        "version_ids": [b["version_id"] for b in bindings if b["family_id"] == identity],
                        **(self.progress(identity) if include_history else {})} for identity in family_ids],
                    "problems": problems, "active_candidate_artifact_ids": sorted(self._active_candidates()),
                    "strategy_windows": self.progress()["strategy_windows"] if include_history else [],
                    "outcomes": self.progress()["outcomes"] if include_history else self._latest_outcome_hint(),
                    "execution_windows": self._values("policy_science_execution_windows") if include_history else [],
                    "requests": requests, "responses": responses,
                    "conclusions": [{**report, "current_applicable": self._conclusion_applicable(report)}
                        for report in self._values("policy_science_conclusions")], "focus": self.focus(),
                    "legacy_unbound": self.mandate() is None}
            if current_mandate and current_mandate.get("idea_portfolio"):
                if current_mandate["idea_portfolio"].get("protocol") == "candidate-comparison/v2":
                    from ..research.candidate_comparison import project_status
                else:
                    from ..research.idea_portfolio import project_status

                value["idea_portfolio"] = project_status(
                    self.conn, self.research, current_mandate, current
                )
            if not include_history:
                value['history_projection'] = 'current-only/v1'
            return value
        finally:
            if owns:
                self.conn.rollback()
