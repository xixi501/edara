"""Run a bounded sequence of prepared live attempts and stop on explicit signals."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import time
from typing import Any, Sequence

try:
    from tools.framework_live_attempt import (
        _atomic_bytes,
        _read_json,
        _release_is_ready,
        _resolve_template,
        classify_run,
        load_release,
        observe_run,
        prepare_run,
        read_generation_balance,
        read_ledger_snapshot,
        start_run,
    )
except ImportError:
    from framework_live_attempt import (
        _atomic_bytes,
        _read_json,
        _release_is_ready,
        _resolve_template,
        classify_run,
        load_release,
        observe_run,
        prepare_run,
        read_generation_balance,
        read_ledger_snapshot,
        start_run,
    )


LOOP_SCHEMA = "edara.framework-live-loop/v1"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _load_journal(path: Path, arguments: argparse.Namespace) -> dict[str, Any]:
    if path.is_file():
        document = _read_json(path)
        if not isinstance(document, dict) or not isinstance(document.get("entries"), list):
            raise ValueError(f"Existing loop journal has an unsupported shape: {path}")
        if document.get("campaign_id") != arguments.campaign:
            raise ValueError(
                "Existing loop journal belongs to another campaign: "
                f"{document.get('campaign_id')}"
            )
        return document
    return {
        "schema_version": LOOP_SCHEMA,
        "campaign_id": arguments.campaign,
        "repo": str(Path(arguments.repo).resolve()),
        "data_root": str(Path(arguments.data_root).resolve()),
        "budget_reserve_microusd": arguments.budget_reserve_microusd,
        "created_at": _now(),
        "entries": [],
    }


def _append_journal(path: Path, document: dict[str, Any], entry: dict[str, Any]) -> None:
    document["entries"].append(entry)
    document["updated_at"] = _now()
    raw = json.dumps(
        document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
    ).encode("utf-8") + b"\n"
    _atomic_bytes(path, raw)


def _active_runs(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        row
        for row in snapshot["all_runs"]
        if not row["paused"] and not row["stopped"]
    ]


def _generation_limit(arguments: argparse.Namespace) -> int:
    config_path = _resolve_template(
        Path(arguments.config_template).resolve(), "config.json"
    )
    configuration = _read_json(config_path)
    value = configuration.get("generation_limit_microusd")
    if type(value) is not int or value < 0:
        raise ValueError("Config template has no nonnegative generation limit")
    return value


def _prepare_arguments(arguments: argparse.Namespace, attempt: int) -> argparse.Namespace:
    return argparse.Namespace(
        attempt=attempt,
        repo=arguments.repo,
        data_root=arguments.data_root,
        campaign=arguments.campaign,
        predecessor_run_id=arguments.predecessor_run_id,
        config_template=arguments.config_template,
        parser_template=arguments.parser_template,
        papers_manifest=arguments.papers_manifest,
        parser_cache_workspace=arguments.parser_cache_workspace,
        workspace=arguments.workspace,
        host_parallel=4,
    )


def _same_defect_twice(entries: list[dict[str, Any]], current: dict[str, Any]) -> bool:
    completed = [
        entry
        for entry in entries
        if entry.get("classification") is not None
        and entry.get("defect_signature")
    ]
    if not completed:
        return False
    previous = completed[-1]
    return (
        previous.get("category") == current.get("category")
        and previous.get("defect_signature") == current.get("defect_signature")
    )


def _controlled_stop(entry: dict[str, Any] | None, condition: str) -> int:
    print(
        json.dumps(
            {
                "status": "stopped",
                "condition": condition,
                "entry": entry,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def run_loop(arguments: argparse.Namespace) -> int:
    if arguments.first_attempt < 1:
        raise ValueError("--first-attempt must be positive")
    if arguments.last_attempt < arguments.first_attempt:
        raise ValueError("--last-attempt must be at least --first-attempt")
    if arguments.budget_reserve_microusd < 0:
        raise ValueError("--budget-reserve-microusd must be nonnegative")
    data_root = Path(arguments.data_root).resolve()
    workspace = Path(arguments.workspace).resolve()
    journal_path = data_root / "loop-journal.json"
    journal = _load_journal(journal_path, arguments)
    generation_limit = _generation_limit(arguments)

    for attempt in range(arguments.first_attempt, arguments.last_attempt + 1):
        before = read_ledger_snapshot(
            workspace, arguments.campaign, arguments.predecessor_run_id
        )
        active = _active_runs(before)
        if active:
            entry = {
                "attempt": attempt,
                "at": _now(),
                "status": "not_started",
                "condition": "another_active_run",
                "active_runs": active,
            }
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "another_active_run")
        balance = read_generation_balance(
            workspace, arguments.campaign, generation_limit
        )
        if balance["available_microusd"] < arguments.budget_reserve_microusd:
            entry = {
                "attempt": attempt,
                "at": _now(),
                "status": "not_started",
                "condition": "generation_balance_below_reserve",
                "generation_balance": balance,
                "budget_reserve_microusd": arguments.budget_reserve_microusd,
            }
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "generation_balance_below_reserve")

        prepared = prepare_run(_prepare_arguments(arguments, attempt))
        run_dir = Path(prepared["run_dir"])
        entry: dict[str, Any] = {
            "attempt": attempt,
            "at": _now(),
            "run_dir": str(run_dir),
            "prepare_status": prepared.get("status"),
            "prepare_checks": prepared.get("checks"),
            "prepare_missing": prepared.get("missing"),
            "generation_balance_before": balance,
            "budget_reserve_microusd": arguments.budget_reserve_microusd,
        }
        if prepared.get("status") != "ready":
            entry.update(status="stopped", condition="release_not_ready")
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "release_not_ready")

        release = load_release(run_dir)
        if not _release_is_ready(release):
            entry.update(status="stopped", condition="release_not_ready")
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "release_not_ready")

        pre_start = read_ledger_snapshot(
            workspace, arguments.campaign, arguments.predecessor_run_id
        )
        active_before_start = _active_runs(pre_start)
        if active_before_start:
            entry.update(
                status="stopped",
                condition="another_active_run",
                active_runs_before_start=active_before_start,
            )
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "another_active_run")
        balance_before_start = read_generation_balance(
            workspace, arguments.campaign, generation_limit
        )
        entry["generation_balance_before_start"] = balance_before_start
        if (
            balance_before_start["available_microusd"]
            < arguments.budget_reserve_microusd
        ):
            entry.update(
                status="stopped",
                condition="generation_balance_below_reserve",
            )
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "generation_balance_below_reserve")

        started = start_run(run_dir)
        entry["start"] = started
        observed = observe_run(run_dir)
        entry["observation"] = {
            key: observed.get(key)
            for key in (
                "run",
                "campaign",
                "counts",
                "generation_returned",
                "setup_verified",
                "latest_return_file",
            )
        }
        current_run_id = (observed.get("run") or {}).get("run_id")
        classified = classify_run(run_dir, run_dir / "attempt-journal.json")
        entry.update(
            status="classified",
            run_id=current_run_id,
            classification=classified["category"],
            category=classified["category"],
            defect_signature=classified["defect_signature"],
            cost=classified["cost"],
            campaign_cumulative=classified["campaign_cumulative"],
            suggested_action=classified["suggested_action"],
        )

        after = read_ledger_snapshot(
            workspace, arguments.campaign, arguments.predecessor_run_id
        )
        active_after = _active_runs(after)
        current_balance = read_generation_balance(
            workspace, arguments.campaign, generation_limit
        )
        entry["generation_balance_after"] = current_balance

        if classified["category"] in {"proposal_complete", "in_progress", "indeterminate"}:
            entry["condition"] = classified["category"]
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, classified["category"])
        if classified["category"].startswith("engineering_"):
            entry["condition"] = "engineering_failure"
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "engineering_failure")
        if current_balance["available_microusd"] < arguments.budget_reserve_microusd:
            entry["condition"] = "generation_balance_below_reserve"
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "generation_balance_below_reserve")
        if active_after:
            entry["condition"] = "another_active_run"
            entry["active_runs_after"] = active_after
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "another_active_run")
        if classified["category"] == "scientific_no_action":
            entry["condition"] = "scientific_no_action"
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "scientific_no_action")
        if _same_defect_twice(journal["entries"], classified):
            entry["condition"] = "same_defect_no_improvement"
            _append_journal(journal_path, journal, entry)
            return _controlled_stop(entry, "same_defect_no_improvement")

        entry["condition"] = "continue"
        _append_journal(journal_path, journal, entry)

    print(
        json.dumps(
            {
                "status": "completed_attempt_range",
                "journal": str(journal_path),
                "attempts": [arguments.first_attempt, arguments.last_attempt],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a bounded prepare/start/observe/classify loop."
    )
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--campaign", required=True)
    parser.add_argument("--first-attempt", required=True, type=int)
    parser.add_argument("--last-attempt", required=True, type=int)
    parser.add_argument("--predecessor-run-id", required=True)
    parser.add_argument("--config-template", required=True, type=Path)
    parser.add_argument("--parser-template", required=True, type=Path)
    parser.add_argument("--papers-manifest", required=True, type=Path)
    parser.add_argument("--parser-cache-workspace", required=True, type=Path)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--budget-reserve-microusd", type=int, default=1_000_000)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        return run_loop(arguments)
    except Exception as error:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error": {
                        "code": getattr(error, "code", type(error).__name__),
                        "message": str(error),
                    },
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
