"""Durable, non-overwriting publication of an already authorized file closure."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from ..domain.contracts import FrameworkError
from ..domain.reporting import DeliveryFile
from ..storage.blobs import canonical, check_root

INVENTORY = "bundle-inventory.json"
REQUEST = ".bundle-publication.json"
SCHEMA = "edara.bundle-inventory/v1"
_TYPES = {".json": "application/json", ".pdf": "application/pdf", ".md": "text/markdown",
          ".tex": "application/x-tex", ".bib": "application/x-bibtex", ".txt": "text/plain",
          ".log": "text/plain", ".csv": "text/csv", ".tsv": "text/tab-separated-values",
          ".py": "text/x-python", ".zip": "application/zip", ".png": "image/png",
          ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
          ".html": "text/html", ".yaml": "application/yaml", ".yml": "application/yaml",
          ".sqlite": "application/vnd.sqlite3"}


@dataclass(frozen=True)
class PreparedBundle:
    """Process-local preparation proof; the caller retains run ownership.

    Prepared files must remain immutable until publication. Never persist this
    object across a restart: repeat preparation and full verification instead.
    """
    output_root: Path
    bundle_id: str
    destination: Path
    stage: Path | None
    files: tuple[DeliveryFile, ...]
    owner_pid: int
    root_identity: tuple[int, int]
    directory_identity: tuple[int, int]
    inventory_identity: tuple[int, int, int, int]


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
        raise FrameworkError("export_path", "Bundle identity must be a stable short path component")
    _member(value)
    return value


def _member(value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise FrameworkError("export_path", "Bundle files require relative portable paths")
    for part in value.split("/"):
        if (not part or part in {".", ".."} or part[-1] in ". "
                or any(ord(char) < 32 or ord(char) == 127 or char in '<>:"|?*' for char in part)
                or re.fullmatch(r"(?i)(?:con|prn|aux|nul|clock\$|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?", part)):
            raise FrameworkError("export_path", "Bundle path has traversal or a filesystem alias")
    return value


def _safe(path):
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise FrameworkError("export_path", "Bundle paths cannot traverse links or junctions")
    return path


def _media_type(name):
    return _TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


def _record(name, raw):
    return DeliveryFile(path=name, sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw), media_type=_media_type(name))


def _validate_names(names):
    normalized = {_member(name).casefold() for name in names}
    if len(normalized) != len(names) or {INVENTORY.casefold(), REQUEST.casefold()} & normalized:
        raise FrameworkError("export_path", "Bundle paths collide or use reserved publication names")
    for name in normalized:
        parents = name.split("/")[:-1]
        if any("/".join(parents[:index]) in normalized for index in range(1, len(parents) + 1)):
            raise FrameworkError("export_path", "A bundle file is also used as a directory")


def _inventory(bundle_id, files):
    if not isinstance(files, dict) or any(not isinstance(value, bytes) for value in files.values()):
        raise FrameworkError("export_input", "Publication requires a dictionary of immutable file bytes")
    _validate_names(list(files))
    records = [_record(name, files[name]) for name in sorted(files)]
    return canonical({"schema_version": SCHEMA, "bundle_id": bundle_id,
                      "files": [item.model_dump(mode="json") for item in records]})


def _read_inventory(directory, bundle_id):
    try:
        raw = _safe(directory / INVENTORY).read_bytes()
        body = json.loads(raw)
        if (set(body) != {"schema_version", "bundle_id", "files"} or body["schema_version"] != SCHEMA
                or body["bundle_id"] != bundle_id or canonical(body) != raw):
            raise ValueError("Inventory identity or canonical bytes differ")
        records = tuple(DeliveryFile.model_validate(item) for item in body["files"])
        _validate_names([item.path for item in records])
        if list(records) != sorted(records, key=lambda item: item.path):
            raise ValueError("Inventory order differs")
        return raw, records
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise FrameworkError("export_integrity", "Bundle inventory is absent or invalid") from error


def _tree(directory):
    files, directories = {}, set()
    pending = [directory]
    while pending:
        parent = pending.pop()
        for child in parent.iterdir():
            child = _safe(child)
            name = child.relative_to(directory).as_posix()
            if child.is_dir():
                directories.add(name)
                pending.append(child)
            elif child.is_file():
                files[name] = child
            else:
                raise FrameworkError("export_integrity", "Bundle contains a non-regular filesystem entry")
    return files, directories


def _verify(directory, bundle_id, *, request=False):
    directory = _safe(directory)
    if not directory.is_dir():
        raise FrameworkError("export_integrity", "Published bundle directory is absent")
    raw, records = _read_inventory(directory, bundle_id)
    actual, directories = _tree(directory)
    expected = {item.path for item in records} | {INVENTORY} | ({REQUEST} if request else set())
    expected_dirs = {parent.as_posix() for name in expected for parent in Path(name).parents if parent != Path(".")}
    if set(actual) != expected or directories != expected_dirs:
        raise FrameworkError("export_integrity", "Bundle has missing or unlisted files or directories")
    for item in records:
        if item.media_type != _media_type(item.path) or _record(item.path, actual[item.path].read_bytes()) != item:
            raise FrameworkError("export_integrity", "Published file differs from its complete inventory")
    return raw, tuple(sorted((*records, _record(INVENTORY, raw)), key=lambda item: item.path))


def verify_bundle(path: Path) -> tuple[DeliveryFile, ...]:
    """Verify every file; return the inventory's own hash for the caller's ledger."""
    path = _safe(Path(path))
    check_root(path.parent)
    return _verify(path, _identifier(path.name))[1]


def _sync_directory(path):
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _write(path, raw):
    path = _safe(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _safe(path.parent)
    with path.open("xb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def _rename_without_replacement(source, destination):
    if os.name == "nt":
        # Windows rename refuses every existing destination, including empty dirs.
        os.rename(source, destination)
        return
    # POSIX rename can overwrite an empty user directory. Use the no-replace
    # primitive or fail explicitly; never weaken the publication contract.
    library = ctypes.CDLL(None, use_errno=True)
    rename = getattr(library, "renameat2", None)
    if rename is None:
        raise FrameworkError("export_platform", "Atomic non-replacing directory rename is unavailable")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1):
        code = ctypes.get_errno()
        if code in {errno.EEXIST, errno.ENOTEMPTY}:
            raise FileExistsError(code, "Bundle destination already exists", str(destination))
        raise OSError(code, os.strerror(code), str(destination))


def _resume_stage(root, bundle_id, inventory):
    prefix = "." + bundle_id + ".staging-"
    request_bytes = canonical({"bundle_id": bundle_id, "inventory_sha256": hashlib.sha256(inventory).hexdigest()})
    for path in sorted(root.iterdir()):
        if not re.fullmatch(re.escape(prefix) + r"[0-9a-f]{32}", path.name):
            continue
        path = _safe(path)
        request = _safe(path / REQUEST)
        if request.exists() and _safe(request).read_bytes() != request_bytes:
            raise FrameworkError("export_identity", "The same bundle identity was prepared with different files")
        if not (path / INVENTORY).exists():
            continue  # An incomplete earlier copy is retained; it is not delivery.
        raw, _ = _read_inventory(path, bundle_id)
        if raw != inventory:
            raise FrameworkError("export_identity", "The same bundle identity was prepared with different files")
        _, records = _verify(path, bundle_id, request=request.exists())
        if request.exists():
            request.unlink()
            _sync_directory(path)
        return path, records
    return None


def _directory_identity(path):
    info = _safe(path).lstat()
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise FrameworkError("export_ownership", "A publication directory has no stable filesystem identity")
    return info.st_dev, info.st_ino


def _inventory_identity(path):
    info = _safe(path / INVENTORY).lstat()
    if not stat.S_ISREG(info.st_mode) or not info.st_ino:
        raise FrameworkError("export_ownership", "A prepared inventory is not a regular file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _prepared(root, bundle_id, destination, stage, records):
    directory = stage if stage is not None else destination
    return PreparedBundle(root, bundle_id, destination, stage, records, os.getpid(),
                          _directory_identity(root), _directory_identity(directory), _inventory_identity(directory))


def prepare_bundle(output_root: Path, bundle_id: str, files: dict[str, bytes]) -> PreparedBundle:
    """Perform all file writes, fsync, traversal and hashing outside application transactions."""
    bundle_id = _identifier(bundle_id)
    inventory = _inventory(bundle_id, files)
    root = _safe(check_root(Path(output_root)))
    root.mkdir(parents=True, exist_ok=True)
    _safe(root)
    destination = _safe(root / bundle_id)
    if destination.exists():
        raw, records = _verify(destination, bundle_id)
        if raw != inventory:
            raise FrameworkError("export_identity", "The published bundle identity belongs to different files")
        return _prepared(root, bundle_id, destination, None, records)
    resumed = _resume_stage(root, bundle_id, inventory)
    if resumed is None:
        stage = root / ("." + bundle_id + ".staging-" + uuid.uuid4().hex)
        stage.mkdir()
        _write(stage / REQUEST, canonical({"bundle_id": bundle_id, "inventory_sha256": hashlib.sha256(inventory).hexdigest()}))
        for name in sorted(files):
            _write(stage / name, files[name])
        _write(stage / INVENTORY, inventory)
        _, records = _verify(stage, bundle_id, request=True)
        (stage / REQUEST).unlink()
        _, directories = _tree(stage)
        for directory in sorted(directories, key=lambda name: len(Path(name).parts), reverse=True):
            _sync_directory(stage / directory)
        _sync_directory(stage)
    else:
        stage, records = resumed
    return _prepared(root, bundle_id, destination, stage, records)


def _unchanged_directory(prepared, directory):
    if (_directory_identity(directory) != prepared.directory_identity
            or _inventory_identity(directory) != prepared.inventory_identity):
        raise FrameworkError("export_preparation_changed", "Prepared publication ownership changed; prepare again outside the transaction")


def publish_prepared_bundle(prepared: PreparedBundle, fault=None) -> tuple[DeliveryFile, ...]:
    """Only check ownership and atomically rename; never scan or hash payloads."""
    if not isinstance(prepared, PreparedBundle) or prepared.owner_pid != os.getpid():
        raise FrameworkError("export_ownership", "Publication must use preparation from this live process")
    root, destination, stage = prepared.output_root, prepared.destination, prepared.stage
    _identifier(prepared.bundle_id)
    if not root.is_absolute() or _directory_identity(root) != prepared.root_identity or destination != root / prepared.bundle_id:
        raise FrameworkError("export_ownership", "The prepared output root or destination changed")
    _safe(destination)
    if destination.exists():
        _unchanged_directory(prepared, destination)
        return prepared.files
    if (stage is None or stage.parent != root
            or not re.fullmatch(re.escape("." + prepared.bundle_id + ".staging-") + r"[0-9a-f]{32}", stage.name)):
        raise FrameworkError("export_preparation_changed", "A previously verified publication disappeared; prepare again")
    _unchanged_directory(prepared, stage)
    if fault:
        fault("before_publish")
    try:
        _safe(stage)
        _safe(destination)
        _rename_without_replacement(stage, destination)
    except OSError:
        if not destination.exists():
            raise
        _unchanged_directory(prepared, destination)
        return prepared.files  # Another caller published this exact prepared stage.
    _sync_directory(root)
    _unchanged_directory(prepared, destination)
    if fault:
        fault("after_publish")
    return prepared.files


def publish_bundle(output_root: Path, bundle_id: str, files: dict[str, bytes], fault=None) -> tuple[DeliveryFile, ...]:
    return publish_prepared_bundle(prepare_bundle(output_root, bundle_id, files), fault)
