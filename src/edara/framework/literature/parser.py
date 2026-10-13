"""Complete immutable parsing with an explicit isolated Docling installation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import stat
import tempfile
import time

from ..domain.contracts import FrameworkError
from ..domain.science import ParsedDocument, ParsedSpan, ParserIdentity
from ..domain.workspace import AdmissionWait
from ..runtime.ownership import own_run

DOCLING_VERSION = "2.113.0"


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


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
            return value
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
        return ParsedDocument(parser=ParserIdentity(name="fixture", version="paragraphs/v1", config={},
            resources_sha256=_digest(b"fixture-no-external-resources")), text=value,
            structure={"fixture": True, "pages": len(value.split("\f"))}, spans=tuple(spans))


class DoclingParser:
    """Fixed child entrypoint, bounded local process, no runtime downloads.

    The resource manifest binds both installed package versions and all model
    files. Cached parsed documents bind raw bytes and this entire identity.
    """
    def __init__(self, python, resources, workspace, resources_sha256, timeout=600):
        self.python = Path(python).resolve(strict=True)
        self.resources = Path(resources).resolve(strict=True)
        self.root = Path(workspace).resolve() / "parser-cache"
        self.root.mkdir(parents=True, exist_ok=True)
        self.resources_sha256 = resources_sha256
        self.timeout = timeout
        self.identity = ParserIdentity(name="docling", version=DOCLING_VERSION,
            config={"ocr": "rapidocr-onnxruntime", "languages": ["english"], "table_mode": "accurate",
                    "device": "cpu", "threads": 4, "complete_document": True, "generate_parsed_pages": True,
                    "adapter": "positions/v1"}, resources_sha256=resources_sha256)

    def parse(self, raw):
        manifest = self.resources / "resource-manifest.json"
        if not manifest.is_file() or _digest(manifest.read_bytes()) != self.resources_sha256:
            raise FrameworkError("parser_resources_invalid", "Resource manifest differs from the configured identity")
        identity = self.identity.model_dump(mode="json")
        key = _digest(raw + json.dumps(identity, sort_keys=True).encode("utf-8"))
        cached = self.root / f"{key}.json"
        # A cache hit cannot conceal changed resource bytes or installed packages.
        prepared = json.loads(manifest.read_text(encoding="utf-8"))
        self._verify_resources(prepared)
        self._verify_environment(prepared)
        if cached.exists():
            result = ParsedDocument.model_validate_json(cached.read_bytes())
            if result.parser != self.identity:
                raise FrameworkError("parser_cache_invalid", "Cached parse has a different parser identity")
            return result
        try:
            with own_run(self.root):
                if cached.exists():
                    return ParsedDocument.model_validate_json(cached.read_bytes())
                return self._convert(raw, identity, cached)
        except FrameworkError as exc:
            if exc.code == "run_owned":
                raise AdmissionWait("The workspace parser slot is occupied", time.time() + 1) from exc
            raise

    def _verify_resources(self, manifest):
        try:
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

    def _verify_environment(self, manifest):
        script = "import importlib.metadata as m,json,sys; print(json.dumps({'python':sys.version.split()[0],'packages':{d.metadata['Name'].lower().replace('_','-'):d.version for d in m.distributions()}}))"
        try:
            result = subprocess.run([str(self.python), "-I", "-c", script], capture_output=True, check=True, timeout=30,
                                    creationflags=0x08000000 if os.name == "nt" else 0)
            installed = json.loads(result.stdout)
            if installed != {"python": manifest["python"], "packages": manifest["packages"]}:
                raise ValueError("Parser environment changed")
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            raise FrameworkError("parser_environment_invalid", "Parser environment differs from its locked manifest") from exc

    def _convert(self, raw, identity, cached):
        with tempfile.TemporaryDirectory(prefix="docling-", dir=self.root) as work:
            work = Path(work)
            (work / "input.pdf").write_bytes(raw)
            request = {"resources": str(self.resources), "manifest_sha256": self.resources_sha256,
                       "identity": identity}
            (work / "request.json").write_text(json.dumps(request), encoding="utf-8")
            environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH") if key in os.environ}
            environment.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "HF_HOME": str(work / "hf"), "USERPROFILE": str(work), "HOME": str(work),
                "TEMP": str(work), "TMP": str(work), "PYTHONIOENCODING": "utf-8", "OMP_NUM_THREADS": "4"})
            try:
                process = subprocess.run([str(self.python), "-I", str(Path(__file__).with_name("docling_child.py")), str(work)],
                    capture_output=True, timeout=self.timeout, env=environment, creationflags=0x08000000 if os.name == "nt" else 0)
            except subprocess.TimeoutExpired as exc:
                raise FrameworkError("parse_timeout", "Docling did not complete within the configured time") from exc
            result_path = work / "result.json"
            if not result_path.exists():
                detail = process.stderr.decode("utf-8", errors="replace")[-1200:]
                raise FrameworkError("parse_failed", f"Docling child failed: {detail}")
            result = json.loads(result_path.read_text(encoding="utf-8"))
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
