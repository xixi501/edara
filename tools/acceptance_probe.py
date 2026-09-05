"""Run one explicit, priced capability probe; never reads research material."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from evaluation.acceptance_probe import probe


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',required=True,type=Path)
    args=parser.parse_args()
    result=probe(**json.loads(args.config.read_bytes()))
    print(json.dumps(result,ensure_ascii=True))
    return 0 if result['status']=='passed' else 2


if __name__=='__main__':
    raise SystemExit(main())
