"""Read-only Idea portfolio report; never calls a model or mutates a run."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ..execution.store import has_table
from ..research.idea_portfolio import (
    REPORT_PROTOCOL,
    analyze,
    get,
    report,
    validate_output,
)
from ..research.service import ResearchService
from ..storage.readonly import readonly_connection


def latest_id(conn) -> str | None:
    if has_table(conn, "research_commands"):
        row = conn.execute(
            "SELECT result_json FROM research_commands WHERE kind='idea_portfolio' ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        if row:
            data = json.loads(row[0])
            if data.get("portfolio_id"):
                return data["portfolio_id"]
    if has_table(conn, "research_idea_portfolios"):
        row = conn.execute(
            "SELECT portfolio_id FROM research_idea_portfolios ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else None
    return None


def build_report(workspace: str | Path, portfolio_id: str | None = None) -> dict:
    db_path = (Path(workspace) / "research.db").resolve()
    with readonly_connection(db_path) as conn:
        identity = portfolio_id or latest_id(conn)
        if not identity:
            raise ValueError("No stored Idea portfolio exists in this workspace")
        stored = get(conn, identity)
        if stored is None:
            raise ValueError("Unknown Idea portfolio: " + identity)
        output = validate_output(stored["packet"], stored["result"])
        recomputed = analyze(conn, ResearchService(conn), stored["packet"], output)
        receipt = stored["receipt"]
        checks = {
            "winner_matches": receipt.get("winner_version_id") == recomputed["winner_version_id"],
            "frontier_matches": receipt.get("frontier_version_ids") == recomputed["frontier_version_ids"],
            "trusted_yield_matches": receipt.get("trusted_yield") == recomputed["trusted_yield"],
            "direction_groups_match": receipt.get("direction_groups") == recomputed["direction_groups"],
        }
        if not all(checks.values()):
            raise ValueError("Stored Idea portfolio receipt does not match deterministic recomputation")
        return {
            "schema_version": REPORT_PROTOCOL,
            "portfolio": report(receipt, stored["result"]),
            "recomputation": recomputed,
            "verification": checks,
            "scientific_acceptance": False,
            "global_novelty_claim": False,
        }


def write_report(workspace: str | Path, output: str | Path, portfolio_id: str | None = None) -> dict:
    value = build_report(workspace, portfolio_id)
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return value
