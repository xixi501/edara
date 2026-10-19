"""Prepare, start, observe and classify one frozen live Proposal attempt."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterable, Sequence

from edara.framework.domain.failures import (
    CAPACITY_CODES,
    PROTOCOL_CODES,
    PROVIDER_CODES,
    SCIENTIFIC_SUBMISSION_CODES,
)

if __package__:
    from .framework_live_snapshot import ReadOnlyWorkspace
else:
    # Isolated frozen interpreters do not add this script directory to
    # sys.path. Load only the adjacent collector; keep package imports frozen.
    import importlib.util
    _snapshot_spec = importlib.util.spec_from_file_location(
        "_edara_live_snapshot", Path(__file__).with_name("framework_live_snapshot.py"))
    _snapshot_module = importlib.util.module_from_spec(_snapshot_spec)
    _snapshot_spec.loader.exec_module(_snapshot_module)
    ReadOnlyWorkspace = _snapshot_module.ReadOnlyWorkspace


RELEASE_SCHEMA = "edara.stage7-execution-release/v3"
ATTEMPT_SCHEMA = "edara.framework-live-attempt/v1"
JOURNAL_SCHEMA = "edara.framework-live-attempt-journal/v1"
REQUIRED_CHECKS = (
    "installed_source",
    "complete_zero_send_preview",
    "source_and_material_binding",
    "service_and_budget_checked",
    "consistent_sqlite_backup",
    "previous_owner_exited",
    "predecessor_eligibility",
)
CATEGORIES = (
    "proposal_complete",
    "in_progress",
    "indeterminate",
    "engineering_menu_collapse",
    "engineering_capacity",
    "engineering_protocol",
    "engineering_provider",
    "scientific_rejection",
    "scientific_no_action",
)
TEMPLATE_RUN_RELATIVE = Path("runs/stage7-provided-20261017-attempt31")


SUGGESTED_ACTIONS = {
    "proposal_complete": "Stop generation; the exact current Proposal passed read-only eligibility verification.",
    "in_progress": "Return control; this run has not reached a terminal outcome. Do not start a successor.",
    "indeterminate": "Return control and resolve missing or inconsistent frozen-state evidence before proceeding.",
    "engineering_menu_collapse": (
        "Return control and inspect the legal-action menu construction before another paid attempt."
    ),
    "engineering_capacity": (
        "Return control and repair complete-input or output capacity without rewriting the failed run."
    ),
    "engineering_protocol": (
        "Return control and repair the protocol, schema or validation defect before another attempt."
    ),
    "engineering_provider": (
        "Return control and inspect the provider or service failure; preserve unknown requests and costs."
    ),
    "scientific_rejection": (
        "Return control and revise the scientific material or design; do not relabel a rejection as success."
    ),
    "scientific_no_action": (
        "Return control and choose a new scientific action or explicit authorization; preserve unresolved gaps."
    ),
}


class ToolFailure(RuntimeError):
    def __init__(self, message: str, *, code: str = "attempt_tool_failure"):
        super().__init__(message)
        self.code = code


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _atomic_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            Path(temporary).unlink()


def _write_json(path: Path, value: Any) -> None:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
    ).encode("utf-8") + b"\n"
    _atomic_bytes(path, raw)


def _read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_bytes())


def _tail(path: Path, limit: int = 4000) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")[-limit:]


def _git(repo: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments], cwd=repo, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise ToolFailure(
            f"git {' '.join(arguments)} failed: {result.stderr.strip()}",
            code="git_identity_failed",
        )
    return result.stdout.strip()


def _project_environment(data_root: Path) -> dict[str, str]:
    environment = os.environ.copy()
    configuration_path = data_root / "config" / "project-paths.json"
    if configuration_path.is_file():
        configuration = _read_json(configuration_path)
        for key, value in configuration.get("variables", {}).items():
            environment.setdefault(key, str(value))
    environment["UV_OFFLINE"] = "true"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _resolve_template(path: Path, filename: str) -> Path:
    candidate = path / filename if path.is_dir() else path
    if not candidate.is_file():
        raise ToolFailure(f"Template file not found: {candidate}", code="template_missing")
    return candidate.resolve()


def _run_dir(data_root: Path, attempt: int) -> Path:
    date = time.strftime("%Y%m%d")
    return data_root.resolve() / "runs" / f"stage7-provided-{date}-attempt{attempt}"


def _logged_command(
    run_dir: Path,
    label: str,
    arguments: Sequence[Any],
    *,
    cwd: Path,
    environment: dict[str, str],
    allowed: Iterable[int] = (0,),
    timeout: float | None = None,
) -> dict[str, Any]:
    command = [str(item) for item in arguments]
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        stdout = error.stdout or b""
        stderr = error.stderr or b""
        if isinstance(stdout, str):
            stdout = stdout.encode("utf-8")
        if isinstance(stderr, str):
            stderr = stderr.encode("utf-8")
        (run_dir / f"{label}.stdout.log").write_bytes(stdout)
        (run_dir / f"{label}.stderr.log").write_bytes(stderr)
        raise ToolFailure(
            f"{label} exceeded its {timeout}-second timeout",
            code=f"{label}_timeout",
        ) from error
    except OSError as error:
        raise ToolFailure(f"{label} could not start: {error}", code="command_start_failed") from error
    (run_dir / f"{label}.stdout.log").write_bytes(result.stdout)
    (run_dir / f"{label}.stderr.log").write_bytes(result.stderr)
    record = {
        "label": label,
        "command": command,
        "cwd": str(cwd),
        "returncode": result.returncode,
        "stdout_sha256": hashlib.sha256(result.stdout).hexdigest(),
        "stderr_sha256": hashlib.sha256(result.stderr).hexdigest(),
    }
    if result.returncode not in set(allowed):
        detail = result.stderr.decode("utf-8", errors="replace")[-4000:]
        raise ToolFailure(
            f"{label} failed with exit code {result.returncode}; logs retained. {detail}",
            code=f"{label}_failed",
        )
    return {"process": result, "record": record}


def _sqlite_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


@contextlib.contextmanager
def _readonly_connection(path: Path):
    connection = sqlite3.connect(
        _sqlite_uri(path), uri=True, timeout=30, isolation_level=None
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    try:
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return bool(
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def _wal_bytes(database: Path) -> int:
    wal = Path(str(database) + "-wal")
    return wal.stat().st_size if wal.is_file() else 0


def _settled_predecessor_proof(workspace: Path, predecessor_run_id: str):
    """Use the same read-only proof as research_progress.bind()."""

    from edara.framework.storage.research_progress import settled_engineering_predecessor

    database = workspace / "application.sqlite"
    with _readonly_connection(database) as db:
        return settled_engineering_predecessor(
            ReadOnlyWorkspace(workspace, readonly=True), db, predecessor_run_id
        )


def _predecessor_proof(workspace: Path, campaign_id: str, predecessor_run_id: str,
                       configuration: dict[str, Any], *, handoff_paused_predecessor: bool = False):
    """The same qualification as run creation, without installing or migrating anything."""
    from edara.framework.domain.live import LiveRunConfig
    from edara.framework.profiles.live import _outline, validate_public_case
    from edara.framework.storage.research_progress import predecessor_eligibility

    frozen = LiveRunConfig.model_validate(configuration)
    problem, _ = _outline(validate_public_case(frozen.public_case))
    database = workspace / "application.sqlite"
    with _readonly_connection(database) as db:
        return predecessor_eligibility(ReadOnlyWorkspace(workspace, readonly=True), db, predecessor_run_id,
            campaign_id=campaign_id, problem=problem,
            handoff_paused_predecessor=handoff_paused_predecessor)


def _normalise_run(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "run_id": row["run_id"],
        "campaign_id": row["campaign_id"],
        "paused": bool(row["paused"]),
        "stopped": bool(row["stopped"]),
        "stop_reason": row["stop_reason"],
    }


def read_ledger_snapshot(
    workspace: Path, campaign: str, predecessor_run_id: str
) -> dict[str, Any]:
    database = (workspace / "application.sqlite").resolve()
    if not database.is_file():
        raise ToolFailure(f"Workspace database not found: {database}", code="database_missing")
    wal = _wal_bytes(database)
    with _readonly_connection(database) as connection:
        all_runs = [
            _normalise_run(row)
            for row in connection.execute(
                "SELECT run_id,campaign_id,paused,stopped,stop_reason "
                "FROM runs ORDER BY rowid"
            )
        ]
        campaign_runs = [row for row in all_runs if row["campaign_id"] == campaign]
        unknown = [
            {
                "operation_id": row["operation_id"],
                "phase": row["phase"],
                "hold": row["hold"],
                "slot_active": row["slot_active"],
                "send_count": row["send_count"],
            }
            for row in connection.execute(
                "SELECT operation_id,phase,hold,slot_active,send_count "
                "FROM operations WHERE campaign_id=? AND phase='outcome_unknown' "
                "ORDER BY operation_id",
                (campaign,),
            )
        ]
        totals = dict(
            connection.execute(
                "SELECT COALESCE(SUM(cost),0) AS spent_microusd,"
                "COALESCE(SUM(hold),0) AS held_microusd,"
                "COALESCE(SUM(cost IS NULL),0) AS unmetered_costs "
                "FROM operations WHERE campaign_id=?",
                (campaign,),
            ).fetchone()
        )
        # start.py compares exactly these two keys against the live ledger.
        campaign_before = {"spent_microusd": totals["spent_microusd"],
                           "held_microusd": totals["held_microusd"]}
        unmetered_costs = int(totals["unmetered_costs"])
        accounts = []
        for row in connection.execute(
            "SELECT account_id,rate_group,limits FROM accounts "
            "ORDER BY account_id,rate_group"
        ):
            try:
                limits = json.loads(row["limits"])
            except (TypeError, ValueError):
                limits = None
            accounts.append(
                {
                    "account_id": row["account_id"],
                    "rate_group": row["rate_group"],
                    "limits": limits,
                    "limits_sha256": hashlib.sha256(
                        str(row["limits"]).encode("utf-8")
                    ).hexdigest(),
                }
            )
        campaign_row = connection.execute(
            "SELECT campaign_id,limit_microusd,blocked FROM campaigns "
            "WHERE campaign_id=?",
            (campaign,),
        ).fetchone()
        predecessor = connection.execute(
            "SELECT run_id,campaign_id,paused,stopped,stop_reason FROM runs "
            "WHERE run_id=?",
            (predecessor_run_id,),
        ).fetchone()
        failures = (
            [dict(row) for row in connection.execute(
                "SELECT task_id,code,message FROM failures WHERE run_id=? "
                "ORDER BY task_id",
                (predecessor_run_id,),
            )]
            if predecessor is not None
            else []
        )
        leaked = [
            dict(row)
            for row in connection.execute(
                "SELECT operation_id,run_id,account_id,phase,hold,slot_active "
                "FROM operations WHERE campaign_id=? AND slot_active=1 "
                "ORDER BY operation_id",
                (campaign,),
            )
        ]
    return {
        "schema_version": "edara.framework-live-ledger-snapshot/v1",
        "captured_at": _utc_now(),
        "database": str(database),
        "wal_bytes": wal,
        "immutable_read": False,
        "campaign_id": campaign,
        "campaign": dict(campaign_row) if campaign_row is not None else None,
        "all_runs": all_runs,
        "campaign_runs": campaign_runs,
        "prior_run_ids": [row["run_id"] for row in campaign_runs],
        "all_unknown_preserved": unknown,
        "campaign_before": campaign_before,
        "campaign_unmetered_costs": unmetered_costs,
        "accounts": accounts,
        "predecessor": _normalise_run(predecessor) if predecessor is not None else None,
        "predecessor_failures": failures,
        "leaked_slots": leaked,
    }


def _lock_is_free(path: Path) -> tuple[bool, str]:
    if not path.exists():
        return True, "owner lock file does not exist"
    if path.stat().st_size == 0:
        return True, "owner lock file has no locked byte"
    try:
        handle = path.open("rb", buffering=0)
    except OSError as error:
        return False, f"owner lock could not be opened without write access: {error}"
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return True, "no process holds the owner lock"
    except OSError as error:
        return False, f"owner lock is held: {error}"
    finally:
        handle.close()


def _owner_state(workspace: Path, snapshot: dict[str, Any]) -> dict[str, Any]:
    roots = workspace.resolve() / "runs"
    results = []
    for run in snapshot["campaign_runs"]:
        path = roots / run["run_id"] / "owner.lock"
        free, reason = _lock_is_free(path)
        results.append(
            {"run_id": run["run_id"], "path": str(path), "free": free, "reason": reason}
        )
    return {
        "all_locks_free": all(item["free"] for item in results),
        "locks": results,
    }


def _parse_limits(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _credential_state(configuration: dict[str, Any]) -> dict[str, Any]:
    names = sorted(
        {
            str(profile.get("credential_env"))
            for profile in configuration.get("models", {}).values()
            if profile.get("credential_env")
        }
    )
    return {
        "checked_without_reading_values": True,
        "variables": [{"name": name, "present": bool(os.environ.get(name))} for name in names],
        "all_present": bool(names) and all(os.environ.get(name) for name in names),
    }


def _service_configuration_state(configuration: dict[str, Any]) -> dict[str, Any]:
    roles = []
    for role, profile in sorted(configuration.get("models", {}).items()):
        pricing = profile.get("pricing") or {}
        roles.append(
            {
                "role": role,
                "capability_verified": profile.get("capability_verified") is True,
                "pricing_verified": pricing.get("verified") is True,
                "credential_reference_present": bool(profile.get("credential_env")),
                "https_endpoint": str(profile.get("base_url", "")).startswith("https://"),
            }
        )
    return {
        "roles": roles,
        "local_configuration_checked": bool(roles)
        and all(
            item["capability_verified"]
            and item["pricing_verified"]
            and item["credential_reference_present"]
            and item["https_endpoint"]
            for item in roles
        ),
        "network_probe_performed": False,
    }


def _budget_state(
    snapshot: dict[str, Any], configuration: dict[str, Any], *, generation_balance: dict[str, Any]
) -> dict[str, Any]:
    campaign = snapshot.get("campaign") or {}
    limit = campaign.get("limit_microusd")
    totals = snapshot["campaign_before"]
    if type(limit) is not int:
        return {"ready": False, "reason": "campaign missing"}
    spent = int(totals.get("spent_microusd") or 0)
    held = int(totals.get("held_microusd") or 0)
    available = limit - spent - held
    generation = configuration.get("generation_limit_microusd")
    evaluation = configuration.get("evaluation_limit_microusd")
    configured = (
        type(generation) is int
        and type(evaluation) is int
        and generation >= 0
        and evaluation >= 0
        and generation + evaluation <= limit
    )
    generation_available = generation_balance["available_microusd"]
    generation_matches = generation_balance["limit_microusd"] == generation
    return {
        "ready": configured and available > 0 and generation_available > 0
                 and generation_matches and not bool(campaign.get("blocked")),
        "limit_microusd": limit,
        "spent_microusd": spent,
        "held_microusd": held,
        "available_microusd": available,
        "generation": generation_balance,
        "generation_available_microusd": generation_available,
        "generation_sublimit_matches": generation_matches,
        "generation_limit_microusd": generation,
        "evaluation_limit_microusd": evaluation,
        "configured_sublimits_fit": configured,
        "campaign_blocked": bool(campaign.get("blocked")),
    }


def read_generation_balance(
    workspace: Path, campaign: str, generation_limit_microusd: int
) -> dict[str, Any]:
    database = (workspace / "application.sqlite").resolve()
    with _readonly_connection(database) as connection:
        shared = connection.execute(
            "SELECT limit_microusd FROM scopes WHERE scope_id=?",
            (f"campaign:{campaign}:generation",),
        ).fetchone()
        limit = (
            shared["limit_microusd"]
            if shared is not None
            else int(generation_limit_microusd)
        )
        used = connection.execute(
            "SELECT COALESCE(SUM(o.cost),0) AS spent_microusd,"
            "COALESCE(SUM(o.hold),0) AS held_microusd "
            "FROM operations o JOIN operation_scopes s USING(operation_id) "
            "WHERE s.scope_id=?",
            (f"campaign:{campaign}:generation",),
        ).fetchone()
    spent = int(used["spent_microusd"] or 0)
    held = int(used["held_microusd"] or 0)
    return {
        "limit_microusd": limit,
        "spent_microusd": spent,
        "held_microusd": held,
        "available_microusd": max(0, limit - spent - held),
    }


def _account_limits_unchanged(
    snapshot: dict[str, Any], configuration: dict[str, Any]
) -> dict[str, Any]:
    model_accounts = sorted(
        {
            str(profile["account_id"])
            for profile in configuration.get("models", {}).values()
        }
    )
    checks = []
    for account_id in model_accounts:
        rows = [
            row
            for row in snapshot["accounts"]
            if row["account_id"] == account_id
            and row["rate_group"] in {"*", "default"}
        ]
        valid = bool(rows) and all(
            (_parse_limits(row["limits"]) or {}).get("concurrent") == 2 for row in rows
        )
        checks.append(
            {
                "account_id": account_id,
                "rows": [
                    {"rate_group": row["rate_group"], "limits": row["limits"]}
                    for row in rows
                ],
                "concurrent_remains_two": valid,
            }
        )
    return {
        "account_limits_config": configuration.get("account_limits"),
        "model_accounts": checks,
        "all_model_accounts_keep_two": bool(checks) and all(
            item["concurrent_remains_two"] for item in checks
        ),
        "database_written": False,
    }


def _find_base_python(data_root: Path) -> Path:
    candidates = sorted((data_root / "python").glob("cpython-*/python.exe"))
    if not candidates:
        raise ToolFailure(
            "No pinned data-root Python was found under python/cpython-*/python.exe",
            code="base_python_missing",
        )
    return candidates[-1].resolve()


def _find_uv() -> Path:
    discovered = shutil.which("uv")
    candidates = [
        Path(discovered) if discovered else None,
        Path.home() / ".local" / "bin" / "uv.exe",
        Path.home() / ".cargo" / "bin" / "uv.exe",
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            return candidate.resolve()
    raise ToolFailure("The existing uv executable was not found", code="uv_missing")


def _install_path_hook(
    run_dir: Path, environment: Path, data_root: Path
) -> dict[str, Any]:
    hook = run_dir / "environment-path-bootstrap.py"
    configuration_path = (data_root / "config" / "project-paths.json").resolve()
    content = f"""# Generated path bootstrap for this frozen attempt only.
import json
import os
from pathlib import Path
import tempfile

configuration = json.loads(Path({str(configuration_path)!r}).read_bytes())
for name, value in configuration.get("variables", {{}}).items():
    os.environ.setdefault(name, str(value))
os.environ.setdefault("PYTHONPYCACHEPREFIX", str(configuration["variables"]["PYTHONPYCACHEPREFIX"]))
tempfile.tempdir = os.environ.get("TMPDIR")
"""
    hook.write_text(content, encoding="utf-8", newline="\n")
    site_packages = environment / "Lib" / "site-packages"
    if not site_packages.is_dir():
        site_packages = next(environment.glob("lib/python*/site-packages"), None)
    if site_packages is None or not site_packages.is_dir():
        raise ToolFailure("Frozen environment has no site-packages directory", code="venv_invalid")
    pth = site_packages / "edara_data_paths.pth"
    pth.write_text(
        f"import runpy; runpy.run_path({str(hook)!r})\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "hook": str(hook),
        "hook_sha256": _sha256(hook),
        "pth": str(pth),
        "pth_sha256": _sha256(pth),
        "global_path_config_modified": False,
    }


def _probe_installed(python: Path, environment: dict[str, str]) -> dict[str, Any]:
    code = (
        "import importlib.metadata as m,json,sys;from pathlib import Path;"
        "import edara;from edara.framework.version import source_version,_runtime_dependencies;"
        "print(json.dumps({'package_root':str(Path(edara.__file__).parent),"
        "'source_version':source_version(),"
        "'runtime_identity':{'python':list(sys.version_info[:3]),'dependencies':_runtime_dependencies()},"
        "'packages':{d.metadata['Name']:d.version for d in m.distributions()}}))"
    )
    result = subprocess.run(
        [str(python), "-I", "-B", "-c", code],
        capture_output=True,
        env=environment,
        check=False,
    )
    if result.returncode != 0:
        raise ToolFailure(
            "Installed package identity probe failed: "
            + result.stderr.decode("utf-8", errors="replace")[-4000:],
            code="installed_probe_failed",
        )
    return json.loads(result.stdout)


def _verify_source_bytes(
    repo: Path, wheel: Path, environment: Path, installed: dict[str, Any]
) -> dict[str, Any]:
    package_root = Path(installed["package_root"]).resolve()
    if not package_root.is_relative_to(environment.resolve()):
        raise ToolFailure("Installed package is outside the frozen environment", code="installed_source_invalid")
    site_packages = package_root.parent
    checks: dict[str, str] = {}
    import zipfile

    with zipfile.ZipFile(wheel) as archive:
        for source in sorted((repo / "src" / "edara").rglob("*.py")):
            relative = source.relative_to(repo / "src").as_posix()
            raw = source.read_bytes()
            try:
                archived = archive.read(relative)
            except KeyError as error:
                raise ToolFailure(
                    f"Wheel omits source file {relative}", code="installed_source_invalid"
                ) from error
            installed_path = site_packages / relative
            if not installed_path.is_file():
                raise ToolFailure(
                    f"Installed environment omits {relative}",
                    code="installed_source_invalid",
                )
            if raw != archived or raw != installed_path.read_bytes():
                raise ToolFailure(
                    f"Source bytes differ for {relative}",
                    code="installed_source_invalid",
                )
            checks[relative] = hashlib.sha256(raw).hexdigest()
    return {
        "all_source_bytes_match": True,
        "compared_all_package_python_files": len(checks),
        "source_file_checks": checks,
    }


def _copy_configuration(
    config_template: Path,
    parser_template: Path,
    run_dir: Path,
) -> dict[str, Any]:
    configuration = _read_json(config_template)
    configuration["max_parallel_tasks"] = 4
    configuration["account_limits"] = {}
    models = configuration.get("models")
    if not isinstance(models, dict):
        raise ToolFailure("Config template has no models object", code="config_invalid")
    for role in ("policy", "evidence", "design", "summary"):
        if (models.get(role) or {}).get("model_family") != "deepseek":
            raise ToolFailure(f"Config role {role} is not frozen to DeepSeek", code="config_invalid")
    if (models.get("reviewer") or {}).get("model_family") != "glm":
        raise ToolFailure("Reviewer is not frozen to GLM", code="config_invalid")
    if (models.get("reviewer") or {}).get("tool_protocol") != "native":
        raise ToolFailure("Reviewer protocol is not native", code="config_invalid")
    destination = run_dir / "config"
    destination.mkdir(parents=True, exist_ok=False)
    config_path = destination / "config.json"
    parser_path = destination / "parser.json"
    _write_json(config_path, configuration)
    parser_path.write_bytes(parser_template.read_bytes())
    authorization = None
    source_authorization = config_template.parent / "user-authorization.json"
    if source_authorization.is_file():
        authorization = destination / "user-authorization.json"
        authorization.write_bytes(source_authorization.read_bytes())
    return {
        "config_path": str(config_path.resolve()),
        "config_sha256": _sha256(config_path),
        "parser_path": str(parser_path.resolve()),
        "parser_config_sha256": _sha256(parser_path),
        "user_authorization": str(authorization.resolve()) if authorization else None,
        "user_authorization_sha256": _sha256(authorization) if authorization else None,
        "configuration": configuration,
        "max_parallel_tasks": 4,
        "account_limits": {},
    }


def _verify_materials(
    manifest_path: Path, parser_cache_workspace: Path, *, fresh_parse=False
) -> dict[str, Any]:
    manifest = _read_json(manifest_path)
    documents = manifest.get("documents")
    if not isinstance(documents, list) or len(documents) != 5:
        raise ToolFailure(
            "Materials manifest must contain exactly five documents",
            code="materials_invalid",
        )
    seen = set()
    items = []
    for document in documents:
        reference = document.get("reference_id")
        path = Path(str(document.get("path", "")))
        if not path.is_absolute():
            path = manifest_path.parent / path
        expected = document.get("expected_sha256")
        if not reference or reference in seen:
            raise ToolFailure("Material reference IDs must be unique", code="materials_invalid")
        seen.add(reference)
        if path.suffix.lower() != ".pdf" or not path.is_file():
            raise ToolFailure(f"Material PDF not found: {path}", code="materials_invalid")
        actual = _sha256(path)
        if actual != expected:
            raise ToolFailure(
                f"Material hash differs for {reference}",
                code="materials_invalid",
            )
        items.append(
            {
                "reference_id": reference,
                "path": str(path.resolve()),
                "size_bytes": path.stat().st_size,
                "sha256": actual,
                "expected_sha256": expected,
            }
        )
    if fresh_parse and not parser_cache_workspace.exists():
        parser_cache_workspace.mkdir(parents=True)
    if not parser_cache_workspace.is_dir():
        raise ToolFailure("Parser cache workspace not found", code="parser_cache_missing")
    parser_files = []
    aggregate = hashlib.sha256()
    for path in sorted(
        (item for item in parser_cache_workspace.rglob("*") if item.is_file()),
        key=lambda item: item.relative_to(parser_cache_workspace).as_posix(),
    ):
        relative = path.relative_to(parser_cache_workspace).as_posix()
        digest = _sha256(path)
        parser_files.append(
            {"path": relative, "size_bytes": path.stat().st_size, "sha256": digest}
        )
        aggregate.update(relative.encode("utf-8"))
        aggregate.update(b"\0")
        aggregate.update(digest.encode("ascii"))
        aggregate.update(b"\n")
    if fresh_parse and parser_files:
        raise ToolFailure("Independent research requires a new empty parser cache", code="parser_cache_not_empty")
    if not parser_files and not fresh_parse:
        raise ToolFailure("Parser cache workspace is empty", code="parser_cache_missing")
    return {
        "papers_manifest": str(manifest_path.resolve()),
        "papers_manifest_sha256": _sha256(manifest_path),
        "document_count": len(items),
        "documents": items,
        "parser_cache_workspace": str(parser_cache_workspace.resolve()),
        "parser_cache_file_count": len(parser_files),
        "parser_cache_sha256": aggregate.hexdigest(),
        "parser_cache_files": parser_files,
    }


def _saved_generation_requests(
    workspace: Path, predecessor_run_id: str, profiles: set[str], *, continuation_plan=None
) -> list[dict[str, Any]]:
    database = (workspace / "application.sqlite").resolve()
    rows = []
    with _readonly_connection(database) as connection:
        operations = connection.execute(
            "SELECT run_id,operation_id,task_id,kind,request_ref,phase FROM operations "
            "WHERE run_id=? AND kind IN ('model','summary','decisions') "
            "ORDER BY rowid",
            (predecessor_run_id,),
        ).fetchall()
        if not operations and continuation_plan is not None:
            from edara.framework.storage.science_sources import digest
            from edara.framework.storage.scientific_continuation import _row
            if (continuation_plan.get("source_run_id") != predecessor_run_id
                    or continuation_plan.get("plan_sha256") != digest(
                        {k:v for k,v in continuation_plan.items() if k != "plan_sha256"})):
                raise ToolFailure("Wire preview requires the exact sealed continuation", code="continuation_identity_conflict")
            campaign = connection.execute("SELECT campaign_id FROM runs WHERE run_id=?", (predecessor_run_id,)).fetchone()[0]
            operations = []
            for proof in continuation_plan["provenance_rows"]:
                if proof["table"] != "operations":
                    continue
                row = _row(connection, proof)
                if row["campaign_id"] != campaign:
                    raise ToolFailure("Wire preview history crosses campaign authority", code="continuation_identity_conflict")
                if row["kind"] in {"model", "summary", "decisions"}:
                    operations.append(row)
    for operation in operations:
        try:
            reference = json.loads(operation["request_ref"])
            blob = (
                workspace
                / "runs"
                / operation["run_id"]
                / "blobs"
                / (str(reference["sha256"]) + ".json")
            )
            raw = blob.read_bytes()
            if (reference.get("run_id") != operation["run_id"]
                    or len(raw) != reference.get("size_bytes")
                    or hashlib.sha256(raw).hexdigest() != reference["sha256"]):
                raise ToolFailure("Saved wire preview request lost its original blob binding", code="continuation_identity_conflict")
            request = json.loads(raw)
        except (KeyError, TypeError, ValueError, OSError):
            continue
        if request.get("purpose") not in profiles or request.get("purpose") in {"judge_a", "judge_b"}:
            continue
        if request.get("task", {}).get("work_kind") == "external_evaluation":
            continue
        rows.append(
            {
                "operation_id": operation["operation_id"],
                "request_owner_run_id": operation["run_id"],
                "task_id": operation["task_id"],
                "kind": operation["kind"],
                "phase": operation["phase"],
                "purpose": request["purpose"],
                "request": request,
            }
        )
    return rows


def _wire_preview(
    run_dir: Path,
    environment_python: Path,
    environment: dict[str, str],
    configuration: dict[str, Any],
    campaign: str,
    predecessor_run_id: str,
    requests: list[dict[str, Any]],
    available_microusd: int,
) -> dict[str, Any]:
    if not requests:
        return {
            "status": "not_ready",
            "sends": 0,
            "missing": [
                {
                    "check": "complete_zero_send_preview",
                    "reason": "No saved generation request can be replayed without sending",
                }
            ],
            "results": [],
        }
    descriptor, temporary = tempfile.mkstemp(
        prefix="wire-preview-input-", suffix=".json", dir=run_dir
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(
                json.dumps(requests, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
        code = r"""
import base64
import json
import sys
from langchain_core.messages import messages_from_dict
from edara.framework.domain.live import LiveRunConfig
from edara.framework.domain.contracts import FrameworkError
from edara.framework.providers.live import prepare_call

config = LiveRunConfig.model_validate_json(open(sys.argv[1], "rb").read())
rows = json.loads(open(sys.argv[2], "rb").read())
available = int(sys.argv[3])
results = []
for row in rows:
    identity = row["operation_id"]
    request = row["request"]
    purpose = request.get("purpose")
    item = {"original_operation_id": identity, "purpose": purpose,
            "request_owner_run_id": row.get("request_owner_run_id"),
            "status": "not_ready", "sends": 0}
    try:
        profile = config.models[purpose]
        parameters = request.get("capacity_parameters")
        if parameters is None:
            body = request.get("prepared_call", {}).get("body", {})
            parameters = {key: value for key, value in body.items()
                          if key in {"temperature", "top_p", "reasoning_effort",
                                     "thinking", "response_format", "tool_choice",
                                     "parallel_tool_calls", "stop"}}
        task_id = str(request.get("task", {}).get("task_id") or row.get("task_id"))
        budget = {
            "schema_version": "edara.framework-capacity-budget/v1",
            "purpose": "zero_send_preview",
            "operation_id": "preview:" + identity,
            "run_id": "preview:" + identity,
            "task_id": task_id,
            "campaign_id": "preview",
            "available_microusd": available,
            "task_calls_remaining": 1,
            "campaign": {"available_microusd": available},
            "scopes": [],
            "task_budget_remaining_microusd": available,
        }
        prepared = prepare_call(
            profile,
            messages_from_dict(request["messages"]),
            request.get("tools", []),
            parameters=parameters,
            capacity_budget=budget if profile.capacity_policy == "max_available/v1" else None,
        )
        if prepared.quote.cost_bound_microusd > available:
            raise FrameworkError("budget_exhausted", "The saved request quote exceeds the remaining generation budget")
        wire = base64.b64decode(prepared.wire_base64, validate=True)
        canonical = json.dumps(
            prepared.body, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if wire != canonical:
            raise ValueError("Prepared wire bytes differ from their body")
        item.update(
            status="ready",
            quote_microusd=prepared.quote.cost_bound_microusd,
            output_limit=prepared.output_limit,
            input_bound=prepared.input_bound,
            request_fingerprint=prepared.request_fingerprint,
            wire_sha256=__import__("hashlib").sha256(wire).hexdigest(),
        )
    except Exception as error:
        item.update(
            diagnostic=type(error).__name__,
            code=getattr(error, "code", "preview_failed"),
            reason=str(error),
        )
    results.append(item)
print(json.dumps({
    "status": "ready" if results and all(item["status"] == "ready" for item in results)
              else "not_ready",
    "sends": 0,
    "results": results,
}, ensure_ascii=False))
"""
        result = subprocess.run(
            [
                str(environment_python),
                "-I",
                "-B",
                "-c",
                code,
                str(run_dir / "config" / "config.json"),
                temporary,
                str(max(0, int(available_microusd))),
            ],
            cwd=run_dir,
            env=environment,
            capture_output=True,
            check=False,
        )
        (run_dir / "wire-preview.stdout.log").write_bytes(result.stdout)
        (run_dir / "wire-preview.stderr.log").write_bytes(result.stderr)
        if result.returncode != 0:
            return {
                "status": "not_ready",
                "sends": 0,
                "missing": [
                    {
                        "check": "complete_zero_send_preview",
                        "reason": result.stderr.decode("utf-8", errors="replace")[-4000:],
                    }
                ],
                "results": [],
            }
        preview = json.loads(result.stdout)
        preview["missing"] = [
            {
                "check": "complete_zero_send_preview",
                "operation_id": item["original_operation_id"],
                "reason": item.get("reason") or item.get("diagnostic"),
            }
            for item in preview["results"]
            if item["status"] != "ready"
        ]
        preview["predecessor_run_id"] = predecessor_run_id
        preview["campaign_id"] = campaign
        return preview
    finally:
        with contextlib.suppress(FileNotFoundError):
            Path(temporary).unlink()


def _configuration_preview(
    run_dir: Path,
    environment_python: Path,
    environment: dict[str, str],
    config_path: Path,
    parser_path: Path,
    manifest_path: Path,
) -> dict[str, Any]:
    outcome = _logged_command(
        run_dir,
        "installed-preview",
        [
            environment_python,
            "-I",
            "-B",
            "-m",
            "edara.framework",
            "live-preview",
            "--config",
            config_path,
            "--parser-config",
            parser_path,
            "--papers-manifest",
            manifest_path,
        ],
        cwd=run_dir,
        environment=environment,
        allowed=(0, 3),
        timeout=900,
    )
    process = outcome["process"]
    try:
        payload = json.loads(process.stdout)
    except ValueError as error:
        raise ToolFailure(
            "Installed live-preview did not emit JSON",
            code="configuration_preview_invalid",
        ) from error
    payload["returncode"] = process.returncode
    payload["sends"] = 0
    return payload


def _independent_wire_preview(run_dir, environment_python, environment, configuration_record, manifest_path, parser_cache):
    """Build the first native Policy wire in an isolated, zero-operation preview.

    Fresh parsing belongs to this preparation. Only its parser output cache is
    used at startup; no preview run, memory, read set or operation is imported.
    """
    outcome = _logged_command(run_dir, "independent-wire-preview",
        [environment_python, "-X", "utf8", "-I", "-B", Path(__file__).with_name("framework_initial_preview.py"),
         "--config", configuration_record["config_path"], "--parser-config", configuration_record["parser_path"],
         "--papers-manifest", manifest_path, "--parser-cache", parser_cache, "--output", run_dir / "initial-policy-request.json"],
        cwd=run_dir, environment=environment, timeout=3600)
    result = json.loads(outcome["process"].stdout)
    if result.get("sends") != 0 or result.get("operations") != 0 or result.get("status") != "ready":
        raise ToolFailure("Independent Policy preview did not remain zero-send", code="configuration_preview_invalid")
    return result


def _backup_database(
    source: Path, target: Path, wal_bytes: int
) -> dict[str, Any]:
    if wal_bytes != 0:
        raise ToolFailure(
            "Source WAL is non-empty; a checkpoint would write the real database. "
            "Preparation stopped without modifying it.",
            code="source_checkpoint_requires_write",
        )
    if target.exists():
        raise ToolFailure("Backup target already exists", code="backup_exists")
    with _readonly_connection(source) as source_connection:
        with contextlib.closing(sqlite3.connect(target)) as target_connection:
            source_connection.backup(target_connection)
            target_connection.execute("PRAGMA journal_mode=DELETE")
            target_connection.commit()
    with contextlib.closing(sqlite3.connect(target)) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise ToolFailure(
            f"SQLite backup integrity check failed: {integrity}",
            code="backup_integrity_failed",
        )
    return {
        "path": str(target.resolve()),
        "size_bytes": target.stat().st_size,
        "sha256": _sha256(target),
        "integrity_check": integrity,
        "checkpoint": {
            "required": False,
            "requested_on_real_database": False,
            "durable_write_performed": False,
            "result": None,
            "reason": (
                "SQLite backup reads a normal read-only snapshot; no checkpoint "
                "is requested on the source database."
            ),
        },
        "source_modified": False,
    }


def _continuation_source_identity(predecessor_dir, predecessor_run_id, installed, environment):
    """Verify the original frozen package instead of trusting an old summary."""
    from edara.framework.storage.continuation_compatibility import current_source_manifest
    predecessor_dir = Path(predecessor_dir).resolve()
    identity = _read_json(predecessor_dir / "run-identity.json")
    saved = _read_json(predecessor_dir / "installed-package.json")
    if identity["run_id"] != predecessor_run_id or saved["status"] != "verified":
        raise ToolFailure("Continuation requires the exact verified predecessor", code="continuation_identity_conflict")
    python = predecessor_dir / "environment" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    original = _probe_installed(python, environment)
    package = Path(original["package_root"]).resolve()
    if (not package.is_relative_to((predecessor_dir / "environment").resolve())
            or original["source_version"] != identity["source_version"]
            or original["source_version"] != saved["source_version"]):
        raise ToolFailure("The predecessor's frozen implementation changed", code="continuation_source_mismatch")
    actual = {"edara/" + p.relative_to(package).as_posix(): _sha256(p) for p in package.rglob("*.py")}
    if actual != saved["source_file_checks"]:
        raise ToolFailure("The predecessor's complete source manifest changed", code="continuation_source_mismatch")
    new_files = current_source_manifest()
    old_files = {p: value for p, value in actual.items()
        if p.startswith("edara/framework/") or p in {"edara/artifacts.py", "edara/path_utils.py", "edara/errors.py"}}
    installed_files = {p: value for p, value in installed["source_file_checks"].items()
        if p.startswith("edara/framework/") or p in {"edara/artifacts.py", "edara/path_utils.py", "edara/errors.py"}}
    if installed_files != new_files:
        raise ToolFailure("Continuation planner is not the newly frozen implementation", code="continuation_source_mismatch")
    return {"predecessor_source_version": original["source_version"], "old_files": old_files,
        "new_files": new_files, "old_runtime": original["runtime_identity"],
        "new_runtime": installed["runtime_identity"]}


def _scientific_continuation_proof(workspace, predecessor_run_id, configuration, parser_config,
                                   manifest_path, source_identity, changes):
    """Read-only scientific prefix planning; creation repeats the same checks."""
    from edara.framework.storage.continuation_compatibility import plan_continuation
    from edara.framework.storage.proposal_repository import ProposalRepository
    from edara.framework.storage.user_materials import _inputs
    from edara.framework.literature.parser import DoclingParser
    rows, _, missing = _inputs(manifest_path, configuration)
    if missing:
        raise ToolFailure("Continuation materials are not fully verified", code="continuation_materials_not_ready")
    with tempfile.TemporaryDirectory(prefix="edara-continuation-parser-") as temporary:
        parser = DoclingParser(**parser_config, workspace=Path(temporary)).identity.model_dump(mode="json")
    with _readonly_connection(workspace / "application.sqlite") as db:
        repo = ProposalRepository(ReadOnlyWorkspace(workspace, readonly=True), predecessor_run_id, verify=False)
        return plan_continuation(repo, db, target_config=configuration, target_parser=parser,
            target_sources=rows, source_identity=source_identity, changes=changes)


def _scientific_validation_preview(configuration, continuation):
    """Display activation from the existing sealed plan; never infer a new scope."""
    requested = configuration.get("scientific_validation")
    activation = continuation.get("activation") if isinstance(continuation, dict) else None
    if requested and requested.get("mode") == "independent_research" and continuation is None:
        from edara.framework.domain.live import ScientificValidation
        value = ScientificValidation.model_validate(requested).model_dump(mode="json")
        return {**value, "requested_mode": value["mode"], "predecessor_run_id": None,
                "model_requests": 0, "new_live_runs_created": 0,
                "boundary": "New empty workspace, fresh parsing and new native subjects; no prior-run scientific or control state is imported."}
    if requested is None:
        if activation is not None:
            raise ToolFailure("Validation activation is absent from its frozen configuration",
                              code="continuation_identity_conflict")
        return None
    if not isinstance(continuation, dict):
        raise ToolFailure("Scientific validation requires the existing compatible continuation plan",
                          code="scientific_continuation_required")
    from edara.framework.domain.live import ScientificValidation
    from edara.framework.storage.science_sources import digest
    try:
        value = ScientificValidation.model_validate(requested).model_dump(mode="json")
    except ValueError as error:
        raise ToolFailure("Scientific validation configuration is invalid", code="configuration_preview_invalid") from error
    if (not isinstance(activation, dict)
            or activation.get("mode") not in {"materials_only_validation", "compatible_science"}
            or activation != {**value, "mode": activation.get("mode")}
            or continuation.get("compatibility_inputs", {}).get("target_config", {}).get("scientific_validation") != value
            or continuation.get("plan_sha256") != digest({k: v for k, v in continuation.items() if k != "plan_sha256"})):
        raise ToolFailure("Scientific validation preview differs from its sealed continuation plan",
                          code="continuation_identity_conflict")
    from edara.framework.storage.scientific_continuation import activation_counts
    return {**activation, "requested_mode": value["mode"], "counts": activation_counts(continuation),
        "compatibility_counts": continuation.get("counts", {}),
        "scientific_continuation_plan_sha256": continuation["plan_sha256"],
        "model_requests": 0, "new_live_runs_created": 0,
        "boundary": "Counts describe this sealed source plan's activation, not new scientific progress. "
            "Earlier inactive science remains in the original run and ancestry proofs. "
            "Engineering successors keep the same validation_scope; original fees, unknown holds and subject authority remain unchanged."}


def _resume_result_capture(content: str) -> str:
    """Keep the CLI's original diagnostics when it returns errors on stderr."""
    before = '''with contextlib.redirect_stdout(io.StringIO()) as output:
    result = main(["resume", "--workspace", identity["workspace"], "--run-id", repo.run_id, "--provider", "live"])
text = output.getvalue()
atomic_write_bytes(root / f"resume-{sequence}-stdout.jsonl", text.encode("utf-8"))
atomic_write_bytes(root / f"resume-{sequence}-result.json", canonical(json.loads(text)))
print(text, end="", flush=True)
raise SystemExit(result)
'''
    after = '''with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as diagnostics:
    result = main(["resume", "--workspace", identity["workspace"], "--run-id", repo.run_id, "--provider", "live"])
text, errors = output.getvalue(), diagnostics.getvalue()
stdout_name, stderr_name = f"resume-{sequence}-stdout.jsonl", f"resume-{sequence}-stderr.log"
atomic_write_bytes(root / stdout_name, text.encode("utf-8"))
atomic_write_bytes(root / stderr_name, errors.encode("utf-8"))

def cli_objects(raw):
    # The CLI emits one top-level JSON object. Warnings can surround it on stderr.
    decoder, values, offset = json.JSONDecoder(), [], 0
    for line in raw.splitlines(keepends=True):
        if line.startswith("{"):
            try:
                value, _ = decoder.raw_decode(raw[offset:])
            except ValueError:
                pass
            else:
                if isinstance(value, dict):
                    values.append(value)
        offset += len(line)
    return values

candidates = [(stream, value) for stream, raw in (("stdout", text), ("stderr", errors))
              for value in cli_objects(raw)]
exit_code = result
if len(candidates) == 1:
    stream, payload = candidates[0]
    if payload.get("error") is not None:
        exit_code = result or 1
    elif result:
        payload["error"] = {"code": "cli_execution_failed",
            "message": "CLI returned a nonzero exit code; inspect the preserved stdout and stderr."}
else:
    stream = None
    payload = {"run_id": repo.run_id, "error": {"code": "invalid_cli_output",
        "message": "CLI did not emit exactly one JSON result; inspect the preserved stdout and stderr."}}
    exit_code = result or 1
payload["operator_execution"] = {"cli_exit_code": result, "exit_code": exit_code,
    "result_stream": stream, "stdout_file": stdout_name, "stderr_file": stderr_name}
atomic_write_bytes(root / f"resume-{sequence}-result.json", canonical(payload))
print(text, end="", flush=True)
print(errors, end="", file=sys.stderr, flush=True)
raise SystemExit(exit_code)
'''
    if content.count(before) != 1:
        raise ToolFailure("Attempt31 resume.py result capture anchor changed", code="operator_template_changed")
    return content.replace(before, after, 1)


def _generate_operator_scripts(
    data_root: Path, run_dir: Path, attempt: int, *, handoff_paused_predecessor: bool = False,
    continue_compatible_predecessor: bool = False,
) -> tuple[dict[str, str], dict[str, Any]]:
    template_dir = (data_root / TEMPLATE_RUN_RELATIVE).resolve()
    if not template_dir.is_dir():
        raise ToolFailure(
            f"Authoritative attempt31 template directory not found: {template_dir}",
            code="operator_template_missing",
        )
    scripts = {}
    template_hashes = {}
    for name in ("start.py", "resume.py", "observe.py"):
        template = template_dir / name
        if not template.is_file():
            raise ToolFailure(f"Operator template missing: {template}", code="operator_template_missing")
        template_hashes[name] = _sha256(template)
        content = template.read_text(encoding="utf-8")
        content = content.replace("Attempt 31:", f"Attempt {attempt}:")
        content = (
            f"# Generated for frozen attempt {attempt} from the attempt31 operator template.\n"
            + content
        )
        if name == "start.py":
            frozen_mode = repr(handoff_paused_predecessor)
            before = '    ready = json.loads((ROOT / "release-ready.json").read_bytes())\n'
            if content.count(before) != 1:
                raise ToolFailure("Attempt31 start.py release anchor changed", code="operator_template_changed")
            content = content.replace(before, before +
                f'    assert ready["handoff_paused_predecessor"] is {frozen_mode}, "Frozen predecessor mode changed"\n', 1)
            pattern = re.compile(
                r'                unknown = dict\(db\.execute\("SELECT phase,hold,slot_active,send_count '
                r'FROM operations WHERE operation_id=\?", \("[0-9a-f]+:policy/policy/1/0",\)\)\.fetchone\(\)\)\n'
                r'                assert unknown == \{"phase":"outcome_unknown", "hold":8342, '
                r'"slot_active":1, "send_count":1\}\n'
                r'                unknown_all = \[dict\(row\) for row in db\.execute\("SELECT '
                r'operation_id,phase,hold,slot_active,send_count FROM operations WHERE campaign_id=\? '
                r'AND phase=\'outcome_unknown\' ORDER BY operation_id", \(campaign,\)\)\]\n'
                r'                assert unknown_all == ready\["all_unknown_preserved"\]\n'
            )
            replacement = (
                '                unknown_all = [dict(row) for row in db.execute("SELECT '
                'operation_id,phase,hold,slot_active,send_count FROM operations WHERE campaign_id=? '
                'AND phase=\'outcome_unknown\' ORDER BY operation_id", (campaign,))]\n'
                '                assert unknown_all == ready["all_unknown_preserved"]\n'
                '                anchor = next((row for row in unknown_all if row["operation_id"] == '
                'ready.get("unknown_anchor_operation_id")), unknown_all[0] if unknown_all else None)\n'
                '                unknown = ({key: anchor[key] for key in '
                '("phase", "hold", "slot_active", "send_count")} if anchor else None)\n'
            )
            content, count = pattern.subn(replacement, content, count=1)
            if count != 1:
                raise ToolFailure(
                    "Attempt31 start.py unknown-anchor block did not match the expected template",
                    code="operator_template_changed",
                )
            identity_anchor = re.search(r'(?m)^([ \t]*)identity = \{"run_id":repo\.run_id', content)
            if identity_anchor is None:
                raise ToolFailure("Attempt31 start.py identity anchor changed", code="operator_template_changed")
            indent = identity_anchor.group(1)
            reentry_checks = (
                f'{indent}handoff = ready["predecessor_proof"]\n'
                f'{indent}if handoff.get("proof") is not None:\n'
                f'{indent}    prefix = {{"failed_control":"failed-control-predecessor:", '
                '"settled_engineering":"settled-control-predecessor:", "paused_engineering":"paused-branch-predecessor:"}'
                '[handoff["predecessor_kind"]]\n'
                f'{indent}    with workspace.connection() as db:\n'
                f'{indent}        saved_handoff = db.execute("SELECT value FROM metadata WHERE key=?", '
                '(prefix + repo.run_id,)).fetchone()\n'
                f'{indent}    assert saved_handoff and json.loads(saved_handoff[0]) == handoff["proof"], '
                '"Interrupted launch handoff proof differs from the sealed release"\n'
            )
            content = content[:identity_anchor.start()] + reentry_checks + content[identity_anchor.start():]
            for before, after in (
                (
                    'identity = {"run_id":repo.run_id',
                    f'identity = {{"attempt":{attempt}, "handoff_paused_predecessor":{frozen_mode}, '
                    '"predecessor_proof_sha256":sha(ROOT / "predecessor-proof.json"), "run_id":repo.run_id',
                ),
                (
                    'seal(intent_path, {"campaign_id":campaign',
                    f'seal(intent_path, {{"attempt":{attempt}, "handoff_paused_predecessor":{frozen_mode}, '
                    '"predecessor_proof_sha256":sha(ROOT / "predecessor-proof.json"), "campaign_id":campaign',
                ),
                (
                    'predecessor_run_id=ready["predecessor_run_id"])',
                    'predecessor_run_id=ready["predecessor_run_id"], '
                    f'handoff_paused_predecessor={frozen_mode}, '
                    'expected_predecessor_eligibility=ready["predecessor_proof"])',
                ),
                (
                    '        intent = json.loads(intent_path.read_bytes())\n',
                    '        intent = json.loads(intent_path.read_bytes())\n'
                    f'        assert intent["handoff_paused_predecessor"] is {frozen_mode}, "Launch intent predecessor mode changed"\n'
                    '        assert intent["predecessor_proof_sha256"] == sha(ROOT / "predecessor-proof.json"), "Launch intent predecessor proof changed"\n',
                ),
            ):
                if content.count(before) != 1:
                    raise ToolFailure(
                        "Attempt31 start.py identity anchor did not match the expected template",
                        code="operator_template_changed",
                    )
                content = content.replace(before, after, 1)
            if continue_compatible_predecessor:
                anchor = '    ready = json.loads((ROOT / "release-ready.json").read_bytes())\n'
                content = content.replace(anchor, anchor +
                    '    assert ready["continue_compatible_predecessor"] is True, "Frozen continuation mode changed"\n'
                    '    continuation = json.loads((ROOT / "scientific-continuation.json").read_bytes())\n'
                    '    assert sha(ROOT / "scientific-continuation.json") == ready["scientific_continuation_sha256"], "Continuation proof changed"\n', 1)
                anchor = 'expected_predecessor_eligibility=ready["predecessor_proof"])'
                if content.count(anchor) != 1:
                    raise ToolFailure("Scientific creation anchor changed", code="operator_template_changed")
                content = content.replace(anchor,
                    'expected_predecessor_eligibility=ready["predecessor_proof"], '
                    'expected_scientific_continuation=continuation)', 1)
                anchor = indent + 'identity = {"attempt":'
                start = content.find(anchor)
                if start < 0:
                    raise ToolFailure("Scientific continuation identity anchor changed", code="operator_template_changed")
                verification = (f'{indent}from edara.framework.storage.scientific_continuation import verify_continuation\n'
                    f'{indent}with workspace.connection() as db:\n'
                    f'{indent}    db.execute("BEGIN")\n'
                    f'{indent}    verify_continuation(repo, db, continuation)\n')
                content = content[:start] + verification + content[start:]
        if name == "resume.py":
            content = _resume_result_capture(content)
        destination = run_dir / name
        destination.write_text(content, encoding="utf-8", newline="\n")
        compile(content, str(destination), "exec")
        scripts[name] = _sha256(destination)
    return scripts, {
        "directory": str(template_dir),
        "template_sha256": template_hashes,
        "handoff_paused_predecessor": handoff_paused_predecessor,
        "continue_compatible_predecessor": continue_compatible_predecessor,
    }


def _release_is_ready(release: dict[str, Any] | None) -> bool:
    if not isinstance(release, dict):
        return False
    checks = release.get("checks")
    if release.get("continue_compatible_predecessor") and (not isinstance(checks, dict)
            or checks.get("scientific_continuation") is not True):
        return False
    return (
        release.get("status") == "ready"
        and isinstance(checks, dict)
        and all(name in checks for name in REQUIRED_CHECKS)
        and all(value is True for value in checks.values())
    )


def load_release(run_dir: Path) -> dict[str, Any]:
    path = run_dir.resolve() / "release-ready.json"
    if not path.is_file():
        raise ToolFailure(f"release-ready.json missing from {run_dir}", code="release_missing")
    return _read_json(path)


def prepare_run(arguments: argparse.Namespace) -> dict[str, Any]:
    attempt = int(arguments.attempt)
    repo = Path(arguments.repo).resolve()
    data_root = Path(arguments.data_root).resolve()
    workspace = Path(arguments.workspace).resolve()
    parser_cache = Path(arguments.parser_cache_workspace).resolve()
    manifest_path = Path(arguments.papers_manifest).resolve()
    target = Path(arguments.run_dir).resolve() if getattr(arguments, "run_dir", None) else _run_dir(data_root, attempt)
    handoff_paused_predecessor = bool(getattr(arguments, "handoff_paused_predecessor", False))
    continue_compatible = bool(getattr(arguments, "continue_compatible_predecessor", False))
    if continue_compatible and (not getattr(arguments, "predecessor_run_dir", None)
            or not getattr(arguments, "continuation_changes", None)):
        raise ToolFailure("Compatible continuation requires the exact frozen predecessor directory and reviewed changes",
                          code="continuation_inputs_required")
    result: dict[str, Any] = {
        "schema_version": ATTEMPT_SCHEMA,
        "command": "prepare",
        "status": "failed",
        "attempt": attempt,
        "run_dir": str(target),
        "checks": {name: False for name in REQUIRED_CHECKS},
        "missing": [],
    }
    if attempt < 1:
        result["missing"].append({"check": "arguments", "reason": "attempt must be positive"})
        return result
    if int(getattr(arguments, "host_parallel", 4)) != 4:
        result["missing"].append(
            {
                "check": "arguments",
                "reason": "--host-parallel must be 4 for this frozen preparation",
            }
        )
        return result
    if target.exists():
        result["missing"].append(
            {"check": "run_directory", "reason": f"Refusing to reuse existing directory: {target}"}
        )
        return result
    checks = result["checks"]
    try:
        target.mkdir(parents=True, exist_ok=False)
        if not (repo / "pyproject.toml").is_file():
            raise ToolFailure(f"Repository entry not found: {repo}", code="repo_invalid")
        if not (workspace / "application.sqlite").is_file():
            raise ToolFailure(f"Workspace database not found: {workspace}", code="workspace_invalid")
        config_template = _resolve_template(Path(arguments.config_template).resolve(), "config.json")
        parser_template = _resolve_template(Path(arguments.parser_template).resolve(), "parser.json")
        environment = _project_environment(data_root)
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        commit = _git(repo, "rev-parse", "HEAD")
        dirty = bool(_git(repo, "status", "--porcelain"))

        initial = read_ledger_snapshot(
            workspace, arguments.campaign, arguments.predecessor_run_id
        )
        _write_json(target / "ledger-snapshot-before.json", initial)
        if initial["campaign"] is None:
            raise ToolFailure("Campaign is absent from the shared ledger", code="campaign_missing")
        if initial["wal_bytes"] != 0:
            raise ToolFailure(
                "The shared database has a non-empty WAL; a real checkpoint is forbidden",
                code="source_checkpoint_requires_write",
            )
        active = [
            row for row in initial["all_runs"] if not row["paused"] and not row["stopped"]
        ]
        if active:
            raise ToolFailure(
                "Another live run is active: " + ", ".join(row["run_id"] for row in active),
                code="active_run",
            )

        # Reject an ineligible predecessor before a wheel, environment or
        # dependency installation is built. A paused flag alone is not proof.
        template_configuration = _read_json(config_template)
        independent = (template_configuration.get("scientific_validation") or {}).get("mode") == "independent_research" and arguments.predecessor_run_id is None
        if independent and (initial["all_runs"] or handoff_paused_predecessor or continue_compatible):
            raise ToolFailure("Independent research requires an empty workspace without predecessor or handoff", code="workspace_not_empty")
        if template_configuration.get("scientific_validation") is not None and not continue_compatible and not independent:
            raise ToolFailure("Scientific validation requires --continue-compatible-predecessor and its frozen plan",
                              code="scientific_continuation_required")
        initial_predecessor = _predecessor_proof(workspace, arguments.campaign,
            arguments.predecessor_run_id, template_configuration,
            handoff_paused_predecessor=handoff_paused_predecessor)
        _write_json(target / "predecessor-precheck.json", initial_predecessor)
        result["predecessor_precheck"] = initial_predecessor
        with _readonly_connection(workspace / "application.sqlite") as db:
            committed = db.execute("SELECT COUNT(*) FROM science_artifacts WHERE run_id=?",
                                   (arguments.predecessor_run_id,)).fetchone()[0]
        if committed and not continue_compatible:
            raise ToolFailure("The predecessor has committed scientific work; prepare its compatible continuation instead of regenerating it",
                              code="scientific_continuation_required")

        uv = _find_uv()
        wheel_dir = target / "wheel"
        wheel_dir.mkdir()
        _logged_command(
            target,
            "build",
            [
                uv,
                "build",
                "--wheel",
                "--no-build-isolation",
                "--offline",
                "--python",
                sys.executable,
                "--out-dir",
                wheel_dir,
                repo,
            ],
            cwd=target,
            environment=environment,
        )
        wheels = sorted(wheel_dir.glob("*.whl"))
        if len(wheels) != 1:
            raise ToolFailure(
                f"Expected one wheel, found {len(wheels)}",
                code="wheel_build_invalid",
            )
        wheel = wheels[0].resolve()

        base_python = _find_base_python(data_root)
        environment_root = target / "environment"
        python = environment_root / "Scripts" / "python.exe"
        core_lock = repo / "requirements" / "framework-stage0.lock"
        supplement_lock = repo / "requirements" / "framework-experiments.lock"
        for lock in (core_lock, supplement_lock):
            if not lock.is_file():
                raise ToolFailure(f"Dependency lock missing: {lock}", code="dependency_lock_missing")
        commands = []
        for label, command, allowed in (
            (
                "venv",
                [
                    uv,
                    "venv",
                    "--no-project",
                    "--offline",
                    "--no-python-downloads",
                    "--python",
                    base_python,
                    environment_root,
                ],
                (0,),
            ),
            (
                "dependencies-core",
                [
                    uv,
                    "pip",
                    "install",
                    "--offline",
                    "--require-hashes",
                    "--link-mode",
                    "copy",
                    "--python",
                    python,
                    "-r",
                    core_lock,
                ],
                (0,),
            ),
            (
                "dependencies-supplement",
                [
                    uv,
                    "pip",
                    "install",
                    "--offline",
                    "--require-hashes",
                    "--link-mode",
                    "copy",
                    "--python",
                    python,
                    "-c",
                    core_lock,
                    "-r",
                    supplement_lock,
                ],
                (0,),
            ),
            (
                "dependencies-check",
                [uv, "pip", "check", "--offline", "--python", python],
                (0,),
            ),
            (
                "install-wheel",
                [
                    uv,
                    "pip",
                    "install",
                    "--offline",
                    "--reinstall-package",
                    "e-dara-autoresearch",
                    "--no-deps",
                    "--python",
                    python,
                    wheel,
                ],
                (0,),
            ),
        ):
            outcome = _logged_command(
                target, label, command, cwd=repo, environment=environment, allowed=allowed
            )
            commands.append(outcome["record"])
        path_hook = _install_path_hook(target, environment_root, data_root)
        installed = _probe_installed(python, environment)
        installed_dependencies = {
            name: version
            for name, version in installed["packages"].items()
            if name.lower().replace("_", "-") != "e-dara-autoresearch"
        }
        source_checks = _verify_source_bytes(
            repo, wheel, environment_root, installed
        )
        help_outcome = _logged_command(
            target,
            "installed-help",
            [python, "-I", "-B", "-m", "edara.framework", "--help"],
            cwd=repo,
            environment=environment,
        )
        commands.append(help_outcome["record"])
        installed_record = {
            "status": "verified",
            "git_commit": commit,
            "git_branch": branch,
            "git_worktree_dirty": dirty,
            "source_version": installed["source_version"],
            "runtime_identity": installed.get("runtime_identity"),
            "package_root": installed["package_root"],
            "wheel": str(wheel),
            "wheel_sha256": _sha256(wheel),
            "dependencies": installed_dependencies,
            "dependency_package_count": len(installed_dependencies),
            "model_calls": 0,
            "new_runs": 0,
            **source_checks,
        }
        _write_json(target / "installed-package.json", installed_record)
        continuation = None
        _write_json(
            target / "environment-preparation.json",
            {
                "schema_version": "edara.framework-live-environment/v1",
                "status": "wheel_installed",
                "base_python": str(base_python),
                "uv": str(uv),
                "environment": str(environment_root),
                "python": str(python),
                "core_lock": str(core_lock),
                "core_lock_sha256": _sha256(core_lock),
                "supplement_lock": str(supplement_lock),
                "supplement_lock_sha256": _sha256(supplement_lock),
                "path_bootstrap": path_hook,
                "commands": commands,
                "model_calls": 0,
                "new_runs": 0,
                "completed_at": _utc_now(),
            },
        )
        checks["installed_source"] = True

        configuration_record = _copy_configuration(
            config_template, parser_template, target
        )
        configuration = configuration_record["configuration"]
        if continue_compatible:
            source_identity = _continuation_source_identity(arguments.predecessor_run_dir,
                arguments.predecessor_run_id, installed_record, environment)
            changes = _read_json(arguments.continuation_changes)
            continuation = _scientific_continuation_proof(workspace, arguments.predecessor_run_id,
                configuration, _read_json(configuration_record["parser_path"]),
                arguments.papers_manifest, source_identity, changes)
            _write_json(target / "scientific-continuation.json", continuation)
            result["scientific_continuation"] = continuation
        validation_preview = _scientific_validation_preview(configuration, continuation)
        if validation_preview is not None:
            result["scientific_validation"] = validation_preview
        materials = _verify_materials(manifest_path, parser_cache, fresh_parse=True) if independent else _verify_materials(manifest_path, parser_cache)
        _write_json(target / "materials-preparation.json", materials)
        configuration_preview = _configuration_preview(
            target,
            python,
            environment,
            Path(configuration_record["config_path"]),
            Path(configuration_record["parser_path"]),
            manifest_path,
        )
        if validation_preview is not None:
            configuration_preview["scientific_validation"] = validation_preview
        _write_json(target / "installed-preview.json", configuration_preview)
        preview_ready = (
            configuration_preview.get("status") == "ready"
            and configuration_preview.get("user_materials", {}).get("status") == "ready"
            and configuration_preview.get("sends", 0) == 0
        )
        missing = result["missing"]
        if not preview_ready:
            missing.append(
                {
                    "check": "complete_zero_send_preview",
                    "reason": "Installed configuration or material preview was not ready",
                    "missing": configuration_preview.get("missing"),
                }
            )

        final = read_ledger_snapshot(
            workspace, arguments.campaign, arguments.predecessor_run_id
        )
        _write_json(target / "ledger-snapshot.json", final)
        owner_state = _owner_state(workspace, final)
        credentials = _credential_state(configuration)
        service_configuration = _service_configuration_state(configuration)
        generation_balance = read_generation_balance(workspace, arguments.campaign,
            configuration["generation_limit_microusd"])
        budget = _budget_state(final, configuration, generation_balance=generation_balance)
        limits = _account_limits_unchanged(final, configuration)
        _write_json(target / "service-budget-evidence.json", {
            "credentials": credentials,
            "service_configuration": service_configuration,
            "budget": budget,
            "accounts": limits,
            "owner_locks": owner_state,
            "provider_service_request_sent": False,
        })

        requests = [] if independent else _saved_generation_requests(
            workspace,
            arguments.predecessor_run_id,
            set(configuration["models"]),
            continuation_plan=continuation,
        )
        wire_preview = _independent_wire_preview(target, python, environment, configuration_record,
            manifest_path, parser_cache) if independent else _wire_preview(
            target,
            python,
            environment,
            configuration,
            arguments.campaign,
            arguments.predecessor_run_id,
            requests,
            budget["generation_available_microusd"],
        )
        if independent:
            materials = _verify_materials(manifest_path, parser_cache)
            materials.update(initial_cache_empty=True, parser_cache_origin="created_by_this_independent_preparation")
            _write_json(target / "materials-preparation.json", materials)
        _write_json(target / "wire-preview.json", wire_preview)
        if wire_preview.get("status") != "ready":
            missing.extend(wire_preview.get("missing") or [{
                "check": "complete_zero_send_preview",
                "reason": "Complete saved-request wire preview was not ready",
            }])
        complete_preview = preview_ready and wire_preview.get("status") == "ready"
        checks["complete_zero_send_preview"] = bool(complete_preview)

        changed = (
            final["campaign_before"] != initial["campaign_before"]
            or final["all_unknown_preserved"] != initial["all_unknown_preserved"]
            or final["prior_run_ids"] != initial["prior_run_ids"]
        )
        if changed:
            missing.append(
                {
                    "check": "service_and_budget_checked",
                    "reason": "Shared ledger changed during preparation",
                }
            )
        no_active = all(
            row["paused"] or row["stopped"] for row in final["all_runs"]
        )
        previous_owner_exited = no_active and owner_state["all_locks_free"]
        service_ok = (
            not changed
            and credentials["all_present"]
            and service_configuration["local_configuration_checked"]
            and budget["ready"]
            and limits["all_model_accounts_keep_two"]
            and final["wal_bytes"] == 0
        )
        checks["service_and_budget_checked"] = bool(service_ok)
        checks["previous_owner_exited"] = bool(previous_owner_exited)

        backup = _backup_database(
            workspace / "application.sqlite",
            target / "pre-extension-application.sqlite",
            final["wal_bytes"],
        )
        post_backup = read_ledger_snapshot(
            workspace, arguments.campaign, arguments.predecessor_run_id
        )
        backup_stable = (
            post_backup["campaign_before"] == final["campaign_before"]
            and post_backup["all_unknown_preserved"] == final["all_unknown_preserved"]
        )
        checks["consistent_sqlite_backup"] = bool(
            backup["integrity_check"] == "ok" and backup_stable
        )
        _write_json(target / "sqlite-backup.json", {
            **backup,
            "post_backup_ledger_unchanged": backup_stable,
        })

        material_binding = (
            materials["papers_manifest_sha256"]
            == hashlib.sha256(manifest_path.read_bytes()).hexdigest()
            and materials["document_count"] == 5
            and installed_record["source_version"]
            and _sha256(Path(configuration_record["config_path"]))
            == configuration_record["config_sha256"]
            and _sha256(Path(configuration_record["parser_path"]))
            == configuration_record["parser_config_sha256"]
        )
        checks["source_and_material_binding"] = bool(material_binding)
        if not material_binding:
            missing.append(
                {
                    "check": "source_and_material_binding",
                    "reason": "Source, config, parser or material binding changed",
                }
            )

        operator_scripts, template = _generate_operator_scripts(
            data_root, target, attempt, handoff_paused_predecessor=handoff_paused_predecessor,
            continue_compatible_predecessor=continue_compatible,
        )
        # Recheck after preparation work and immediately before sealing release
        # evidence. start.py still invokes core qualification again at creation.
        predecessor_proof = _predecessor_proof(workspace, arguments.campaign,
            arguments.predecessor_run_id, configuration,
            handoff_paused_predecessor=handoff_paused_predecessor)
        _write_json(target / "predecessor-proof.json", predecessor_proof)
        if predecessor_proof != initial_predecessor:
            raise ToolFailure("Predecessor eligibility evidence changed during preparation",
                              code="predecessor_snapshot_changed")
        result["predecessor_proof"] = predecessor_proof
        checks["predecessor_eligibility"] = True
        if continue_compatible:
            again = _scientific_continuation_proof(workspace, arguments.predecessor_run_id,
                configuration, _read_json(configuration_record["parser_path"]),
                arguments.papers_manifest, source_identity, changes)
            if again != continuation:
                raise ToolFailure("Committed scientific stages changed during preparation",
                                  code="continuation_snapshot_changed")
        checks["scientific_continuation"] = not continue_compatible or again == continuation
        evidence_paths = [
            target / "installed-package.json",
            target / "environment-preparation.json",
            target / "materials-preparation.json",
            target / "installed-preview.json",
            target / "wire-preview.json",
            target / "service-budget-evidence.json",
            target / "ledger-snapshot.json",
            target / "sqlite-backup.json",
            target / "predecessor-precheck.json",
            target / "predecessor-proof.json",
        ]
        if configuration_record["user_authorization"]:
            evidence_paths.append(Path(configuration_record["user_authorization"]))
        if continue_compatible:
            evidence_paths.append(target / "scientific-continuation.json")
        if independent:
            evidence_paths.append(target / "initial-policy-request.json")
        evidence = {str(path.resolve()): _sha256(path) for path in evidence_paths}
        computed_new_runs = len(
            set(post_backup["prior_run_ids"]) - set(initial["prior_run_ids"])
        )
        checks["new_live_runs_created"] = computed_new_runs == 0
        if computed_new_runs:
            missing.append(
                {
                    "check": "new_live_runs_created",
                    "reason": f"Preparation created or observed {computed_new_runs} new runs",
                }
            )
        ready = _release_is_ready({"status": "ready", "checks": checks})
        release = {
            "schema": RELEASE_SCHEMA,
            "status": "ready" if ready else "blocked",
            "attempt": attempt,
            "run_dir": str(target),
            "published_at_utc": _utc_now(),
            "checks": checks,
            "missing": missing,
            "git_branch": branch,
            "git_commit": commit,
            "git_worktree_dirty": dirty,
            "source_version": installed_record["source_version"],
            "wheel_sha256": installed_record["wheel_sha256"],
            "config_path": configuration_record["config_path"],
            "config_sha256": configuration_record["config_sha256"],
            "parser_config_sha256": configuration_record["parser_config_sha256"],
            "papers_manifest": materials["papers_manifest"],
            "papers_manifest_sha256": materials["papers_manifest_sha256"],
            "material_documents": materials["documents"],
            "parser_cache_workspace": materials["parser_cache_workspace"],
            "parser_cache_sha256": materials["parser_cache_sha256"],
            "workspace": str(workspace),
            "campaign_id": arguments.campaign,
            "predecessor_run_id": arguments.predecessor_run_id,
            "handoff_paused_predecessor": handoff_paused_predecessor,
            "continue_compatible_predecessor": continue_compatible,
            **({"scientific_validation": validation_preview} if validation_preview is not None else {}),
            "scientific_continuation_sha256": _sha256(target / "scientific-continuation.json") if continue_compatible else None,
            "predecessor_proof": predecessor_proof,
            "campaign_before": final["campaign_before"],
            "prior_run_ids": final["prior_run_ids"],
            "all_runs": final["all_runs"],
            "all_unknown_preserved": final["all_unknown_preserved"],
            "unknown_anchor_operation_id": (
                next(
                    (
                        row["operation_id"]
                        for row in final["all_unknown_preserved"]
                        if row["slot_active"]
                    ),
                    (
                        final["all_unknown_preserved"][0]["operation_id"]
                        if final["all_unknown_preserved"]
                        else None
                    ),
                )
            ),
            "backup_sha256": backup["sha256"],
            "backup_evidence": backup,
            "budget_microusd": {
                "generation": configuration["generation_limit_microusd"],
                "evaluation": configuration["evaluation_limit_microusd"],
                "campaign": configuration["campaign_limit_microusd"],
            },
            "operator_scripts": operator_scripts,
            "operator_template": template,
            "evidence": evidence,
            "new_live_runs_created": computed_new_runs,
            "new_paid_requests": 0,
            "model_requests": 0,
            "experiments": "not_run",
            "automatic_continuation": False,
            "provider_service_probe": "not_performed",
            "boundary": (
                "Preparation is read-only against the shared ledger. Start remains gated by "
                "every release check, a sealed launch intent, and ready user materials."
            ),
        }
        _write_json(target / "release-ready.json", release)
        result.update(
            status="ready" if ready else "blocked",
            release_ready_path=str((target / "release-ready.json").resolve()),
            checks=checks,
            missing=missing,
            source_version=installed_record["source_version"],
            wheel_sha256=installed_record["wheel_sha256"],
            config_sha256=configuration_record["config_sha256"],
            papers_manifest_sha256=materials["papers_manifest_sha256"],
            parser_cache_sha256=materials["parser_cache_sha256"],
            backup_sha256=backup["sha256"],
            campaign_before=final["campaign_before"],
            all_unknown_count=len(final["all_unknown_preserved"]),
            account_rows=len(final["accounts"]),
            operator_scripts=operator_scripts,
            template=template,
            new_live_runs_created=computed_new_runs,
            model_requests=0,
        )
    except ToolFailure as error:
        result["status"] = "failed"
        result["error"] = {"code": error.code, "message": str(error)}
        result["missing"].append(
            {"check": "prepare", "code": error.code, "reason": str(error)}
        )
    except Exception as error:
        result["status"] = "failed"
        result["error"] = {
            "code": getattr(error, "code", type(error).__name__),
            "message": str(error),
        }
        result["missing"].append(
            {
                "check": "prepare",
                "code": getattr(error, "code", "unexpected_error"),
                "reason": str(error),
            }
        )
    result["release_ready"] = _release_is_ready(
        _read_json(target / "release-ready.json")
        if (target / "release-ready.json").is_file()
        else None
    )
    _write_json(target / "prepare-result.json", result)
    return result


def _verify_release_before_start(run_dir: Path) -> dict[str, Any]:
    release = load_release(run_dir)
    if not _release_is_ready(release):
        raise ToolFailure(
            "release-ready checks are not all true; start refused",
            code="release_not_ready",
        )
    backup = run_dir / "pre-extension-application.sqlite"
    if not backup.is_file() or _sha256(backup) != release.get("backup_sha256"):
        raise ToolFailure("Release backup hash differs", code="release_evidence_changed")
    for path, expected in release.get("operator_scripts", {}).items():
        if _sha256(run_dir / path) != expected:
            raise ToolFailure(
                f"Operator script changed after release: {path}",
                code="release_evidence_changed",
            )
    for path, expected in release.get("evidence", {}).items():
        if _sha256(Path(path)) != expected:
            raise ToolFailure(
                f"Release evidence changed: {path}", code="release_evidence_changed"
            )
    return release


def start_run(run_dir: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    release = _verify_release_before_start(run_dir)
    python = run_dir / "environment" / "Scripts" / "python.exe"
    if not python.is_file():
        raise ToolFailure("Frozen environment Python is missing", code="environment_missing")
    workspace = Path(release["workspace"]).resolve()
    fallback_root = workspace.parents[2] if len(workspace.parents) > 2 else workspace.parent
    data_root = next(
        (
            parent
            for parent in (workspace, *workspace.parents)
            if (parent / "config" / "project-paths.json").is_file()
        ),
        fallback_root,
    )
    environment = _project_environment(data_root)
    process = subprocess.run(
        [str(python), "-X", "utf8", "-I", "-B", str(run_dir / "start.py")],
        cwd=run_dir,
        env=environment,
        check=False,
    )
    return {
        "command": "start",
        "run_dir": str(run_dir),
        "status": "returned" if process.returncode == 0 else "failed",
        "returncode": process.returncode,
        "model_requests": "controlled by start.py",
    }


def _read_control_snapshot(run_dir: Path, identity: dict[str, Any]) -> dict[str, Any]:
    python = run_dir / "environment" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        return {"verified": False, "reason": "frozen_interpreter_missing"}
    try:
        completed = subprocess.run([str(python), "-X", "utf8", "-I", "-B",
            str(Path(__file__).with_name("framework_live_snapshot.py")),
            "--workspace", identity["workspace"], "--run-id", identity["run_id"],
            "--source-version", identity["source_version"]], capture_output=True, text=True,
            encoding="utf-8", timeout=60, check=True)
        result = json.loads(completed.stdout)
        if (not isinstance(result, dict) or result.get("run_id") != identity["run_id"]
                or result.get("source_version") != identity["source_version"]):
            return {"verified": False, "reason": result.get("reason", "snapshot_identity_mismatch") if isinstance(result, dict) else "invalid_snapshot"}
        result["collector_sha256"] = hashlib.sha256(Path(__file__).with_name("framework_live_snapshot.py").read_bytes()).hexdigest()
        return result
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        return {"verified": False, "reason": type(error).__name__ + ": " + str(error)}


def observe_run(run_dir: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    identity_path = run_dir / "run-identity.json"
    if not identity_path.is_file():
        return {
            "status": "preparing",
            "run_dir": str(run_dir),
            "stdout": _tail(run_dir / "generation.stdout.log"),
            "stderr": _tail(run_dir / "generation.stderr.log"),
            "setup_verified": (run_dir / "setup-verification.json").is_file(),
            "generation_returned": (run_dir / "generation-result.json").is_file(),
        }
    identity = _read_json(identity_path)
    workspace = Path(identity["workspace"]).resolve()
    database = workspace / "application.sqlite"
    with _readonly_connection(database) as db:
        run = db.execute(
            "SELECT run_id,campaign_id,paused,stopped,stop_reason FROM runs "
            "WHERE run_id=?",
            (identity["run_id"],),
        ).fetchone()
        if run is None:
            raise ToolFailure("Run identity is absent from the ledger", code="run_missing")
        phases = [
            dict(row)
            for row in db.execute(
                "SELECT kind,phase,count(*) AS operations,sum(send_count) AS attempts,"
                "sum(cost) AS cost,sum(hold) AS held FROM operations "
                "WHERE run_id=? GROUP BY kind,phase ORDER BY kind,phase",
                (identity["run_id"],),
            )
        ]
        campaign = dict(
            db.execute(
                "SELECT COALESCE(SUM(cost),0) AS spent_microusd,"
                "COALESCE(SUM(hold),0) AS held_microusd "
                "FROM operations WHERE campaign_id=?",
                (identity["campaign_id"],),
            ).fetchone()
        )
        tasks = []
        for row in db.execute(
            "SELECT t.task_id,t.data,f.code FROM tasks t "
            "LEFT JOIN failures f ON t.run_id=f.run_id AND t.task_id=f.task_id "
            "WHERE t.run_id=? ORDER BY t.rowid",
            (identity["run_id"],),
        ):
            data = json.loads(row["data"])
            tasks.append(
                {
                    "task_id": row["task_id"],
                    "role": data["role"],
                    "work_kind": data.get("work_kind"),
                    "failure": row["code"],
                }
            )
        counts = {}
        for table in (
            "decisions",
            "sources",
            "documents",
            "science_reads",
            "science_artifacts",
            "science_reviews",
            "proposal_artifacts",
            "proposal_selections",
            "proposal_manifests",
        ):
            if _table_exists(db, table):
                counts[table] = db.execute(
                    f"SELECT count(*) FROM {table} WHERE run_id=?",
                    (identity["run_id"],),
                ).fetchone()[0]
        proposal_kinds = (
            [
                dict(row)
                for row in db.execute(
                    "SELECT kind,count(*) AS count FROM proposal_artifacts "
                    "WHERE run_id=? GROUP BY kind ORDER BY kind",
                    (identity["run_id"],),
                )
            ]
            if _table_exists(db, "proposal_artifacts")
            else []
        )
        review_verdicts = (
            [
                dict(row)
                for row in db.execute(
                    "SELECT json_extract(data,'$.verdict') AS verdict,count(*) AS count "
                    "FROM science_reviews WHERE run_id=? GROUP BY verdict "
                    "ORDER BY verdict",
                    (identity["run_id"],),
                )
            ]
            if _table_exists(db, "science_reviews")
            else []
        )
    with _readonly_connection(database) as db:
        uncertain_attempts = []
        for row in db.execute("SELECT value FROM metadata WHERE key LIKE 'model-recovery:uncertain:%'"):
            item = json.loads(row[0])
            owner = db.execute('SELECT run_id,phase FROM operations WHERE operation_id=?',(item['operation_id'],)).fetchone()
            settled = db.execute('SELECT 1 FROM metadata WHERE key=?',('model-recovery:settled:'+item['operation_id']+':'+str(item['attempt']),)).fetchone()
            if owner and owner['run_id']==identity['run_id'] and not settled:
                uncertain_attempts.append({'operation_id':item['operation_id'],'attempt':item['attempt'],
                    'status':'billing_uncertain','held_microusd':item['reserved_microusd'],'logical_operation_phase':owner['phase']})
    returns = sorted(
        [
            *run_dir.glob("generation-result.json"),
            *run_dir.glob("resume-*-result.json"),
            *run_dir.glob("generation-error.json"),
        ],
        key=lambda path: path.stat().st_mtime,
    )
    result = {
        "status": "observed",
        "run": {
            "run_id": run["run_id"],
            "campaign_id": run["campaign_id"],
            "paused": bool(run["paused"]),
            "stopped": bool(run["stopped"]),
            "stop_reason": run["stop_reason"],
        },
        "operations": phases,
        "campaign": campaign,
        "counts": counts,
        "tasks": tasks,
        "generation_returned": (run_dir / "generation-result.json").is_file(),
        "setup_verified": (run_dir / "setup-verification.json").is_file(),
        "proposal_kinds": proposal_kinds,
        "review_verdicts": review_verdicts,
        "uncertain_model_attempts": uncertain_attempts,
    }
    if returns:
        result["latest_return_file"] = returns[-1].name
        if returns[-1].suffix == ".json":
            with contextlib.suppress(ValueError, OSError):
                value = _read_json(returns[-1])
                if isinstance(value, dict):
                    result["resource_waits"] = value.get("resource_waits")
    result["control"] = _read_control_snapshot(run_dir, identity)
    return result


def _classify_signal(
    observation: dict[str, Any],
    result_payload: dict[str, Any] | None,
    error_payload: dict[str, Any] | None,
) -> dict[str, Any]:
    # Saved returns remain evidence, never the current controller state.
    history = {str(t["failure"]) for t in observation.get("tasks", []) if t.get("failure")}
    history.update(str(f["code"]) for f in (result_payload or {}).get("failures", []) if f.get("code"))
    if error_payload and error_payload.get("code"):
        history.add(str(error_payload["code"]))
    control = observation.get("control") or {}
    active = control.get("active_failures", [])
    failure_codes = sorted({str(f["code"]) for f in active} |
        {str(w["code"]) for w in control.get("resource_waits", [])})
    capacity_hits = sorted(c for c in failure_codes if c in CAPACITY_CODES or "capacity" in c or "truncated" in c)
    review_codes = set(control.get("review_submission_codes", ())) | set(control.get("review_input_integrity_codes", ()))
    scientific_hits = sorted(c for c in failure_codes if c in SCIENTIFIC_SUBMISSION_CODES)
    protocol_hits = sorted(c for c in failure_codes if c in PROTOCOL_CODES or c in review_codes or
        any(t in c for t in ("protocol", "format", "schema", "invalid_model")))
    provider_hits = sorted(c for c in failure_codes if c in PROVIDER_CODES or
        any(t in c for t in ("provider", "http", "connection", "timeout", "rate_limit", "not_sent")))
    run = control.get("run") or {}
    eligibility = control.get("eligibility") or {}
    stop_reason = run.get("stop_reason") or ""
    # This flag is accepted only from frozen code with recorded-menu evidence.
    menu_collapse = bool(control.get("menu_collapse"))
    if not control.get("verified"):
        category, reason = "indeterminate", control.get("reason", "No verified frozen current snapshot")
    elif provider_hits:
        category, reason = "engineering_provider", "Current provider operation or unresolved transport failure"
    elif capacity_hits:
        category, reason = "engineering_capacity", "Current unresolved capacity or resource failure"
    elif protocol_hits:
        category, reason = "engineering_protocol", "Current unresolved submission or protocol failure"
    elif (failure_codes and control.get("scientific_blockers")
          and set(failure_codes) <= SCIENTIFIC_SUBMISSION_CODES):
        category, reason = "scientific_rejection", "Current scientific blockers with only submission-scope failures"
    elif failure_codes:
        category, reason = "indeterminate", "Unclassified current failure requires inspection"
    elif eligibility.get("error"):
        category, reason = "indeterminate", "Claimed delivery failed exact eligibility verification"
    elif (run.get("stopped") and not control.get("pending_task_ids") and not control.get("resource_waits")
            and not control.get("scientific_blockers") and eligibility.get("complete")):
        category, reason = "proposal_complete", "Exact current Proposal passed independent final delivery verification"
    elif not run.get("stopped") or control.get("pending_task_ids"):
        category, reason = "in_progress", "The run has not reached a closed terminal outcome"
    elif menu_collapse:
        category, reason = "engineering_menu_collapse", "Recorded stop-only menu conflicts with admissible work"
    elif control.get("scientific_blockers"):
        category, reason = "scientific_rejection", "Current formal scientific blockers remain unresolved"
    else:
        category, reason = "scientific_no_action", "Closed run without a complete Proposal or current engineering blocker"
    signature = {"category": category, "failure_codes": failure_codes,
        "scientific_blocked": bool(control.get("scientific_blockers")), "menu_collapse": menu_collapse}
    return {"category": category, "reason": reason, "failure_codes": failure_codes,
        "historical_failure_codes": sorted(history | {f["code"] for f in control.get("historical_failures", [])}),
        "capacity_hits": capacity_hits, "protocol_hits": protocol_hits, "provider_hits": provider_hits,
        "scientific_hits": scientific_hits,
        "rejected_verdicts": [], "menu_collapse": menu_collapse, "control": control,
        "defect_signature": hashlib.sha256(_canonical(signature)).hexdigest(),
        "stop_reason_sha256": hashlib.sha256(stop_reason.encode("utf-8")).hexdigest(),
        "stop_reason_excerpt": stop_reason[:2000]}


def classify_run(run_dir: Path, output: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve()
    output = output.resolve()
    observation = observe_run(run_dir)
    result_paths = sorted(
        [
            *run_dir.glob("generation-result.json"),
            *run_dir.glob("resume-*-result.json"),
        ],
        key=lambda path: path.stat().st_mtime,
    )
    error_paths = sorted(
        run_dir.glob("generation-error.json"),
        key=lambda path: path.stat().st_mtime,
    )
    result_payload = _read_json(result_paths[-1]) if result_paths else None
    error_payload = _read_json(error_paths[-1]) if error_paths else None
    signal = _classify_signal(observation, result_payload, error_payload)
    campaign = observation.get("campaign", {})
    identity_path = run_dir / "run-identity.json"
    identity = _read_json(identity_path) if identity_path.is_file() else {}
    attempt_match = re.search(r"-attempt(\d+)$", run_dir.name)
    attempt = (
        identity.get("attempt")
        or (int(attempt_match.group(1)) if attempt_match else None)
    )
    generation_balance = None
    config_path = run_dir / "config" / "config.json"
    if config_path.is_file() and identity.get("workspace") and identity.get("campaign_id"):
        configuration = _read_json(config_path)
        generation_balance = read_generation_balance(
            Path(identity["workspace"]),
            identity["campaign_id"],
            configuration["generation_limit_microusd"],
        )
    run_costs = {
        "operations": len(observation.get("operations", [])),
        "spent_microusd": sum(
            int(item.get("cost") or 0) for item in observation.get("operations", [])
        ),
        "held_microusd": sum(
            int(item.get("held") or 0) for item in observation.get("operations", [])
        ),
    }
    journal = {
        "schema_version": JOURNAL_SCHEMA,
        "classified_at": _utc_now(),
        "attempt": attempt,
        "run_id": observation.get("run", {}).get("run_id"),
        "campaign_id": observation.get("run", {}).get("campaign_id"),
        "category": signal["category"],
        "classification": signal["category"],
        "reason": signal["reason"],
        "defect_signature": signal["defect_signature"],
        "evidence": signal,
        "cost": run_costs,
        "campaign_cumulative": {
            "spent_microusd": int(campaign.get("spent_microusd") or 0),
            "held_microusd": int(campaign.get("held_microusd") or 0),
        },
        "generation_balance": generation_balance,
        "suggested_action": SUGGESTED_ACTIONS[signal["category"]],
        "engineering": signal["category"].startswith("engineering_"),
        "sends": 0,
    }
    _write_json(run_dir / "attempt-journal.json", journal)
    _write_json(output, journal)
    return journal


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare, start, observe or classify one frozen live Proposal attempt."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    prepare = commands.add_parser(
        "prepare", help="Build and freeze one attempt without starting research."
    )
    prepare.add_argument("--attempt", required=True, type=int)
    prepare.add_argument("--repo", required=True, type=Path)
    prepare.add_argument("--data-root", required=True, type=Path)
    prepare.add_argument("--campaign", required=True)
    prepare.add_argument("--predecessor-run-id")
    prepare.add_argument("--run-dir", type=Path, help="Explicit new frozen output directory; existing directories are never reused.")
    prepare.add_argument("--handoff-paused-predecessor", action="store_true",
        help="Explicitly authorize a checked quiescent paused predecessor handoff; unknown fees remain reserved.")
    prepare.add_argument("--continue-compatible-predecessor", action="store_true",
        help="Freeze and recheck committed scientific-stage compatibility before creating the successor.")
    prepare.add_argument("--predecessor-run-dir", type=Path)
    prepare.add_argument("--continuation-changes", type=Path,
        help="Reviewed complete source/runtime diff with stage effects; never inferred from the aggregate source hash.")
    prepare.add_argument("--config-template", required=True, type=Path)
    prepare.add_argument("--parser-template", required=True, type=Path)
    prepare.add_argument("--papers-manifest", required=True, type=Path)
    prepare.add_argument("--parser-cache-workspace", required=True, type=Path)
    prepare.add_argument("--workspace", required=True, type=Path)
    prepare.add_argument("--host-parallel", type=int, default=4)

    start = commands.add_parser("start", help="Run start.py inside the frozen environment.")
    start.add_argument("--run-dir", required=True, type=Path)

    observe = commands.add_parser("observe", help="Read saved run state without writing.")
    observe.add_argument("--run-dir", required=True, type=Path)

    classify = commands.add_parser("classify", help="Classify one terminal attempt and write its journal.")
    classify.add_argument("--run-dir", required=True, type=Path)
    classify.add_argument("--output", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        if arguments.command == "prepare":
            result = prepare_run(arguments)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0 if result.get("status") == "ready" else 1
        if arguments.command == "start":
            result = start_run(arguments.run_dir)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return int(result["returncode"])
        if arguments.command == "observe":
            result = observe_run(arguments.run_dir)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
        if arguments.command == "classify":
            result = classify_run(arguments.run_dir, arguments.output)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            return 0
    except ToolFailure as error:
        print(
            json.dumps(
                {
                    "status": "failed",
                    "error": {"code": error.code, "message": str(error)},
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1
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
    raise AssertionError("Unhandled command")


if __name__ == "__main__":
    raise SystemExit(main())
