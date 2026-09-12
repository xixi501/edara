"""Read-only, partial ARAC diagnosis of an already exported research snapshot."""
from __future__ import annotations

import hashlib
import html
import json
import copy
import difflib
import re
from pathlib import Path

from edara.agent.contracts import canonical_json_bytes
from edara.agent.store_v2 import ObjectRef, StateStoreError
from .arac_proposal_rules import _judge_prompt, validate_judge_response

PACKET_SCHEMA = 'edara.current-artifact-diagnosis-packet/v1'
REPORT_SCHEMA = 'edara.current-artifact-diagnosis/v1'
CARD_SCHEMA = 'edara.diagnostic-execution-card/v2'
DESIGN_SCHEMAS = {
    'candidate': 'edara.hypothesis-candidate/v1',
    'method': 'edara.method-design/v1',
    'experiment_plan': 'edara.minimum-experiment-plan/v2',
    'evidence_view': 'edara.proposal-evidence-view/v3',
}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def packet_from_export(export_raw, verdict_raw):
    """Check original exported bytes and the matching recorded full-audit result.

    This is not a new full Store audit or a completed-Proposal qualification.
    Only design materials enter the judge packet: no code, checker, trials,
    scores, scientific review conclusions, or model conversations.
    """
    exported, verdict = json.loads(export_raw), json.loads(verdict_raw)
    state = exported['state_ref']
    if (verdict['state_ref'] != state or verdict['audit']['head'] != state
            or verdict['audit']['verdict'] != 'passed'):
        raise StateStoreError('Diagnosis requires the matching recorded audited snapshot.')
    rows = {}
    for row in exported['materials']:
        ref = ObjectRef.parse(row['ref'])
        value = row['value']
        if ref.object_schema not in set(DESIGN_SCHEMAS.values()) | {CARD_SCHEMA}:
            continue
        raw = canonical_json_bytes(value)
        if (digest(raw) != ref.sha256 or len(raw) != ref.size_bytes
                or ref.run_id != state['run_id'] or value.get('schema_version') != ref.object_schema):
            raise StateStoreError('Exported diagnosis material differs from its original reference.')
        rows[ref.sha256] = row
    cards = [row for row in rows.values() if row['ref']['object_schema'] == CARD_SCHEMA]
    if len(cards) != 1:
        raise StateStoreError('Choose one unambiguous current execution card before diagnosis.')
    card = cards[0]
    selected = {'execution_card': card}
    for name, schema in DESIGN_SCHEMAS.items():
        row = rows.get(card['value'][name + '_sha256'])
        if row is None or row['ref']['object_schema'] != schema:
            raise StateStoreError('Diagnosis lacks a card-bound design component.')
        selected[name] = row
    method, experiment = selected['method']['value'], selected['experiment_plan']['value']
    for value in (method, experiment):
        if value['candidate_sha256'] != selected['candidate']['ref']['sha256']:
            raise StateStoreError('Diagnosis contains mixed candidate versions.')
    if experiment['method_sha256'] != selected['method']['ref']['sha256']:
        raise StateStoreError('Diagnosis contains mixed method versions.')
    proposal = json.dumps({key: row['value'] for key, row in selected.items()},
                          ensure_ascii=False, sort_keys=True, indent=2)
    return dict(schema_version=PACKET_SCHEMA, source_state_ref=state,
        source_export_sha256=digest(export_raw), source_verdict_sha256=digest(verdict_raw),
        recorded_audit='passed_at_source_snapshot', target_status='partial_exploratory_design',
        material_refs={key: row['ref'] for key, row in selected.items()},
        proposal=proposal, proposal_sha256=digest(proposal.encode()),
        exclusions=['implementation', 'checker', 'trial_outputs', 'formal_results',
                    'reviewer_verdicts', 'model_conversations'],
        related_work=dict(status='not_assessed', score=None, max_score=5,
                          reason='No complete retrieval history in this bounded snapshot.'),
        benchmark_accessibility=dict(status='not_verified', score=None, max_score=5,
                                     reason='No independent resource-loading check in this diagnosis.'))


def judge_messages(packet, case_root):
    if packet['schema_version'] != PACKET_SCHEMA or digest(packet['proposal'].encode()) != packet['proposal_sha256']:
        raise StateStoreError('Diagnosis proposal changed after freezing.')
    prompt, system = _judge_prompt(packet['proposal'], None, Path(case_root))
    prompt += '''\nThis is an explicitly incomplete exploratory design, not a completed paper.
Score only the 30 model-judged Proposal points against the original topic and supplied principles.
Missing evidence earns no inferred credit. Distinguish limited topic coverage from errors within
the declared local experiment. A useful synthetic mechanism study need not already prove real
diffusion-model quality. Explain this distinction within deduction reasons; do not rewrite the
design or supply a solution. Do not score Experiment, Synthesis, title recall, or accessibility.
The research used an open literature time range, not ARAC's mid-2025 cutoff. This is a preliminary
artifact diagnosis, not an official benchmark score or a ranking against other frameworks.
You have no trial results, code-review verdicts, or checker scores: do not infer them.
Write deduction reasons and diagnostic reasons in Simplified Chinese; preserve exact evidence quotes.
'''
    return [dict(role='system', content=system), dict(role='user', content=prompt)]


def score_response(packet, response):
    judge = validate_judge_response(response, packet['proposal'])
    subtotal = (sum(row['score'] for row in judge['principles'])
                + judge['proposal_details']['score'] + judge['benchmark_rationality']['score'])
    return dict(schema_version=REPORT_SCHEMA, source_state_ref=packet['source_state_ref'],
        packet_sha256=digest(canonical_json_bytes(packet)), proposal_sha256=packet['proposal_sha256'],
        target_status=packet['target_status'], judge=judge, assessed_score=subtotal, assessed_maximum=30,
        related_work=packet['related_work'], benchmark_accessibility=packet['benchmark_accessibility'],
        proposal_total=None, proposal_maximum=40, total_100=None,
        experiment=dict(status='not_assessed', score=None, max_score=35),
        synthesis=dict(status='not_assessed', score=None, max_score=25),
        comparison='E-DARA artifact only; paper aggregate scores are contextual references, not same-task ranks.',
        scientific_boundary='No formal experiment effectiveness or completed-paper claim.')


def inspect_unaccepted_response(packet, response):
    """Inspect retained judge output without promoting it to an accepted score.

    The original payload and quotes remain unchanged. A misplaced diagnostics
    array may be projected for display. Evidence membership is audited separately
    from shape/ranges, and an affected scoring section receives no checked credit.
    """
    projected = copy.deepcopy(response)
    projections = []
    if 'diagnostics' in projected and 'diagnostics' not in projected.get('proposal_details', {}):
        projected['proposal_details']['diagnostics'] = projected.pop('diagnostics')
        projections.append(dict(source='/diagnostics', target='/proposal_details/diagnostics',
                                operation='display_projection_only'))
    sections = [(f'principle_{row["principle_number"]}', row, 3) for row in projected['principles']]
    sections += [('proposal_details', projected['proposal_details'], 10),
                 ('benchmark_rationality', projected['benchmark_rationality'], 5)]
    def quotes(row):
        if 'diagnostics' in row:
            for diagnostic in row['diagnostics']:
                for index, quote in enumerate(diagnostic['evidence']):
                    yield diagnostic['dimension'] + '/' + str(index), quote
        else:
            for index, quote in enumerate(row['evidence']):
                yield str(index), quote
    # Reuse the existing field/range checks on a temporary corpus. This does not
    # establish source membership or produce an accepted scientific evaluation.
    all_quotes = [quote for _, row, _ in sections for _, quote in quotes(row)]
    validate_judge_response(projected, packet['proposal'] + '\n' + '\n'.join(all_quotes))
    candidates = []
    def source_strings(value, path=''):
        if isinstance(value, str):
            for sentence in re.split(r'(?<=[.!?])\s+(?=[A-Z])', value):
                candidates.append((path, sentence))
        elif isinstance(value, dict):
            for key, item in value.items(): source_strings(item, path + '/' + key)
        elif isinstance(value, list):
            for index, item in enumerate(value): source_strings(item, path + '/' + str(index))
    source_strings(json.loads(packet['proposal']))
    audits = []
    for name, row, maximum in sections:
        citations = []
        for location, quote in quotes(row):
            exact = quote in packet['proposal']
            item = dict(location=location, original_quote=quote, exact_match=exact)
            if not exact:
                path, sentence = max(candidates, key=lambda item: difflib.SequenceMatcher(None, quote, item[1]).ratio())
                item.update(nearest_source_candidate=sentence, source_json_path=path,
                            candidate_is_not_accepted_quote=True)
            citations.append(item)
        audits.append(dict(section=name, model_score=row['score'], maximum=maximum,
            status='exact_quotes_checked' if all(c['exact_match'] for c in citations) else 'citation_review_needed',
            citations=citations))
    checked = [row for row in audits if row['status'] == 'exact_quotes_checked']
    return dict(schema_version=REPORT_SCHEMA, status='preliminary_score_obtained_strict_citations_failed',
        source_state_ref=packet['source_state_ref'], packet_sha256=digest(canonical_json_bytes(packet)),
        proposal_sha256=packet['proposal_sha256'], target_status=packet['target_status'],
        original_judge=response, judge=projected, format_projections=projections,
        original_model_score=sum(row['model_score'] for row in audits), assessed_maximum=30,
        assessed_score=None, citation_checked_score=sum(row['model_score'] for row in checked),
        citation_checked_maximum=sum(row['maximum'] for row in checked), section_audit=audits,
        strict_validation='not_passed', related_work=packet['related_work'],
        benchmark_accessibility=packet['benchmark_accessibility'], proposal_total=None,
        proposal_maximum=40, total_100=None, experiment=dict(status='not_assessed', score=None, max_score=35),
        synthesis=dict(status='not_assessed', score=None, max_score=25),
        scope='Only shape/range and exact quote membership were checked; model scientific judgments are not independently endorsed.')


def render_markdown(report):
    judged = report['judge']
    partial = report.get('strict_validation') == 'not_passed'
    score_line = (f"**Judge 原始给分：{report['original_model_score']:g} / 30；严格引用验收未通过。**\n\n"
        f"逐字引用核查通过的分项小计：{report['citation_checked_score']:g} / {report['citation_checked_maximum']:g}。"
        "这只核查引用及结构，不独立认可模型的科学判断；不能把小计折算为完整分数。"
        if partial else f"**已评分：{report['assessed_score']:g} / 30。**")
    lines = ['# E-DARA 当前产物的 ARAC 初步诊断', '',
        f"固定状态：`{report['source_state_ref']['run_id']}` / `{report['source_state_ref']['sequence']}`。", '',
        score_line + ' Proposal完整满分40，本次另10分未核实；不折算100分。', '',
        '本次仅评价已冻结的局部探索设计。Judge未读取试跑成绩、checker成绩、代码或既有接受结论。', '',
        '| 项目 | 得分 | 理由 |', '|---|---:|---|']
    for row in judged['principles']:
        reason = row['deduction_reason'].replace('|', '\\|').replace('\n', ' ')
        lines.append(f"| 原则{row['principle_number']} | {row['score']:g} / 3 | {reason} |")
    for label, key, maximum in [('设计详细性与自洽', 'proposal_details', 10), ('基准选择合理性', 'benchmark_rationality', 5)]:
        row = judged[key]
        reason = row['deduction_reason'].replace('|', '\\|').replace('\n', ' ')
        lines.append(f"| {label} | {row['score']:g} / {maximum} | {reason} |")
    if partial:
        lines += ['', '## 本次响应的引用核查', '',
            '上表全部保留Judge原始分数。顶层diagnostics仅为展示移入proposal_details，原响应未改写。',
            '下列分项包含非逐字引文，未计入已核查小计；候选原句仅用于人工核对，没有自动替换或补词。']
        for section in report['section_audit']:
            if section['status'] != 'citation_review_needed': continue
            lines += ['', f"- `{section['section']}`：{section['model_score']:g} / {section['maximum']:g} 原始分，引用待复核。"]
            for citation in section['citations']:
                if citation['exact_match']: continue
                lines += ['', '**Judge原引文：**', '', '> ' + citation['original_quote'], '',
                          '**冻结材料中的邻近原句（未自动认定等价）：**', '',
                          '> ' + citation['nearest_source_candidate'], '',
                          f"材料位置：`{citation['source_json_path']}`。"]
    lines += ['', '文献召回：not_assessed；资源可获得性：not_verified。Experiment和Synthesis不评分。', '',
        '这是对原始课题覆盖与现有设计的诊断。局部合成机制检查的解释范围，与完整diffusion模型实验不同。',
        '使用的研究材料未执行mid-2025检索截止；模型和任务条件也与论文不同，不能作为严格ARAC复现或框架排名。', '',
        '## 已发表结果的背景参考', '',
        '以下是论文Table 3的跨课题总体均分，不是12047同题分数，不与本次30分直接排名。', '',
        '| 框架 | Proposal40 | Experiment35 | Synthesis25 | 论文总分100 |',
        '|---|---:|---:|---:|---:|',
        '| AutoResearchClaw | 24.02 | 26.49 | 17.39 | 67.90 |',
        '| ARIS | 23.14 | 24.76 | 17.00 | 64.90 |',
        '| AI-Scientist-v2 | 20.99 | 21.49 | 19.20 | 61.68 |',
        '| ClaudeCode | 15.30 | 26.57 | 12.66 | 54.53 |', '',
        '[ARAC论文及评分说明](https://arxiv.org/html/2608.12788#S3.SS2)', '',
        '完整证据引句与各项诊断保存在同目录' + ('preliminary-score.json' if partial else 'score.json') + '；原请求、响应与费用另行保存。']
    return '\n'.join(lines) + '\n'


def render_html(report):
    esc = lambda value: html.escape(str(value))
    judged = report['judge']
    rows = []
    scored = [(f"原则{r['principle_number']}", r, 3) for r in judged['principles']]
    scored += [('设计详细性与自洽', judged['proposal_details'], 10),
               ('基准选择合理性', judged['benchmark_rationality'], 5)]
    for label, row, maximum in scored:
        quotes = ''.join('<blockquote>'+esc(text)+'</blockquote>' for text in row.get('evidence', []))
        rows.append('<tr><td>'+esc(label)+'</td><td>'+esc(row['score'])+' / '+str(maximum)
            +'</td><td>'+esc(row['deduction_reason'])
            +('<details><summary>产物证据</summary>'+quotes+'</details>' if quotes else '')+'</td></tr>')
    state = report['source_state_ref']
    partial = report.get('strict_validation') == 'not_passed'
    displayed_score = report['original_model_score'] if partial else report['assessed_score']
    citation_notice = ''
    if partial:
        citation_notice = ('<p><strong>以上为Judge原始给分；严格引用验收未通过。</strong>逐字引用核查通过的分项小计为 '
            + esc(report['citation_checked_score']) + ' / ' + esc(report['citation_checked_maximum'])
            + '，仅核查结构与引用，不独立认可科学判断，不折算完整分数。</p>')
        for section in report['section_audit']:
            if section['status'] != 'citation_review_needed': continue
            citation_notice += '<details><summary>' + esc(section['section']) + '：非逐字引用，需复核</summary>'
            for citation in section['citations']:
                if citation['exact_match']: continue
                citation_notice += ('<p>Judge原引文</p><blockquote>' + esc(citation['original_quote'])
                    + '</blockquote><p>冻结材料邻近原句（未自动认定等价）</p><blockquote>'
                    + esc(citation['nearest_source_candidate']) + '</blockquote><code>'
                    + esc(citation['source_json_path']) + '</code>')
            citation_notice += '</details>'
        citation_notice += '<p>diagnostics层级只做留痕展示投影；原始响应、评分和引句均保留。</p>'
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>E-DARA 当前产物初评</title><style>'
        'body{max-width:1080px;margin:36px auto;padding:20px;font:16px/1.75 system-ui;background:#f4f6fa;color:#172033}'
        '.card,table{background:#fff;border-radius:12px;padding:24px;margin:20px 0}h1{line-height:1.4}'
        '.score{font-size:42px;color:#2459a6}table{width:100%;border-collapse:collapse}th,td{border-bottom:1px solid #dfe5ed;padding:14px;text-align:left;vertical-align:top}'
        'td:nth-child(1){min-width:90px}td:nth-child(2){white-space:nowrap}blockquote{margin:12px 0;padding:12px;background:#f4f7fb;border-left:3px solid #7598c2;white-space:pre-wrap;overflow-wrap:anywhere}'
        '.muted{color:#576477}code{overflow-wrap:anywhere}details{margin-top:10px}a{color:#2459a6}</style>'
        '<h1>E-DARA 当前产物的 ARAC 初步诊断</h1><p class="muted">固定产物 · 独立评价 · 未形成整篇论文得分</p>'
        '<section class="card"><div class="score">'+esc(displayed_score)+' / 30</div>' + citation_notice +
        '<p>这是已评分部分。Proposal完整满分40，文献召回5分未评，资源实际可获得性5分未核实。<strong>不折算100分。</strong></p>'
        '<p>Judge只读取设计与来源材料，没有试跑成绩、checker成绩、实验代码或既有设计接受结论。Experiment与Synthesis本次不评分。</p></section>'
        '<table><thead><tr><th>项目</th><th>得分</th><th>诊断与来源</th></tr></thead><tbody>'+''.join(rows)+'</tbody></table>'
        '<section class="card"><h2>如何理解这些分数</h2><p>评分针对原始课题的原则覆盖及设计自洽。局部合成机制实验可以提供有限信息，但不能自动替代完整diffusion模型实验。</p>'
        '<p>研究材料采用开放时间范围，未执行ARAC的mid-2025检索截止；模型及任务条件也不同。因此不能将此分数当作官方ARAC结果或同题框架排名。</p>'
        '<p>论文的总体均分仅作为背景，详见<a href="说明.md">说明MD</a>。本次未运行或重新评分其它框架。</p></section>'
        '<section class="card"><h2>固定来源</h2><p>run：<code>'+esc(state['run_id'])+'</code><br>提交序号：'
        +esc(state['sequence'])+'<br>状态hash：<code>'+esc(state['sha256'])+'</code></p>'
        '<p><a href="' + ('preliminary-score.json' if partial else 'score.json') + '">完整评分JSON</a> · <a href="packet.json">冻结被评产物</a> · <a href="freeze.json">来源清单</a> · '
        '<a href="https://arxiv.org/html/2608.12788#S3.SS2">ARAC评分原则</a></p></section></html>')
