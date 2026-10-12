"""Explicit local preparation/export/preview/evaluation commands; no hidden download."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation import ai_idea_bench as bench
from evaluation import ai_idea_bench_judging as judging
from evaluation.passage_pilot import freeze


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    prepare = commands.add_parser('prepare')
    prepare.add_argument('--source', type=Path, required=True)
    prepare.add_argument('--generation-dir', type=Path, required=True)
    prepare.add_argument('--evaluation-dir', type=Path, required=True)
    fulltexts = commands.add_parser('bind-fulltexts')
    fulltexts.add_argument('--case', type=Path, required=True)
    fulltexts.add_argument('--materials', type=Path, required=True)
    fulltexts.add_argument('--output', type=Path, required=True)
    export = commands.add_parser('export')
    export.add_argument('--source-run', type=Path, required=True)
    export.add_argument('--output', type=Path, required=True)
    costs = commands.add_parser('costs', help='Saved cumulative costs; never settle pending reservations.')
    costs.add_argument('--source-run', type=Path, required=True)
    costs.add_argument('--history-run', type=Path, action='append', default=[])
    costs.add_argument('--config', type=Path, required=True)
    costs.add_argument('--output', type=Path, required=True)
    diagnostic_preview = commands.add_parser('diagnostic-preview', help='Offline 54-call upper bound; no ledger or model calls.')
    diagnostic_preview.add_argument('--config', type=Path, required=True)
    diagnostic_preview.add_argument('--role', required=True)
    diagnostic_preview.add_argument('--input-token-limit', type=int, required=True)
    diagnostic_preview.add_argument('--context-token-limit', type=int, required=True)
    diagnostic_preview.add_argument('--output', type=Path, required=True)
    diagnostic_replay = commands.add_parser('diagnostic-replay', help='Score saved synthetic-diagnostic responses only.')
    diagnostic_replay.add_argument('--saved', type=Path, required=True)
    diagnostic_replay.add_argument('--output', type=Path, required=True)
    for command in ('preview', 'evaluate'):
        task = commands.add_parser(command)
        task.add_argument('--case', type=Path, required=True)
        task.add_argument('--answer', type=Path, required=True)
        task.add_argument('--source-run', type=Path, required=True)
        task.add_argument('--config', type=Path, required=True)
        task.add_argument('--output', type=Path, required=True)
        if command == 'evaluate':
            task.add_argument('--replay-only', action='store_true')
    args = parser.parse_args(argv)
    read = lambda path: json.loads(path.read_bytes())
    if args.command in {'diagnostic-preview', 'diagnostic-replay'}:
        from evaluation import proposal_diagnostics as diagnostic
        cases = diagnostic.load_cases()
        if args.command == 'diagnostic-preview':
            result = diagnostic.preview_chain(cases, read(args.config), role=args.role,
                input_token_limit=args.input_token_limit, context_token_limit=args.context_token_limit)
        else:
            result = diagnostic.replay_episodes(cases, diagnostic.load_reference(cases), read(args.saved))
        freeze(args.output, result)
        result = {k: v for k, v in result.items() if k not in {'calls', 'episodes', 'parameters'}}
    elif args.command == 'prepare':
        public, private = bench.save_case(args.source, args.generation_dir, args.evaluation_dir, row_offset=0)
        result = dict(case_id=public['case_id'], row_offset=0, source_index=private['source_index'],
            references=len(public['references']), split='development')
    elif args.command == 'bind-fulltexts':
        result = bench.bind_fulltexts(read(args.case), read(args.materials))
        freeze(args.output, result)
        result = dict(references=len(result['references']))
    elif args.command == 'export':
        submission = bench.capture_submission(args.source_run)
        freeze(args.output, submission)
        result = dict(review_status=submission['review_status'], best_of_two=False)
    elif args.command == 'costs':
        from evaluation.ai_idea_bench_costs import capture_costs
        from edara.agent.runtime_registration import CODECS, VALIDATORS
        from edara.agent.store_v2 import AgentStateStoreV2
        with ExitStack() as stack:
            stores = [stack.enter_context(AgentStateStoreV2.open(path, codecs=CODECS, validators=VALIDATORS,
                writable=False, audit_on_open=False, allow_codec_superset=True))
                for path in [args.source_run, *args.history_run]]
            result = capture_costs(read(args.config)['campaign'], views=[store.view() for store in stores])
        freeze(args.output, result)
        result = dict(totals=result['totals'], unattributed_calls=result['unattributed_calls'],
                      scope_budget=result['scope_budget'])
    else:
        public, private, config = read(args.case), read(args.answer), read(args.config)
        if args.command == 'preview':
            result = judging.preview(public, private, bench.capture_submission(args.source_run), config)
            freeze(args.output, result)
            result = {k:v for k,v in result.items() if k != 'calls'}
        else:
            from edara.agent.campaign_budget import CampaignLedger
            from edara.agent.runtime_registration import CODECS, VALIDATORS
            from edara.agent.store_v2 import AgentStateStoreV2
            with AgentStateStoreV2.open(args.source_run, codecs=CODECS, validators=VALIDATORS,
                    writable=False, audit_on_open=False, allow_codec_superset=True) as store:
                with CampaignLedger(config['campaign'], scope_id=judging.SCOPE) as ledger:
                    report = judging.evaluate(public, private, view=store.view(), config=config,
                        ledger=ledger, root=args.output, replay_only=args.replay_only)
            result = {k:report[k] for k in ('status', 'planned_calls', 'scored_calls')}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
