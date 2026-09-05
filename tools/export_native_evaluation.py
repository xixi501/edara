"""Create an isolated evaluation packet from a verified native run; no model calls."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from evaluation.native_proposal import build_packet
from edara.agent.runtime import open_store, local_directory
from edara.agent.store_v2 import canonical_bytes


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--run-dir',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args(argv)
    local_directory(args.output.parent,must_exist=False).mkdir(parents=True,exist_ok=True)
    with open_store(args.run_dir) as store:
        packet=build_packet(store)
    with args.output.open('xb') as output:
        output.write(canonical_bytes(packet))
    print(json.dumps({'status':packet['status'],'output':str(args.output)}))
    return 0 if packet['status']=='ready' else 2


if __name__=='__main__':
    raise SystemExit(main())
