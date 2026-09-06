"""Observe a bounded real research prefix through the product runtime; choose no research actions."""
from __future__ import annotations

import argparse
import hashlib
import html
import json
from pathlib import Path

from edara.agent import runtime
from edara.agent.plan_state import read_plan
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
                   'edara.candidate-review/v2', 'edara.literature-shortlist/v2',
                   'edara.fulltext-receipt/v1', 'edara.parsed-paper/v1', 'edara.source-chunk-index/v1',
                   'edara.technical-atom-set/v1', 'edara.atom-review/v1', 'edara.atom-focus-portfolio/v1'}]
    failed = [a for a in attempts if a['result']['state'] in {'failed', 'rejected'}]
    following = [d for d in decisions if d['selected_action']['action_type'] == 'propose_plan_delta'
                 and any(a['source_state_ref']['sequence'] < d['source_state_ref']['sequence'] for a in failed)]
    return dict(decisions=decisions, attempts=attempts, sources=sources,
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
    page = '<!doctype html><meta charset="utf-8"><title>研究前缀真实检查</title><style>' \
           'body{max-width:1100px;margin:40px auto;font:16px system-ui}td,th{padding:10px;border-bottom:1px solid #ddd}' \
           'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f5f7;padding:20px}</style>' \
           '<h1>研究前缀真实检查</h1><p>' + html.escape(report['verdict']) \
           + '；本报告不代表 W11 或 Proposal 完成。</p><table><tr><th>状态序号</th><th>能力</th><th>结果</th><th>原因</th></tr>' \
           + rows + '</table><details><summary>决策、查询、来源和审计明细</summary><pre>' \
           + html.escape(json.dumps(report, ensure_ascii=False, indent=2)) + '</pre></details>'
    (output/'report.html').write_text(page, encoding='utf-8')
    print(json.dumps({'verdict':report['verdict'], 'report':str(output/'report.json')}, ensure_ascii=True))
    return 0 if report['verdict'] == 'passed' else 2 if report['verdict'] == 'inconclusive' else 1


if __name__ == '__main__':
    raise SystemExit(main())
