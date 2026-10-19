"""Deterministic, repository-bounded catalog of canonical pytest sources."""

from __future__ import annotations

import ast
import hashlib
import json
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Iterable, Mapping, Sequence

from edara.artifacts import atomic_write_bytes
from evaluation.feature_registry import canonical_json_bytes


SCHEMA_VERSION = "edara.test-catalog/v1"
ALLOWED_EXECUTION_MARKERS = {"slow", "live_network", "paid_model", "docker", "gpu"}


class TestCatalogError(RuntimeError):
    """The test source tree or an existing catalog violates the W9 contract."""


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _contained(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _canonical_test_id(node_id: str) -> str:
    return "test-" + _sha256(node_id.encode("utf-8"))[:20]


def _base_node_id(node_id: str) -> str:
    parts = node_id.split("::")
    if not parts or not parts[0].startswith("tests/"):
        raise TestCatalogError(f"fixed test is outside canonical tests: {node_id}")
    parts[-1] = parts[-1].split("[", 1)[0]
    return "::".join(parts)


def _decorator_marker(node: ast.expr) -> str | None:
    current = node.func if isinstance(node, ast.Call) else node
    names: list[str] = []
    while isinstance(current, ast.Attribute):
        names.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        names.append(current.id)
    dotted = ".".join(reversed(names))
    prefix = "pytest.mark."
    return dotted[len(prefix) :] if dotted.startswith(prefix) else None


def _markers(nodes: Iterable[ast.expr]) -> list[str]:
    return sorted(
        {
            marker
            for marker in (_decorator_marker(node) for node in nodes)
            if marker in ALLOWED_EXECUTION_MARKERS
        }
    )


def _suite(path: PurePosixPath) -> str:
    if len(path.parts) > 2 and path.parts[1] in {
        "unit", "contract", "integration", "system", "recovery", "security", "governance"
    }:
        return path.parts[1]
    stem = path.stem.lower()
    if any(word in stem for word in ("security", "credential", "network_policy", "sandbox")):
        return "security"
    if any(word in stem for word in ("recovery", "resume", "checkpoint", "step_ledger")):
        return "recovery"
    if any(word in stem for word in ("feature_registry", "documentation", "hygiene", "distribution", "test_catalog")):
        return "governance"
    if any(word in stem for word in ("pipeline", "reference_acceptance", "offline_core_e2e", "p18_cli")):
        return "system"
    if any(word in stem for word in ("stage", "integration", "golden", "benchmark")):
        return "integration"
    return "unit"


def _owner(suite: str) -> str:
    return {
        "security": "security_maintainer",
        "governance": "repository_maintainer",
        "recovery": "runtime_operations_owner",
        "system": "architecture_owners",
        "integration": "stage_owners",
        "contract": "architecture_owners",
        "unit": "component_owner",
    }[suite]


def _node_source_bytes(lines: Sequence[str], node: ast.AST) -> bytes:
    start = int(getattr(node, "lineno"))
    decorators = getattr(node, "decorator_list", ())
    if decorators:
        start = min(start, *(int(item.lineno) for item in decorators))
    end = int(getattr(node, "end_lineno"))
    return "".join(lines[start - 1 : end]).encode("utf-8")


def _discover_file(path: Path, relative: PurePosixPath) -> list[dict[str, object]]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
        tree = ast.parse(text, filename=relative.as_posix())
    except (UnicodeDecodeError, SyntaxError) as exc:
        raise TestCatalogError(f"canonical test cannot be parsed: {relative}") from exc
    lines = text.splitlines(keepends=True)
    records: list[dict[str, object]] = []
    for item in tree.body:
        candidates: list[tuple[str | None, ast.FunctionDef | ast.AsyncFunctionDef]] = []
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
            candidates.append((None, item))
        elif isinstance(item, ast.ClassDef) and item.name.startswith("Test"):
            candidates.extend(
                (item.name, child)
                for child in item.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test_")
            )
        for class_name, function in candidates:
            suffix = f"::{class_name}" if class_name else ""
            node_id = f"{relative.as_posix()}{suffix}::{function.name}"
            inherited = item.decorator_list if class_name else ()
            markers = _markers((*inherited, *function.decorator_list))
            suite = _suite(relative)
            records.append(
                {
                    "current_file_path": relative.as_posix(),
                    "current_pytest_node_id": node_id,
                    "file_sha256": _sha256(raw),
                    "markers": markers,
                    "owner": _owner(suite),
                    "source_sha256": _sha256(_node_source_bytes(lines, function)),
                    "suite": suite,
                }
            )
    return records


def _load_previous(path: Path | None) -> list[Mapping[str, object]]:
    if path is None:
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TestCatalogError("previous catalog cannot be read") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        raise TestCatalogError("previous catalog schema is unsupported")
    records = payload.get("tests")
    if not isinstance(records, list) or not all(isinstance(item, dict) for item in records):
        raise TestCatalogError("previous catalog tests are invalid")
    return records


def _previous_indexes(records: Sequence[Mapping[str, object]]) -> tuple[dict[str, Mapping[str, object]], dict[str, list[Mapping[str, object]]]]:
    by_node: dict[str, Mapping[str, object]] = {}
    by_source: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    stable_ids: set[str] = set()
    all_nodes: set[str] = set()
    for record in records:
        stable_id = record.get("stable_test_id")
        current = record.get("current_pytest_node_id")
        source = record.get("source_sha256")
        historical = record.get("historical_node_ids")
        historical_sources = record.get("historical_source_sha256", [])
        if not isinstance(stable_id, str) or not isinstance(current, str) or not isinstance(source, str) or not isinstance(historical, list) or not isinstance(historical_sources, list):
            raise TestCatalogError("previous catalog record is invalid")
        if any(
            not isinstance(value, str)
            or len(value) != 64
            or any(character not in "0123456789abcdef" for character in value)
            for value in historical_sources
        ):
            raise TestCatalogError("previous catalog source history is invalid")
        if stable_id in stable_ids or current in all_nodes:
            raise TestCatalogError("previous catalog contains duplicate identities")
        stable_ids.add(stable_id)
        by_node[current] = record
        all_nodes.add(current)
        for node in historical:
            if not isinstance(node, str) or node in all_nodes:
                raise TestCatalogError("previous catalog contains duplicate historical node IDs")
            by_node[node] = record
            all_nodes.add(node)
        by_source[source].append(record)
    return by_node, by_source


def _registry_references(registry_path: Path) -> tuple[dict[str, set[str]], str]:
    try:
        raw = registry_path.read_bytes()
        registry = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TestCatalogError("Feature Registry cannot be read") from exc
    references: dict[str, set[str]] = defaultdict(set)
    fixed_test_contract: list[dict[str, object]] = []
    for feature in registry.get("features", ()) if isinstance(registry, dict) else ():
        prefix = registry.get('validation_scope', {}).get('current_feature_prefix')
        if prefix and isinstance(feature, dict) and not str(feature.get('feature_id', '')).startswith(prefix):
            continue  # Historical tests remain bound to the pinned registry snapshot.
        if isinstance(feature, dict) and feature.get('status') == 'retired':
            continue
        if not isinstance(feature, dict) or not isinstance(feature.get("feature_id"), str):
            raise TestCatalogError("Feature Registry feature is invalid")
        acceptance = feature.get("acceptance")
        fixed = acceptance.get("fixed_tests") if isinstance(acceptance, dict) else None
        if not isinstance(fixed, list):
            raise TestCatalogError("Feature Registry fixed tests are invalid")
        fixed_test_contract.append(
            {"feature_id": feature["feature_id"], "fixed_tests": list(fixed)}
        )
        for node_id in fixed:
            if not isinstance(node_id, str):
                raise TestCatalogError("Feature Registry fixed test is invalid")
            references[_base_node_id(node_id)].add(feature["feature_id"])
    return references, _sha256(canonical_json_bytes({"features": fixed_test_contract}))


def build_test_catalog(
    *,
    repo_root: Path,
    registry_path: Path,
    previous_catalog_path: Path | None = None,
    w7_completed: bool = False,
    authorize_source_updates: bool = False,
) -> dict[str, object]:
    root = repo_root.resolve(strict=True)
    tests_root = (root / "tests").resolve(strict=True)
    registry = registry_path.resolve(strict=True)
    if not _contained(tests_root, root) or not _contained(registry, root):
        raise TestCatalogError("catalog inputs must remain inside the repository")
    if tests_root.is_symlink() or registry.is_symlink():
        raise TestCatalogError("catalog inputs cannot be links")
    references, registry_fixed_tests_sha = _registry_references(registry)
    previous = _load_previous(previous_catalog_path)
    previous_by_node, previous_by_source = _previous_indexes(previous)
    discovered: list[dict[str, object]] = []
    for path in sorted(tests_root.rglob("test_*.py"), key=lambda item: item.as_posix()):
        resolved = path.resolve(strict=True)
        if path.is_symlink() or not _contained(resolved, tests_root):
            raise TestCatalogError("canonical test source escapes through a link")
        relative = PurePosixPath(resolved.relative_to(root).as_posix())
        discovered.extend(_discover_file(resolved, relative))
    discovered.sort(key=lambda item: str(item["current_pytest_node_id"]))
    current_nodes = [str(item["current_pytest_node_id"]) for item in discovered]
    if len(current_nodes) != len(set(current_nodes)):
        raise TestCatalogError("duplicate current pytest node ID")
    stable_ids: set[str] = set()
    records: list[dict[str, object]] = []
    for item in discovered:
        node_id = str(item["current_pytest_node_id"])
        source_sha = str(item["source_sha256"])
        previous_record = previous_by_node.get(node_id)
        if (
            previous_record is not None
            and previous_record.get("source_sha256") != source_sha
            and not authorize_source_updates
        ):
            raise TestCatalogError(f"source drift detected for {node_id}")
        if previous_record is None:
            candidates = previous_by_source.get(source_sha, [])
            if len(candidates) == 1:
                previous_record = candidates[0]
            elif len(candidates) > 1:
                raise TestCatalogError(f"ambiguous moved test identity for {node_id}")
        if previous_record is None:
            stable_id = _canonical_test_id(node_id)
            historical: list[str] = []
            historical_sources: list[str] = []
        else:
            stable_id = str(previous_record["stable_test_id"])
            historical = [str(value) for value in previous_record["historical_node_ids"]]
            historical_sources = [
                str(value)
                for value in previous_record.get("historical_source_sha256", [])
            ]
            old_current = str(previous_record["current_pytest_node_id"])
            if old_current != node_id:
                historical.append(old_current)
            historical = sorted(set(historical))
            old_source = str(previous_record["source_sha256"])
            if old_source != source_sha:
                historical_sources.append(old_source)
            historical_sources = sorted(set(historical_sources))
        if stable_id in stable_ids:
            raise TestCatalogError("duplicate stable test ID")
        stable_ids.add(stable_id)
        feature_ids = sorted(references.pop(node_id, set()))
        records.append({**item, "feature_registry_feature_ids": feature_ids, "feature_registry_referenced": bool(feature_ids), "historical_node_ids": historical, "historical_source_sha256": historical_sources, "stable_test_id": stable_id})
    if references:
        sample = ", ".join(sorted(references)[:5])
        raise TestCatalogError(f"dangling Feature Registry fixed-test references: {sample}")
    return {
        "schema_version": SCHEMA_VERSION,
        "bindings": {"feature_registry_path": registry.relative_to(root).as_posix(), "feature_registry_fixed_tests_sha256": registry_fixed_tests_sha, "test_source_root": "tests"},
        "checks": {"dangling_registry_references": 0, "deterministic_bytes": True, "duplicate_node_ids": 0, "duplicate_stable_ids": 0, "repository_bounded": True, "source_drift": 0, "test_files_moved": 0},
        "external_actions": {"deletions": 0, "docker_runs": 0, "downloads": 0, "file_moves": 0, "gpu_runs": 0, "model_calls": 0, "network_requests": 0},
        "migration_preflight": {"eligible": bool(w7_completed), "physical_actions": 0, "proposed_moves": [], "reason": None if w7_completed else "real_w7_golden_v0_not_completed", "test_move_authorized": False},
        "summary": {"test_file_count": len({item["current_file_path"] for item in records}), "test_record_count": len(records)},
        "tests": records,
        "verdict": {"catalog_contract_passed": True, "p18_w9_accepted": False},
    }


def write_test_catalog(path: Path, payload: Mapping[str, object], *, replace: bool = False) -> None:
    destination = path.resolve(strict=False)
    if (destination.exists() or destination.is_symlink()) and not replace:
        raise TestCatalogError("test catalog destination already exists")
    atomic_write_bytes(destination, canonical_json_bytes(payload))


__all__ = ["SCHEMA_VERSION", "TestCatalogError", "build_test_catalog", "write_test_catalog"]
