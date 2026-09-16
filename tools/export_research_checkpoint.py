"""Export a verified research prefix without importing old control state."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from edara.agent import runtime
from edara.agent.research_checkpoint import export_checkpoint


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.output.exists():
        raise SystemExit("Checkpoint output already exists.")
    store = runtime.open_store(
        args.run,
        writable=False,
        allow_source_mismatch=True,
        audit_on_open=True,
    )
    try:
        checkpoint = export_checkpoint(store, created_at=runtime.now())
    finally:
        store.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(checkpoint, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "source_state_ref": checkpoint["source_state_ref"],
                "artifact_count": len(checkpoint["artifacts"]),
                "outputs": checkpoint["outputs"],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
