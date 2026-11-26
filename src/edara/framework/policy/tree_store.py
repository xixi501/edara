"""Append-only Checkpoint-Tree DAG and reopen-trigger storage in research.db."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction

BRANCH_KINDS = ("idea", "method", "proposal", "experiment_plan")
FORK_REASONS = (
    "initial",
    "divergent_candidate",
    "review_finding",
    "implementation_finding",
    "new_evidence",
    "user_change",
    "experiment_feedback",
)
FRESH_LINEAGE_REASONS = frozenset({"initial", "divergent_candidate"})
TRIGGER_KINDS = (
    "implementation_finding",
    "new_evidence",
    "user_change",
    "review_finding",
    "experiment_feedback",
)
STAGES = (
    "stage_0",
    "stage_1",
    "stage_2",
    "stage_3",
    "stage_4",
    "stage_5",
    "stage_5b",
    "stage_6",
    "waiting_downstream",
)
STAGE_STATUSES = (
    "active",
    "completed",
    "waiting_design",
    "waiting_downstream",
    "invalidated",
    "abandoned",
    "exhausted",
    "inconclusive",
)

TREE_SCHEMA = """
CREATE TABLE IF NOT EXISTS research_tree_branches (
    branch_id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL REFERENCES execution_state(execution_id),
    round_id TEXT NOT NULL DEFAULT 'default',
    parent_branch_id TEXT REFERENCES research_tree_branches(branch_id),
    origin_checkpoint_id TEXT,
    origin_version_id TEXT,
    artifact_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('idea','method','proposal','experiment_plan')),
    lineage_id TEXT NOT NULL,
    fork_reason TEXT NOT NULL CHECK(fork_reason IN ('initial','divergent_candidate','review_finding','implementation_finding','new_evidence','user_change','experiment_feedback')),
    created_at TEXT NOT NULL,
    UNIQUE(execution_id, round_id, artifact_id)
);
CREATE TABLE IF NOT EXISTS reopen_triggers (
    trigger_id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL,
    round_id TEXT NOT NULL DEFAULT 'default',
    source_version_id TEXT NOT NULL,
    target_version_id TEXT NOT NULL,
    target_kind TEXT NOT NULL CHECK(target_kind IN ('idea','method','proposal','experiment_plan')),
    trigger_kind TEXT NOT NULL CHECK(trigger_kind IN ('implementation_finding','new_evidence','user_change','review_finding','experiment_feedback')),
    trigger_ref TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    affected_fields_json TEXT NOT NULL,
    failure_attribution TEXT,
    empirically_validated INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_tree_checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL REFERENCES execution_state(execution_id),
    round_id TEXT NOT NULL DEFAULT 'default',
    branch_id TEXT NOT NULL REFERENCES research_tree_branches(branch_id),
    parent_checkpoint_id TEXT REFERENCES research_tree_checkpoints(checkpoint_id),
    stage TEXT NOT NULL CHECK(stage IN ('stage_0','stage_1','stage_2','stage_3','stage_4','stage_5','stage_5b','stage_6','waiting_downstream')),
    stage_status TEXT NOT NULL CHECK(stage_status IN ('active','completed','waiting_design','waiting_downstream','invalidated','abandoned','exhausted','inconclusive')),
    version_id TEXT REFERENCES research_versions(version_id),
    evidence_bundle_sha256 TEXT,
    stage_dependency_digest TEXT NOT NULL,
    reopen_trigger_id TEXT REFERENCES reopen_triggers(trigger_id),
    world_state_summary_json TEXT NOT NULL,
    score_metrics_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
"""


def _table_columns(conn, table: str) -> set[str]:
    if not has_table(conn, table):
        return set()
    return {item[1] for item in conn.execute(f"PRAGMA table_info({table})")}


def ensure_tree_schema(conn) -> None:
    """Create research_tree_branches, reopen_triggers, research_tree_checkpoints, indexes, and immutable triggers."""
    with transaction(conn):
        for statement in TREE_SCHEMA.split(";"):
            if statement.strip():
                conn.execute(statement)

        ckpt_cols = _table_columns(conn, "research_tree_checkpoints")
        if "reopen_trigger_id" in ckpt_cols:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_ckpt_unique_trigger "
                "ON research_tree_checkpoints(reopen_trigger_id) "
                "WHERE reopen_trigger_id IS NOT NULL"
            )
        if {"branch_id", "created_at"} <= ckpt_cols:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ckpt_branch_created "
                "ON research_tree_checkpoints(branch_id, created_at)"
            )
        if {"execution_id", "round_id", "created_at"} <= ckpt_cols:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ckpt_exec_round "
                "ON research_tree_checkpoints(execution_id, round_id, created_at)"
            )

        triggers = (
            ("research_tree_branches", "immutable research tree branch"),
            ("reopen_triggers", "immutable reopen trigger"),
            ("research_tree_checkpoints", "immutable research tree checkpoint"),
        )
        for table, msg in triggers:
            for action in ("UPDATE", "DELETE"):
                conn.execute(
                    f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action.lower()} "
                    f"BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, '{msg}'); END"
                )


def _decode_branch(record: dict | None) -> dict | None:
    return dict(record) if record is not None else None


def _decode_trigger(record: dict | None) -> dict | None:
    if record is None:
        return None
    out = dict(record)
    out["affected_fields"] = json.loads(out.get("affected_fields_json") or "[]")
    out["payload"] = json.loads(out.get("payload_json") or "{}")
    out["empirically_validated"] = int(out.get("empirically_validated") or 0)
    return out


def _decode_checkpoint(record: dict | None) -> dict | None:
    if record is None:
        return None
    out = dict(record)
    out["world_state_summary"] = json.loads(out.get("world_state_summary_json") or "{}")
    out["score_metrics"] = json.loads(out.get("score_metrics_json") or "{}")
    return out


def get_branch(conn, branch_id: str) -> dict | None:
    if not branch_id or not has_table(conn, "research_tree_branches"):
        return None
    return _decode_branch(row(conn, "SELECT * FROM research_tree_branches WHERE branch_id=?", (branch_id,)))


def get_branch_by_artifact(conn, execution_id: str, round_id: str, artifact_id: str) -> dict | None:
    if not has_table(conn, "research_tree_branches"):
        return None
    cols = _table_columns(conn, "research_tree_branches")
    if not {"execution_id", "round_id", "artifact_id"} <= cols:
        return None
    return _decode_branch(
        row(
            conn,
            "SELECT * FROM research_tree_branches WHERE execution_id=? AND round_id=? AND artifact_id=?",
            (execution_id, round_id or "default", artifact_id),
        )
    )


def list_branches(conn, execution_id: str, round_id: str | None = None) -> list[dict]:
    if not has_table(conn, "research_tree_branches"):
        return []
    cols = _table_columns(conn, "research_tree_branches")
    if "execution_id" not in cols:
        return []
    if round_id is not None and "round_id" in cols:
        found = rows(
            conn,
            "SELECT * FROM research_tree_branches WHERE execution_id=? AND round_id=? ORDER BY rowid ASC",
            (execution_id, round_id),
        )
    else:
        found = rows(
            conn,
            "SELECT * FROM research_tree_branches WHERE execution_id=? ORDER BY rowid ASC",
            (execution_id,),
        )
    return [_decode_branch(item) for item in found if item is not None]


def resolve_branch_lineage_id(
    conn,
    *,
    branch_id: str,
    fork_reason: str,
    origin_branch_id: str | None = None,
) -> str:
    """Enforce lineage_id inheritance: only initial/divergent_candidate mint a fresh lineage_id."""
    if fork_reason not in FORK_REASONS:
        raise FrameworkError("research_tree_invalid_fork_reason", f"Unsupported fork_reason: {fork_reason}")
    if fork_reason in FRESH_LINEAGE_REASONS:
        return branch_id
    if not origin_branch_id:
        raise FrameworkError(
            "research_tree_lineage_missing",
            f"Fork reason {fork_reason!r} requires origin_branch_id to inherit lineage_id",
        )
    origin = get_branch(conn, origin_branch_id)
    if not origin:
        raise FrameworkError("research_tree_branch_missing", f"Origin branch not found: {origin_branch_id}")
    return origin["lineage_id"]


def insert_branch(
    conn,
    *,
    branch_id: str,
    execution_id: str,
    round_id: str = "default",
    parent_branch_id: str | None = None,
    origin_checkpoint_id: str | None = None,
    origin_version_id: str | None = None,
    artifact_id: str,
    kind: str,
    fork_reason: str,
    lineage_id: str | None = None,
    created_at: str | None = None,
) -> dict:
    if kind not in BRANCH_KINDS:
        raise FrameworkError("research_tree_invalid_kind", f"Unsupported branch kind: {kind}")
    if fork_reason not in FORK_REASONS:
        raise FrameworkError("research_tree_invalid_fork_reason", f"Unsupported fork_reason: {fork_reason}")
    resolved_round = round_id or "default"
    resolved_lineage = resolve_branch_lineage_id(
        conn,
        branch_id=branch_id,
        fork_reason=fork_reason,
        origin_branch_id=parent_branch_id,
    )
    if lineage_id is not None and lineage_id != resolved_lineage:
        raise FrameworkError(
            "research_tree_lineage_violation",
            f"Fork reason {fork_reason!r} requires lineage_id={resolved_lineage!r}, got {lineage_id!r}",
        )
    stamp = created_at or now()
    with transaction(conn):
        existing = get_branch(conn, branch_id)
        if existing:
            if (
                existing["execution_id"] == execution_id
                and existing["round_id"] == resolved_round
                and existing["artifact_id"] == artifact_id
                and existing["kind"] == kind
                and existing["lineage_id"] == resolved_lineage
                and existing["fork_reason"] == fork_reason
            ):
                return existing
            raise FrameworkError("research_tree_branch_conflict", f"Branch {branch_id} already exists with different attributes")
        conn.execute(
            "INSERT INTO research_tree_branches("
            "branch_id, execution_id, round_id, parent_branch_id, origin_checkpoint_id, "
            "origin_version_id, artifact_id, kind, lineage_id, fork_reason, created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                branch_id,
                execution_id,
                resolved_round,
                parent_branch_id,
                origin_checkpoint_id,
                origin_version_id,
                artifact_id,
                kind,
                resolved_lineage,
                fork_reason,
                stamp,
            ),
        )
    return get_branch(conn, branch_id)


def get_reopen_trigger(conn, trigger_id: str) -> dict | None:
    if not trigger_id or not has_table(conn, "reopen_triggers"):
        return None
    return _decode_trigger(row(conn, "SELECT * FROM reopen_triggers WHERE trigger_id=?", (trigger_id,)))


def list_reopen_triggers(
    conn,
    execution_id: str | None = None,
    *,
    round_id: str | None = None,
    target_version_id: str | None = None,
    confirmed_only: bool = False,
) -> list[dict]:
    if not has_table(conn, "reopen_triggers"):
        return []
    clauses: list[str] = []
    args: list[object] = []
    if execution_id is not None:
        clauses.append("execution_id=?")
        args.append(execution_id)
    if round_id is not None:
        clauses.append("round_id=?")
        args.append(round_id)
    if target_version_id is not None:
        clauses.append("target_version_id=?")
        args.append(target_version_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    found = rows(conn, f"SELECT * FROM reopen_triggers{where} ORDER BY rowid ASC", tuple(args))
    decoded = [_decode_trigger(item) for item in found if item is not None]
    if confirmed_only:
        decoded = [
            item for item in decoded
            if item["empirically_validated"] == 1 or is_reopen_trigger_confirmed(conn, item["trigger_id"])
        ]
    return decoded


def insert_reopen_trigger(
    conn,
    *,
    trigger_id: str | None = None,
    execution_id: str,
    round_id: str = "default",
    source_version_id: str,
    target_version_id: str,
    target_kind: str,
    trigger_kind: str,
    trigger_ref: str,
    source_sha256: str,
    affected_fields: list[str] | tuple[str, ...],
    failure_attribution: str | None = None,
    empirically_validated: bool | int = False,
    payload: dict | None = None,
    actor: str = "system",
    created_at: str | None = None,
) -> dict:
    if target_kind not in BRANCH_KINDS:
        raise FrameworkError("reopen_trigger_invalid", f"Unsupported target_kind: {target_kind}")
    if trigger_kind not in TRIGGER_KINDS:
        raise FrameworkError("reopen_trigger_invalid", f"Unsupported trigger_kind: {trigger_kind}")
    resolved_round = round_id or "default"
    fields_list = list(affected_fields)
    payload_dict = dict(payload or {})
    validated_int = 1 if empirically_validated else 0
    identity = trigger_id or "trg-" + digest(
        [
            execution_id,
            resolved_round,
            source_version_id,
            target_version_id,
            target_kind,
            trigger_kind,
            trigger_ref,
            source_sha256,
        ]
    )[:24]
    stamp = created_at or now()
    with transaction(conn):
        existing = get_reopen_trigger(conn, identity)
        if existing:
            if (
                existing["execution_id"] == execution_id
                and existing["target_version_id"] == target_version_id
                and existing["trigger_kind"] == trigger_kind
                and existing["trigger_ref"] == trigger_ref
                and existing["source_sha256"] == source_sha256
            ):
                return existing
            raise FrameworkError("reopen_trigger_conflict", f"Trigger {identity} already exists with different attributes")
        conn.execute(
            "INSERT INTO reopen_triggers("
            "trigger_id, execution_id, round_id, source_version_id, target_version_id, target_kind, "
            "trigger_kind, trigger_ref, source_sha256, affected_fields_json, failure_attribution, "
            "empirically_validated, payload_json, actor, created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                identity,
                execution_id,
                resolved_round,
                source_version_id,
                target_version_id,
                target_kind,
                trigger_kind,
                trigger_ref,
                source_sha256,
                canonical(fields_list),
                failure_attribution,
                validated_int,
                canonical(payload_dict),
                actor,
                stamp,
            ),
        )
    return get_reopen_trigger(conn, identity)


def confirm_reopen_trigger(
    conn,
    *,
    trigger_id: str,
    actor: str = "human",
    reason: str = "",
    idempotency_key: str | None = None,
    execution_id: str | None = None,
) -> dict:
    """Append an immutable confirmation receipt in execution_commands; never UPDATE reopen_triggers."""
    if not has_table(conn, "reopen_triggers"):
        raise FrameworkError("reopen_trigger_missing", f"Trigger table missing for {trigger_id}")
    trigger = get_reopen_trigger(conn, trigger_id)
    if not trigger:
        raise FrameworkError("reopen_trigger_missing", f"Unknown reopen_trigger_id: {trigger_id}")
    if not has_table(conn, "execution_commands"):
        raise FrameworkError("execution_schema_missing", "execution_commands table is required to confirm reopen triggers")
    if not isinstance(actor, str) or not actor.strip() or actor in {"downstream-experiment"}:
        raise FrameworkError("reopen_trigger_confirmation_invalid", "Confirmation requires an authorized human or host actor")
    cmd_key = idempotency_key or f"reopen-confirm:{trigger_id}"
    request = {
        "action": "confirm_reopen_trigger",
        "trigger_id": trigger_id,
        "actor": actor,
        "reason": reason,
    }
    request_hash = digest(request)
    with transaction(conn):
        old = row(conn, "SELECT * FROM execution_commands WHERE idempotency_key=?", (cmd_key,))
        if old:
            if old["request_hash"] != request_hash:
                raise FrameworkError("idempotency_conflict", "Confirmation key is bound to another request")
            return json.loads(old["result_json"])
        receipt = {
            "trigger_id": trigger_id,
            "execution_id": execution_id or trigger["execution_id"],
            "round_id": trigger["round_id"],
            "target_version_id": trigger["target_version_id"],
            "actor": actor,
            "reason": reason,
            "confirmed": True,
            "confirmed_at": now(),
        }
        conn.execute(
            "INSERT INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (cmd_key, request_hash, "reopen_trigger_confirmed", receipt["execution_id"], canonical(receipt), now()),
        )
        return receipt


def is_reopen_trigger_confirmed(conn, trigger_id: str) -> bool:
    trigger = get_reopen_trigger(conn, trigger_id)
    if not trigger:
        return False
    if int(trigger.get("empirically_validated") or 0) == 1:
        return True
    if not has_table(conn, "execution_commands"):
        return False
    for cmd in rows(conn, "SELECT result_json FROM execution_commands WHERE kind='reopen_trigger_confirmed'"):
        try:
            data = json.loads(cmd["result_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if data.get("trigger_id") == trigger_id and data.get("confirmed") is True:
            return True
    return False


def get_checkpoint(conn, checkpoint_id: str) -> dict | None:
    if not checkpoint_id or not has_table(conn, "research_tree_checkpoints"):
        return None
    return _decode_checkpoint(row(conn, "SELECT * FROM research_tree_checkpoints WHERE checkpoint_id=?", (checkpoint_id,)))


def latest_checkpoint(conn, branch_id: str, *, execution_id: str | None = None) -> dict | None:
    if not branch_id or not has_table(conn, "research_tree_checkpoints"):
        return None
    cols = _table_columns(conn, "research_tree_checkpoints")
    if "branch_id" not in cols:
        return None
    order_col = "created_at DESC, rowid DESC" if "created_at" in cols else "rowid DESC"
    if execution_id is not None and "execution_id" in cols:
        rec = row(
            conn,
            f"SELECT * FROM research_tree_checkpoints WHERE branch_id=? AND execution_id=? ORDER BY {order_col} LIMIT 1",
            (branch_id, execution_id),
        )
    else:
        rec = row(
            conn,
            f"SELECT * FROM research_tree_checkpoints WHERE branch_id=? ORDER BY {order_col} LIMIT 1",
            (branch_id,),
        )
    return _decode_checkpoint(rec)


def list_checkpoints(
    conn,
    *,
    execution_id: str | None = None,
    round_id: str | None = None,
    branch_id: str | None = None,
) -> list[dict]:
    if not has_table(conn, "research_tree_checkpoints"):
        return []
    cols = _table_columns(conn, "research_tree_checkpoints")
    clauses: list[str] = []
    args: list[object] = []
    if execution_id is not None:
        if "execution_id" not in cols:
            return []
        clauses.append("execution_id=?")
        args.append(execution_id)
    if round_id is not None:
        if "round_id" not in cols:
            return []
        clauses.append("round_id=?")
        args.append(round_id)
    if branch_id is not None:
        if "branch_id" not in cols:
            return []
        clauses.append("branch_id=?")
        args.append(branch_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    order = "created_at ASC, rowid ASC" if "created_at" in cols else "rowid ASC"
    return [
        _decode_checkpoint(item)
        for item in rows(conn, f"SELECT * FROM research_tree_checkpoints{where} ORDER BY {order}", tuple(args))
        if item is not None
    ]


def insert_checkpoint(
    conn,
    *,
    checkpoint_id: str,
    execution_id: str,
    round_id: str = "default",
    branch_id: str,
    parent_checkpoint_id: str | None = None,
    stage: str,
    stage_status: str,
    version_id: str | None = None,
    evidence_bundle_sha256: str | None = None,
    stage_dependency_digest: str,
    reopen_trigger_id: str | None = None,
    world_state_summary: dict | str | None = None,
    score_metrics: dict | str | None = None,
    created_at: str | None = None,
) -> dict:
    if stage not in STAGES:
        raise FrameworkError("research_tree_invalid_stage", f"Unsupported stage: {stage}")
    if stage_status not in STAGE_STATUSES:
        raise FrameworkError("research_tree_invalid_status", f"Unsupported stage_status: {stage_status}")
    if reopen_trigger_id is not None:
        trigger = get_reopen_trigger(conn, reopen_trigger_id)
        if not trigger:
            raise FrameworkError("reopen_trigger_missing", f"Unknown reopen_trigger_id: {reopen_trigger_id}")
        if int(trigger.get("empirically_validated") or 0) == 0 and not is_reopen_trigger_confirmed(conn, reopen_trigger_id):
            raise FrameworkError(
                "reopen_trigger_unconfirmed",
                "Unconfirmed Tier B reopen trigger cannot be bound to a checkpoint",
            )
    resolved_round = round_id or "default"
    summary_json = (
        world_state_summary
        if isinstance(world_state_summary, str)
        else canonical(world_state_summary if world_state_summary is not None else {})
    )
    metrics_json = (
        score_metrics
        if isinstance(score_metrics, str)
        else canonical(score_metrics if score_metrics is not None else {})
    )
    stamp = created_at or now()
    with transaction(conn):
        existing = get_checkpoint(conn, checkpoint_id)
        if existing:
            if (
                existing["execution_id"] == execution_id
                and existing["branch_id"] == branch_id
                and existing["stage"] == stage
                and existing["stage_status"] == stage_status
                and existing["stage_dependency_digest"] == stage_dependency_digest
            ):
                return existing
            raise FrameworkError("research_tree_checkpoint_conflict", f"Checkpoint {checkpoint_id} already exists with different attributes")
        conn.execute(
            "INSERT INTO research_tree_checkpoints("
            "checkpoint_id, execution_id, round_id, branch_id, parent_checkpoint_id, "
            "stage, stage_status, version_id, evidence_bundle_sha256, stage_dependency_digest, "
            "reopen_trigger_id, world_state_summary_json, score_metrics_json, created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                checkpoint_id,
                execution_id,
                resolved_round,
                branch_id,
                parent_checkpoint_id,
                stage,
                stage_status,
                version_id,
                evidence_bundle_sha256,
                stage_dependency_digest,
                reopen_trigger_id,
                summary_json,
                metrics_json,
                stamp,
            ),
        )
    return get_checkpoint(conn, checkpoint_id)


def active_path(conn, execution_id: str, active_branch_id: str | None, round_id: str | None = None) -> list[dict]:
    """Return root-to-leaf branches along active_branch_id's parent chain."""
    if not active_branch_id or not has_table(conn, "research_tree_branches"):
        return []
    branches = {b["branch_id"]: b for b in list_branches(conn, execution_id, round_id=round_id)}
    path: list[dict] = []
    seen: set[str] = set()
    cursor: str | None = active_branch_id
    while cursor:
        if cursor in seen or cursor not in branches:
            raise FrameworkError("research_tree_corrupt", "Research tree ancestry must be acyclic and present")
        seen.add(cursor)
        branch = branches[cursor]
        path.append(branch)
        cursor = branch.get("parent_branch_id")
    path.reverse()
    return path


def total_branches(conn, execution_id: str, round_id: str | None = None) -> int:
    if not has_table(conn, "research_tree_branches"):
        return 0
    cols = _table_columns(conn, "research_tree_branches")
    if "execution_id" not in cols:
        return 0
    if round_id is not None and "round_id" in cols:
        rec = row(
            conn,
            "SELECT COUNT(*) AS n FROM research_tree_branches WHERE execution_id=? AND round_id=?",
            (execution_id, round_id),
        )
    else:
        rec = row(
            conn,
            "SELECT COUNT(*) AS n FROM research_tree_branches WHERE execution_id=?",
            (execution_id,),
        )
    return int((rec or {}).get("n") or 0)


def lineage_backtrack_depth(
    conn,
    lineage_id: str,
    *,
    execution_id: str | None = None,
    round_id: str | None = None,
    branch_id: str | None = None,
) -> int:
    """Count backtrack forks along a branch ancestry or max backtrack depth across a lineage."""
    if not lineage_id or not has_table(conn, "research_tree_branches"):
        return 0
    cols = _table_columns(conn, "research_tree_branches")
    if not {"branch_id", "lineage_id", "parent_branch_id", "fork_reason"} <= cols:
        return 0
    clauses = ["lineage_id=?"]
    args: list[object] = [lineage_id]
    if execution_id is not None and "execution_id" in cols:
        clauses.append("execution_id=?")
        args.append(execution_id)
    if round_id is not None and "round_id" in cols:
        clauses.append("round_id=?")
        args.append(round_id)
    by_id = {
        b["branch_id"]: b
        for b in rows(conn, "SELECT * FROM research_tree_branches WHERE " + " AND ".join(clauses), tuple(args))
    }
    if not by_id:
        return 0

    def _depth(target_id: str) -> int:
        depth = 0
        seen: set[str] = set()
        curr: str | None = target_id
        while curr and curr in by_id and curr not in seen:
            seen.add(curr)
            node = by_id[curr]
            if node["fork_reason"] not in FRESH_LINEAGE_REASONS:
                depth += 1
            curr = node.get("parent_branch_id")
        return depth

    if branch_id is not None:
        return _depth(branch_id)
    return max((_depth(bid) for bid in by_id), default=0)


def lineage_reopen_count(
    conn,
    lineage_id: str,
    *,
    execution_id: str | None = None,
    round_id: str | None = None,
) -> int:
    """Count distinct reopen triggers bound to checkpoints in this lineage."""
    if not lineage_id or not has_table(conn, "research_tree_branches") or not has_table(conn, "research_tree_checkpoints"):
        return 0
    branch_cols = _table_columns(conn, "research_tree_branches")
    ckpt_cols = _table_columns(conn, "research_tree_checkpoints")
    if "lineage_id" not in branch_cols or "reopen_trigger_id" not in ckpt_cols:
        return 0
    clauses = ["b.lineage_id=?", "c.reopen_trigger_id IS NOT NULL"]
    args: list[object] = [lineage_id]
    if execution_id is not None and "execution_id" in ckpt_cols:
        clauses.append("c.execution_id=?")
        args.append(execution_id)
    if round_id is not None and "round_id" in ckpt_cols:
        clauses.append("c.round_id=?")
        args.append(round_id)
    rec = row(
        conn,
        "SELECT COUNT(DISTINCT c.reopen_trigger_id) AS n "
        "FROM research_tree_checkpoints c "
        "JOIN research_tree_branches b ON b.branch_id = c.branch_id "
        "WHERE " + " AND ".join(clauses),
        tuple(args),
    )
    return int((rec or {}).get("n") or 0)


def branch_for_version(conn, version_id: str, *, execution_id: str | None = None) -> dict | None:
    if not version_id:
        return None
    if has_table(conn, "research_tree_checkpoints") and has_table(conn, "research_tree_branches"):
        ckpt_cols = _table_columns(conn, "research_tree_checkpoints")
        if "version_id" in ckpt_cols:
            if execution_id is not None and "execution_id" in ckpt_cols:
                rec = row(
                    conn,
                    "SELECT b.* FROM research_tree_checkpoints c "
                    "JOIN research_tree_branches b ON b.branch_id = c.branch_id "
                    "WHERE c.version_id=? AND c.execution_id=? ORDER BY c.rowid DESC LIMIT 1",
                    (version_id, execution_id),
                )
            else:
                rec = row(
                    conn,
                    "SELECT b.* FROM research_tree_checkpoints c "
                    "JOIN research_tree_branches b ON b.branch_id = c.branch_id "
                    "WHERE c.version_id=? ORDER BY c.rowid DESC LIMIT 1",
                    (version_id,),
                )
            if rec:
                return _decode_branch(rec)
    if has_table(conn, "research_tree_branches"):
        branch_cols = _table_columns(conn, "research_tree_branches")
        if "origin_version_id" in branch_cols:
            if execution_id is not None and "execution_id" in branch_cols:
                rec = row(
                    conn,
                    "SELECT * FROM research_tree_branches WHERE origin_version_id=? AND execution_id=? ORDER BY rowid DESC LIMIT 1",
                    (version_id, execution_id),
                )
            else:
                rec = row(
                    conn,
                    "SELECT * FROM research_tree_branches WHERE origin_version_id=? ORDER BY rowid DESC LIMIT 1",
                    (version_id,),
                )
            if rec:
                return _decode_branch(rec)
    return None


TERMINAL_TARGETS = frozenset({"preparation_ready", "plan_reviewed", "plan_delivered"})
DELIVERY_KINDS = ("idea", "method", "proposal", "experiment_plan")


def _tree_round_scope(conn) -> tuple[str | None, str | None]:
    from . import research_rounds
    active_round = research_rounds.active_id(conn)
    round_id = research_rounds.scope_id(conn) if active_round is not None else None
    return active_round, round_id


def _tree_execution_context(conn) -> dict | None:
    active_round, round_id = _tree_round_scope(conn)
    exec_row = None
    if has_table(conn, "execution_state"):
        cols = _table_columns(conn, "execution_state")
        if "active_branch_id" in cols:
            if round_id is not None:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL "
                    "AND json_extract(config_json,'$.round_id') IS ? ORDER BY rowid DESC LIMIT 1",
                    (round_id,),
                )
            elif active_round is not None:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL "
                    "AND json_extract(config_json,'$.round_id') IS NULL ORDER BY rowid DESC LIMIT 1",
                )
            else:
                exec_row = row(
                    conn,
                    "SELECT * FROM execution_state WHERE active_branch_id IS NOT NULL ORDER BY rowid DESC LIMIT 1",
                )
    has_branches = False
    branch_cols = _table_columns(conn, "research_tree_branches")
    if branch_cols:
        if round_id is not None and "round_id" in branch_cols:
            has_branches = bool(row(conn, "SELECT 1 FROM research_tree_branches WHERE round_id=? LIMIT 1", (round_id,)))
        elif active_round is not None and "round_id" in branch_cols:
            has_branches = bool(row(conn, "SELECT 1 FROM research_tree_branches WHERE round_id IN ('default', '') OR round_id IS NULL LIMIT 1"))
        else:
            has_branches = bool(row(conn, "SELECT 1 FROM research_tree_branches LIMIT 1"))
    if exec_row is None and not has_branches:
        return None
    if exec_row is not None:
        try:
            cfg = json.loads(exec_row.get("config_json") or "{}")
        except (TypeError, ValueError):
            cfg = {}
        return {
            "execution_id": exec_row["execution_id"],
            "round_id": cfg.get("round_id") or None,
            "config": cfg,
            "exec_row": exec_row,
        }
    if round_id is not None and "round_id" in branch_cols:
        latest = row(conn, "SELECT execution_id, round_id FROM research_tree_branches WHERE round_id=? ORDER BY rowid DESC LIMIT 1", (round_id,))
    elif active_round is not None and "round_id" in branch_cols:
        latest = row(conn, "SELECT execution_id, round_id FROM research_tree_branches WHERE round_id IN ('default', '') OR round_id IS NULL ORDER BY rowid DESC LIMIT 1")
    else:
        latest = row(conn, "SELECT execution_id, round_id FROM research_tree_branches ORDER BY rowid DESC LIMIT 1")
    if not latest:
        return None
    exec_fallback = row(conn, "SELECT * FROM execution_state WHERE execution_id=?", (latest["execution_id"],)) if has_table(conn, "execution_state") else None
    try:
        cfg = json.loads((exec_fallback or {}).get("config_json") or "{}")
    except (TypeError, ValueError):
        cfg = {}
    return {
        "execution_id": latest["execution_id"],
        "round_id": latest.get("round_id") or cfg.get("round_id"),
        "config": cfg,
        "exec_row": exec_fallback,
    }


def tree_enabled(conn) -> bool:
    if _tree_execution_context(conn) is not None:
        return True
    from . import research_rounds
    identity = research_rounds.scope_id(conn)
    if has_table(conn, "policy_research_round_tree") and identity:
        if row(conn, "SELECT 1 FROM policy_research_round_tree WHERE round_id=?", (identity,)):
            return True
    if has_table(conn, "policy_research_tree_config"):
        cfg_row = row(conn, "SELECT data_json FROM policy_research_tree_config WHERE singleton=1")
        if cfg_row:
            if identity is None:
                return True
            try:
                cfg = json.loads(cfg_row["data_json"] or "{}")
            except (TypeError, ValueError):
                cfg = {}
            if cfg.get("round_id") == identity or (cfg.get("execution_id") and research_rounds.execution_round(conn, cfg["execution_id"]) == identity):
                return True
    return False


def current_cursor(conn) -> dict:
    default = {"revision": 0, "active_branch_id": None, "status": "selecting", "states": {}, "priority": {}, "final_version_id": None}
    from . import research_rounds
    identity = research_rounds.scope_id(conn)
    if has_table(conn, "policy_research_round_tree") and identity:
        scoped = row(conn, "SELECT cursor_json FROM policy_research_round_tree WHERE round_id=?", (identity,))
        if scoped:
            return json.loads(scoped["cursor_json"])
    ctx = _tree_execution_context(conn)
    if ctx is not None:
        exec_id = ctx["execution_id"]
        round_id = ctx["round_id"]
        exec_row = ctx["exec_row"] or {}
        branches = list_branches(conn, exec_id, round_id=round_id) or list_branches(conn, exec_id)
        checkpoints = list_checkpoints(conn, execution_id=exec_id, round_id=round_id) or list_checkpoints(conn, execution_id=exec_id)
        active_branch_id = exec_row.get("active_branch_id") or (branches[-1]["branch_id"] if branches else None)
        try:
            states = json.loads(exec_row.get("branch_states_json") or "{}")
        except (TypeError, ValueError):
            states = {}
        latest_by_branch = {ckpt["branch_id"]: ckpt for ckpt in checkpoints}
        for b in branches:
            bid = b["branch_id"]
            if bid not in states:
                ck = latest_by_branch.get(bid)
                states[bid] = (ck or {}).get("stage_status") or ("active" if bid == active_branch_id else "unexplored")
        try:
            priority = json.loads(exec_row.get("priority_json") or "{}")
        except (TypeError, ValueError):
            priority = {}
        final_version_id = None
        status = exec_row.get("tree_status") or ("active" if active_branch_id else "selecting")
        if has_table(conn, "jobs"):
            job_row = row(conn, "SELECT result FROM jobs WHERE job_id=?", (exec_id,))
            if job_row and job_row.get("result"):
                try:
                    res_obj = json.loads(job_row["result"])
                except (TypeError, ValueError):
                    res_obj = {}
                if isinstance(res_obj, dict):
                    if res_obj.get("final_version_id"):
                        final_version_id = res_obj["final_version_id"]
                    if res_obj.get("status") in TERMINAL_TARGETS | {"inconclusive"}:
                        status = res_obj["status"]
        if final_version_id is None and active_branch_id and active_branch_id in latest_by_branch:
            ck = latest_by_branch[active_branch_id]
            if ck.get("stage_status") == "completed":
                final_version_id = ck.get("version_id")
        revision = exec_row.get("state_seq")
        if revision is None:
            revision = len(checkpoints)
        return {
            "revision": int(revision),
            "active_branch_id": active_branch_id,
            "status": status,
            "states": states,
            "priority": priority,
            "final_version_id": final_version_id,
        }
    if has_table(conn, "policy_research_tree_cursor"):
        saved = row(conn, "SELECT data_json FROM policy_research_tree_cursor WHERE singleton=1")
        if saved:
            return json.loads(saved["data_json"])
    return default


def closing(conn, *, execution_id: str | None = None) -> dict | None:
    if execution_id is None:
        from ..execution.context import current_context
        ctx = current_context(conn) or {}
        execution_id = ctx.get("execution_id")
    if execution_id and has_table(conn, "execution_commands"):
        cmd = row(
            conn,
            "SELECT result_json FROM execution_commands WHERE kind='research_tree_closing' AND execution_id=? ORDER BY rowid DESC LIMIT 1",
            (execution_id,),
        )
        if cmd and cmd.get("result_json"):
            return json.loads(cmd["result_json"])
    cur = current_cursor(conn)
    if cur.get("delivery"):
        return cur["delivery"]
    if has_table(conn, "policy_research_tree_closing"):
        legacy = row(conn, "SELECT data_json FROM policy_research_tree_closing ORDER BY rowid DESC LIMIT 1")
        if legacy and legacy.get("data_json"):
            return json.loads(legacy["data_json"])
    return None


def final_review_required(conn) -> bool:
    ctx = _tree_execution_context(conn)
    if ctx and isinstance(ctx.get("config"), dict) and "final_plan_review_required" in ctx["config"]:
        return bool(ctx["config"]["final_plan_review_required"])
    from . import research_rounds
    scope = research_rounds.scope_id(conn)
    if has_table(conn, "execution_state"):
        clause = "WHERE json_extract(config_json,'$.round_id') IS ?" if scope is not None or research_rounds.active_id(conn) is not None else ""
        args = (scope,) if clause else ()
        for item in rows(conn, f"SELECT config_json FROM execution_state {clause} ORDER BY rowid DESC LIMIT 1", args):
            try:
                return bool(json.loads(item["config_json"]).get("final_plan_review_required"))
            except (TypeError, ValueError):
                pass
    return False


def draft_authority(conn, kind: str, parents, *, execution_id: str | None = None) -> dict | None:
    from ..execution.context import current_context
    context = current_context(conn)
    exec_id = execution_id or (context or {}).get("execution_id")
    receipt = closing(conn, execution_id=exec_id)
    if not receipt or not context or context.get("execution_id") != receipt.get("execution_id"):
        return None
    if execution_id and execution_id != context.get("execution_id"):
        return None
    cur = current_cursor(conn)
    if cur.get("status") in TERMINAL_TARGETS:
        return None
    if kind == "idea" or kind not in DELIVERY_KINDS:
        return None
    if has_table(conn, "execution_state"):
        st = row(conn, "SELECT tree_status FROM execution_state WHERE execution_id=?", (exec_id,))
        if st and st.get("tree_status") in {"completed", "abandoned", "exhausted", "inconclusive"}:
            return None
    expected_parent = DELIVERY_KINDS[DELIVERY_KINDS.index(kind) - 1]
    from ..research.service import ResearchService
    svc = ResearchService(conn)
    parent_list = list(parents)
    if len(parent_list) != 1:
        return None
    parent_ver = svc.get_version(parent_list[0])
    if not parent_ver or parent_ver["kind"] != expected_parent or svc._version_issues(parent_ver):
        return None
    return receipt

