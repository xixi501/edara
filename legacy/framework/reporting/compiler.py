"""Pinned local Tectonic compilation; no download, shell, or scientific retry."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile
from xml.sax.saxutils import escape as escape_xml

from edara.artifacts import atomic_write_bytes
from ..domain.contracts import FrameworkError
from ..runtime.ownership import own_run
from ..storage.blobs import canonical, check_root

SCHEMA = "edara.report-compiler-environment/v1"
SOURCE_NAMES = frozenset({"report.tex", "references.bib", "report.md", "claim-evidence.json"})
FONT_NAMES = frozenset({"fonts/NotoSerifCJKsc-Regular.otf", "fonts/NotoSerifCJKsc-Bold.otf"})
_SYSTEM_ENV = frozenset({"SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "SYSTEMDRIVE",
                         "OS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "NUMBER_OF_PROCESSORS"})


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise FrameworkError("compiler_path", "Compiler resources need portable relative paths")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"..", "."} for part in value.split("/")):
        raise FrameworkError("compiler_path", "Compiler resource path escapes its root")
    return value


def environment_fingerprint(receipt: dict) -> str:
    # The optional execution location does not change the pinned resource
    # identity or invalidate an already archived compilation receipt.
    return hashlib.sha256(canonical({k: v for k, v in receipt.items()
                                    if k not in {"environment_sha256", "temp_root"}})).hexdigest()


def _file(root, record):
    path = check_root(root / _relative(record["path"]))
    if (not isinstance(record.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
            or type(record.get("size_bytes")) is not int or record["size_bytes"] < 0
            or not path.is_file() or path.stat().st_size != record["size_bytes"]
            or _digest(path) != record["sha256"]):
        raise FrameworkError("compiler_environment", "Pinned compiler resource is absent or changed")
    return path


def check_compiler_environment(receipt: dict) -> dict:
    try:
        if receipt.get("schema_version") != SCHEMA or receipt["compiler"]["version"] != "0.17.0":
            raise FrameworkError("compiler_environment", "Only the prepared Tectonic 0.17.0 environment is supported")
        fingerprint = environment_fingerprint(receipt)
        if receipt.get("environment_sha256") != fingerprint:
            raise FrameworkError("compiler_environment", "Compiler environment receipt fingerprint differs")
        if not Path(receipt["root"]).is_absolute():
            raise FrameworkError("compiler_environment", "The prepared resource root must be explicit and absolute")
        root = check_root(Path(receipt["root"]))
        _file(root, receipt["compiler"])
        bundle = _file(root, receipt["bundle"])
        if bundle.suffix.lower() != ".zip":
            raise FrameworkError("compiler_environment", "Runtime requires a pinned local ZIP bundle")
        records = receipt["bundle"]["files"]
        expected = {_relative(item["path"]): item for item in records}
        if len(expected) != len(records) or "SHA256SUM" not in expected:
            raise FrameworkError("compiler_environment", "Offline bundle manifest is incomplete")
        with zipfile.ZipFile(bundle) as archive:
            if len(archive.namelist()) != len(expected) or set(archive.namelist()) != set(expected):
                raise FrameworkError("compiler_environment", "Offline bundle members differ from the manifest")
            for name, record in expected.items():
                raw = archive.read(name)
                if len(raw) != record["size_bytes"] or hashlib.sha256(raw).hexdigest() != record["sha256"]:
                    raise FrameworkError("compiler_environment", "An offline bundle member differs")
        fonts = receipt["fonts"]
        if len(fonts) != len(FONT_NAMES) or {_relative(font["stage_path"]) for font in fonts} != FONT_NAMES:
            raise FrameworkError("compiler_environment", "The pinned bilingual template requires both CJK font faces")
        for record in (*fonts, *receipt["licenses"]):
            _file(root, record)
        limits = receipt["limits"]
        if (type(limits["timeout_seconds"]) is not int or not 0 < limits["timeout_seconds"] <= 180
                or type(limits["max_output_bytes"]) is not int or not 0 < limits["max_output_bytes"] <= 16777216):
            raise FrameworkError("compiler_environment", "Compiler limits exceed the supported bound")
        return json.loads(canonical(receipt))
    except (KeyError, TypeError, ValueError, OSError, zipfile.BadZipFile) as error:
        raise FrameworkError("compiler_environment", "Invalid or unavailable compiler resource receipt") from error


def _write_exact(path, raw):
    path = check_root(path)
    if path.exists():
        if path.read_bytes() != raw:
            raise FrameworkError("compile_identity", "An existing compilation file has different content")
    else:
        atomic_write_bytes(path, raw)


def _saved_result(work, receipt, input_hash, environment_hash):
    if receipt["input_sha256"] != input_hash or receipt["environment_sha256"] != environment_hash:
        raise FrameworkError("compile_identity", "A completed compilation belongs to different inputs")
    files = {item["name"]: _file(work, item).read_bytes() for item in receipt["files"]}
    return {"status": receipt["status"], "files": files, "diagnostic": receipt["diagnostic"],
            "input_sha256": input_hash, "environment_sha256": environment_hash}


def _input_fingerprint(source_files):
    if (not {"report.tex", "references.bib"} <= source_files.keys() or not source_files.keys() <= SOURCE_NAMES
            or any(not isinstance(raw, bytes) for raw in source_files.values())):
        raise FrameworkError("compile_input", "Compilation requires the renderer's named source files")
    return hashlib.sha256(canonical({name: {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}
                                     for name, raw in source_files.items()})).hexdigest()


def compile_report(source_files: dict[str, bytes], environment: dict, work_dir: Path) -> dict:
    """Keep original receipts while running path-sensitive Tectonic in a short directory."""
    input_hash = _input_fingerprint(source_files)
    environment_hash = environment_fingerprint(environment)
    work = Path(os.path.abspath(work_dir))
    if not environment.get("temp_root") and not (os.name == "nt" and len(str(work)) > 160):
        return _compile_in_place(source_files, environment, work)
    failure = {"status": "failed", "files": {}, "diagnostic": None,
               "input_sha256": input_hash, "environment_sha256": environment_hash}
    try:
        environment = check_compiler_environment(environment)
        work = check_root(work)
        request = {"input_sha256": input_hash, "environment_sha256": environment_hash}
        marker, saved = work / "compile-request.json", work / "compile-result.json"
        if work.exists() and any(work.iterdir()) and not marker.exists():
            raise FrameworkError("compile_identity", "Compiler destination contains unowned files")
        _write_exact(marker, canonical(request))
        if saved.exists():
            return _saved_result(work, json.loads(saved.read_bytes()), input_hash, environment_hash)
        temporary_root = Path(environment.get("temp_root", str(Path(environment["root"]) / "tmp")))
        if not temporary_root.is_absolute():
            raise FrameworkError("compiler_path", "Compiler temp_root must be explicit and absolute")
        owner = {**request, "work_dir": str(work)}
        identity = hashlib.sha256(canonical(owner)).hexdigest()[:24]
        scratch = check_root(temporary_root / ("c-" + identity))
        if os.name == "nt" and len(str(scratch)) > 140:
            raise FrameworkError("compiler_path", "Choose a shorter compiler temp_root for Windows format-cache filenames")
        scratch.mkdir(parents=True, exist_ok=True)
        with own_run(scratch):
            scratch_owner = scratch / "compile-owner.json"
            if not scratch_owner.exists() and any(path.name != "owner.lock" for path in scratch.iterdir()):
                raise FrameworkError("compile_identity", "Compiler scratch directory contains unowned files")
            _write_exact(scratch_owner, canonical(owner))
            _write_exact(scratch / "compile-request.json", canonical(request))
            # The short directory has its own durable result receipt. A process
            # exiting during archive can reuse it without launching Tectonic.
            compiled = _compile_in_place(source_files, environment, scratch)
            files = []
            for name, raw in source_files.items():
                _write_exact(work / "source" / name, raw)
            for name, raw in sorted(compiled["files"].items()):
                destination = work / "output" / name
                _write_exact(destination, raw)
                files.append({"name": name, "path": destination.relative_to(work).as_posix(),
                              "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)})
            execution_receipt = scratch / "compile-result.json"
            command = json.loads(execution_receipt.read_bytes()).get("command", []) if execution_receipt.exists() else []
            receipt = {**request, "status": compiled["status"], "diagnostic": compiled["diagnostic"],
                       "files": files, "command": command, "execution_workspace": str(scratch)}
            _write_exact(saved, canonical(receipt))
        return _saved_result(work, receipt, input_hash, environment_hash)
    except (FrameworkError, OSError, KeyError, ValueError, TypeError) as error:
        failure["diagnostic"] = str(error)
        return failure


def _compile_in_place(source_files: dict[str, bytes], environment: dict, work_dir: Path) -> dict:
    input_hash = _input_fingerprint(source_files)
    environment_hash = environment_fingerprint(environment)
    failure = {"status": "failed", "files": {}, "diagnostic": None,
               "input_sha256": input_hash, "environment_sha256": environment_hash}
    try:
        environment = check_compiler_environment(environment)
        work = check_root(Path(work_dir))
        request = {"input_sha256": input_hash, "environment_sha256": environment_hash}
        marker = work / "compile-request.json"
        if work.exists() and any(work.iterdir()) and not marker.exists():
            raise FrameworkError("compile_identity", "Compiler destination contains unowned files")
        _write_exact(marker, canonical(request))
        saved = work / "compile-result.json"
        if saved.exists():
            return _saved_result(work, json.loads(saved.read_bytes()), input_hash, environment_hash)
        source = work / "source"
        output = work / "output"
        temporary = work / "tmp"
        for directory in (source, output, temporary):
            check_root(directory).mkdir(parents=True, exist_ok=True)
        for name, raw in source_files.items():
            _write_exact(source / name, raw)
        resources = Path(environment["root"])
        for font in environment["fonts"]:
            _write_exact(source / font["stage_path"], (resources / font["path"]).read_bytes())
        cache = work / "cache"
        fontconfig = work / "fontconfig.conf"
        _write_exact(fontconfig, ("<?xml version=\"1.0\"?>\n<fontconfig><dir>" +
            escape_xml((source / "fonts").as_posix()) + "</dir><cachedir>" +
            escape_xml((cache / "fontconfig").as_posix()) + "</cachedir></fontconfig>\n").encode("utf-8"))
        process_env = {name: value for name, value in os.environ.items() if name.upper() in _SYSTEM_ENV}
        process_env.update(TECTONIC_CACHE_DIR=str(cache), XDG_CACHE_HOME=str(cache), SOURCE_DATE_EPOCH="1704067200",
                           TECTONIC_UNTRUSTED_MODE="1")
        process_env.update(FONTCONFIG_FILE=str(fontconfig), FONTCONFIG_PATH=str(work))
        process_env.update({name: str(temporary) for name in ("TEMP", "TMP", "TMPDIR")})
        command = [str(resources / environment["compiler"]["path"]), "-X", "compile",
                   "--bundle", (resources / environment["bundle"]["path"]).as_uri(),
                   "--only-cached", "--untrusted", "--keep-logs", "--outdir", str(output), str(source / "report.tex")]
        diagnostic, status = None, "failed"
        stdout, stderr = work / "compile.stdout.log", work / "compile.stderr.log"
        try:
            with stdout.open("wb") as out, stderr.open("wb") as err:
                completed = subprocess.run(command, cwd=source, env=process_env, stdout=out, stderr=err,
                                           timeout=environment["limits"]["timeout_seconds"], check=False)
            pdf = output / "report.pdf"
            if completed.returncode != 0:
                diagnostic = "Tectonic exited with code " + str(completed.returncode)
            elif not pdf.is_file():
                diagnostic = "Tectonic did not produce a PDF"
            else:
                with pdf.open("rb") as handle:
                    header = handle.read(5)
                if header == b"%PDF-":
                    status = "succeeded"
                else:
                    diagnostic = "Tectonic did not produce a PDF"
        except (OSError, subprocess.SubprocessError) as error:
            diagnostic = "Compiler execution failed: " + type(error).__name__
        candidates = {"compile.stdout.log": stdout, "compile.stderr.log": stderr,
                      "report.log": output / "report.log"}
        if status == "succeeded":
            candidates["report.pdf"] = output / "report.pdf"
        available = {name: check_root(path) for name, path in candidates.items() if path.is_file()}
        if sum(path.stat().st_size for path in available.values()) > environment["limits"]["max_output_bytes"]:
            status, diagnostic, available = "failed", "Compiler outputs exceed the collection bound", {}
        files = [{"name": name, "path": path.relative_to(work).as_posix(), "sha256": _digest(path),
                  "size_bytes": path.stat().st_size} for name, path in sorted(available.items())]
        receipt = {**request, "status": status, "diagnostic": diagnostic, "files": files, "command": command}
        _write_exact(saved, canonical(receipt))
        return _saved_result(work, receipt, input_hash, environment_hash)
    except (FrameworkError, OSError, KeyError, ValueError, TypeError) as error:
        failure["diagnostic"] = str(error)
        return failure
