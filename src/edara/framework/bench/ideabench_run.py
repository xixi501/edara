"""IdeaBench adapter to native bootstrap/Policy/R1/R2, without another executor.

Each public case has one immutable attempt identity and a cumulative topic cap.
Recovery uses its existing R2 execution; a failed case is never replaced.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from .ideabench import (load_case, publish, reference_text, OUTPUT_REQUIREMENT,
                        CONCISE_OUTPUT_VERSION, CONCISE_OUTPUT_REQUIREMENT)
from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, transaction
from ..execution.service import RuntimeService
from ..execution.context import execution_scope
from ..p1a.db import Database
from ..policy.bootstrap import bootstrap
try:
    from ..policy.guidance import VERSION, VERSIONS, SCOPE_VERSIONS
except ImportError:
    VERSION, VERSIONS, SCOPE_VERSIONS = "v2", ("v1", "v2"), ("scope/v1", "scope/v2")
from ..policy.runtime import build_tree_engine, freeze_runtime_config, load_profile
from ..policy import research_rounds, tree_store
from ..research import rubrics
from ..research.policy import PLAN_POLICY
from ..research.service import ResearchService
from ..scout.boundary import FILE as BOUNDARY_FILE
from ..storage.readonly import open_readonly_sqlite
from ..topic.service import slug

CAP = 7_000_000
SEARCH_POLICY = 'idea-first-evidence/v3'
INPUT_GUIDANCE = 'public-supplement/v1'
TITLED_INPUT_GUIDANCE = 'public-supplement/v2'


def input_constraints(config):
    boundary = ('Supplementary literature must satisfy the frozen source boundary; supplied excerpts are abstracts only.'
        if config.get('benchmark_input_guidance_version') is None else
        'Only the supplied seed excerpts are abstracts. Authorized supplementary public literature may be searched '
        'and read, including available full text and public resource documentation, only after satisfying the frozen '
        'identity and publication-date boundary. The seed format is not an abstract-only restriction on supplementary '
        'material. This grants no private access, resource possession or experiment execution authority.')
    output = OUTPUT_REQUIREMENT
    if config.get('benchmark_output_guidance_version') == CONCISE_OUTPUT_VERSION:
        output += ' ' + CONCISE_OUTPUT_REQUIREMENT
    return [output,
        'Work ends at an independently reviewed prospective research Plan. No experiment execution is authorized.',
        boundary]


def case_config(case, config, *, mode):
    if mode not in {'fake', 'live'}:
        raise FrameworkError('benchmark_config_invalid', 'Only explicit fake/live modes are supported')
    guidance = config.get('policy_guidance_version', VERSION)
    rubric = config.get('rubric_policy', rubrics.CONDITIONAL_CARRY_PROTOCOL)
    if guidance not in VERSIONS or rubric not in rubrics.STAGED_PROTOCOLS:
        raise FrameworkError('benchmark_config_invalid', 'Unknown frozen Policy or stage-rubric version')
    if config.get('benchmark_input_guidance_version') not in (None, INPUT_GUIDANCE, TITLED_INPUT_GUIDANCE):
        raise FrameworkError('benchmark_config_invalid', 'Unknown frozen benchmark input guidance')
    if config.get('benchmark_output_guidance_version') not in (None, CONCISE_OUTPUT_VERSION):
        raise FrameworkError('benchmark_config_invalid', 'Unknown frozen benchmark output guidance')
    from ..topic.models import STARTUP_CONTRACT, STARTUP_CONTRACTS, LEGACY_STARTUP_CONTRACT
    if config.get('scope_guidance_version') not in (None, *SCOPE_VERSIONS):
        raise FrameworkError('benchmark_config_invalid', 'Unknown frozen scope guidance')
    startup_contract = config.get('startup_contract_version', STARTUP_CONTRACT if mode == 'live' else LEGACY_STARTUP_CONTRACT)
    if startup_contract not in STARTUP_CONTRACTS:
        raise FrameworkError('benchmark_config_invalid', 'Unknown startup contract')
    if startup_contract == STARTUP_CONTRACT and config.get('scope_guidance_version') is not None:
        raise FrameworkError('benchmark_config_invalid', 'startup-contract/v2 owns its scope prompt')
    budget = config.get('budget_microusd', CAP)
    if type(budget) is not int or not 0 < budget <= CAP:
        raise FrameworkError('benchmark_config_invalid', 'A case budget must be positive and cannot exceed the pilot cap')
    settings = config.get('research_tree', {})
    if not isinstance(settings, dict):
        raise FrameworkError('benchmark_config_invalid', 'Research tree must be an explicit object')
    if settings.get('protocol') == 'tree-pipeline/v2' or config.get('engine') == 'tree' or config.get('protocol') == 'tree-pipeline/v2':
        profile = config.get('execution_profile') or settings.get('execution_profile') or 'linear_fast'
        target = settings.get('completion_target', 'plan_reviewed')
        if not isinstance(target, str) or target not in {'plan_reviewed', 'plan_delivered'}:
            raise FrameworkError('benchmark_config_invalid', 'Unknown Plan completion target')
        expected_v2 = {
            'mode': mode,
            'budget_microusd': budget,
            'engine': 'tree',
            'execution_profile': profile,
            'authorization_scope': 'research_plan',
            'research_tree': {'protocol': 'tree-pipeline/v2', 'execution_profile': profile, 'completion_target': target},
            'literature_boundary': case['source_boundary'],
            'startup_contract_version': startup_contract,
        }
        return freeze_runtime_config({**config, **expected_v2})
    target = settings.get('completion_target', 'plan_reviewed')
    if not isinstance(target, str) or target not in {'plan_reviewed', 'plan_delivered'}:
        raise FrameworkError('benchmark_config_invalid', 'Unknown Plan completion target')
    expected = {'mode':mode, 'budget_microusd':budget, 'policy_protocol':'research/offers-v2',
        'policy_guidance_version':guidance, 'authorization_scope':'research_plan',
        'research_tree':{'protocol':'priority-dfs/v1', 'completion_target':target},
        'evidence_search_policy':SEARCH_POLICY, 'author_review_routing':'author-review/v1',
        'literature_boundary':case['source_boundary'], 'rubric_policy':rubric,
        'startup_contract_version':startup_contract,
        'scope_guidance_version':None if startup_contract == STARTUP_CONTRACT else config.get('scope_guidance_version')}
    if config.get('runtime_config_schema') != 'execution-config/v1' or 'final_plan_review_required' in config:
        expected['final_plan_review_required'] = True
    for key, value in expected.items():
        if key in config and config[key] != value:
            raise FrameworkError('benchmark_config_invalid', 'Pilot configuration mismatch: '+key)
    frozen = freeze_runtime_config({**config, **expected})
    return frozen


def _latest_mandate(conn):
    if not has_table(conn, 'research_commands'):
        return None
    row = conn.execute(
        "SELECT result_json, created_at FROM research_commands WHERE kind='research_mandate' ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    if not row:
        return None
    data = json.loads(row['result_json'])
    mid = data.get('mandate_version') or data.get('version_id')
    return {**data, 'mandate_version': mid, 'version_id': mid} if mid else data


def _read_round_record(conn):
    if has_table(conn, 'research_commands'):
        row = conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='research_round' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if row:
            return json.loads(row['result_json'])
    return None


def _tree_terminal_state(conn):
    if not (has_table(conn, 'execution_state') and has_table(conn, 'jobs')):
        return {}
    row = conn.execute(
        'SELECT s.execution_id, s.config_json, s.active_branch_id, s.active_checkpoint_id, '
        's.tree_status, j.status AS job_status, j.result AS job_result '
        'FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id '
        'ORDER BY s.rowid DESC LIMIT 1'
    ).fetchone()
    if not row:
        return {}
    result = {}
    if row['job_result']:
        try:
            parsed = json.loads(row['job_result'])
            if isinstance(parsed, dict):
                result = parsed
        except (TypeError, ValueError):
            pass
    status = result.get('status') or row['tree_status'] or row['job_status'] or 'no_research_tree'
    final_version_id = result.get('final_version_id')
    if not final_version_id and row['active_checkpoint_id'] and has_table(conn, 'research_tree_checkpoints'):
        ckpt = tree_store.get_checkpoint(conn, row['active_checkpoint_id'])
        if ckpt and ckpt.get('stage') == 'stage_5b':
            final_version_id = ckpt.get('version_id')
    return {'status': status, 'final_version_id': final_version_id}


def initialize_research(workspace, config, *, case_id, contract_version, seed_hashes, reason, artifact_root):
    """Shared native round/rubric adoption for new benchmark workspaces only."""
    db = Database(Path(workspace) / 'research.db')
    try:
        research = ResearchService(db.conn)
        round_key = 'ideabench-round:'+case_id
        round_record = _read_round_record(db.conn)
        if round_record is None:
            from ..policy import research_scope
            mandate = _latest_mandate(db.conn)
            if not mandate:
                raise FrameworkError('mandate_missing', 'Bootstrap mandate is required before starting a benchmark round')
            contract = research.current_contract()
            if not contract or contract.get('version_id') != contract_version:
                raise FrameworkError('contract_conflict', 'Active topic contract does not match startup contract')
            request = {
                'expected_topic_contract_version':contract_version,
                'expected_mandate_version':mandate['mandate_version'],
                'evidence_search_policy':SEARCH_POLICY,
                'completion_target':config['research_tree']['completion_target'],
                'material_carryover':{'paper_ids':[], 'document_sha256s':seed_hashes},
                'reason':reason}
            scope = config.get('research_scope')
            if scope is None and config.get('idea_portfolio'):
                scope = research_scope.portfolio_default()
            if scope is not None:
                request['research_scope'] = research_scope.validate(scope)
            round_id = 'round-' + uuid.uuid4().hex[:16]
            with execution_scope(db, kind='research_round_start', source='cli', actor='ideabench',
                                 config={'mode':'local', 'round_id':round_id,
                                         'research_tree':{'completion_target':config['research_tree']['completion_target']}},
                                 budget_microusd=0, idempotency_key=round_key) as execution:
                round_record = {
                    'round_id': round_id,
                    'idempotency_key': round_key,
                    'topic_contract_version': contract_version,
                    'mandate_version': mandate['mandate_version'],
                    'evidence_search_policy': SEARCH_POLICY,
                    'materials': {'papers': [], 'documents': [{'document_sha256': h} for h in seed_hashes]},
                    'request': request,
                    'execution_id': execution['execution_id'],
                    'created_at': now(),
                }
                with transaction(db.conn):
                    db.conn.execute(
                        'INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) '
                        'VALUES(?,?,?,?,?,?)',
                        (round_key, digest(request), 'research_round', execution['execution_id'], canonical(round_record), now()),
                    )
                RuntimeService(db.conn).finish(execution['execution_id'], result=round_record)
        if round_record.get('idempotency_key') != round_key:
            raise FrameworkError('benchmark_attempt_changed', 'Case round or stage rubrics differ from the frozen pilot')
        stored_target = (round_record.get('request') or {}).get('completion_target')
        if stored_target != config['research_tree']['completion_target']:
            raise FrameworkError('benchmark_attempt_changed', 'The existing round retains its frozen completion target')
        if (rubrics.active(db.conn) or {}).get('protocol') != config['rubric_policy']:
            # Only a new attempt's explicit configuration can adopt a later rubric.
            # Existing artifacts/runs require the separate native migration workflow.
            if db.fetchone('SELECT 1 FROM research_versions LIMIT 1'):
                raise FrameworkError('benchmark_attempt_changed', 'An existing scientific run requires explicit rubric migration')
            proposed = research.review_policy_preview(PLAN_POLICY, rubric_policy=config['rubric_policy'])
            adoption_key = 'ideabench-rubric:'+case_id+':'+config['rubric_policy']
            with execution_scope(db, kind='research_policy_change', source='cli', actor='ideabench',
                    config={'mode':'local', 'round_id':round_record['round_id']},
                    budget_microusd=0, idempotency_key=adoption_key) as execution:
                receipt = research.apply_review_policy(proposed, idempotency_key=adoption_key,
                    execution_context={'source':'cli','actor':'ideabench','execution_id':execution['execution_id'],
                                       'round_id':round_record['round_id']})
                RuntimeService(db.conn).finish(execution['execution_id'], result=receipt)
            publish(Path(artifact_root)/'rubric-adoption.json', receipt)
        if (rubrics.active(db.conn) or {}).get('protocol') != config['rubric_policy']:
            raise FrameworkError('benchmark_attempt_changed', 'Case rubric adoption differs from its frozen configuration')
        effective_scope = (round_record.get('request') or {}).get('research_scope')
        config = {**config, 'round_id':round_record['round_id'],
                  **({'research_scope': effective_scope} if effective_scope is not None else {})}
        publish(Path(artifact_root)/'policy-config.json', config)
        return config
    finally:
        db.close()


def run_case(case_path, root, config, *, mode='live', resume=False,
             bootstrap_options=None, runtime_factory=None):
    """Consume only a public case. No evaluation-directory path is accepted."""
    case = load_case(case_path)
    config = case_config(case, config, mode=mode)
    budget = config['budget_microusd']
    base = Path(root).resolve() / case['case_id']
    request = {'protocol':'ideabench-native-attempt/v1', 'case_sha256':digest(case),
               'config':config, 'policy_run_id':'policy-'+digest(case['case_id'])[:24],
               'source_revision':config.get('source_revision'), 'mode':mode}
    marker = base / 'attempt.json'
    if marker.exists() and not resume:
        raise FrameworkError('benchmark_attempt_exists', 'Use explicit recovery of the frozen attempt; do not rerun the case')
    publish(marker, request)
    files = []
    for index, reference in enumerate(case['references']):
        path = base / 'inputs' / f'reference-{index+1}.md'
        raw = reference_text(reference)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_text() != raw:
                raise FrameworkError('benchmark_input_changed', 'A frozen seed document changed')
        else:
            with path.open('x') as stream:
                stream.write(raw)
        files.append(path)
    options = dict(bootstrap_options or {})
    if options and mode != 'fake':
        raise FrameworkError('benchmark_config_invalid', 'Bootstrap fixture injection is fake-only')
    if config.get('benchmark_input_guidance_version') == TITLED_INPUT_GUIDANCE:
        options['seed_document_titles'] = {
            hashlib.sha256(path.read_bytes()).hexdigest(): ref['title'] for path, ref in zip(files, case['references'])}
    is_v2_tree = (
        config.get('engine') == 'tree'
        or (isinstance(config.get('research_tree'), dict) and config['research_tree'].get('protocol') == 'tree-pipeline/v2')
    )
    if mode == 'live':
        planner_cfg = config.get('topic_model_config') or config.get('author_model_config') or config.get('policy_model_config')
        audit_cfg = config.get('audit_model_config') or config.get('verifier_model_config')
        if planner_cfg:
            options['planner_profile'] = load_profile(planner_cfg)
        if audit_cfg:
            options['audit_profile'] = load_profile(audit_cfg)
    start = bootstrap(base / 'topics', case['topic'], files=files, mode=mode,
        budget_microusd=budget, idempotency_key='ideabench-startup:'+case['case_id'], resume=resume,
        user_constraints=input_constraints(config),
        out_of_scope=['Executing experiments or claiming unperformed results.'],
        planning_context=json.dumps({'source_type':'provided_reference_abstracts', 'references':case['references']}, ensure_ascii=False),
        scope_guidance_version=config.get('scope_guidance_version'),
        startup_contract_version=config.get('startup_contract_version'),
        idea_portfolio=config.get('idea_portfolio'),
        control_cost_policy=config.get('control_cost_policy'),
        dispatch_deadline_epoch=config.get('dispatch_deadline_epoch'),
        scope_audit_protocol=config.get('scope_audit_protocol'),
        require_supplementary_search=(False if is_v2_tree else True),
        evidence_search_policy=(None if is_v2_tree else SEARCH_POLICY), **options)
    if start.get('status') != 'bootstrapped':
        return {'case_id':case['case_id'], 'phase':'bootstrap', **start}
    workspace = Path(start['workspace'])
    publish(workspace / BOUNDARY_FILE, case['source_boundary'])
    if not is_v2_tree:
        config = initialize_research(workspace, config, case_id=case['case_id'], contract_version=start['contract_version'],
            seed_hashes=case['source_boundary']['seed_document_sha256s'], artifact_root=base,
            reason='Start the approved development case from its new bootstrap and exact public seed abstracts.')
    db = Database(workspace / 'research.db')
    try:
        if has_table(db.conn, 'execution_commands'):
            cmd = db.fetchone('SELECT execution_id FROM execution_commands WHERE idempotency_key=?', (request['policy_run_id'],))
            if cmd:
                execution = RuntimeService(db.conn).get_execution(cmd['execution_id'])
                if execution and execution['status'] in {'completed','failed','cancelled'}:
                    return {'case_id':case['case_id'], 'workspace':str(workspace), 'execution_id':execution['execution_id'],
                            'status':execution['status'], 'result':execution['result'], 'replayed':True}
    finally:
        db.close()
    if runtime_factory is not None:
        if mode != 'fake':
            raise FrameworkError('benchmark_config_invalid', 'Runtime fixture injection is fake-only')
        raise FrameworkError('legacy_policy_loop_retired', 'PolicyLoop is retired; use tree-pipeline/v2')
    engine = build_tree_engine(workspace, config)
    try:
        result = engine.run(idempotency_key=request['policy_run_id'])
        return {'case_id':case['case_id'], 'workspace':str(workspace), **result, 'execution_id':engine.execution_id}
    finally:
        engine.close()


def workspace_for(case, root):
    return Path(root).resolve() / case['case_id'] / 'topics' / slug(' '.join(case['topic'].split()))


def export_case(case_path, root, output):
    """Freeze the exact eligible terminal Plan; all other states stay missing."""
    case = load_case(case_path)
    workspace = workspace_for(case, root)
    result = {'schema_version':'ideabench-reviewed-export/v1', 'case_id':case['case_id'],
              'public_case_sha256':digest(case), 'setting':case['setting'], 'split':'development',
              'hypotheses':[], 'status':'missing', 'workspace':str(workspace), 'stages':{}, 'lineage':[]}
    attempt_path = Path(root).resolve() / case['case_id'] / 'attempt.json'
    if attempt_path.is_file():
        attempt = json.loads(attempt_path.read_text())
        if attempt.get('case_sha256') != digest(case):
            raise FrameworkError('benchmark_export_invalid', 'Attempt belongs to another public case')
        result.update(attempt_sha256=digest(attempt), source_revision=attempt.get('source_revision'))
    path = workspace / 'research.db'
    if path.is_file():
        conn = open_readonly_sqlite(path)
        try:
            research = ResearchService(conn)
            result['budget'] = RuntimeService(conn).budget()
            versions = [research.get_version(r[0]) for r in conn.execute('SELECT version_id FROM research_versions ORDER BY rowid')]
            for version in versions:
                stage = result['stages'].setdefault(version['kind'], {'authored':0,'eligible':0})
                stage['authored'] += 1
                stage['eligible'] += int(research.eligibility(version['version_id'])['qualification']=='eligible')
            state = _tree_terminal_state(conn)
            result['terminal'] = state.get('status', 'no_research_tree')
            identity = state.get('final_version_id')
            if state.get('status') == 'plan_reviewed' and identity:
                plan = research.get_version(identity)
                qualification = research.eligibility(identity)
                hypothesis = plan['payload'].get('hypothesis')
                if (plan['kind'] != 'experiment_plan' or qualification['qualification'] != 'eligible'
                        or not qualification['review_completed'] or not isinstance(hypothesis, str) or not hypothesis.strip()):
                    raise FrameworkError('benchmark_export_invalid', 'Terminal Plan lacks its exact qualification/hypothesis')
                pending, seen = [identity], set()
                while pending:
                    current = pending.pop()
                    if current in seen:
                        continue
                    seen.add(current)
                    version = research.get_version(current)
                    if version is None:
                        raise FrameworkError('benchmark_export_invalid', 'An exact dependency is missing')
                    result['lineage'].append(version)
                    pending.extend(d['version_id'] for d in version['dependencies'] if 'version_id' in d)
                if not {'idea','method','proposal','experiment_plan'} <= {v['kind'] for v in result['lineage']}:
                    raise FrameworkError('benchmark_export_invalid', 'Plan lineage is incomplete')
                result.update(status='qualified', plan_version_id=identity, plan_content_hash=plan['content_hash'],
                              qualification=qualification, hypotheses=[' '.join(hypothesis.split())])
            result['executions'] = [dict(r) for r in conn.execute(
                'SELECT s.execution_id,j.status,s.created_at,j.started_at,j.finished_at,s.config_sha256 '
                'FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id ORDER BY s.rowid')]
        finally:
            conn.close()
    else:
        result['terminal'] = 'not_started'
    publish(Path(output) / (case['case_id']+'.json'), result)
    return result
