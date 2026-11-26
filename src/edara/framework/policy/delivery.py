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
from ..storage.readonly import readonly_connection
from . import research_rounds


def _read_mandate(conn):
    if not has_table(conn, 'research_commands'):
        return None
    items = []
    for saved in rows(conn, "SELECT result_json, created_at FROM research_commands WHERE kind='research_mandate' ORDER BY rowid"):
        item = json.loads(saved['result_json'])
        mid = item.get('mandate_version') or item.get('version_id')
        if mid:
            items.append({**item, 'mandate_version': mid, 'version_id': mid, 'created_at': item.get('created_at') or saved['created_at']})
    if research_rounds.active_id(conn) is not None:
        scope = research_rounds.scope_id(conn)
        items = [v for v in items if v.get('round_id') == scope]
    return {**items[-1], 'version_id': items[-1]['mandate_version']} if items else None


def _final_review_required(conn):
    if not has_table(conn, 'execution_state'):
        return False
    scope = research_rounds.scope_id(conn)
    clause = "WHERE json_extract(config_json,'$.round_id') IS ?" if scope is not None or research_rounds.active_id(conn) is not None else ""
    args = (scope,) if clause else ()
    for item in rows(conn, f"SELECT config_json FROM execution_state {clause} ORDER BY rowid DESC LIMIT 1", args):
        try:
            return bool(json.loads(item['config_json']).get('final_plan_review_required'))
        except (TypeError, ValueError):
            pass
    return False


def _plan_completeness(conn, version_id):
    from ..experiments.models import ExperimentPlan
    from ..research.candidate_comparison import project_status
    from ..research.design_oversight import is_exploratory, novelty_review, protocol
    from ..research.reviews import evaluate_bundle

    kinds = ('idea', 'method', 'proposal', 'experiment_plan')
    service, chain, pending = ResearchService(conn), {}, [version_id]
    while pending:
        identity = pending.pop()
        version = service.get_version(identity)
        if not version or service._version_issues(version):
            return {'complete': False, 'reason': 'missing_or_stale_version', 'version_id': identity}
        if version['kind'] in chain:
            if chain[version['kind']]['version_id'] != identity:
                return {'complete': False, 'reason': 'incompatible_scientific_chain'}
            continue
        chain[version['kind']] = version
        pending.extend(d['version_id'] for d in version['dependencies'])
    if set(chain) != set(kinds):
        return {'complete': False, 'reason': 'incomplete_author_chain'}
    plan = ExperimentPlan.model_validate(chain['experiment_plan']['payload']).model_dump(mode='json')
    required = ('objective', 'hypothesis', 'conditions', 'protocol', 'analysis', 'decision_rules', 'resource_requirements')
    if any(not plan.get(k) for k in required) or not chain['proposal']['payload'].get('method'):
        return {'complete': False, 'reason': 'missing_plan_section'}
    qualifications = {k: service.eligibility(v['version_id']) for k, v in chain.items()}
    exploratory = is_exploratory(protocol(conn))
    plan_qualification = qualifications['experiment_plan']
    if (exploratory or _final_review_required(conn)) and not plan_qualification.get('review_completed'):
        return {'complete': False, 'reason': 'final_plan_review_required'}
    novelty = plan_qualification.get('novelty_status', 'unconfirmed')
    if exploratory and 'novelty_status' not in plan_qualification:
        novelty = novelty_review(evaluate_bundle(conn, plan_qualification.get('review_bundle_id')))
    if exploratory and (novelty == 'duplicate' or qualifications['method'].get('novelty_status') == 'duplicate'):
        return {'complete': False, 'reason': 'duplicate_contribution'}
    if exploratory:
        status = project_status(conn, service, _read_mandate(conn), service.snapshot()['artifacts'])
        if not status or chain['idea']['version_id'] not in status['eligible_version_ids']:
            return {'complete': False, 'reason': 'candidate_comparison_selection_required'}
    return {
        'complete': True,
        'version_id': version_id,
        'chain': {k: v['version_id'] for k, v in chain.items()},
        **({'novelty_status': novelty, 'innovation_supported': novelty == 'contrast_supported'} if exploratory else {}),
        'scientific_qualification': qualifications['experiment_plan']['qualification'],
        'review_completed': bool(qualifications['experiment_plan'].get('review_completed')),
        'unresolved': [
            {
                'kind': k,
                'version_id': chain[k]['version_id'],
                'qualification': q,
                'requirements': chain[k]['requirements'],
                'limitations': chain[k]['payload'].get('limitations', []),
            }
            for k, q in qualifications.items()
        ],
        'execution_authorized': False,
        'empirically_validated': False,
    }


@scoped_read
def snapshot(conn, *, policy_run_id=None):
    """Read one consistent snapshot; a damaged projection retains its raw record."""
    owner = None
    if has_table(conn, 'execution_state'):
        if policy_run_id:
            matches = rows(conn, "SELECT s.execution_id,s.config_json,s.config_sha256,"
                           "COALESCE(json_extract(j.payload,'$.policy_run_id'),s.execution_id) AS policy_run_id "
                           "FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id "
                           "WHERE json_extract(j.payload,'$.kind')='policy' "
                           "AND (json_extract(j.payload,'$.policy_run_id')=? OR s.execution_id=?) "
                           "ORDER BY j.rowid DESC LIMIT 1", (policy_run_id, policy_run_id))
        else:
            matches = rows(conn, "SELECT s.execution_id,s.config_json,s.config_sha256,"
                           "COALESCE(json_extract(j.payload,'$.policy_run_id'),s.execution_id) AS policy_run_id "
                           "FROM execution_state s JOIN jobs j ON j.job_id=s.execution_id "
                           "WHERE json_extract(j.payload,'$.kind')='policy' "
                           "AND json_extract(s.config_json,'$.round_id') IS ? ORDER BY j.rowid DESC LIMIT 1",
                           (research_rounds.scope_id(conn),))
        owner = matches[0] if len(matches) == 1 else None
    if policy_run_id and owner is None:
        raise FrameworkError('policy_run_missing', 'The requested Policy run does not exist or has no unique execution owner')
    scope = (json.loads(owner['config_json']).get('round_id') if owner
             else research_rounds.scope_id(conn))
    with research_rounds.historical_scope(conn, scope):
        return _snapshot(conn, owner, scope, requested_policy_run_id=policy_run_id)


def _snapshot(conn, owner, scope, *, requested_policy_run_id=None):
    diagnostics = []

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

    history = {name: [] for name in ('problems', 'requests', 'responses', 'conclusions')}
    cmd_map = {'research_problem': 'problems', 'research_request': 'requests',
               'research_response': 'responses', 'research_conclusion': 'conclusions'}
    if has_table(conn, 'research_commands'):
        for stored in rows(conn, 'SELECT kind,result_json,created_at FROM research_commands ORDER BY rowid'):
            bucket = cmd_map.get(stored['kind'])
            if not bucket:
                continue
            value = read('research_commands:' + stored['kind'], lambda s=stored: json.loads(s['result_json']))
            if value and value.get('round_id') == scope:
                history[bucket].append({'data': value, 'created_at': stored['created_at']})

    execution_id = (owner or {}).get('execution_id')
    execution = read('execution', lambda: runtime.get_execution(execution_id)) if execution_id else None
    policy = ({'policy_run_id': owner.get('policy_run_id'), 'execution_id': execution_id,
               'status': execution.get('status'), 'error': execution.get('error'),
               'started_at': execution.get('started_at'), 'ended_at': execution.get('finished_at'),
               'config_sha256': owner.get('config_sha256'),
               'mode': (execution.get('config') or {}).get('mode')}
              if owner and execution else None)
    if execution:
        # Source configuration is identified by the frozen Policy hash; do not
        # turn a user-facing delivery into an export of provider configuration.
        execution = {key: value for key, value in execution.items() if key not in {'config', 'command'}}
    qualified = [v['version_id'] for v in artifacts if v['kind'] == 'experiment_plan'
                 and (v.get('eligibility') or {}).get('qualification') == 'eligible']
    complete = [read('plan-completeness:'+v['version_id'], lambda v=v: _plan_completeness(conn, v['version_id']), {'complete':False})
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
    from ..research import candidate_comparison as comparison
    mandate = read('mandate', lambda: _read_mandate(conn))
    if comparison.config_from_mandate(mandate):
        status = read('candidate_comparison', lambda: comparison.project_status(conn, service, mandate,
            [v for v in artifacts if v.get('is_head')]))
        records = []
        artifact_ids = {v['version_id'] for v in artifacts}
        for stored in comparison._all_comparisons(conn):
            if set(stored.get('receipt', {}).get('candidate_version_ids', ())) <= artifact_ids:
                cid = stored['comparison_id']
                records.append(read('comparison:' + cid, lambda cid=cid, stored=stored: {
                    **stored, 'verification': comparison.recompute(conn, cid)}))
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
    with readonly_connection(path) as conn:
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
