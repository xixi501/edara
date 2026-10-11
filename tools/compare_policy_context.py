"""Freeze, preview or execute the bounded offline Policy context comparison."""
import argparse
import json
from pathlib import Path
import sys

# Direct execution keeps the repository evaluation package importable.
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from edara.agent.campaign_budget import CampaignLedger
from evaluation.passage_pilot import freeze
from evaluation.policy_context_comparison import suite, suite_v2, suite_v3, preview, run, freeze_development


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['freeze-suite','preview','run','freeze-development'])
    p.add_argument('--suite',type=Path)
    p.add_argument('--config',type=Path)
    p.add_argument('--root',type=Path)
    p.add_argument('--output',type=Path)
    p.add_argument('--replay-from',type=Path)
    p.add_argument('--protocol',choices=['legacy-v1','json-explicit-v2','equal-capacity-v3'],default='legacy-v1')
    p.add_argument('--split',choices=['development','check','all'],default='development')
    args=p.parse_args()
    if args.mode=='freeze-suite':
        if args.output is None:p.error('--output is required')
        args.output.parent.mkdir(parents=True,exist_ok=True)
        freeze(args.output,{'legacy-v1':suite,'json-explicit-v2':suite_v2,'equal-capacity-v3':suite_v3}[args.protocol]())
        print(json.dumps(dict(status='frozen',cases=18)))
        return
    if args.root is None and args.mode!='preview':p.error('--root is required')
    if args.mode=='freeze-development':
        freeze_development(args.root)
        print(json.dumps(dict(status='development_frozen')))
        return
    if args.suite is None or args.config is None:p.error('--suite and --config are required')
    value=json.loads(args.suite.read_bytes())
    config=json.loads(args.config.read_bytes())
    if args.mode=='preview':
        result=preview(value,config,split=args.split)
    else:
        with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
            result=run(value,config=config,ledger=ledger,root=args.root,split=args.split,replay_from=args.replay_from)
    if args.output is not None:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        freeze(args.output,result)
    print(json.dumps({k:v for k,v in result.items() if k in {'schema_version','split','max_calls',
        'complete_reservation_microusd','completed','expected','boundary'}},ensure_ascii=False))


if __name__=='__main__':
    main()
