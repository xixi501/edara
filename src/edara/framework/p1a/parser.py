"""Complete immutable parsing with an explicit isolated Docling installation."""
from __future__ import annotations

import atexit
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import queue
import select
import shutil
import subprocess
import stat
import sqlite3
import tempfile
import threading
import time
import uuid

from pydantic import ValidationError

from ..domain.contracts import FrameworkError
from ..domain.science import ParsedDocument, ParsedSpan, ParserIdentity
from ..storage.readonly import open_readonly_sqlite

DOCLING_VERSION = "2.113.0"
_VERIFY_CACHE_LIMIT = 256
_VERIFY_CACHE_LOCK = threading.Lock()
_VERIFIED_RESOURCES_CACHE: OrderedDict[tuple, bool] = OrderedDict()
_VERIFIED_ENV_CACHE: OrderedDict[tuple, bool] = OrderedDict()
_WARM_POOLS_LOCK = threading.Lock()
_WARM_POOLS: dict[tuple, "_WarmDoclingPool"] = {}


def shutdown_warm_parser_pools() -> None:
    """Terminate all resident warm Docling workers cleanly."""
    with _WARM_POOLS_LOCK:
        pools = list(_WARM_POOLS.values())
        _WARM_POOLS.clear()
    for pool in pools:
        pool.close()


atexit.register(shutdown_warm_parser_pools)


class _WarmDoclingWorker:
    """Single resident Docling child bound to one OS file-lock slot."""

    def __init__(
        self,
        *,
        python: Path,
        resources: Path,
        resources_sha256: str,
        identity: dict,
        slot_dir: Path,
        cache_root: Path,
        queue_timeout: float,
    ):
        self.python = python
        self.resources = resources
        self.resources_sha256 = resources_sha256
        self.identity = identity
        self.slot_dir = slot_dir
        self.cache_root = cache_root
        self.queue_timeout = queue_timeout
        self.proc: subprocess.Popen | None = None
        self.work_dir: Path | None = None
        self._stderr_handle = None
        self._ready = False

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None and self._ready

    def start(self, assert_control) -> None:
        self.close()
        self.slot_dir.mkdir(parents=True, exist_ok=True)
        self.work_dir = Path(tempfile.mkdtemp(prefix="docling-warm-", dir=self.cache_root))
        init_cfg = {
            "resources": str(self.resources),
            "manifest_sha256": self.resources_sha256,
            "identity": self.identity,
            "slot": str(self.slot_dir),
            "queue_timeout": self.queue_timeout,
        }
        init_file = self.work_dir / "init.json"
        init_file.write_text(json.dumps(init_cfg), encoding="utf-8")
        environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH") if key in os.environ}
        environment.update({
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HOME": str(self.work_dir / "hf"),
            "USERPROFILE": str(self.work_dir),
            "HOME": str(self.work_dir),
            "TEMP": str(self.work_dir),
            "TMP": str(self.work_dir),
            "PYTHONIOENCODING": "utf-8",
            "OMP_NUM_THREADS": "4",
        })
        self._stderr_handle = (self.work_dir / "stderr.log").open("wb")
        self.proc = subprocess.Popen(
            [str(self.python), "-I", str(Path(__file__).with_name("docling_child.py")), "--worker", str(init_file)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr_handle,
            env=environment,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        msg = self._read_line_with_timeout(
            deadline=time.monotonic() + max(120.0, float(self.queue_timeout)),
            assert_control=assert_control,
            timeout_code="parser_queue_timeout",
            timeout_msg="Warm Docling worker failed to become ready within queue timeout",
        )
        if msg.get("status") != "ready":
            err_code = msg.get("error") or "parse_failed"
            detail = msg.get("detail") or "Warm Docling worker startup failed"
            self.close()
            if err_code == "parser_busy":
                raise FrameworkError("parser_queue_timeout", detail)
            raise FrameworkError("parse_failed", detail)
        self._ready = True

    def _read_line_with_timeout(self, *, deadline: float, assert_control, timeout_code: str, timeout_msg: str) -> dict:
        assert self.proc is not None and self.proc.stdout is not None
        stdout = self.proc.stdout
        while True:
            assert_control()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise FrameworkError(timeout_code, timeout_msg)
            if os.name != "nt":
                ready, _, _ = select.select([stdout], [], [], min(0.2, remaining))
                if not ready:
                    if self.proc.poll() is not None:
                        detail = self._tail_stderr()
                        self.close()
                        raise FrameworkError("parse_failed", f"Docling warm worker exited unexpectedly: {detail}")
                    continue
            line = stdout.readline()
            if not line:
                detail = self._tail_stderr()
                self.close()
                raise FrameworkError("parse_failed", f"Docling warm worker closed stdout unexpectedly: {detail}")
            try:
                return json.loads(line)
            except ValueError as exc:
                self.close()
                raise FrameworkError("parse_failed", f"Invalid warm worker response: {line[:200]}") from exc

    def _tail_stderr(self) -> str:
        if self.work_dir is None:
            return ""
        err_path = self.work_dir / "stderr.log"
        if not err_path.is_file():
            return ""
        try:
            return err_path.read_text(encoding="utf-8", errors="replace")[-1200:]
        except OSError:
            return ""

    def run_job(self, work: Path, *, timeout: float, assert_control) -> dict:
        if not self.is_alive():
            self.start(assert_control)
        assert self.proc is not None and self.proc.stdin is not None
        try:
            self.proc.stdin.write(json.dumps({"work": str(work)}) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            self.close()
            raise FrameworkError("parse_failed", f"Failed to send job to warm Docling worker: {exc}") from exc
        return self._read_line_with_timeout(
            deadline=time.monotonic() + float(timeout),
            assert_control=assert_control,
            timeout_code="parse_timeout",
            timeout_msg="Docling did not complete within the configured time",
        )

    def close(self) -> None:
        self._ready = False
        proc = self.proc
        self.proc = None
        if proc is not None:
            try:
                if proc.stdin and not proc.stdin.closed:
                    try:
                        proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                        proc.stdin.flush()
                    except OSError:
                        pass
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if self._stderr_handle is not None:
            try:
                self._stderr_handle.close()
            except OSError:
                pass
            self._stderr_handle = None
        if self.work_dir is not None:
            shutil.rmtree(self.work_dir, ignore_errors=True)
            self.work_dir = None


class _WarmDoclingPool:
    """Bounded multi-slot pool of resident Docling workers sharing one parser identity."""

    def __init__(
        self,
        *,
        python: Path,
        resources: Path,
        resources_sha256: str,
        identity: dict,
        base_slot: Path,
        cache_root: Path,
        max_slots: int,
        queue_timeout: float,
    ):
        self.max_slots = max(1, int(max_slots))
        self._available: queue.LifoQueue[_WarmDoclingWorker] = queue.LifoQueue(maxsize=self.max_slots)
        self._workers: list[_WarmDoclingWorker] = []
        for idx in range(self.max_slots):
            slot_dir = base_slot if self.max_slots == 1 else (base_slot / f"slot-{idx}")
            worker = _WarmDoclingWorker(
                python=python,
                resources=resources,
                resources_sha256=resources_sha256,
                identity=identity,
                slot_dir=slot_dir,
                cache_root=cache_root,
                queue_timeout=queue_timeout,
            )
            self._workers.append(worker)
            self._available.put(worker)

    @contextmanager
    def checkout(self, *, queue_timeout: float, assert_control):
        deadline = time.monotonic() + float(queue_timeout)
        worker: _WarmDoclingWorker | None = None
        while worker is None:
            assert_control()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FrameworkError("parser_queue_timeout", "The workspace parser queue exceeded its time limit")
            try:
                worker = self._available.get(timeout=min(0.2, remaining))
            except queue.Empty:
                continue
        try:
            yield worker
        finally:
            self._available.put(worker)

    def close(self) -> None:
        for worker in self._workers:
            worker.close()


def _cache_put(cache: OrderedDict[tuple, bool], key: tuple) -> None:
    with _VERIFY_CACHE_LOCK:
        cache[key] = True
        cache.move_to_end(key)
        while len(cache) > _VERIFY_CACHE_LIMIT:
            cache.popitem(last=False)


def _cache_has(cache: OrderedDict[tuple, bool], key: tuple) -> bool:
    with _VERIFY_CACHE_LOCK:
        if key in cache:
            cache.move_to_end(key)
            return True
        return False


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def cancellation_event():
    """Windows venv launchers require cancellation to reach the real child."""
    if os.name != "nt":
        yield None, lambda: None
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    name = "Local\\edara-parser-" + uuid.uuid4().hex
    handle = kernel.CreateEventW(None, True, False, name)
    if not handle:
        raise FrameworkError("parser_environment_invalid", "Cannot create parser cancellation event")
    try:
        yield name, lambda: kernel.SetEvent(handle)
    finally:
        kernel.CloseHandle(handle)


class FixtureParser:
    """Visible synthetic text fixtures; never advertised as actual PDF parsing."""
    def __init__(self, documents):
        self.documents = {_digest(raw): parsed for raw, parsed in documents.items()}
        self.parse_count = 0

    def parse(self, raw):
        self.parse_count += 1
        if _digest(raw) not in self.documents:
            raise FrameworkError("parse_failed", "No explicit parsing fixture for these PDF bytes")
        value = self.documents[_digest(raw)]
        if isinstance(value, ParsedDocument):
            if value.parser.name != "fixture":
                raise FrameworkError("parser_invalid", "Fixture transport cannot claim a real parser identity")
            identity = value.parser.model_copy(update={"config": {**value.parser.config,
                "fixture_sha256": _digest(value.model_dump_json().encode("utf-8"))}})
            return value.model_copy(update={"parser": identity})
        spans, cursor = [], 0
        for page_no, page in enumerate(value.split("\f"), 1):
            for chunk in page.split("\n\n"):
                start = cursor
                cursor += len(chunk)
                if chunk.strip():
                    spans.append(ParsedSpan(key=f"p{page_no}-{len(spans)}", page=page_no,
                        start=start, end=cursor, origin="fixture"))
                cursor += 2
            cursor -= 1  # the page delimiter is one character, not two
        spans = [s.model_copy(update={"context_keys": tuple(x.key for x in spans[max(0, i-1):i+2] if x.key != s.key)})
                 for i, s in enumerate(spans)]
        return ParsedDocument(parser=ParserIdentity(name="fixture", version="paragraphs/v1", config={"text_sha256": _digest(value.encode("utf-8"))},
            resources_sha256=_digest(b"fixture-no-external-resources")), text=value,
            structure={"fixture": True, "pages": len(value.split("\f"))}, spans=tuple(spans))


class DoclingParser:
    """Fixed child entrypoint, bounded local process, no runtime downloads.

    The resource manifest binds both installed package versions and all model
    files. Cached parsed documents bind raw bytes and this entire identity.
    """
    def __init__(
        self,
        python,
        resources,
        workspace,
        resources_sha256,
        timeout=600,
        workspace_lock=None,
        queue_timeout=1800,
        *,
        max_slots: int = 1,
        warm_pool: bool = False,
    ):
        # Resolving a venv executable symlink bypasses its pyvenv.cfg on POSIX.
        self.python = Path(python).absolute()
        self.python.stat()  # Keep the explicit interpreter existence check.
        self.resources = Path(resources).resolve(strict=True)
        self.root = Path(workspace).resolve() / "parser-cache"
        self.root.mkdir(parents=True, exist_ok=True)
        self.slot = Path(workspace_lock or workspace).resolve() / "parser-resource"
        self.slot.mkdir(parents=True, exist_ok=True)
        self.resources_sha256 = resources_sha256
        self.timeout = timeout
        if any(type(value) not in (int,float) or not 0 < value <= 86400 for value in (timeout,queue_timeout)):
            raise FrameworkError('parser_timeout_invalid','Parser and queue timeouts must be positive and at most one day')
        self.queue_timeout = queue_timeout
        if type(max_slots) is not int or not 1 <= max_slots <= 8:
            raise FrameworkError("parser_slots_invalid", "Parser max_slots must be an integer between 1 and 8")
        self.max_slots = max_slots
        self.warm_pool = bool(warm_pool) and os.name != "nt"
        self.identity = ParserIdentity(name="docling", version=DOCLING_VERSION,
            config={"ocr": "rapidocr-onnxruntime", "languages": ["english"], "table_mode": "accurate",
                    "device": "cpu", "threads": 4, "complete_document": True, "generate_parsed_pages": True,
                    "bbox_coordinate_system": "top-left-points", "adapter": "positions/v3",
                    "wrapper_sha256": _digest(Path(__file__).with_name("docling_child.py").read_bytes())}, resources_sha256=resources_sha256)

    def parse(self, raw):
        if _digest(Path(__file__).with_name("docling_child.py").read_bytes()) != self.identity.config["wrapper_sha256"]:
            raise FrameworkError("parser_environment_invalid", "Parser wrapper changed after identity preparation")
        manifest = self.resources / "resource-manifest.json"
        if not manifest.is_file() or _digest(manifest.read_bytes()) != self.resources_sha256:
            raise FrameworkError("parser_resources_invalid", "Resource manifest differs from the configured identity")
        identity = self.identity.model_dump(mode="json")
        key = _digest(raw + json.dumps(identity, sort_keys=True).encode("utf-8"))
        cached = self.root / f"{key}.json"
        if cached.exists():
            try:
                result = ParsedDocument.model_validate_json(cached.read_bytes())
            except (ValueError, ValidationError) as exc:
                raise FrameworkError("parser_cache_invalid", "Cached parse is malformed or corrupt") from exc
            if result.parser != self.identity:
                raise FrameworkError("parser_cache_invalid", "Cached parse has a different parser identity")
            return result
        # A cache hit cannot conceal changed resource bytes or installed packages.
        prepared = json.loads(manifest.read_text(encoding="utf-8"))
        self._verify_resources(prepared)
        self._verify_environment(prepared)
        return self._convert(raw, identity, cached)

    def _verify_resources(self, manifest):
        cache_key = None
        try:
            manifest_digest = _digest(json.dumps(manifest, sort_keys=True).encode("utf-8"))
            cache_key = (str(self.resources), getattr(self, "resources_sha256", None), manifest_digest)
            if _cache_has(_VERIFIED_RESOURCES_CACHE, cache_key):
                return
            if manifest["docling_version"] != DOCLING_VERSION or not manifest["files"]:
                raise ValueError("Manifest version or file set differs")
            for item in manifest["files"]:
                relative = Path(item["path"])
                path = self.resources / relative
                if relative.is_absolute() or ".." in relative.parts or not path.is_file():
                    raise ValueError("Invalid parser resource path")
                for parent in (path, *path.parents):
                    if parent == self.resources.parent:
                        break
                    if parent.is_symlink() or getattr(parent.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                        raise ValueError("Parser resources cannot use links or junctions")
                with path.open("rb") as handle:
                    if hashlib.file_digest(handle, "sha256").hexdigest() != item["sha256"]:
                        raise ValueError("Parser resource contents differ")
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise FrameworkError("parser_resources_invalid", "Prepared parser resources are missing or changed") from exc
        if cache_key is not None:
            _cache_put(_VERIFIED_RESOURCES_CACHE, cache_key)

    def _verify_environment(self, manifest):
        script = "import importlib.metadata as m,json,sys; print(json.dumps({'python':sys.version.split()[0],'packages':{d.metadata['Name'].lower().replace('_','-'):d.version for d in m.distributions()}}))"
        cache_key = None
        try:
            manifest_digest = _digest(json.dumps(manifest, sort_keys=True).encode("utf-8"))
            cache_key = (str(self.python), str(self.resources), getattr(self, "resources_sha256", None),
                         id(subprocess.run), manifest_digest)
            if _cache_has(_VERIFIED_ENV_CACHE, cache_key):
                return
            result = subprocess.run([str(self.python), "-I", "-c", script], capture_output=True, check=True, timeout=30,
                                    creationflags=0x08000000 if os.name == "nt" else 0)
            installed = json.loads(result.stdout)
            if installed != {"python": manifest["python"], "packages": manifest["packages"]}:
                raise ValueError("Parser environment changed")
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            raise FrameworkError("parser_environment_invalid", "Parser environment differs from its locked manifest") from exc
        if cache_key is not None:
            _cache_put(_VERIFIED_ENV_CACHE, cache_key)

    def _wait_for_child(self, process, work):
        """Queue time and parse time are separate; control checks never dispatch."""
        from ..execution.context import current_context_token
        from ..execution.service import RuntimeService
        context = current_context_token()
        conn = None
        if context:
            conn = open_readonly_sqlite(context['database'])
        queued = time.monotonic()
        started = None
        try:
            while True:
                if conn:
                    RuntimeService(conn).assert_dispatch(context['execution_id'],context['owner_token'],context['control_revision'])
                if process.poll() is not None:
                    return
                if started is None and (work/'child.json').exists():
                    started = time.monotonic()
                if started is None and time.monotonic()-queued > self.queue_timeout+5:
                    raise FrameworkError('parser_queue_timeout','The workspace parser queue exceeded its time limit')
                if started is not None and time.monotonic()-started > self.timeout:
                    raise FrameworkError('parse_timeout','Docling did not complete within the configured time')
                try:
                    process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if conn:
                conn.close()

    def _get_warm_pool(self, identity: dict) -> _WarmDoclingPool:
        key = (
            str(self.python),
            str(self.resources),
            self.resources_sha256,
            str(self.slot),
            self.identity.config["wrapper_sha256"],
            self.max_slots,
        )
        with _WARM_POOLS_LOCK:
            pool = _WARM_POOLS.get(key)
            if pool is None:
                pool = _WarmDoclingPool(
                    python=self.python,
                    resources=self.resources,
                    resources_sha256=self.resources_sha256,
                    identity=identity,
                    base_slot=self.slot,
                    cache_root=self.root,
                    max_slots=self.max_slots,
                    queue_timeout=self.queue_timeout,
                )
                _WARM_POOLS[key] = pool
            return pool

    def _convert_warm(self, raw, identity, cached):
        from ..execution.context import current_context_token
        from ..execution.service import RuntimeService

        context = current_context_token()
        conn = open_readonly_sqlite(context["database"]) if context else None

        def _assert_control() -> None:
            if conn is not None and context is not None:
                RuntimeService(conn).assert_dispatch(
                    context["execution_id"],
                    context["owner_token"],
                    context["control_revision"],
                )

        pool = self._get_warm_pool(identity)
        try:
            with tempfile.TemporaryDirectory(prefix="docling-", dir=self.root) as work_str:
                work = Path(work_str)
                (work / "input.pdf").write_bytes(raw)
                request = {
                    "resources": str(self.resources),
                    "manifest_sha256": self.resources_sha256,
                    "identity": identity,
                    "slot": str(self.slot),
                    "parent_pid": os.getpid(),
                    "queue_timeout": self.queue_timeout,
                }
                (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
                with pool.checkout(queue_timeout=self.queue_timeout, assert_control=_assert_control) as worker:
                    try:
                        worker.run_job(work, timeout=self.timeout, assert_control=_assert_control)
                    except BaseException:
                        worker.close()
                        raise
                result_path = work / "result.json"
                if not result_path.exists():
                    raise FrameworkError("parse_failed", "Warm Docling worker completed without result.json")
                result = json.loads(result_path.read_text(encoding="utf-8"))
                if result.get("error") == "parser_busy":
                    raise FrameworkError("parser_queue_timeout", result["detail"])
                if "error" in result:
                    raise FrameworkError(result["error"], result["detail"])
                document = ParsedDocument.model_validate(result)
                if document.parser != self.identity:
                    raise FrameworkError("parser_invalid", "Child parser identity differs")
                data = document.model_dump_json().encode("utf-8")
                temporary = cached.with_suffix(".pending")
                with temporary.open("wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, cached)
                return document
        finally:
            if conn is not None:
                conn.close()

    def _convert(self, raw, identity, cached):
        if self.warm_pool:
            return self._convert_warm(raw, identity, cached)
        with tempfile.TemporaryDirectory(prefix="docling-", dir=self.root) as work, cancellation_event() as (event, cancel):
            work = Path(work)
            (work / "input.pdf").write_bytes(raw)
            request = {"resources": str(self.resources), "manifest_sha256": self.resources_sha256,
                       "identity": identity, "slot": str(self.slot), "parent_pid": os.getpid(), "cancel_event": event,
                       "queue_timeout": self.queue_timeout}
            (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
            environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH") if key in os.environ}
            environment.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "HF_HOME": str(work / "hf"), "USERPROFILE": str(work), "HOME": str(work),
                "TEMP": str(work), "TMP": str(work), "PYTHONIOENCODING": "utf-8", "OMP_NUM_THREADS": "4"})
            try:
                # On POSIX stdin is a parent-lifetime pipe. Windows libraries
                # inspect stdin during native imports, so Windows uses process
                # and cancellation handles and leaves stdin attached to DEVNULL.
                with (work / "stdout.log").open("wb") as stdout, (work / "stderr.log").open("wb") as stderr:
                    with subprocess.Popen([str(self.python), "-I", str(Path(__file__).with_name("docling_child.py")), str(work)],
                        stdin=subprocess.DEVNULL if event else subprocess.PIPE, stdout=stdout, stderr=stderr, env=environment,
                        creationflags=0x08000000 if os.name == "nt" else 0) as process:
                        try:
                            self._wait_for_child(process,work)
                        finally:
                            if process.stdin:
                                process.stdin.close()
                            cancel()
                            try:
                                process.wait(timeout=15)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait()
            except subprocess.TimeoutExpired as exc:
                raise FrameworkError("parse_timeout", "Docling did not complete within the configured time") from exc
            result_path = work / "result.json"
            if not result_path.exists():
                detail = (work / "stderr.log").read_text(encoding="utf-8", errors="replace")[-1200:]
                raise FrameworkError("parse_failed", f"Docling child failed: {detail}")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if result.get("error") == "parser_busy":
                raise FrameworkError('parser_queue_timeout',result['detail'])
            if "error" in result:
                raise FrameworkError(result["error"], result["detail"])
            document = ParsedDocument.model_validate(result)
            if document.parser != self.identity:
                raise FrameworkError("parser_invalid", "Child parser identity differs")
            data = document.model_dump_json().encode("utf-8")
            temporary = cached.with_suffix(".pending")
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, cached)
            return document
