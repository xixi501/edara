"""Benchmark adapters: existing AI Idea Bench and isolated KDD IdeaBench."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.entrypoints import execution_cli, restore_cli, cli_origin
from ..bench.case import (list_cases, load_public_case, materialize, p2_manifest_for_row,
                          papers_for_row)
from ..bench.pipeline import run_row


def _parser():
    p = argparse.ArgumentParser(description="Research benchmark preparation, native runs and frozen exports")
    c = p.add_subparsers(dest="command", required=True)
    aiib_prepare = c.add_parser('aiib-prepare')
    for name in ('source', 'selection', 'papers', 'output'):
        aiib_prepare.add_argument('--'+name, type=Path, required=True)
    aiib_prepare.add_argument('--parser-python', type=Path, required=True,
        help='Existing isolated parser Python; identity screening uses local PDFium without model calls')
    aiib_run = c.add_parser('aiib-run-batch')
    for name in ('batch', 'root', 'config'):
        aiib_run.add_argument('--'+name, type=Path, required=True)
    aiib_run.add_argument('--mode', choices=('fake','live'), default='fake')
    aiib_run.add_argument('--total-budget-microusd', type=int, required=True)
    aiib_run.add_argument('--prior-consumed-microusd', type=int, required=True)
    aiib_run.add_argument('--overall-cap-microusd', type=int, required=True)
    aiib_run.add_argument('--max-active', type=int, default=2)
    aiib_run.add_argument('--max-admitted', type=int)
    aiib_export = c.add_parser('aiib-export')
    aiib_export.add_argument('--root', type=Path, required=True)
    aiib_export.add_argument('--output', type=Path, required=True)
    candidates = c.add_parser('ideabench-candidates')
    candidates.add_argument('--source', type=Path, required=True)
    candidates.add_argument('--output', type=Path, required=True)
    prepare = c.add_parser('ideabench-prepare')
    prepare.add_argument('--source', type=Path, required=True)
    prepare.add_argument('--eligibility', type=Path, required=True)
    prepare.add_argument('--output', type=Path, required=True)
    comparison = c.add_parser('ideabench-comparison-prepare')
    comparison.add_argument('--batch', type=Path, required=True)
    comparison.add_argument('--output', type=Path, required=True)
    comparison.add_argument('--ordinals', nargs='+', type=int, required=True)
    comparison.add_argument('--prior-consumed-microusd', type=int, required=True)
    comparison.add_argument('--total-cap-microusd', type=int, default=100_000_000)
    direct = c.add_parser('ideabench-direct')
    direct.add_argument('--case', type=Path, required=True)
    direct.add_argument('--root', type=Path, required=True)
    direct.add_argument('--profile', type=Path, required=True)
    direct.add_argument('--source-revision', required=True)
    direct.add_argument('--budget-microusd', type=int, default=1_000_000)
    for name in ('ideabench-run','ideabench-export'):
        sub = c.add_parser(name)
        sub.add_argument('--case', type=Path, required=True)
        sub.add_argument('--root', type=Path, required=True)
        if name == 'ideabench-run':
            sub.add_argument('--config', type=Path, required=True)
            sub.add_argument('--mode', choices=('fake','live'), default='fake')
            sub.add_argument('--resume', action='store_true')
        else:
            sub.add_argument('--output', type=Path, required=True)
    idea_export = c.add_parser('ideabench-export-ideas')
    idea_export.add_argument('--batch', type=Path, required=True)
    idea_export.add_argument('--root', type=Path, action='append', required=True)
    idea_export.add_argument('--output', type=Path, required=True)
    external = c.add_parser('ideabench-import-external')
    external.add_argument('--case', type=Path, required=True)
    external.add_argument('--input', type=Path, required=True)
    external.add_argument('--output', type=Path, required=True)
    external.add_argument(
        '--arm',
        choices=('evoscientist', 'ai-scientist-v2'),
        default='evoscientist',
    )
    freeze_eval = c.add_parser('ideabench-freeze-evaluation')
    freeze_eval.add_argument('--batch', type=Path, required=True)
    freeze_eval.add_argument('--official-data', type=Path, required=True)
    freeze_eval.add_argument('--exports', type=Path, required=True)
    freeze_eval.add_argument('--output', type=Path, required=True)
    freeze_eval.add_argument('--arm', choices=('system','direct'))
    freeze_idea = c.add_parser('ideabench-freeze-idea-evaluation')
    freeze_idea.add_argument('--batch', type=Path, required=True)
    freeze_idea.add_argument('--official-data', type=Path, required=True)
    freeze_idea.add_argument('--exports', type=Path, required=True)
    freeze_idea.add_argument('--output', type=Path, required=True)
    freeze_idea.add_argument(
        '--arm',
        choices=('edara','evoscientist','ai-scientist-v2'),
        required=True,
    )
    freeze_idea.add_argument('--per-case-cap-microusd', type=int, default=500_000)
    idea_report = c.add_parser('ideabench-idea-report')
    for name in ('edara-bundle','edara-judge','edara-semantic',
                 'evoscientist-bundle','evoscientist-judge','evoscientist-semantic'):
        idea_report.add_argument('--'+name, dest=name.replace('-','_'), type=Path, required=True)
    idea_report.add_argument('--output', type=Path, required=True)
    idea_report_v2 = c.add_parser('ideabench-idea-report-v2')
    for name in (
        'edara-bundle','edara-judge','edara-semantic',
    ):
        idea_report_v2.add_argument(
            '--' + name,
            dest=name.replace('-', '_'),
            type=Path,
            required=True,
        )
    for name in (
        'evoscientist-bundle','evoscientist-judge','evoscientist-semantic',
        'ai-scientist-v2-bundle','ai-scientist-v2-judge',
        'ai-scientist-v2-semantic',
    ):
        idea_report_v2.add_argument(
            '--' + name,
            dest=name.replace('-', '_'),
            type=Path,
            required=False,
        )
    idea_report_v2.add_argument('--output', type=Path, required=True)
    maturity = c.add_parser('ideabench-export-maturity')
    maturity.add_argument('--batch', type=Path, required=True)
    maturity.add_argument('--root', type=Path, action='append', required=True)
    maturity.add_argument('--output', type=Path, required=True)
    maturity.add_argument('--stage', choices=('proposal', 'plan'), required=True)
    portfolio_report = c.add_parser('idea-portfolio-report')
    portfolio_report.add_argument('--workspace', type=Path, required=True)
    portfolio_report.add_argument('--portfolio-id')
    portfolio_report.add_argument('--output', type=Path, required=True)
    judge = c.add_parser('ideabench-judge')
    judge.add_argument('--bundle', type=Path, required=True)
    judge.add_argument('--official-source', type=Path, required=True)
    judge.add_argument('--profile', type=Path, required=True)
    judge.add_argument('--output', type=Path, required=True)
    judge.add_argument('--alternate-judge-model', help='Explicit alternative model; must match the profile and is frozen separately from GPT-4o results')
    semantic = c.add_parser('ideabench-semantic')
    semantic.add_argument('--bundle', type=Path, required=True)
    semantic.add_argument('--output', type=Path, required=True)
    semantic.add_argument('--python', type=Path, help='Python in the isolated official metric environment')
    inspect = c.add_parser("inspect")
    inspect.add_argument("--case", type=Path, required=True)
    listing = c.add_parser("list")
    listing.add_argument("--root", type=Path, required=True)
    mat = c.add_parser("materialize")
    mat.add_argument("--case", type=Path, required=True)
    mat.add_argument("--pdf-root", type=Path, required=True)
    mat.add_argument("--output", type=Path, required=True)
    papers = c.add_parser("papers")
    papers.add_argument("--row", type=Path, required=True)
    manifest = c.add_parser("p2-manifest")
    manifest.add_argument("--row", type=Path, required=True)
    manifest.add_argument("--output", type=Path, required=True)
    pipeline = c.add_parser("run-row")
    pipeline.add_argument("--row", type=Path, required=True)
    pipeline.add_argument("--workspace", type=Path, required=True)
    pipeline.add_argument("--mode", choices=("fake", "live"), default="fake")
    pipeline.add_argument("--parser-config", type=Path)
    pipeline.add_argument("--parser-workspace", type=Path)
    pipeline.add_argument("--model-config", type=Path)
    pipeline.add_argument("--critic-config", type=Path)
    pipeline.add_argument("--p2-budget-microusd", type=int, default=5_000_000)
    pipeline.add_argument("--p3-budget-microusd", type=int, default=1_000_000)
    pipeline.add_argument("--p4b-budget-microusd", type=int, default=1_000_000)
    pipeline.add_argument("--review-model-config", dest="review_model_configs", type=Path, action="append", default=[])
    pipeline.add_argument("--review-arbiter-model-config", type=Path)
    pipeline.add_argument("--topic-contract", type=Path)
    return execution_cli(p, ("run-row",))


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == 'aiib-prepare':
            from .aiib import prepare
            value = prepare(args.source,args.selection,args.papers,args.output,parser_python=args.parser_python)
            _print({'batch_id':value['batch_id'],'cases':len(value['entries'])})
            return 0
        if args.command == 'aiib-run-batch':
            from .aiib_batch import run_batch
            value = run_batch(args.batch,args.root,json.loads(args.config.read_text()),mode=args.mode,
                total_budget_microusd=args.total_budget_microusd,max_active=args.max_active,max_admitted=args.max_admitted,
                prior_consumed_microusd=args.prior_consumed_microusd,overall_cap_microusd=args.overall_cap_microusd)
            _print({'planned_denominator':value['planned_denominator'],'qualified_count':value['qualified_count'],
                    'batch_error':value['batch_error']})
            return 1 if value['batch_error'] else 0
        if args.command == 'aiib-export':
            from .aiib_batch import export_cohort
            value = export_cohort(args.root,args.output)
            _print({'planned_denominator':value['planned_denominator'],'qualified_count':value['qualified_count']})
            return 0
        if args.command == 'ideabench-candidates':
            from .ideabench import candidates, publish
            values = candidates(args.source)
            publish(args.output, values)
            _print({'output':str(args.output), 'candidates':len(values)})
            return 0
        if args.command == 'ideabench-prepare':
            from .ideabench import prepare
            _print(prepare(args.source, args.eligibility, args.output))
            return 0
        if args.command == 'ideabench-comparison-prepare':
            from .ideabench_comparison import prepare_comparison
            result = prepare_comparison(args.batch, args.output, args.ordinals,
                prior_consumed_microusd=args.prior_consumed_microusd, total_cap_microusd=args.total_cap_microusd)
            print(json.dumps(result, ensure_ascii=False, indent=2)); return 0
        if args.command == 'ideabench-direct':
            from .ideabench_direct import run_direct
            from ..policy.runtime import load_profile
            result = run_direct(args.case, args.root, load_profile(args.profile),
                source_revision=args.source_revision, budget_microusd=args.budget_microusd)
            _print({k: result.get(k) for k in ('case_id', 'status', 'reason', 'budget')})
            return 0 if result['status'] == 'generated' else 1
        if args.command == 'ideabench-run':
            from .ideabench_run import run_case
            value = run_case(args.case, args.root, json.loads(args.config.read_text()), mode=args.mode, resume=args.resume)
            _print(value)
            return 0 if value.get('status') in {'plan_reviewed','completed'} else 1
        if args.command == 'ideabench-export':
            from .ideabench_run import export_case
            value = export_case(args.case, args.root, args.output)
            _print({k:v for k,v in value.items() if k not in {'lineage','qualification'}})
            return 0
        if args.command == 'ideabench-export-ideas':
            from .ideabench_idea import export_idea_batch
            value = export_idea_batch(args.batch, args.root, args.output)
            _print({k:value[k] for k in ('planned_denominator','available','missing')})
            return 0 if value['available'] else 1
        if args.command == 'ideabench-import-external':
            from .ideabench_idea import import_external_candidate
            value = import_external_candidate(
                args.case, args.input, args.output, arm=args.arm)
            _print({k:value.get(k) for k in ('case_id','arm','status','candidate_sha256','missing_reason')})
            return 0 if value['status'] == 'available' else 1
        if args.command == 'ideabench-freeze-evaluation':
            from .ideabench_eval import freeze_evaluation
            value = freeze_evaluation(args.batch, args.exports, args.output, source=args.official_data, arm=args.arm)
            _print({'output':str(args.output), 'planned_denominator':value['planned_denominator']})
            return 0
        if args.command == 'ideabench-freeze-idea-evaluation':
            from .ideabench_eval import freeze_idea_evaluation
            value = freeze_idea_evaluation(args.batch, args.exports, args.output, source=args.official_data,
                arm=args.arm, per_case_cap_microusd=args.per_case_cap_microusd)
            _print({'output':str(args.output), 'planned_denominator':value['planned_denominator'],
                    'available':sum(case['status']=='available' for case in value['cases'])})
            return 0
        if args.command == 'ideabench-idea-report':
            from .ideabench_idea_report import build_idea_report
            value = build_idea_report(
                edara_bundle=args.edara_bundle, edara_judge=args.edara_judge,
                edara_semantic=args.edara_semantic,
                evoscientist_bundle=args.evoscientist_bundle,
                evoscientist_judge=args.evoscientist_judge,
                evoscientist_semantic=args.evoscientist_semantic,
                output=args.output,
            )
            _print({'report':str(args.output/'report.json'), 'paired_denominator':value['paired_denominator']})
            return 0
        if args.command == 'ideabench-idea-report-v2':
            from .ideabench_idea_report_v2 import build_three_arm_idea_report
            value = build_three_arm_idea_report(
                edara_bundle=args.edara_bundle,
                edara_judge=args.edara_judge,
                edara_semantic=args.edara_semantic,
                evoscientist_bundle=args.evoscientist_bundle,
                evoscientist_judge=args.evoscientist_judge,
                evoscientist_semantic=args.evoscientist_semantic,
                ai_scientist_v2_bundle=args.ai_scientist_v2_bundle,
                ai_scientist_v2_judge=args.ai_scientist_v2_judge,
                ai_scientist_v2_semantic=args.ai_scientist_v2_semantic,
                output=args.output,
            )
            _print({
                'report': str(args.output / 'report.json'),
                'planned_denominator': value['planned_denominator'],
            })
            return 0
        if args.command == 'ideabench-export-maturity':
            from .ideabench_maturity import export_maturity_batch
            value = export_maturity_batch(
                args.batch,
                args.root,
                args.output,
                stage=args.stage,
            )
            _print({
                'stage': args.stage,
                'planned_denominator': value['planned_denominator'],
                'available': value['available'],
                'missing': value['missing'],
            })
            return 0 if value['available'] else 1
        if args.command == 'idea-portfolio-report':
            from .idea_portfolio_report import write_report

            value = write_report(args.workspace, args.output, args.portfolio_id)
            _print({
                'output': str(args.output),
                'portfolio_id': value['portfolio']['portfolio_id'],
                'trusted_yield': value['portfolio']['trusted_yield'],
                'winner_version_id': value['portfolio']['winner_version_id'],
            })
            return 0
        if args.command == 'ideabench-judge':
            from .ideabench_eval import judge_bundle, load_protocol
            from ..policy.runtime import load_profile
            value = judge_bundle(args.bundle, load_protocol(args.official_source), load_profile(args.profile), args.output,
                                 alternate_judge_model=args.alternate_judge_model)
            _print({'cases':len(value), 'results':str(args.output)})
            return 0
        if args.command == 'ideabench-semantic':
            from .ideabench_eval import semantic_scores
            value = semantic_scores(args.bundle, args.output, python=args.python)
            _print({'cases':len(value['cases']), 'results':str(args.output)})
            return 0
        if args.command == "inspect":
            case = load_public_case(args.case)
            _print({"case_id": case["case_id"], "topic": case["topic"], "split": case["split"],
                    "references": len(case["references"]), "setting": case["setting"]})
            return 0
        if args.command == "list":
            _print({"cases": list_cases(args.root)})
            return 0
        if args.command == "materialize":
            _print(materialize(args.case, pdf_root=args.pdf_root, output_dir=args.output))
            return 0
        if args.command == "papers":
            _print({"papers": [{"reference_id": item.reference_id, "title": item.title,
                                "path": str(item.path)} for item in papers_for_row(args.row)]})
            return 0
        if args.command == "p2-manifest":
            value = p2_manifest_for_row(args.row)
            args.output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            _print({"manifest": str(args.output), "documents": len(value["documents"])})
            return 0
        if args.command == "run-row":
            result = run_row(args.row, args.workspace, mode=args.mode,
                             parser_config=args.parser_config, parser_workspace=args.parser_workspace,
                             model_config=args.model_config, critic_config=args.critic_config,
                             p2_budget_microusd=args.p2_budget_microusd,
                             p3_budget_microusd=args.p3_budget_microusd,
                             p4b_budget_microusd=args.p4b_budget_microusd,
                             review_model_configs=args.review_model_configs,
                             review_arbiter_model_config=args.review_arbiter_model_config,
                             topic_contract=args.topic_contract,
                             execution_context=cli_origin(args, "edara-bench", include_arguments=True))
            _print(result)
            return 0 if result.get("status") == "done" else 1
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "execution_error", "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, ensure_ascii=False),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
