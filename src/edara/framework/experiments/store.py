"""Immutable experiment facts inside research.db; R2 owns operations and money."""
import json

from ..execution.store import canonical, digest, has_table, now, row, rows, transaction

TABLES = ("environments", "implementations", "validations", "commitments", "result_manifests", "analysis_results", "handoffs",
          "preparation_steps", "preparations", "preflight_checks", "draft_files", "draft_manifests", "design_resolutions")
EXTRA_FACT_KINDS = ("external_exposure_receipts", "resource_revocations")
FACT_KINDS = TABLES + EXTRA_FACT_KINDS
ALLOWED_BINDINGS = {"task_id", "implementation_id", "plan_version_id", "resource_id"}


def initialize(conn):
    with transaction(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS experiment_facts ("
            "id TEXT PRIMARY KEY, fact_kind TEXT NOT NULL, plan_version_id TEXT, "
            "job_id TEXT REFERENCES jobs(job_id), payload_json TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        cols = {item[1] for item in conn.execute("PRAGMA table_info(experiment_facts)")}
        if "plan_version_id" not in cols:
            conn.execute("ALTER TABLE experiment_facts ADD COLUMN plan_version_id TEXT")
        if "job_id" not in cols:
            conn.execute("ALTER TABLE experiment_facts ADD COLUMN job_id TEXT REFERENCES jobs(job_id)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_experiment_facts_kind_plan "
            "ON experiment_facts(fact_kind, plan_version_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_experiment_facts_task_id "
            "ON experiment_facts(json_extract(payload_json, '$.task_id'))"
        )
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS immutable_experiment_facts_{op.lower()} "
                f"BEFORE {op} ON experiment_facts "
                "BEGIN SELECT RAISE(ABORT,'immutable experiment fact'); END"
            )


def _decode_fact(record, name=None):
    payload = json.loads(record["payload_json"]) if record.get("payload_json") else {}
    fact_kind = name or record.get("fact_kind")
    return {**dict(record), **payload, "fact_kind": fact_kind}


def _matches_bindings(item, bindings):
    for key, expected in bindings.items():
        if item.get(key) != expected:
            return False
    return True


def values(conn, name, **bindings):
    if name not in FACT_KINDS or set(bindings) - ALLOWED_BINDINGS:
        raise ValueError("Unknown experiment fact scope")
    results = []
    seen = set()
    if has_table(conn, "experiment_facts"):
        predicates = ["fact_kind=?"]
        args = [name]
        for key, val in bindings.items():
            if key == "plan_version_id":
                predicates.append("COALESCE(plan_version_id, json_extract(payload_json, '$.plan_version_id'))=?")
            else:
                predicates.append(f"json_extract(payload_json,'$.{key}')=?")
            args.append(val)
        where = " WHERE " + " AND ".join(predicates)
        for r in rows(conn, f"SELECT * FROM experiment_facts{where} ORDER BY rowid", tuple(args)):
            decoded = _decode_fact(r, name)
            seen.add(decoded["id"])
            results.append(decoded)
    if has_table(conn, "execution_commands"):
        cmd_kind = f"experiment_fact:{name}"
        for r in rows(conn, "SELECT result_json FROM execution_commands WHERE kind=? ORDER BY rowid", (cmd_kind,)):
            decoded = json.loads(r["result_json"])
            if decoded.get("id") not in seen and _matches_bindings(decoded, bindings):
                seen.add(decoded["id"])
                results.append(decoded)
    if has_table(conn, "research_commands"):
        cmd_kind = f"experiment_fact:{name}"
        for r in rows(conn, "SELECT result_json FROM research_commands WHERE kind=? ORDER BY rowid", (cmd_kind,)):
            decoded = json.loads(r["result_json"])
            if decoded.get("id") not in seen and _matches_bindings(decoded, bindings):
                seen.add(decoded["id"])
                results.append(decoded)
    if name in TABLES or name == "external_exposure_receipts":
        table = "experiment_" + name
        if has_table(conn, table):
            predicates = ["plan_version_id=?" if key == "plan_version_id" else f"json_extract(payload_json,'$.{key}')=?" for key in bindings]
            where = " WHERE " + " AND ".join(predicates) if predicates else ""
            for r in rows(conn, f"SELECT * FROM {table}{where} ORDER BY rowid", tuple(bindings.values())):
                decoded = _decode_fact(r, name)
                if decoded["id"] not in seen:
                    seen.add(decoded["id"])
                    results.append(decoded)
    return results


def get(conn, identity):
    if has_table(conn, "experiment_facts"):
        r = row(conn, "SELECT * FROM experiment_facts WHERE id=?", (identity,))
        if r:
            return _decode_fact(r)
    if has_table(conn, "execution_commands"):
        r = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind LIKE 'experiment_fact:%'",
                (f"exp-fact:{identity}",))
        if r:
            return json.loads(r["result_json"])
    if has_table(conn, "research_commands"):
        r = row(conn, "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind LIKE 'experiment_fact:%'",
                (f"exp-fact:{identity}",))
        if r:
            return json.loads(r["result_json"])
    for name in (*TABLES, "external_exposure_receipts"):
        table = "experiment_" + name
        value = row(conn, f"SELECT * FROM {table} WHERE id=?", (identity,)) if has_table(conn, table) else None
        if value:
            return _decode_fact(value, name)
    return None


def put(conn, name, plan, job, payload):
    if name not in FACT_KINDS:
        raise ValueError("Unknown experiment fact scope")
    identity = "exp-" + digest([name, plan, payload])
    existing = get(conn, identity)
    if existing:
        return existing
    stamp = now()
    encoded = canonical(payload)
    has_valid_job = job is None or (has_table(conn, "jobs") and row(conn, "SELECT 1 FROM jobs WHERE job_id=?", (job,)) is not None)
    if has_valid_job:
        if not has_table(conn, "experiment_facts"):
            initialize(conn)
        conn.execute(
            "INSERT INTO experiment_facts(id, fact_kind, plan_version_id, job_id, payload_json, created_at) VALUES(?,?,?,?,?,?)",
            (identity, name, plan, job, encoded, stamp),
        )
    else:
        record = {
            "id": identity,
            "plan_version_id": plan,
            "job_id": job,
            "payload_json": encoded,
            "created_at": stamp,
            **payload,
            "fact_kind": name,
        }
        cmd_key = f"exp-fact:{identity}"
        cmd_kind = f"experiment_fact:{name}"
        if has_table(conn, "execution_commands"):
            conn.execute(
                "INSERT OR IGNORE INTO execution_commands(idempotency_key, request_hash, kind, execution_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                (cmd_key, digest(payload), cmd_kind, None, canonical(record), stamp),
            )
        elif has_table(conn, "research_commands"):
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) VALUES(?,?,?,?,?,?)",
                (cmd_key, digest(payload), cmd_kind, job or "experiment", canonical(record), stamp),
            )
        else:
            if not has_table(conn, "experiment_facts"):
                initialize(conn)
            conn.execute(
                "INSERT INTO experiment_facts(id, fact_kind, plan_version_id, job_id, payload_json, created_at) VALUES(?,?,?,?,?,?)",
                (identity, name, plan, None, encoded, stamp),
            )
    return get(conn, identity)


def public(value):
    return {k: v for k, v in value.items() if k != "payload_json"} if value else None
