"""Observe a bounded real research prefix through the product runtime; choose no research actions."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
from pathlib import Path

from edara.agent import runtime
from edara.agent.plan_state import read_plan
from edara.agent.store_v2 import ObjectRef
from edara.agent.runtime_config import load_config
from edara.agent.runtime_export import export_payload
from edara.artifacts import atomic_write_json


def collect(store):
    view = store.view()
    attempts = [view.read_object(ref) for _, ref in view.references('action_attempts')]
    turns = [view.read_object(ref) for _, ref in view.references('turn_decisions')]
    attempts.sort(key=lambda a: a['source_state_ref']['sequence'])
    turns.sort(key=lambda a: a['source_state_ref']['sequence'])
    decisions = [dict(source_state_ref=t['source_state_ref'], selected_action=t['selected_action'],
                      decision=t['policy_decision'], policy_view_ref=t['policy_view_ref'])
                 for t in turns if t['mode'] == 'policy']
    sources = [dict(ref=ref.as_dict(), artifact=view.read_object(ref))
               for _, ref in view.references('research_artifacts') if ref.object_schema in {
                   'edara.literature-query-plan/v2', 'edara.literature-search-receipt/v2',
                   'edara.candidate-review/v2', 'edara.literature-shortlist/v2', 'edara.reading-selection/v1',
                   'edara.atom-extraction-plan/v2', 'edara.technical-atom-set/v2',
                   'edara.atom-extraction-plan/v3', 'edara.technical-atom-set/v3',
                   'edara.fulltext-receipt/v1', 'edara.fulltext-receipt/v2', 'edara.parsed-paper/v1', 'edara.source-chunk-index/v1',
                   'edara.technical-atom-set/v1', 'edara.atom-review/v1', 'edara.atom-focus-portfolio/v1'}]
    material_choices = []
    for decision in decisions:
        fixed = view.read_object(ObjectRef.parse(decision['policy_view_ref']))
        chosen = set(decision['decision'].get('material_ids', []))
        material_choices.append(dict(source_state_ref=decision['source_state_ref'],
            capability=decision['selected_action']['capability_id'],
            intent=decision['decision'].get('research_intent'),
            selected=[m for m in fixed.get('materials', []) if m['material_id'] in chosen],
            available_material_count=len(fixed.get('materials', [])),
            action_menu_utf8_bytes=len(json.dumps(fixed['legal_actions'],ensure_ascii=True,separators=(',',':')).encode()),
            materials_utf8_bytes=len(json.dumps(fixed.get('materials',[]),ensure_ascii=True,separators=(',',':')).encode())))
    atom_sets = [s for s in sources if s['artifact']['schema_version'].startswith('edara.technical-atom-set/')]
    reviews = {s['artifact']['atom_set_sha256']:s['artifact'] for s in sources
               if s['artifact']['schema_version']=='edara.atom-review/v1'}
    allocations = []
    for source in sources:
        if source['artifact']['schema_version'] not in {'edara.atom-extraction-plan/v2','edara.atom-extraction-plan/v3'}:
            continue
        for assignment in source['artifact']['assignments']:
            from edara.agent.research_evidence_contracts import atom_assignment_id
            task_id = atom_assignment_id(assignment)
            extracted = [(a,sets['ref']['sha256']) for sets in atom_sets
                         if sets['artifact']['extraction_plan_sha256']==source['ref']['sha256']
                         for a in sets['artifact']['atoms'] if (
                             a['atom_id'] in sets['artifact']['assignment_atoms'].get(task_id,[])
                             if 'assignment_atoms' in sets['artifact'] else a['candidate_id']==assignment['candidate_id'])]
            allocations.append(dict(plan_ref=source['ref'],assignment_id=task_id,**assignment,actual_count=len(extracted),
                atoms=[dict(atom_id=a['atom_id'],role=a['technical_atom']['atom_role'],
                    topic_relevance=a['technical_atom']['topic_relevance'],
                    source_bindings={k:v for k,v in a.items() if k!='technical_atom'},
                    review=next((i for i in reviews.get(sha,{}).get('items',[]) if i['atom_id']==a['atom_id']),None))
                       for a,sha in extracted]))
    reading_outcomes = []
    acquired = {}
    for s in sources:
        if s['artifact']['schema_version'] in {'edara.fulltext-receipt/v1','edara.fulltext-receipt/v2'}:
            receipt=s['artifact']
            plan=view.read_object(view.reference('research_artifacts',receipt['plan_sha256']))
            acquired[(plan['shortlist_sha256'],receipt['candidate_id'])]=receipt['status']
    from edara.agent.research_capability_routing import outputs_by_node
    node_outputs=outputs_by_node(view)
    selected_papers = {}
    for _,ref in view.references('atomization_requests'):
        request=view.read_object(ref)
        turn=view.read_object(ObjectRef.parse(request['turn_ref']))
        if turn['selected_action']['capability_id']!='literature.fulltext.acquire':
            continue
        fixed=view.read_object(ObjectRef.parse(turn['policy_view_ref']))
        chosen=set(turn['policy_decision'].get('material_ids',[]))
        for m in fixed.get('materials',[]):
            if m['material_id'] in chosen:
                for candidate in m['binding']['material_ids']:
                    for node_id in m['binding']['dependencies']:
                        selected_papers[(node_outputs[node_id]['shortlist_sha256'],candidate)]=turn['policy_decision']['reason_code']
    for source in sources:
        reading=source['artifact']
        if reading['schema_version']!='edara.reading-selection/v1':
            continue
        candidates=view.read_object(view.reference('research_artifacts',reading['candidate_set_sha256']))['candidates']
        titles={c['candidate_id']:c['title'] for c in candidates}
        for item in reading['items']:
            cid=item['candidate_id']; key=(source['ref']['sha256'],cid); observed=acquired.get(key)
            reading_outcomes.append(dict(reading_ref=source['ref'],candidate_id=cid,title=titles[cid],
                review_verdict=item['verdict'],review_reason=item['reason_code'],
                reading_status=observed or ('selected' if key in selected_papers else 'not_selected'),
                selection_reason=selected_papers.get(key,'No separate deferral reason was recorded; not selected does not mean rejected.')))
    contexts = [dict(ref=r.as_dict(),**{k:v for k,v in view.read_object(r).items()
                if k in {'role','token_count','token_limit','retrieval_token_count','retrieval_token_limit','tokenizer_identity'}})
                for _,r in view.references('contexts')]
    calls = [view.read_object(r) for _,r in view.references('model_calls')]
    output_feedback = [view.read_object(r) for _,r in view.references('output_feedback')]
    output_compositions = [view.read_object(r) for _,r in view.references('output_compositions')]
    output_reuses = [view.read_object(r) for _,r in view.references('output_reuses')]
    failed = [a for a in attempts if a['result']['state'] in {'failed', 'rejected'}]
    following = [d for d in decisions if d['selected_action']['action_type'] == 'propose_plan_delta'
                 and any(a['source_state_ref']['sequence'] < d['source_state_ref']['sequence'] for a in failed)]
    return dict(decisions=decisions, attempts=attempts, sources=sources,
                material_choices=material_choices, reading_outcomes=reading_outcomes, extraction_allocations=allocations, contexts=contexts, model_calls=calls,
                output_feedback=output_feedback, output_compositions=output_compositions, output_reuses=output_reuses,
                token_accounting="Context and menu counts are conservative UTF-8 bounds; actual model usage is recorded separately in model_calls.",
                decisions_after_failed_feedback=following,
                interpretation='Model decisions after failed feedback are recorded for inspection; order alone does not prove their scientific quality.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--topic', required=True, type=Path)
    parser.add_argument('--run-dir', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--live', action='store_true', required=True)
    parser.add_argument('--boundary', choices=('stage0', 'stage1'), default='stage0')
    args = parser.parse_args(argv)
    boundary_capability = 'literature.shortlist.verify' if args.boundary == 'stage0' else 'literature.atom.focus'
    output = runtime.local_directory(args.output, must_exist=False)
    output.mkdir(parents=True, exist_ok=False)
    config = load_config(args.config, target='evidence-prefix')
    schema = 'edara.stage0-observation/v1' if args.boundary == 'stage0' else 'edara.research-prefix-observation/v1'
    report = dict(schema_version=schema, scope=args.boundary + ' boundary; no W11/Proposal completion claim',
        package_sources=runtime.package_sources(), config_sha256=hashlib.sha256(args.config.read_bytes()).hexdigest(),
        topic_sha256=hashlib.sha256(args.topic.read_bytes()).hexdigest(), verdict='failed')
    with runtime.create_run(args.run_dir, topic_path=args.topic, config=config, target='evidence-prefix') as agent:
        try:
            def shortlisted():
                return any(n['capability_id'] == boundary_capability and n['state'] == 'verified'
                           for n in read_plan(agent.store.view())['nodes'])
            while agent.loop.status()['status'] == 'running' and not shortlisted():
                agent.loop.step(created_at=runtime.now(), policy_model=agent.policy)
                atomic_write_json(output/'progress.json', agent.loop.status())
            if shortlisted():
                agent.loop.pause(created_at=runtime.now(), reason_code=args.boundary + '_acceptance_boundary')
            report.update(status=agent.loop.status(), audit=agent.store.verify(), **collect(agent.store))
            report['verdict'] = 'passed' if shortlisted() else 'inconclusive'
            atomic_write_json(output/'agent-export.json', export_payload(agent.store))
        except Exception as error:
            report.update(error_type=type(error).__name__, error=str(error), status=agent.loop.status())
            try:
                report.update(audit=agent.store.verify(), **collect(agent.store))
            except Exception as audit_error:
                report['audit_error_type'] = type(audit_error).__name__
        atomic_write_json(output/'report.json', report)
    rows = ''.join('<tr><td>' + html.escape(str(a['source_state_ref']['sequence'])) + '</td><td>'
        + html.escape(a['action_type']) + '</td><td>' + html.escape(a['result']['state']) + '</td><td>'
        + html.escape(a['result']['reason_code']) + '</td></tr>' for a in report.get('attempts', []))
    choice_rows = ''.join('<tr><td>'+html.escape(c['capability'] or '')+'</td><td>'
        +html.escape(' | '.join(m['description'] for m in c['selected']))+'</td><td>'
        +html.escape(json.dumps(c['intent'],ensure_ascii=False))+'</td></tr>' for c in report.get('material_choices',[]))
    reading_rows = ''.join('<tr><td>'+html.escape(r['title'])+'</td><td>'+html.escape(r['review_verdict'])
        +'</td><td>'+html.escape(r['reading_status'])+'</td><td>'+html.escape(r['selection_reason'])+'</td></tr>'
        for r in report.get('reading_outcomes',[]))
    allocation_rows = ''.join('<tr><td>'+html.escape(a['candidate_id'])+'</td><td>'
        +str(a['max_atoms'])+' / '+str(a['actual_count'])+'</td><td>'+html.escape(', '.join(a['roles']))
        +'</td><td>'+html.escape(a['reason'])+'</td></tr>' for a in report.get('extraction_allocations',[]))
    page = '<!doctype html><meta charset="utf-8"><title>研究前缀真实检查</title><style>' \
           'body{max-width:1100px;margin:40px auto;font:16px system-ui}td,th{padding:10px;border-bottom:1px solid #ddd}' \
           'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f5f7;padding:20px}</style>' \
           '<h1>研究前缀真实检查</h1><p>' + html.escape(report['verdict']) \
           + '；本报告不代表 W11 或 Proposal 完成。</p><table><tr><th>状态序号</th><th>能力</th><th>结果</th><th>原因</th></tr>' \
           + rows + '</table><h2>Agent 材料选择与研究意图</h2><table><tr><th>Skill</th><th>已选择材料</th><th>意图</th></tr>' + choice_rows + '</table><h2>阅读与评审</h2><table><tr><th>论文</th><th>单篇评审</th><th>阅读结果</th><th>选择原因</th></tr>' + reading_rows + '</table><h2>按论文提取</h2><p>计划为上限，未选择不等于科学拒绝。原始评审与阅读资格见明细。</p><table><tr><th>论文</th><th>上限 / 实际</th><th>技术角色</th><th>理由</th></tr>' + allocation_rows + '</table><details><summary>决策、查询、来源和审计明细</summary><pre>' \
           + html.escape(json.dumps(report, ensure_ascii=False, indent=2)) + '</pre></details>'
    (output/'report.html').write_text(page, encoding='utf-8')
    print(json.dumps({'verdict':report['verdict'], 'report':str(output/'report.json')}, ensure_ascii=True))
    return 0 if report['verdict'] == 'passed' else 2 if report['verdict'] == 'inconclusive' else 1


if __name__ == '__main__':
    raise SystemExit(main())
