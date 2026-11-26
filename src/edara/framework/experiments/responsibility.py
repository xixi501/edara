"""System-owned preparation routing over existing R2 and research records."""
from __future__ import annotations

import json
from typing import Literal
from pydantic import Field, model_validator
from ..domain.contracts import Contract, FrameworkError
from ..execution.context import current_context
from ..execution.read_scope import scoped_read
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, row, rows, transaction, now
from .catalog import ResourceNeed, match_requirements

DESIGN_ACTIONS = (
    "organize_evidence", "inspect", "seek_evidence", "admit_evidence", "assess_evidence",
    "author_artifact", "focus_candidate", "review_version", "review_portfolio",
    "select_candidate", "conclude", "request_user_input",
)
EXPERIMENT_ACTIONS = (
    "prepare_resources", "implement_experiment", "verify_implementation",
    "execute_experiment", "analyze_result", "review_result", "synthesize_study", "handoff_writing",
)
EXPERIMENT_KINDS = ("experiment_plan", "result_assessment", "study_synthesis")
ACTIONS = DESIGN_ACTIONS + EXPERIMENT_ACTIONS + ("compare_candidates",)


def design_actions(idea_portfolio=None):
    """Construct design authority from the explicit portfolio protocol."""
    if hasattr(idea_portfolio, "model_dump"):
        idea_portfolio = idea_portfolio.model_dump(mode="json")
    if (idea_portfolio or {}).get("protocol") == "candidate-comparison/v2":
        return tuple(a for a in DESIGN_ACTIONS if a != "review_portfolio") + ("compare_candidates",)
    return DESIGN_ACTIONS


class MandatePolicy(Contract):
    target_stage: Literal[
        "idea", "method", "proposal", "experiment_plan",
        "result_assessment", "study_synthesis", "writing_ready",
    ] = "proposal"
    candidate_target: int = Field(default=2, ge=1, strict=True)
    candidate_max: int = Field(default=3, ge=1, strict=True)
    stagnation_limit: int = Field(default=5, ge=1, strict=True)
    execution_window_steps: int | None = Field(default=None, ge=1, strict=True, exclude=True)
    allowed_actions: tuple[str, ...] = DESIGN_ACTIONS
    allowed_artifact_kinds: tuple[
        Literal["idea", "method", "proposal", "experiment_plan", "result_assessment", "study_synthesis"], ...
    ] = ("idea", "method", "proposal")
    scientific_caps: dict[str, int] = Field(default_factory=dict)
    require_supplementary_search: bool = False
    evidence_search_policy: Literal[
        "topic-first-atom/v1", "topic-core-first-atom/v2", "idea-first-evidence/v3"
    ] | None = Field(default=None, exclude_if=lambda value: value is None)
    idea_portfolio: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    active: bool = True
    plan_proposal_version_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    preparation_plan_version_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    authorization_scope: Literal["research_preparation", "research_plan"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    research_tree: dict | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def valid_limits(self):
        if self.evidence_search_policy and not self.require_supplementary_search:
            raise ValueError("Topic-first-atom requires the frozen supplementary-search obligation")
        if self.candidate_target > self.candidate_max or not set(self.allowed_actions) <= set(ACTIONS):
            raise ValueError("Invalid candidate allocation or action authority")
        if isinstance(self.idea_portfolio, dict):
            proto = self.idea_portfolio.get("protocol")
            if proto == "idea-portfolio/v1" and (
                self.candidate_target != 3 or self.candidate_max != 3 or "review_portfolio" not in self.allowed_actions
            ):
                raise ValueError("Idea portfolio requires three candidate slots and review_portfolio authority")
            if proto == "candidate-comparison/v2" and (
                self.candidate_target != 2 or self.candidate_max != 3 or "compare_candidates" not in self.allowed_actions
            ):
                raise ValueError("Candidate comparison requires two initial slots, three maximum slots, and comparison authority")
        if any(type(value) is not int or value < 0 for value in self.scientific_caps.values()):
            raise ValueError("Scientific caps must be explicit nonnegative integer authorizations")
        return self


class UserResearchRequest(Contract):
    status: Literal["needs_user_decision", "needs_resources"]
    question: str = Field(min_length=3)
    reason: str = Field(min_length=3)
    options: tuple[str, ...] = ()
    expected_mandate_version: str | None = None
    idempotency_key: str = Field(min_length=1)
    job_id: str | None = None
    requirements: tuple[dict, ...] = Field(default=(), exclude_if=lambda value: not value)
    task_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    plan_version_id: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def resource_requirements(self):
        if self.requirements and self.status == "needs_resources":
            for requirement in self.requirements:
                ResourceNeed.model_validate(requirement)
            if not (self.task_id or self.job_id):
                raise ValueError("Resource requirements need their exact waiting task")
        return self


def read_mandate(conn):
    """Read the current active-round mandate from research_commands first, falling back to policy_science_mandates."""
    from ..policy import research_rounds
    active_round = research_rounds.active_id(conn)
    scope = research_rounds.scope_id(conn)
    if has_table(conn, 'research_commands'):
        for item in rows(conn, "SELECT result_json FROM research_commands WHERE kind='research_mandate' ORDER BY rowid DESC"):
            data = json.loads(item['result_json'])
            if active_round is not None and data.get('round_id') != scope:
                continue
            return {**data, 'version_id': data['mandate_version']}
    if has_table(conn, 'policy_science_mandates'):
        for saved in rows(conn, "SELECT mandate_version, previous_version, data_json, created_at FROM policy_science_mandates ORDER BY rowid DESC"):
            data = json.loads(saved['data_json'])
            if active_round is not None and data.get('round_id') != scope:
                continue
            mid = saved['mandate_version']
            return {**data, 'mandate_version': mid, 'version_id': mid, 'previous_version': saved['previous_version'], 'created_at': saved['created_at']}
    return None


def require_mandate(conn, expected, *, research=None, require_active=True):
    """Validate expected mandate version and topic contract without initializing legacy tables."""
    from ..research.service import ResearchService
    mandate = read_mandate(conn)
    if not mandate or mandate.get('mandate_version') != expected:
        raise FrameworkError('stale_snapshot', 'The research mandate changed')
    rsvc = research or ResearchService(conn)
    contract = rsvc.current_contract()
    if not contract or contract['version_id'] != mandate.get('topic_contract_version'):
        raise FrameworkError('mandate_contract_stale', 'Explicitly authorize the changed research contract')
    if require_active and not mandate.get('active'):
        raise FrameworkError('mandate_inactive', 'The mandate no longer authorizes automatic work')
    return mandate


def save_mandate(conn, body, previous, *, job_id=None):
    """Persist an immutable mandate into policy_science_mandates (if present) and/or research_commands."""
    from ..policy import research_rounds
    stamped = research_rounds.stamp(conn, body)
    identity = 'mandate-' + digest([previous, stamped])
    stamp = now()
    result = {**stamped, 'mandate_version': identity, 'version_id': identity, 'previous_version': previous, 'created_at': stamp}
    if has_table(conn, 'research_commands'):
        conn.execute(
            "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
            (f'mandate:{identity}', digest([previous, stamped]), 'research_mandate', job_id or 'research', canonical(result), stamp),
        )
    if has_table(conn, 'policy_science_mandates'):
        conn.execute(
            'INSERT OR IGNORE INTO policy_science_mandates VALUES(?,?,?,?)',
            (identity, previous, canonical(stamped), stamp),
        )
    return result


def _request_execution_id(conn, request):
    if request.get('execution_id'):
        return request['execution_id']
    if request.get('job_id') and has_table(conn, 'jobs'):
        job = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (request['job_id'],))
        if job and job.get('execution_id'):
            return job['execution_id']
    return None


def read_research_request(conn, request_id):
    if has_table(conn, 'execution_commands'):
        item = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='research_request'",
                   (f'research-req:{request_id}',))
        if item:
            return json.loads(item['result_json'])
    if has_table(conn, 'research_commands'):
        item = row(conn, "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_request'",
                   (f'research-req:{request_id}',))
        if item:
            return json.loads(item['result_json'])
    if has_table(conn, 'policy_science_requests'):
        item = row(conn, 'SELECT data_json FROM policy_science_requests WHERE request_id=?', (request_id,))
        if item:
            return {**json.loads(item['data_json']), 'request_id': request_id}
    return None


def read_research_response(conn, request_id):
    if has_table(conn, 'execution_commands'):
        item = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='research_response'",
                   (f'research-resp:{request_id}',))
        if item:
            return json.loads(item['result_json'])
    if has_table(conn, 'research_commands'):
        item = row(conn, "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='research_response'",
                   (f'research-resp:{request_id}',))
        if item:
            return json.loads(item['result_json'])
    if has_table(conn, 'policy_science_responses'):
        item = row(conn, 'SELECT data_json FROM policy_science_responses WHERE request_id=?', (request_id,))
        if item:
            return json.loads(item['data_json'])
    return None


def require_answerable(conn, request):
    from ..policy import research_rounds
    identity = _request_execution_id(conn, request)
    if identity:
        execution = RuntimeService(conn).get_execution(identity)
        if execution and (execution['desired_control'] == 'stop' or execution['status'] in {'stopped', 'completed', 'failed'}):
            raise FrameworkError('request_sealed', 'A stopped or sealed execution cannot be revived by an answer')
    if request.get('round_id') != research_rounds.active_id(conn):
        raise FrameworkError('request_stale', 'The request belongs to a historical round')


def requests(conn, execution_id=None):
    by_id: dict[str, dict] = {}
    order: list[str] = []

    def _merge(item: dict):
        rid = item.get('request_id')
        if not rid:
            return
        if rid not in by_id:
            order.append(rid)
        by_id[rid] = item

    if has_table(conn, 'policy_science_requests'):
        for saved in rows(conn, 'SELECT request_id, data_json, created_at FROM policy_science_requests ORDER BY rowid'):
            value = json.loads(saved['data_json'])
            _merge({**value, 'request_id': saved['request_id'], 'created_at': saved['created_at']})
    for tbl in ('research_commands', 'execution_commands'):
        if has_table(conn, tbl):
            for saved in rows(conn, f"SELECT result_json, created_at FROM {tbl} WHERE kind='research_request' ORDER BY rowid"):
                raw = json.loads(saved['result_json'])
                payload = raw.get('payload') if isinstance(raw.get('payload'), dict) else {}
                merged = {**payload, **{k: v for k, v in raw.items() if k != 'payload'}}
                merged.setdefault('created_at', saved['created_at'])
                _merge(merged)

    result = []
    for rid in order:
        value = by_id[rid]
        identity = _request_execution_id(conn, value)
        if execution_id and identity != execution_id:
            continue
        answer = read_research_response(conn, rid)
        result.append({
            **value,
            'request_id': rid,
            'execution_id': identity,
            'answered': bool(answer),
            'response': answer,
        })
    return result


def resume_answered(conn, execution):
    if execution['status'] != 'waiting' or execution['desired_control'] != 'run':
        return None
    if (execution.get('result') or {}).get('status') not in {'needs_user_decision', 'needs_resources'}:
        return None
    waiting = requests(conn, execution['execution_id'])
    if not waiting or any(not q['answered'] for q in waiting):
        return None
    latest = waiting[-1]
    require_answerable(conn, latest)
    mandate = read_mandate(conn) or {}
    if latest['response'].get('mandate_version') != mandate.get('mandate_version'):
        return None
    from ..providers.resilience import dispatch_blockers
    if execution['budget']['blocked'] or dispatch_blockers(conn, execution['execution_id']):
        return None
    return RuntimeService(conn).control(
        execution['execution_id'],
        'resume',
        expected_control_revision=execution['control_revision'],
        idempotency_key='research-answer-resume:' + latest['response']['response_id'],
        reason='Continue the original run after its exact current research answer; no new budget',
    )


def write_research_request(conn, request):
    from ..policy import research_rounds
    req_data = research_rounds.stamp(conn, UserResearchRequest.model_validate(dict(request)).model_dump(mode='json'))
    exec_id = _request_execution_id(conn, req_data)
    cmd_key = f"research-req-cmd:{req_data['idempotency_key']}"
    req_hash = digest(req_data)
    with transaction(conn):
        for tbl in ('execution_commands', 'research_commands'):
            if has_table(conn, tbl):
                saved = row(conn, f"SELECT request_hash,result_json FROM {tbl} WHERE idempotency_key=?", (cmd_key,))
                if saved:
                    if saved['request_hash'] != req_hash:
                        raise FrameworkError('idempotency_conflict', 'The command key belongs to another scientific action')
                    return json.loads(saved['result_json'])
        if has_table(conn, 'policy_science_commands'):
            saved = row(conn, 'SELECT request_hash, result_json FROM policy_science_commands WHERE idempotency_key=?', (req_data['idempotency_key'],))
            if saved:
                if saved['request_hash'] != req_hash:
                    raise FrameworkError('idempotency_conflict', 'The command key belongs to another scientific action')
                return json.loads(saved['result_json'])
        if read_mandate(conn) is not None or req_data['expected_mandate_version'] is not None:
            require_mandate(conn, req_data['expected_mandate_version'], require_active=False)
        active_round = research_rounds.active_id(conn)
        for prior in requests(conn):
            if active_round is not None and prior.get('round_id') != active_round:
                continue
            if prior.get('answered'):
                continue
            bound = (prior.get('task_id') == req_data.get('task_id')
                     and prior.get('plan_version_id') == req_data.get('plan_version_id')
                     and list(prior.get('requirements') or []) == list(req_data.get('requirements') or []))
            if (bound and prior.get('status') == req_data['status']
                    and prior.get('question') == req_data['question']
                    and list(prior.get('options') or []) == list(req_data['options'])):
                return {**prior, 'answered': False, 'already_pending': True}
        identity = 'question-' + digest(req_data)
        value = {**req_data, 'request_id': identity, 'answered': False}
        stamp = now()
        if exec_id and has_table(conn, 'execution_commands'):
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f'research-req:{identity}', req_hash, 'research_request', exec_id, canonical(value), stamp),
            )
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (cmd_key, req_hash, 'research_request_receipt', exec_id, canonical(value), stamp),
            )
        elif has_table(conn, 'research_commands'):
            jid = req_data.get('job_id') or exec_id or 'research'
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f'research-req:{identity}', req_hash, 'research_request', jid, canonical(value), stamp),
            )
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (cmd_key, req_hash, 'research_request_receipt', jid, canonical(value), stamp),
            )
        if has_table(conn, 'policy_science_requests'):
            conn.execute('INSERT OR IGNORE INTO policy_science_requests VALUES(?,?,?)', (identity, canonical(req_data), stamp))
        if has_table(conn, 'policy_science_commands'):
            conn.execute('INSERT OR IGNORE INTO policy_science_commands VALUES(?,?,?,?)', (req_data['idempotency_key'], req_hash, canonical(value), stamp))
        return value


def write_research_response(conn, request_id, *, expected_mandate_version, idempotency_key, answer, actor='user'):
    from ..policy import research_rounds
    command = {'request_id': request_id, 'expected_mandate_version': expected_mandate_version, 'answer': answer, 'actor': actor}
    cmd_key = f'research-resp-cmd:{idempotency_key}'
    cmd_hash = digest(command)
    with transaction(conn):
        for tbl in ('execution_commands', 'research_commands'):
            if has_table(conn, tbl):
                saved = row(conn, f"SELECT request_hash,result_json FROM {tbl} WHERE idempotency_key=?", (cmd_key,))
                if saved:
                    if saved['request_hash'] != cmd_hash:
                        raise FrameworkError('idempotency_conflict', 'The command key belongs to another scientific action')
                    return json.loads(saved['result_json'])
        if has_table(conn, 'policy_science_commands'):
            saved = row(conn, 'SELECT request_hash, result_json FROM policy_science_commands WHERE idempotency_key=?', (idempotency_key,))
            if saved:
                if saved['request_hash'] != cmd_hash:
                    raise FrameworkError('idempotency_conflict', 'The command key belongs to another scientific action')
                return json.loads(saved['result_json'])
        mandate = require_mandate(conn, expected_mandate_version, require_active=False) if read_mandate(conn) is not None else None
        req_data = read_research_request(conn, request_id)
        if not req_data or read_research_response(conn, request_id):
            raise FrameworkError('request_not_pending', request_id)
        require_answerable(conn, req_data)
        if req_data.get('expected_mandate_version') != expected_mandate_version:
            raise FrameworkError('stale_snapshot', 'The pending request belongs to an earlier mandate')
        changes = answer.get('mandate_changes', {}) if isinstance(answer, dict) else {}
        if changes:
            if mandate is None:
                raise FrameworkError('mandate_contract_missing', 'A resource answer cannot invent scientific authorization')
            policy = MandatePolicy.model_validate({k: mandate[k] for k in MandatePolicy.model_fields if k in mandate}).model_dump(mode='json')
            policy = MandatePolicy.model_validate({**policy, **changes}).model_dump(mode='json')
            mandate = save_mandate(conn, {**policy, 'topic_contract_version': mandate['topic_contract_version']}, expected_mandate_version,
                                   job_id=req_data.get('job_id'))
        identity = 'answer-' + digest(command)
        value = research_rounds.stamp(conn, {**command, 'response_id': identity, 'mandate_version': (mandate or {}).get('mandate_version'), 'budget_granted': False})
        exec_id = _request_execution_id(conn, req_data)
        stamp = now()
        if exec_id and has_table(conn, 'execution_commands'):
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f'research-resp:{request_id}', cmd_hash, 'research_response', exec_id, canonical(value), stamp),
            )
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key,request_hash,kind,execution_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (cmd_key, cmd_hash, 'research_response_receipt', exec_id, canonical(value), stamp),
            )
        elif has_table(conn, 'research_commands'):
            jid = req_data.get('job_id') or exec_id or 'research'
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (f'research-resp:{request_id}', cmd_hash, 'research_response', jid, canonical(value), stamp),
            )
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (cmd_key, cmd_hash, 'research_response_receipt', jid, canonical(value), stamp),
            )
        if has_table(conn, 'policy_science_responses'):
            conn.execute('INSERT OR IGNORE INTO policy_science_responses VALUES(?,?,?,?)', (identity, request_id, canonical(value), stamp))
        if has_table(conn, 'policy_science_commands'):
            conn.execute('INSERT OR IGNORE INTO policy_science_commands VALUES(?,?,?,?)', (idempotency_key, cmd_hash, canonical(value), stamp))
        return value

POLICY = 'system-preparation/v1'
COMMAND = 'preparation_responsibility_adoption'
RESEARCH_PREPARATION = 'research_preparation'
RESEARCH_PLAN = 'research_plan'
GUIDANCE = ('The user supplies external model APIs, compute hosts/devices and access permissions, not research artifacts. '
    'Designer must propose and justify missing scientific parameters using the actual resource catalogue, then obtain independent Review. '
    'Implementation must acquire or generate materials, implement code, build the environment and run synthetic checks within preparation authority. '
    'Do not invent resources, evidence, approvals or test results. Choosing and validating a prospective design is not inventing empirical facts. '
    'Formal experiment authorization is a later release condition, never a prerequisite for preparation. '
    'Earlier delegated text that assigns preparation deliverables to the user is retained as provenance and superseded by this responsibility policy.')


class DesignTask(Contract):
    question: str = Field(min_length=3)
    required_outputs: tuple[str, ...] = Field(min_length=1)


class ExternalResource(ResourceNeed):
    kind: Literal['model', 'compute']


class ExternalRequest(Contract):
    capability: Literal['model_api', 'compute_host', 'access_permission']
    blocking_action: Literal['model_binding', 'fetch_file', 'fetch_repository', 'probe_environment',
                             'resolve_dependencies', 'prepare_environment', 'run_preflight', 'verify_implementation']
    resource: ExternalResource

    @model_validator(mode='after')
    def external_only(self):
        if self.resource.kind not in {'model', 'compute'}:
            raise ValueError('Only model/compute access capabilities are external resources; design, materials and results are system work')
        if self.capability == 'model_api' and self.resource.kind != 'model':
            raise ValueError('A model API requires model capability')
        if self.capability == 'compute_host' and self.resource.kind != 'compute':
            raise ValueError('A compute host requires compute capability')
        if self.capability == 'access_permission' and not self.resource.candidate_ids:
            raise ValueError('Access permission must identify an actual registered resource')
        return self


def deny_plan_execution(conn, *, config=None, job_id=None):
    """Reject experimental side effects under any participating frozen Plan scope."""
    configs = [config] if config is not None else []
    context = current_context(conn) or {}
    identities = {context.get('execution_id')} - {None}
    if job_id and has_table(conn, 'jobs'):
        job = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (job_id,))
        if job and job.get('execution_id'):
            identities.add(job['execution_id'])
    if has_table(conn, 'execution_state'):
        for identity in identities:
            execution = row(conn, 'SELECT config_json FROM execution_state WHERE execution_id=?', (identity,))
            if execution:
                configs.append(json.loads(execution['config_json']))
    if any(value.get('authorization_scope') == RESEARCH_PLAN for value in configs):
        raise FrameworkError('research_plan_only',
            'Research Plan authority ends at independent Plan Review; implementation, preparation and experiment execution are not authorized')


def adopted(conn, execution_id):
    if not execution_id or not has_table(conn, 'execution_commands'):
        return None
    item = row(conn, 'SELECT result_json FROM execution_commands WHERE kind=? AND execution_id=? ORDER BY rowid DESC LIMIT 1',
               (COMMAND, execution_id))
    return json.loads(item['result_json']) if item else None


@scoped_read
def preparation_authorized(conn, config, *, plan_version_id=None, mandate_version=None, readiness_replay=False):
    """The DFS/Tree grant reaches only its exact independently qualified active Plan."""
    if config.get('authorization_scope') == 'preparation':
        return True  # Historical scope keeps its original Plan-lineage checks.
    tree_config = config.get('research_tree') or {}
    protocol = tree_config.get('protocol') if isinstance(tree_config, dict) else None
    if (config.get('authorization_scope') != RESEARCH_PREPARATION
            or not isinstance(tree_config, dict)
            or set(tree_config) != {'protocol', 'completion_target'}
            or protocol not in {'priority-dfs/v1', 'tree-pipeline/v2'}
            or tree_config.get('completion_target') != 'preparation_ready'):
        return False
    from ..policy import tree_store
    from ..research.service import ResearchService
    mandate = read_mandate(conn)
    if protocol == 'priority-dfs/v1' or mandate is not None:
        mandate = mandate or {}
        identity = mandate.get('preparation_plan_version_id')
        if (not mandate.get('active') or mandate.get('authorization_scope') != RESEARCH_PREPARATION
                or not identity or (plan_version_id is not None and identity != plan_version_id)
                or (mandate_version is not None and mandate.get('mandate_version') != mandate_version)
                or 'implement_experiment' not in mandate.get('allowed_actions', [])
                or 'execute_experiment' in mandate.get('allowed_actions', [])):
            return False
    else:
        identity = plan_version_id

    exec_row = None
    if has_table(conn, 'execution_state'):
        exec_cols = {c[1] for c in conn.execute('PRAGMA table_info(execution_state)')}
        if 'active_branch_id' in exec_cols:
            ctx = current_context(conn) or {}
            if ctx.get('execution_id'):
                exec_row = row(conn, 'SELECT * FROM execution_state WHERE execution_id=?', (ctx['execution_id'],))
            if exec_row is None:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state WHERE authorization_scope=? AND active_branch_id IS NOT NULL "
                    "ORDER BY rowid DESC LIMIT 1",
                    (RESEARCH_PREPARATION,),
                )
    if exec_row and exec_row.get('active_branch_id'):
        exec_id = exec_row['execution_id']
        branch_id = exec_row['active_branch_id']
        path = tree_store.active_path(conn, exec_id, branch_id)
        if not path:
            return False
        path_branch_ids = {b['branch_id'] for b in path}
        ckpts = [
            c for c in tree_store.list_checkpoints(conn, execution_id=exec_id)
            if c.get('branch_id') in path_branch_ids and c.get('stage_status') != 'invalidated'
        ]
        active_versions = {c['version_id'] for c in ckpts if c.get('version_id')}
        latest = tree_store.latest_checkpoint(conn, branch_id, execution_id=exec_id)
        if identity is None and latest:
            identity = latest.get('version_id')
        if not identity or identity not in active_versions or not latest:
            return False
        replay = bool(readiness_replay and latest.get('stage_status') == 'completed' and latest.get('version_id') == identity)
        if latest.get('stage_status') != 'active' and not replay:
            return False
        if exec_row.get('tree_status') not in {'active', 'completed', None} and not replay:
            return False
    elif tree_store.tree_enabled(conn):
        cur = tree_store.current_cursor(conn)
        replay = (readiness_replay and cur.get('status') == 'preparation_ready'
                  and cur.get('final_version_id') == identity)
        active_versions = set()
        if cur.get('active_branch_id'):
            if has_table(conn, 'research_tree_checkpoints'):
                active_versions.update(
                    r['version_id'] for r in rows(conn, 'SELECT version_id FROM research_tree_checkpoints WHERE branch_id=? AND version_id IS NOT NULL', (cur['active_branch_id'],))
                )
            if has_table(conn, 'policy_research_tree_versions'):
                active_versions.update(
                    r['version_id'] for r in rows(conn, 'SELECT version_id FROM policy_research_tree_versions WHERE branch_id=?', (cur['active_branch_id'],))
                )
        if cur.get('final_version_id'):
            active_versions.add(cur['final_version_id'])
        if ((cur.get('status') != 'active' and not replay)
                or not identity or identity not in active_versions):
            return False
    else:
        return False

    research = ResearchService(conn)
    plan = research.get_version(identity) if identity else None
    return bool(plan and plan['kind'] == 'experiment_plan' and not research._version_issues(plan)
                and research.eligibility(identity)['qualification'] == 'eligible')


@scoped_read
def enabled(conn, execution_id=None):
    context = current_context(conn) or {}
    identity = execution_id or context.get('execution_id')
    if not identity:
        return False
    execution = row(conn, 'SELECT config_json,config_sha256 FROM execution_state WHERE execution_id=?', (identity,))
    config = json.loads(execution['config_json']) if execution else {}
    if not execution or not preparation_authorized(conn, config):
        return False
    receipt = adopted(conn, identity)
    if receipt and receipt['config_sha256'] != execution['config_sha256']:
        raise FrameworkError('preparation_policy_binding_changed', 'Adopted responsibility policy lost its frozen execution binding')
    return config.get('preparation', {}).get('responsibility_policy') == POLICY or bool(receipt)


def design_tasks(conn, plan_version_id=None, *, execution_id=None):
    from . import store as experiment_store
    identity = execution_id or (current_context(conn) or {}).get('execution_id')
    if not identity:
        return []
    bindings = {'plan_version_id': plan_version_id} if plan_version_id is not None else {}
    steps = experiment_store.values(conn, 'preparation_steps', **bindings)
    if not steps:
        return []
    resolutions = experiment_store.values(conn, 'design_resolutions', **bindings)
    resolved_jobs = {
        r.get('source_job_id')
        for r in resolutions
        if r.get('source_job_id') and r.get('disposition', 'new_plan') in {'new_plan', 'keep_plan', 'superseded_by_upstream'}
    }
    superseded_plans = {
        r.get('plan_version_id')
        for r in resolutions
        if r.get('disposition') == 'superseded_by_upstream' and r.get('plan_version_id')
    }
    job_execs = {}
    if has_table(conn, 'jobs'):
        for step in steps:
            jid = step.get('job_id')
            if jid and jid not in job_execs:
                jrow = row(conn, 'SELECT execution_id FROM jobs WHERE job_id=?', (jid,))
                job_execs[jid] = jrow['execution_id'] if jrow else None
    result = []
    for step in steps:
        if job_execs.get(step.get('job_id')) != identity:
            continue
        outcome = step.get('outcome') or {}
        if outcome.get('status') != 'needs_design':
            continue
        if outcome.get('source_job_id') in resolved_jobs or outcome.get('plan_version_id') in superseded_plans:
            continue
        if plan_version_id is not None and outcome.get('plan_version_id') != plan_version_id:
            continue
        result.append(outcome)
    return result


def external_gaps(requests, catalog):
    parsed = [ExternalRequest.model_validate(r) for r in requests]
    needs = [r.resource.model_dump(mode='json') for r in parsed]
    matched = match_requirements(needs, catalog)
    if matched['satisfied'] or len(matched['remaining']) != len(needs):
        raise FrameworkError('preparation_resource_already_available', 'Request only independently verified missing capabilities; use the available catalogue first')
    for request in parsed:
        if request.capability == 'access_permission':
            found = [r for r in catalog['entries'] if r['id'] in request.resource.candidate_ids]
            if not found or any(r.get('credential', {}).get('configured') is not False for r in found):
                raise FrameworkError('preparation_access_unverified', 'A missing credential reference is required; do not infer inaccessible resources from absent outputs')
    return needs, matched


def adoption_preview(conn, execution_id, request_id):
    """Read-only admission to a new preparation step, never reinterpret old raw."""
    from ..execution.correction import consumed_output_receipt
    from ..execution.operations import OperationService
    from ..research.service import ResearchService
    rt = RuntimeService(conn)
    execution = rt.get_execution(execution_id)
    def require(value, message):
        if not value: raise FrameworkError('preparation_adoption_blocked', message)
    require(execution and execution['status'] in {'waiting', 'paused'} and execution['desired_control'] != 'stop', 'The original task must be inactive and waiting')
    require(current_context(conn) is None, 'Policy adoption is an explicit human command')
    rt.assert_quiescent()
    require(not (execution.get('worker') or {}).get('lease_valid'), 'The prior owner must be released')
    require(execution['config'].get('authorization_scope') == 'preparation', 'Preparation authority is required')
    require(not adopted(conn, execution_id), 'This execution already adopted the policy')
    request = read_research_request(conn, request_id)
    require(request and not read_research_response(conn, request_id), 'The original unanswered request is required')
    require(request.get('status') == 'needs_resources', 'Only a pending resource classification may be reassessed')
    job = row(conn, 'SELECT * FROM jobs WHERE job_id=?', (request.get('job_id'),))
    require(job and job['execution_id'] == execution_id, 'The original preparation step must own this request')
    packet = json.loads(job['payload']).get('packet', {})
    require(packet.get('protocol') == 'experiment-preparation/v1' and not packet.get('responsibility_policy'), 'Only a frozen legacy preparation packet may be adopted')
    calls = rows(conn, 'SELECT o.operation_id,o.job_id FROM execution_operations o JOIN jobs j ON j.job_id=o.job_id '
                 'WHERE o.execution_id=? AND j.parent_job_id=?', (execution_id, job['job_id']))
    require(len(calls) == 1, 'The original author operation must be unambiguous')
    op = OperationService(conn).get(calls[0]['operation_id'])
    proof = consumed_output_receipt(conn, op['operation_id'], job_id=calls[0]['job_id'])
    require(proof['result'].get('action') == 'needs_resources' and proof['result'].get('requirements') == request.get('requirements'),
            'Keep the exact original response and requirement list')
    mandate = read_mandate(conn)
    require(mandate and mandate['mandate_version'] == request.get('expected_mandate_version') and mandate.get('active'), 'The original mandate must remain active')
    research = ResearchService(conn); plan = research.get_version(request.get('plan_version_id'))
    require(plan and not research._version_issues(plan) and research.eligibility(plan['version_id'])['qualification'] == 'eligible', 'The exact reviewed Plan must remain current')
    budgets = {'topic':rt.budget(),'execution':execution['budget']}
    require(all(b['outstanding_hold_microusd'] == 0 and not b['blocked'] and b['available_microusd'] > 0 for b in budgets.values()), 'Resolve liabilities or exhausted budgets before adoption')
    require(has_table(conn, 'policy_steps') and has_table(conn, 'policy_runs'), 'Legacy policy step tables are missing')
    step = row(conn, "SELECT s.step_id,s.decision_json,s.result_json,s.action_job_id FROM policy_steps s JOIN policy_runs r ON r.policy_run_id=s.policy_run_id "
                "WHERE r.execution_id=? AND s.status='resource_waiting' ORDER BY s.step DESC LIMIT 1", (execution_id,))
    require(step and json.loads(step['result_json']).get('request_id') == request_id, 'The waiting Policy delegation must bind the original request')
    value = {'policy':POLICY,'execution_id':execution_id,'request_id':request_id,'step_id':step['step_id'],
        'config_sha256':execution['config_sha256'],'control_revision':execution['control_revision'],
        'original_request_sha256':digest(request),'original_packet_sha256':digest(packet),
        'original_operation_id':op['operation_id'],'raw_hash':op['raw']['raw_hash'],'decision_sha256':digest(json.loads(step['decision_json'])),
        'plan_version_id':plan['version_id'],'plan_content_hash':plan['content_hash'],'mandate_version':mandate['mandate_version'],
        'budgets':budgets,'old_classification_preserved':True,'resource_fulfillment_claimed':False,
        'next_action':'system_reassessment_with_new_packet','worker_started':False}
    return {**value,'preview_id':digest(value),'applicable':True}


def adopt(conn, execution_id, request_id, *, expected_preview_id, expected_control_revision, idempotency_key, reason, actor='user'):
    if not reason.strip(): raise FrameworkError('preparation_adoption_reason', 'Record the explicit user policy change')
    rt = RuntimeService(conn)
    command = dict(execution_id=execution_id,request_id=request_id,expected_preview_id=expected_preview_id,
                   expected_control_revision=expected_control_revision,reason=reason,actor=actor,policy=POLICY)
    with transaction(conn):
        old = rt._command(idempotency_key, command)
        if old: return old
        value = adoption_preview(conn, execution_id, request_id)
        if value['preview_id'] != expected_preview_id or value['control_revision'] != expected_control_revision:
            raise FrameworkError('conflict', 'Preparation adoption preview changed')
        answer = write_research_response(conn, request_id, expected_mandate_version=value['mandate_version'],
            idempotency_key=idempotency_key+':disposition', actor=actor,
            answer={'resolution':'system_preparation','policy':POLICY,'reason':reason,'resources_provided':False})
        receipt = {**value,'status':'adopted_paused','response_id':answer['response_id'],
                   'control_revision':expected_control_revision+1,'original_control_revision':expected_control_revision}
        rt._receipt(idempotency_key,command,COMMAND,execution_id,receipt)
        conn.execute("UPDATE execution_state SET desired_control='pause',control_revision=?,acknowledged_revision=? WHERE execution_id=?",
                     (receipt['control_revision'],receipt['control_revision'],execution_id))
        conn.execute("UPDATE jobs SET status='paused' WHERE job_id=?",(execution_id,))
        conn.execute('INSERT INTO execution_control_events(execution_id,revision,action,reason,created_at) VALUES(?,?,?,?,?)',
                     (execution_id,receipt['control_revision'],'preparation_responsibility',reason,now()))
        return receipt
