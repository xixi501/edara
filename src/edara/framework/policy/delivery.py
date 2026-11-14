"""Read-only delivery of saved progress, including incomplete research.

This is a projection of R1/R2 records, not a publication or qualification
command. In particular it does not replace the qualified-Plan bench export.
"""
from __future__ import annotations

from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3

from ..domain.contracts import FrameworkError
from ..execution.read_scope import scoped_read
from ..execution.service import RuntimeService
from ..execution.store import digest, has_table, row, rows
from ..research.reviews import get_bundle
from ..research.service import ResearchService
from . import research_rounds


def _decoded(record):
    return {key[:-5] if key.endswith('_json') else key:
            json.loads(value) if key.endswith('_json') and value is not None else value
            for key, value in record.items()}


@scoped_read
def snapshot(conn, *, policy_run_id=None):
    """Read one consistent snapshot; a damaged projection retains its raw record."""
    run = None
    if has_table(conn, 'policy_runs'):
        if policy_run_id:
            run = row(conn, 'SELECT * FROM policy_runs WHERE policy_run_id=?', (policy_run_id,))
        else:
            run = row(conn, 'SELECT * FROM policy_runs WHERE '
                      "json_extract(config_json,'$.round_id') IS ? ORDER BY rowid DESC LIMIT 1",
                      (research_rounds.scope_id(conn),))
    pending = None
    if (run is None or not policy_run_id) and has_table(conn, 'execution_state'):
        # A Policy owner may fail before _record_run. Resolve only its exact
        # command or the current round's newest owner; never fabricate a row.
        selector = ("json_extract(j.payload,'$.policy_run_id')=?" if policy_run_id else
                    "json_extract(s.config_json,'$.round_id') IS ? ORDER BY j.rowid DESC LIMIT 1")
        matches = rows(conn, "SELECT s.execution_id,s.config_json,"
                       "json_extract(j.payload,'$.policy_run_id') AS policy_run_id FROM execution_state s "
                       "JOIN jobs j ON j.job_id=s.execution_id "
                       "WHERE json_extract(j.payload,'$.kind')='policy' "
                       "AND " + selector, (policy_run_id if policy_run_id else research_rounds.scope_id(conn),))
        owner = matches[0] if len(matches) == 1 else None
        if owner and not policy_run_id and (not run or run['execution_id'] != owner['execution_id']):
            run = row(conn, 'SELECT * FROM policy_runs WHERE execution_id=? ORDER BY rowid DESC LIMIT 1',
                      (owner['execution_id'],)) if has_table(conn, 'policy_runs') else None
        pending = owner if owner and run is None else None
    if policy_run_id and run is None and pending is None:
        raise FrameworkError('policy_run_missing', 'The requested Policy run does not exist or has no unique execution owner')
    scoped_record = run or pending
    scope = (json.loads(scoped_record['config_json']).get('round_id') if scoped_record
             else research_rounds.scope_id(conn))
    with research_rounds.historical_scope(conn, scope):
        return _snapshot(conn, run, scope, pending=pending, requested_policy_run_id=policy_run_id)


def _snapshot(conn, run, scope, *, pending=None, requested_policy_run_id=None):
    diagnostics = []
    if pending:
        diagnostics.append({'section':'policy_run', 'code':'policy_run_not_started',
                            'message':'The exact execution exists but failed or is waiting before its Policy row was recorded.'})

    def read(label, function, fallback=None):
        # Preserve the stored science when a derived eligibility/definition view
        # is unavailable. Failure is explicit and never grants qualification.
        try:
            return function()
        except (FrameworkError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
            diagnostics.append({'section': label, 'code': getattr(error, 'code', type(error).__name__),
                                'message': str(error)})
            return fallback

    service, runtime = ResearchService(conn), RuntimeService(conn)
    artifacts, reviews = [], []
    if has_table(conn, 'research_versions'):
        predicate, args = research_rounds.version_predicate(conn)
        versions = rows(conn, 'SELECT v.* FROM research_versions v WHERE ' + predicate + ' ORDER BY v.rowid', args)
        heads = {v['version_id'] for v in rows(conn, 'SELECT version_id FROM research_heads')}
        for stored in versions:
            identity = stored['version_id']
            value = read('version:' + identity, lambda: service.get_version(identity),
                         {'version_id': identity, 'kind': stored['kind'], 'stored_record': stored})
            value['is_head'] = identity in heads
            value['eligibility'] = (read('eligibility:' + identity, lambda: service.eligibility(identity))
                                    if value['is_head'] and value['kind'] != 'topic_contract' else None)
            artifacts.append(value)
        ids = {v['version_id'] for v in artifacts}
        if has_table(conn, 'research_review_bundles'):
            for stored in rows(conn, 'SELECT * FROM research_review_bundles ORDER BY rowid'):
                binding = read('review-binding:' + stored['bundle_id'], lambda: json.loads(stored['binding_json']), {})
                if binding.get('version_id') in ids:
                    reviews.append(read('review:' + stored['bundle_id'],
                        lambda: get_bundle(conn, stored['bundle_id']), {'stored_record': stored}))

    history = {}
    for name in ('problems', 'requests', 'responses', 'conclusions'):
        table = 'policy_science_' + name
        history[name] = []
        if has_table(conn, table):
            for stored in rows(conn, f'SELECT * FROM {table} ORDER BY rowid'):
                value = read(table + ':' + str(stored.get(name[:-1] + '_id', '')), lambda: _decoded(stored))
                if value and value.get('data', {}).get('round_id') == scope:
                    history[name].append(value)

    execution_id = (run or pending or {}).get('execution_id')
    execution = read('execution', lambda: runtime.get_execution(execution_id)) if execution_id else None
    if execution:
        # Source configuration is identified by the frozen Policy hash; do not
        # turn a user-facing delivery into an export of provider configuration.
        execution = {key: value for key, value in execution.items() if key not in {'config', 'command'}}
    policy = ({key: run.get(key) for key in ('policy_run_id', 'execution_id', 'status', 'error',
               'started_at', 'ended_at', 'config_sha256', 'mode', 'policy_model', 'audit_model')} if run else None)
    qualified = [v['version_id'] for v in artifacts if v['kind'] == 'experiment_plan'
                 and (v.get('eligibility') or {}).get('qualification') == 'eligible']
    from .plan_completion import completeness
    complete = [read('plan-completeness:'+v['version_id'], lambda v=v: completeness(conn, v['version_id']), {'complete':False})
                for v in artifacts if v['kind']=='experiment_plan' and v.get('is_head')]
    complete = [v for v in complete if v['complete']]
    limited_novelty = {v['version_id'] for v in complete if v.get('innovation_supported') is False}
    qualified = [identity for identity in qualified if identity not in limited_novelty]
    result = {'schema_version': 'edara.research-progress/v1', 'round_id': scope,
              'topic_contract': read('topic_contract', service.current_contract),
              'policy_run': policy, 'execution': execution,
              'topic_budget': read('topic_budget', runtime.budget),
              'delivery_status': 'qualified_plan_available' if qualified else 'complete_plan_with_limits' if complete else 'partial',
              'complete_plan_version_ids':[v['version_id'] for v in complete], 'plan_delivery_details':complete,
              'qualified_plan_version_ids': qualified, 'artifacts': artifacts, 'reviews': reviews,
              'scientific_history': history, 'diagnostics': diagnostics,
              'boundary': 'Saved progress only. Runtime completion, scientific qualification and experimental '
                          'validation are separate. Historical problems are not automatically marked resolved; '
                          'consult exact-version reviews and current eligibility. This export authorizes no action.'}
    if pending:
        result['requested_policy_run_id'] = requested_policy_run_id or pending['policy_run_id']
    from .science import PolicyScienceService
    from ..research import candidate_comparison as comparison
    mandate = read('mandate', lambda: PolicyScienceService(conn).mandate())
    if comparison.config_from_mandate(mandate):
        status = read('candidate_comparison', lambda: comparison.project_status(conn, service, mandate,
            [v for v in artifacts if v.get('is_head')]))
        records = []
        if has_table(conn, 'research_candidate_comparisons'):
            artifact_ids = {v['version_id'] for v in artifacts}
            for stored in rows(conn, 'SELECT comparison_id,receipt_json FROM research_candidate_comparisons ORDER BY rowid'):
                receipt = json.loads(stored['receipt_json'])
                if set(receipt['candidate_version_ids']) <= artifact_ids:
                    records.append(read('comparison:'+stored['comparison_id'], lambda: {
                        **comparison.get(conn, stored['comparison_id']),
                        'verification': comparison.recompute(conn, stored['comparison_id'])}))
        selected = read('selected_candidate', service.current_selection)
        selected_id = (selected or {}).get('version_id')
        novelty = 'unconfirmed'
        if status and status['comparison'] and selected_id in status['candidate_version_ids']:
            alias = chr(ord('A') + status['candidate_version_ids'].index(selected_id))
            novelty = next(p['novelty_status'] for p in status['comparison']['priority'] if p['candidate_ref'] == alias)
        result['candidate_comparison'] = {
            'status': status, 'records': records, 'selected_idea_version_id': selected_id,
            'selected_idea_novelty_status': novelty,
            'boundary': 'Novelty is assessed only within cited supplied work. Unconfirmed novelty does not imply novelty or scientific failure; independent Plan qualification is reported separately.',
        }
    result['snapshot_sha256'] = digest(result)
    return result


def load(workspace, *, policy_run_id=None):
    path = (Path(workspace) / 'research.db').resolve()
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        return snapshot(conn, policy_run_id=policy_run_id)


def render_html(value):
    """Standalone, escaped view; no model rewriting or remote assets."""
    def show(data):
        if isinstance(data, dict):
            return '<dl>' + ''.join('<dt>' + escape(str(k)) + '</dt><dd>' + show(v) + '</dd>'
                                    for k, v in data.items()) + '</dl>'
        if isinstance(data, list):
            return '<ul>' + ''.join('<li>' + show(v) + '</li>' for v in data) + '</ul>' if data else '<p>无</p>'
        return '<p>' + escape('未记录' if data is None else str(data)) + '</p>'

    count = len(value['qualified_plan_version_ids'])
    body = ('<h1>研究成果与运行交付</h1><p>合格 Plan：' + str(count) + '；保存版本：' +
            str(len(value['artifacts'])) + '。未通过审核的内容仍是草稿。</p>'
            '<p>运行结束不等于科学通过；设计通过不等于实验已验证。以下内容来自已保存记录。</p>')
    body += '<p>完整 Plan：'+str(len(value.get('complete_plan_version_ids', [])))+'；完整交付与科学评审资格分别统计。</p>'
    if 'candidate_comparison' in value:
        body += '<h2>候选比较与新颖性边界</h2>' + show(value['candidate_comparison'])
    for title, data in (('当前研究目标与范围', value['topic_contract']),
                        ('运行状态', value['policy_run']), ('执行与恢复状态', value['execution']),
                        ('Topic 累计费用（microUSD）', value['topic_budget']),
                        ('读取问题', value['diagnostics'])):
        body += '<h2>' + title + '</h2>' + show(data)
    body += '<h2>研究版本、依赖与证据</h2>'
    for artifact in value['artifacts']:
        status = (artifact.get('eligibility') or {}).get('qualification', '历史版本／资格未计算')
        body += ('<details><summary>' + escape(artifact['kind'] + ' · ' + artifact['version_id'] + ' · ' + status) +
                 '</summary>' + show(artifact) + '</details>')
    body += '<h2>独立评审</h2><p>以下保留原评审结果；完整输入包和原始回复保存在 JSON 交付中。</p>'
    for review in value['reviews']:
        fields = ('attempt_id', 'reviewer_id', 'model_family', 'status', 'result', 'error_code', 'error', 'call_ids')
        summary = {key: child for key, child in review.items() if key not in {'packet', 'attempts'}}
        summary['attempts'] = [{key: attempt.get(key) for key in fields} for attempt in review.get('attempts', [])]
        body += ('<details><summary>' + escape(review.get('stage', '') + ' · ' + review.get('bundle_id', '') +
                 ' · ' + review.get('status', '读取异常')) + '</summary>' + show(summary) + '</details>')
    body += '<h2>问题、用户决定与结论历史（不推定已解决）</h2>' + show(value['scientific_history'])
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>研究成果交付</title><style>body{font:16px/1.6 system-ui;max-width:1050px;margin:40px auto;padding:0 20px;'
            'color:#223}p{white-space:pre-wrap;overflow-wrap:anywhere}dt,summary{font-weight:600}dd{margin-left:20px}'
            'details{border:1px solid #ccd;padding:12px;margin:12px 0}h2{margin-top:32px}</style>' + body +
            '<p>Snapshot SHA-256: ' + escape(value['snapshot_sha256']) + '</p></html>')


def export(workspace, output, *, policy_run_id=None):
    """Append a content-addressed delivery; existing snapshots are never replaced."""
    from ..experiments.resources import publish_bytes

    value = load(workspace, policy_run_id=policy_run_id)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    name = 'research-progress-' + value['snapshot_sha256']
    paths = {}
    for suffix, content in (('json', json.dumps(value, ensure_ascii=False, indent=2) + '\n'),
                            ('html', render_html(value))):
        path = output / (name + '.' + suffix)
        publish_bytes(path, content.encode('utf-8'))
        paths[suffix] = str(path.resolve())
    return {'snapshot_sha256': value['snapshot_sha256'], 'delivery_status': value['delivery_status'], **paths}
