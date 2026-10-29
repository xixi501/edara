"""CLI for the P3 readable Proposal slice."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..policy.entrypoints import execution_cli, restore_cli, cli_origin
from ..domain.live import ModelProfile
from ..p1a.client import LiveModelClient
from ..p1a.db import Database
from ..p1b.fake import FixtureJsonClient
from ..p3.agents import write_proposal
from ..p3.db import ensure_schema
from ..p3.fake import heuristic_editor, heuristic_final_review
from ..p3.guard import require_allow_new_version
from ..p3.rubrics import RubricLearner, RubricRegistry
from ..p3.runner import P3Runner


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="P3 readable Proposal")
    c = p.add_subparsers(dest="command", required=True)
    run = c.add_parser("run", help="Run P3 on a P2 workspace")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="live")
    run.add_argument("--budget-microusd", type=int, default=1_000_000)
    run.add_argument("--editor-model-config", type=Path)
    run.add_argument("--reviewer-model-config", type=Path)
    run.add_argument("--review-model-config", dest="review_model_configs", type=Path, action="append", default=[])
    run.add_argument("--review-arbiter-model-config", type=Path)
    run.add_argument("--rerun-review", action="store_true")
    run.add_argument("--new-proposal", action="store_true")
    run.add_argument("--allow-new-version", action="store_true")
    for name, text in (("rubrics", "Show active rubric"), ("rubric-learn", "Propose rubric improvements from observations"), ("status", "Read P3 state"), ("export", "Rewrite proposal.md"),
                       ("show", "Print proposal path"), ("review", "Print final review"),
                       ("tree", "Show P2 branches and P3 proposal"), ("ledger", "Show P3 calls"),
                       ("claims", "List proposal claims"), ("sources", "List proposal evidence")):
        command = c.add_parser(name, help=text)
        command.add_argument("--workspace", type=Path, required=True)
    return execution_cli(p, ("run",))


def _print(value, *, error: bool = False):
    if isinstance(value, str):
        print(value, file=sys.stderr if error else sys.stdout)
    else:
        print(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2), file=sys.stderr if error else sys.stdout)


def _load_profile(path: Path) -> ModelProfile:
    value = dict(path) if isinstance(path, dict) else json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


def _db(path: Path) -> Database:
    db = Database(path / "research.db")
    ensure_schema(db)
    return db


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        args = restore_cli(parser, args, argv)
        if args.command == "run":
            if args.new_proposal:
                require_allow_new_version(args.allow_new_version)
            runner = P3Runner(args.workspace, mode=args.mode, budget_microusd=args.budget_microusd,
                              execution_context=cli_origin(args, "edara-p3"))
            runner.db.execution_cli_arguments = getattr(args, "_execution_cli", None)
            try:
                from ..policy.runtime import build_reviewers
                runner.reviewers, runner.arbiter = build_reviewers(runner.db, vars(args), mode=args.mode,
                                                                    budget_microusd=args.budget_microusd)
                if args.mode == "fake":
                    fixture = FixtureJsonClient(p3_editor=heuristic_editor, p3_final_review=heuristic_final_review)
                    runner.editor_client = fixture
                    runner.reviewer_client = fixture
                else:
                    if args.editor_model_config is None:
                        raise FrameworkError("model_config_required", "Live P3 needs an editor config and the independent stage review suite")
                    runner.editor_client = LiveModelClient(runner.db, _load_profile(args.editor_model_config),
                                                           budget_microusd=runner.budget_microusd, phase="p3")
                result = runner.run(rerun_review=args.rerun_review, force_new=args.new_proposal)
            finally:
                runner.close()
            _print(result, error=result["status"] not in {"done"})
            return 0 if result["status"] == "done" else 1
        if args.command == "rubrics":
            db = _db(args.workspace)
            registry = RubricRegistry(db)
            active = registry.active()
            _print({"active": active["version"], "scope": active["scope_key"],
                    "criteria": len(registry.criteria(active["version"])),
                    "status": active["status"]})
            db.close()
            return 0
        if args.command == "rubric-learn":
            db = _db(args.workspace)
            result = RubricLearner(db).propose()
            _print(result)
            db.close()
            return 0
        if args.command == "status":
            db = _db(args.workspace)
            row = db.fetchone("SELECT proposal_id,status,title,content_sha256 FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
            review = db.fetchone("SELECT verdict,scores FROM reviews WHERE target_kind='p3_proposal' "
                                 "AND target_id=? ORDER BY rowid DESC LIMIT 1", (row["proposal_id"],)) if row else None
            proposal_file = args.workspace / "proposal.md"
            import hashlib
            file_sha = hashlib.sha256(proposal_file.read_bytes()).hexdigest() if proposal_file.exists() else None
            _print({"status": "ok" if row else "empty", "proposal": dict(row) if row else None,
                    "review": dict(review) if review else None,
                    "proposal_file": str(proposal_file) if proposal_file.exists() else None,
                    "file_sha256": file_sha,
                    "hash_match": bool(row and file_sha and row["content_sha256"] == file_sha)})
            db.close()
            return 0
        if args.command == "export":
            db = _db(args.workspace)
            result = write_proposal(db, args.workspace)
            db.close()
            _print(result)
            return 0
        if args.command == "show":
            path = args.workspace / "proposal.md"
            if not path.exists():
                raise FrameworkError("proposal_missing", "proposal.md does not exist")
            _print(path.read_text(encoding="utf-8"))
            return 0
        if args.command == "review":
            db = _db(args.workspace)
            row = db.fetchone("SELECT * FROM reviews WHERE target_kind='p3_proposal' ORDER BY rowid DESC LIMIT 1")
            _print(dict(row) if row else {"review": None})
            db.close()
            return 0
        if args.command == "tree":
            db = _db(args.workspace)
            branches = [dict(row) for row in db.fetchall(
                "SELECT branch_id,artifact_kind,status,score,reason FROM p2_branches ORDER BY rowid")]
            proposal = db.fetchone("SELECT proposal_id,status FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
            _print({"branches": branches, "proposal": dict(proposal) if proposal else None})
            db.close()
            return 0
        if args.command == "ledger":
            db = _db(args.workspace)
            rows = [dict(row) for row in db.fetchall(
                "SELECT c.call_id,c.kind,c.phase,c.cost_microusd,c.held_microusd,c.error "
                "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase='p3' ORDER BY c.rowid")]
            _print({"calls": rows, "cost_microusd": sum(int(row["cost_microusd"] or 0) + int(row["held_microusd"] or 0) for row in rows)})
            db.close()
            return 0
        if args.command == "claims":
            db = _db(args.workspace)
            rows = [dict(row) for row in db.fetchall(
                "SELECT claim_id,section,text,evidence_ids FROM p3_claims ORDER BY rowid")]
            _print({"claims": rows})
            db.close()
            return 0
        if args.command == "sources":
            db = _db(args.workspace)
            row = db.fetchone("SELECT content_json FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
            payload = json.loads(row["content_json"]) if row else {}
            _print({"evidence": payload.get("evidence", [])})
            db.close()
            return 0
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        _print({"error": {"code": error.code, "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, error=True)
        return 2
    except Exception as error:
        _print({"error": {"code": "execution_error", "message": str(error)}, "execution_id": getattr(error, "execution_id", None)}, error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
