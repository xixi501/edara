"""CLI for the mission Policy planner and bounded executor."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..domain.live import ModelProfile
from ..p1a.client import LiveModelClient
from ..p1a.db import Database
from .dispatch import Dispatcher
from .loop import PolicyLoop
from .model import PolicyModel
from .state import plan


def _profile(path: Path) -> ModelProfile:
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value.get("models"), dict):
        value = value["models"].get("evidence") or next(iter(value["models"].values()))
    elif isinstance(value.get("profile"), dict):
        value = value["profile"]
    return ModelProfile.model_validate(value)


class StopPolicy:
    """Deterministic fake policy for CLI smoke tests."""
    def decide(self, observation, *, repair_error=None, job_id=None):
        from .models import PolicyDecision
        return PolicyDecision(action="stop", reason="fake policy stop")

    def audit(self, decision, observation, *, job_id=None):
        raise RuntimeError("fake policy has no audit")


def _parser():
    p = argparse.ArgumentParser(description="E-DARA mission policy planner/executor")
    c = p.add_subparsers(dest="command", required=True)
    for name in ("plan", "state"):
        command = c.add_parser(name)
        command.add_argument("--workspace", type=Path, required=True)
    run = c.add_parser("run")
    run.add_argument("--workspace", type=Path, required=True)
    run.add_argument("--mode", choices=("fake", "live"), default="live")
    run.add_argument("--execute", action="store_true")
    run.add_argument("--allow-new-version", action="store_true")
    run.add_argument("--max-steps", type=int, default=4)
    run.add_argument("--budget-microusd", type=int, default=50_000)
    run.add_argument("--policy-model-config", type=Path)
    run.add_argument("--audit-model-config", type=Path)
    run.add_argument("--p3-editor-model-config", type=Path)
    run.add_argument("--p3-reviewer-model-config", type=Path)
    run.add_argument("--p4b-generator-model-config", type=Path)
    run.add_argument("--p4b-judge-model-config", type=Path)
    runs = c.add_parser("runs")
    runs.add_argument("--workspace", type=Path, required=True)
    show = c.add_parser("show")
    show.add_argument("--workspace", type=Path, required=True)
    show.add_argument("--run", required=True)
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command in {"plan", "state"}:
            print(json.dumps(plan(args.workspace), ensure_ascii=False, sort_keys=True, indent=2))
            return 0
        if args.command == "runs":
            db = Database(args.workspace / "research.db")
            rows = [dict(row) for row in db.fetchall("SELECT policy_run_id,status,mode,started_at,ended_at "
                                                     "FROM policy_runs ORDER BY rowid DESC LIMIT 20")]
            db.close()
            print(json.dumps({"runs": rows}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "show":
            db = Database(args.workspace / "research.db")
            run = db.fetchone("SELECT * FROM policy_runs WHERE policy_run_id=?", (args.run,))
            steps = [dict(row) for row in db.fetchall("SELECT * FROM policy_steps WHERE policy_run_id=? "
                                                      "ORDER BY step", (args.run,))]
            db.close()
            print(json.dumps({"run": dict(run) if run else None, "steps": steps}, ensure_ascii=False,
                             indent=2, default=str))
            return 0
        if args.command == "run":
            if args.mode == "fake":
                policy = StopPolicy()
                audit = None
                dispatcher = Dispatcher(args.workspace, mode="fake")
            else:
                if args.policy_model_config is None:
                    raise FrameworkError("model_config_required", "live policy needs --policy-model-config")
                memory = Database(args.workspace / "research.db")
                policy = PolicyModel(LiveModelClient(memory, _profile(args.policy_model_config),
                                                       budget_microusd=args.budget_microusd, phase="policy"))
                audit = (PolicyModel(LiveModelClient(memory, _profile(args.audit_model_config),
                                                       budget_microusd=args.budget_microusd, phase="policy_audit"))
                         if args.audit_model_config else None)
                p3_editor = (LiveModelClient(memory, _profile(args.p3_editor_model_config),
                                             budget_microusd=args.budget_microusd, phase="p3")
                             if args.p3_editor_model_config else None)
                p3_reviewer = (LiveModelClient(memory, _profile(args.p3_reviewer_model_config),
                                               budget_microusd=args.budget_microusd, phase="p3")
                               if args.p3_reviewer_model_config else None)
                p4b_generator = (LiveModelClient(memory, _profile(args.p4b_generator_model_config),
                                                 budget_microusd=args.budget_microusd, phase="p4b")
                                 if args.p4b_generator_model_config else None)
                p4b_judge = (LiveModelClient(memory, _profile(args.p4b_judge_model_config),
                                             budget_microusd=args.budget_microusd, phase="p4b")
                             if args.p4b_judge_model_config else None)
                dispatcher = Dispatcher(args.workspace, mode="live", p3_editor=p3_editor,
                                       p3_reviewer=p3_reviewer, p4b_generator=p4b_generator,
                                       p4b_judge=p4b_judge)
            result = PolicyLoop(args.workspace, policy, dispatcher, mode=args.mode,
                                max_steps=args.max_steps, budget_microusd=args.budget_microusd,
                                allow_new_version=args.allow_new_version, execute=args.execute,
                                audit_model=audit).run()
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, default=str))
            return 0 if result["status"] in {"done", "max_steps"} else 1
        raise FrameworkError("invalid_command", "Unknown command")
    except FrameworkError as error:
        print(json.dumps({"error": {"code": error.code, "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    except Exception as error:
        print(json.dumps({"error": {"code": "policy_error", "message": str(error)}}, ensure_ascii=False),
              file=sys.stderr)
        return 1
