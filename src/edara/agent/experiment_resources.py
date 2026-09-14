"""Prepare the external assets declared by a complete execution card."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Mapping, Protocol

from edara.errors import ArtifactValidationError
from .contracts import canonical_json_bytes
from .proposal_contracts import COMPLETE_EXECUTION_CARD_SCHEMA, validate_complete_execution_card
from .store_v2 import StateRef

RESOURCE_PREPARATION_SCHEMA = "edara.experiment-resource-preparation/v1"
ENVIRONMENT_RESOURCE_SCHEMA = "edara.experiment-resource-preparation/v2"
RESOURCE_PREPARE_CAPABILITY = "experiment.resource.prepare"


def environment_binding(summary, image):
    """Bind only versions actually reported by the frozen experiment probe."""
    if summary is None or image is None:
        return None
    if summary.get('schema_version') != 'edara.execution-resource-summary/v1':
        raise ArtifactValidationError('Experiment environment summary is invalid.')
    if not re.fullmatch(r'(?:[\w./:-]+@)?sha256:[0-9a-f]{64}', image):
        raise ArtifactValidationError('Experiment environment image is not frozen.')
    probe = summary['experiment_container']
    version_fields = [
        ('cpython', 'python'),
        ('numpy', 'numpy'),
        ('torch', 'torch'),
        ('diffusers', 'diffusers'),
        ('safetensors', 'safetensors'),
        ('pillow', 'pillow'),
    ]
    return dict(image=image, summary_sha256=hashlib.sha256(canonical_json_bytes(summary)).hexdigest(),
                probe_sha256=_sha(summary['probe_sha256'], 'Environment probe'),
                versions={name: _text(probe[key], 'Environment version')
                          for name, key in version_fields if key in probe})


def environment_component(asset, environment):
    if (environment is None or asset['role'] != 'dependency' or asset['origin'] != 'local'
            or asset['expected_sha256'] is not None or asset['locator'] is not None):
        return None
    aliases = {
        'python': 'cpython',
        'python standard library': 'cpython',
        'torch cpu build': 'torch',
    }
    for raw in (asset['asset_id'], asset['identity']):
        name = str(raw).casefold().strip()
        name = aliases.get(name, name)
        if name in environment['versions'] and asset['version'] == environment['versions'][name]:
            return name
    return None


def _text(value: object, label: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value or value != value.strip():
        raise ArtifactValidationError(f"{label} is invalid.")
    return value


def _sha(value: object, label: str, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ArtifactValidationError(f"{label} is invalid.")
    return value


def resolve_resource_locator(asset: Mapping[str, object]) -> str:
    """Resolve declared GitHub/Hugging Face file pages without changing identity."""
    locator = str(asset["locator"])
    parsed = urllib.parse.urlsplit(locator)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ArtifactValidationError("Experiment resource locator must be public HTTPS.")
    origin, version = asset["origin"], asset["version"]
    parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    if origin == "github":
        if parsed.netloc.casefold() == "github.com" and len(parts) >= 5 and parts[2] == "blob":
            if parts[3] != version:
                raise ArtifactValidationError("GitHub resource locator differs from its frozen version.")
            return "https://raw.githubusercontent.com/" + "/".join((parts[0], parts[1], *parts[3:]))
        if parsed.netloc.casefold() == "raw.githubusercontent.com" and len(parts) >= 4 and parts[2] == version:
            return locator
        raise ArtifactValidationError("GitHub resource locator is not a frozen file URL.")
    if origin == "huggingface":
        if parsed.netloc.casefold() != "huggingface.co" or "blob" not in parts:
            raise ArtifactValidationError("Hugging Face resource locator is not a frozen file URL.")
        marker = parts.index("blob")
        if marker + 2 >= len(parts) or parts[marker + 1] != version:
            raise ArtifactValidationError("Hugging Face resource locator differs from its frozen version.")
        parts[marker] = "resolve"
        return urllib.parse.urlunsplit(("https", parsed.netloc, "/" + "/".join(parts), parsed.query, ""))
    if origin != "public_https":
        raise ArtifactValidationError("Only declared downloadable assets have remote locators.")
    return locator


class ResourceFetcher(Protocol):
    def fetch(self, *, url: str, target: Path, max_bytes: int) -> Mapping[str, object]: ...


class HTTPSResourceFetcher:
    """Stream one public HTTPS asset through the run's existing network transport."""

    def __init__(self, network_transport, *, timeout_seconds: int = 120) -> None:
        self.network_transport = network_transport
        self.timeout_seconds = timeout_seconds

    def fetch(self, *, url: str, target: Path, max_bytes: int) -> Mapping[str, object]:
        opener = urllib.request.build_opener()
        request = urllib.request.Request(url, headers={"User-Agent": "E-DARA/1.0"})
        digest = hashlib.sha256()
        size = 0
        with self.network_transport.open(opener, request, timeout=self.timeout_seconds, max_bytes=max_bytes) as response:
            # The caller reserves a unique temporary path with mkstemp so the
            # transfer can be resumed and audited without a name race.
            with target.open("wb") as handle:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    size += len(block)
                    digest.update(block)
                    handle.write(block)
                handle.flush()
                os.fsync(handle.fileno())
            resolved = response.geturl()
            media_type = response.headers.get_content_type() if response.headers is not None else None
        return {"sha256": digest.hexdigest(), "size_bytes": size,
                "resolved_locator": resolved, "media_type": media_type}


def validate_resource_preparation(value: object) -> dict[str, object]:
    fields = {"schema_version", "preparation_id", "execution_card_sha256", "source_state_ref",
              "resource_root", "status", "items"}
    native_environment = isinstance(value, Mapping) and value.get('schema_version') == ENVIRONMENT_RESOURCE_SCHEMA
    if native_environment:
        fields.add('environment')
    if not isinstance(value, Mapping) or set(value) != fields or value["schema_version"] not in {RESOURCE_PREPARATION_SCHEMA, ENVIRONMENT_RESOURCE_SCHEMA}:
        raise ArtifactValidationError("Experiment resource preparation fields are invalid.")
    environment = value.get('environment')
    if native_environment:
        if not isinstance(environment, Mapping) or set(environment) != {'image', 'summary_sha256', 'probe_sha256', 'versions'}:
            raise ArtifactValidationError('Experiment environment binding is invalid.')
        if not re.fullmatch(r'(?:[\w./:-]+@)?sha256:[0-9a-f]{64}', str(environment['image'])):
            raise ArtifactValidationError('Experiment environment image is invalid.')
        for key in ('summary_sha256', 'probe_sha256'):
            _sha(environment[key], 'Experiment environment identity')
        if (not isinstance(environment['versions'], Mapping)
                or not set(environment['versions']) <= {
                    'cpython', 'numpy', 'torch', 'diffusers', 'safetensors', 'pillow'}):
            raise ArtifactValidationError('Experiment environment versions are invalid.')
        for version in environment['versions'].values():
            _text(version, 'Environment version')
    StateRef.parse(value["source_state_ref"])
    if value["status"] not in {"ready_for_coding", "resources_pending"} or not isinstance(value["items"], list):
        raise ArtifactValidationError("Experiment resource preparation status is invalid.")
    items = []
    for item in value["items"]:
        required = {"asset_id", "status", "source_locator", "resolved_locator", "local_path",
                    "sha256", "size_bytes", "reason_code"}
        if native_environment:
            required.add('environment_component')
        if not isinstance(item, Mapping) or set(item) != required:
            raise ArtifactValidationError("Experiment resource item fields are invalid.")
        if item["status"] not in {"reused", "acquired", "generated_during_experiment", "needs_user", "unavailable"} | ({'environment_available'} if native_environment else set()):
            raise ArtifactValidationError("Experiment resource item status is invalid.")
        if native_environment:
            component = item['environment_component']
            if item['status'] == 'environment_available':
                if (component not in environment['versions'] or item['size_bytes'] != 0
                        or any(item[k] is not None for k in ('local_path', 'sha256', 'source_locator', 'resolved_locator'))
                        or item['reason_code'] != 'verified_container_dependency'):
                    raise ArtifactValidationError('Environment resource must bind a probed component, not a file.')
            elif component is not None:
                raise ArtifactValidationError('File resource cannot claim an environment component.')
        size = item["size_bytes"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ArtifactValidationError("Experiment resource item size is invalid.")
        items.append({"asset_id": _text(item["asset_id"], "Experiment resource asset ID"),
            "status": item["status"], "source_locator": _text(item["source_locator"], "Experiment resource source", optional=True),
            "resolved_locator": _text(item["resolved_locator"], "Experiment resource resolved source", optional=True),
            "local_path": _text(item["local_path"], "Experiment resource local path", optional=True),
            "sha256": _sha(item["sha256"], "Experiment resource hash", optional=True),
            "size_bytes": size, "reason_code": _text(item["reason_code"], "Experiment resource reason")})
        if native_environment:
            items[-1]['environment_component'] = item['environment_component']
    ids = [str(item["asset_id"]) for item in items]
    if len(ids) != len(set(ids)):
        raise ArtifactValidationError("Experiment resource preparation repeats an asset.")
    body = {"schema_version": value['schema_version'],
            "execution_card_sha256": _sha(value["execution_card_sha256"], "Experiment resource card"),
            "source_state_ref": dict(value["source_state_ref"]),
            "resource_root": _text(value["resource_root"], "Experiment resource root"),
            "status": value["status"], "items": items}
    if native_environment:
        body['environment'] = dict(environment)
    expected = "resource-preparation-" + hashlib.sha256(
        json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if value["preparation_id"] != expected:
        raise ArtifactValidationError("Experiment resource preparation ID is not content-derived.")
    return {"preparation_id": expected, **body}


def _file_identity(path: Path) -> tuple[str, int]:
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def resource_handoff(card, preparation, *, local_catalog=None):
    """Explain a fixed card's missing assets without inventing resource claims.

    This is a derived report, not a readiness receipt or scientific artifact.
    Compute requirements remain estimates unless the card says otherwise; an
    unprobed GPU is not automatically a request for the user to buy a GPU.
    """
    card = validate_complete_execution_card(card)
    record = validate_resource_preparation(preparation)
    if (hashlib.sha256(canonical_json_bytes(card)).hexdigest() != record['execution_card_sha256']
            or [a['asset_id'] for a in card['assets']] != [i['asset_id'] for i in record['items']]):
        raise ArtifactValidationError('Resource handoff differs from its card and asset bindings.')
    catalog = local_catalog or {}
    missing = []
    for asset, item in zip(card['assets'], record['items']):
        if item['status'] not in {'needs_user', 'unavailable'}:
            continue
        steps = [step for step in card['procedures'] if asset['asset_id'] in step['inputs']]
        path = catalog.get(asset['asset_id'])
        missing.append(dict(asset=dict(asset), status=item['status'], reason_code=item['reason_code'],
            dependent_steps=steps, step_binding='explicit' if steps else 'needs_design_clarification',
            acquisition_source=asset['locator'], configured_path=None if path is None else str(path),
            provision_instruction=('将所需文件放到已配置路径，再请求系统重检；不要覆盖历史结果。' if path is not None else
                '提供符合此身份和版本的本地文件及来源说明；登记到本 run 后再重检，不能修改冻结配置冒充原绑定。'),
            verification=dict(expected_sha256=asset['expected_sha256'],
                provenance=('compare_declared_hash' if asset['expected_sha256'] is not None else
                            'version_and_source_require_confirmation; a newly computed hash alone is not version proof'),
                execution_environment='must_be_checked_separately')))
    return dict(schema_version='edara.experiment-resource-handoff/v1',
        execution_card_sha256=record['execution_card_sha256'], preparation_id=record['preparation_id'],
        input_state_ref=record['source_state_ref'], status=record['status'], missing_assets=missing,
        resource_requirements=card['resource_requirements'], procedures=card['procedures'],
        boundary='This fixed preparation report does not establish environment readiness or experiment success.')


def validate_environment_execution(view, execution, batch):
    """An installed dependency must match the original config, card and image."""
    from .store_v2 import ObjectRef, StateStoreError
    from .task_state import read_task_root
    from .research_workspace_v2 import ResearchArtifactReadView
    prepared = view.read_object(ObjectRef.parse(execution['prepared_ref']))
    call, result = prepared['invocation'], execution['skill_result']
    if (call['capability_id'] != RESOURCE_PREPARE_CAPABILITY
            or prepared['skill_spec']['skill_version'] != 'v2' or result['status'] != 'completed'):
        return
    config = json.loads(view.read_blob(ObjectRef.parse(read_task_root(view)['config_capsule'])))
    frozen = config['exploration']
    expected = environment_binding(frozen['resource_summary'], frozen['container']['image'])
    workspace = ResearchArtifactReadView(view, staged_refs=tuple(r for r in batch.audit_refs if r.kind == 'research_artifact'))
    record = validate_resource_preparation(workspace.read_json(result['outputs']['preparation_sha256']))
    card = workspace.read_json(call['inputs']['execution_card_sha256'])
    if (record.get('environment') != expected or record['source_state_ref'] != call['source_state_ref']
            or record['execution_card_sha256'] != call['inputs']['execution_card_sha256']
            or [i['asset_id'] for i in record['items']] != [a['asset_id'] for a in card['assets']]):
        raise StateStoreError('Prepared environment differs from its frozen card and config.')
    for item, asset in zip(record['items'], card['assets']):
        component = environment_component(asset, expected)
        if item.get('environment_component') != component or (component is not None and item['status'] != 'environment_available'):
            raise StateStoreError('Prepared environment component differs from its required version.')
    pending = sum(i['status'] in {'needs_user', 'unavailable'} for i in record['items'])
    blocking = any(a['required'] and i['status'] in {'needs_user', 'unavailable'} for a, i in zip(card['assets'], record['items']))
    if (result['outputs']['ready_for_coding'] != (not blocking) or result['outputs']['pending_count'] != pending
            or record['status'] != ('resources_pending' if blocking else 'ready_for_coding')):
        raise StateStoreError('Resource readiness differs from its required assets.')


def prepare_experiment_resources(*, card: Mapping[str, object], execution_card_sha256: str,
        source_state_ref: Mapping[str, object], resource_root: Path,
        local_catalog: Mapping[str, Path], fetcher: ResourceFetcher | None,
        environment: Mapping[str, object] | None = None,
        max_asset_bytes: int = 4 * 1024 * 1024 * 1024) -> dict[str, object]:
    normalized = validate_complete_execution_card(card)
    card_sha256 = _sha(execution_card_sha256, "Experiment resource execution card")
    if hashlib.sha256(canonical_json_bytes(normalized)).hexdigest() != card_sha256:
        raise ArtifactValidationError("Experiment resource card identity differs from its bytes.")
    StateRef.parse(source_state_ref)
    if isinstance(max_asset_bytes, bool) or not isinstance(max_asset_bytes, int) or max_asset_bytes <= 0:
        raise ArtifactValidationError("Experiment resource byte limit is invalid.")
    root = resource_root.resolve()
    if not root.is_absolute() or root.drive.casefold() != "d:":
        raise ArtifactValidationError("Experiment resources require an explicit D-drive root.")
    root.mkdir(parents=True, exist_ok=True)
    items, blocking = [], False
    for asset in normalized["assets"]:
        asset_id, status = str(asset["asset_id"]), None
        source_locator = asset["locator"]
        resolved_locator = local_path = digest = None
        size, reason = 0, "resource_not_prepared"
        component = environment_component(asset, environment)
        if asset["origin"] == "generated":
            status, reason = "generated_during_experiment", "produced_by_execution_card"
        elif component is not None:
            status, reason = 'environment_available', 'verified_container_dependency'
        elif asset_id in local_catalog:
            source = Path(local_catalog[asset_id]).resolve()
            if source.is_file():
                digest, size = _file_identity(source)
                if asset["expected_sha256"] is None or digest == asset["expected_sha256"]:
                    status, reason, local_path = "reused", "verified_local_resource", str(source)
                else:
                    status, reason = "unavailable", "local_content_mismatch"
            else:
                status, reason = "needs_user", "declared_local_resource_missing"
        elif asset["origin"] == "local":
            status, reason = "needs_user", "local_resource_not_provided"
        elif fetcher is None:
            status, reason = "unavailable", "download_transport_unavailable"
        else:
            descriptor, temporary_name = tempfile.mkstemp(prefix=".resource-", suffix=".part", dir=root)
            os.close(descriptor)
            temporary = Path(temporary_name)
            try:
                resolved_locator = resolve_resource_locator(asset)
                result = fetcher.fetch(url=resolved_locator, target=temporary, max_bytes=max_asset_bytes)
                digest = _sha(result.get("sha256"), "Downloaded experiment resource hash")
                size = result.get("size_bytes")
                if isinstance(size, bool) or not isinstance(size, int) or size < 0 or not temporary.is_file():
                    raise ArtifactValidationError("Downloaded experiment resource result is invalid.")
                actual_digest, actual_size = _file_identity(temporary)
                if digest != actual_digest or size != actual_size:
                    raise ArtifactValidationError("Downloaded experiment resource receipt differs from its bytes.")
                if asset["expected_sha256"] is not None and digest != asset["expected_sha256"]:
                    status, reason = "unavailable", "downloaded_content_mismatch"
                else:
                    destination = root / asset_id / digest
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if destination.exists():
                        existing_digest, existing_size = _file_identity(destination)
                        if (existing_digest, existing_size) != (digest, size):
                            raise ArtifactValidationError("Existing experiment resource path has different bytes.")
                        temporary.unlink()
                        status, reason = "reused", "verified_content_addressed_resource"
                    else:
                        temporary.replace(destination)
                        status, reason = "acquired", "public_resource_acquired"
                    local_path = str(destination)
                    resolved_locator = _text(result.get("resolved_locator"), "Downloaded resolved locator", optional=True) or resolved_locator
            except (ArtifactValidationError, OSError, TimeoutError) as error:
                if isinstance(error, ArtifactValidationError):
                    raise
                status, reason = "unavailable", "resource_transfer_failed"
            finally:
                temporary.unlink(missing_ok=True)
        if asset["required"] and status in {"needs_user", "unavailable"}:
            blocking = True
        items.append({"asset_id": asset_id, "status": status, "source_locator": source_locator,
            "resolved_locator": resolved_locator, "local_path": local_path, "sha256": digest,
            "size_bytes": size, "reason_code": reason})
        if environment is not None:
            items[-1]['environment_component'] = component
    body = {"schema_version": ENVIRONMENT_RESOURCE_SCHEMA if environment is not None else RESOURCE_PREPARATION_SCHEMA,
            "execution_card_sha256": card_sha256, "source_state_ref": dict(source_state_ref),
            "resource_root": str(root), "status": "resources_pending" if blocking else "ready_for_coding",
            "items": items}
    if environment is not None:
        body['environment'] = dict(environment)
    identifier = "resource-preparation-" + hashlib.sha256(
        json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return validate_resource_preparation({"preparation_id": identifier, **body})
