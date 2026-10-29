"""Immutable experiment facts inside research.db; R2 owns operations and money."""
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction

TABLES = ("environments", "implementations", "validations", "commitments", "result_manifests", "analysis_results", "handoffs",
          "preparation_steps", "preparations", "preflight_checks", "draft_files", "draft_manifests", "design_resolutions")


def initialize(conn):
    with transaction(conn):
        for name in TABLES:
            table = "experiment_" + name
            conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, plan_version_id TEXT NOT NULL, "
                         "job_id TEXT NOT NULL REFERENCES jobs(job_id), payload_json TEXT NOT NULL, created_at TEXT NOT NULL)")
            for op in ("UPDATE", "DELETE"):
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{op.lower()} BEFORE {op} ON {table} "
                             "BEGIN SELECT RAISE(ABORT,'immutable experiment fact'); END")


def values(conn, name, **bindings):
    if name not in TABLES or set(bindings) - {"task_id", "implementation_id", "plan_version_id"}:
        raise ValueError("Unknown experiment fact scope")
    table = "experiment_" + name
    if not has_table(conn, table):
        return []
    import json
    predicates = ["plan_version_id=?" if key == "plan_version_id" else f"json_extract(payload_json,'$.{key}')=?" for key in bindings]
    where = " WHERE " + " AND ".join(predicates) if predicates else ""
    return [{**dict(r), **json.loads(r["payload_json"]), "fact_kind": name}
            for r in rows(conn, f"SELECT * FROM {table}{where} ORDER BY rowid", tuple(bindings.values()))]


def get(conn, identity):
    import json
    for name in TABLES:
        table = "experiment_" + name
        value = row(conn, f"SELECT * FROM {table} WHERE id=?", (identity,)) if has_table(conn, table) else None
        if value:
            return {**value, **json.loads(value["payload_json"]), "fact_kind": name}
    return None


def put(conn, name, plan, job, payload):
    identity = "exp-" + digest([name, plan, payload])
    existing = get(conn, identity)
    if existing:
        return existing
    conn.execute(f"INSERT INTO experiment_{name} VALUES(?,?,?,?,?)", (identity, plan, job, canonical(payload), now()))
    return get(conn, identity)


def public(value):
    return {k: v for k, v in value.items() if k != "payload_json"} if value else None
