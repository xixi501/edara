from __future__ import annotations

import hashlib
import json
import importlib
import importlib.metadata
import os
import re
import stat
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping
from edara.errors import ArtifactValidationError

DOCLING_PARSER_NAME = "docling"


DOCLING_REQUESTED_VERSION = "2.113.0"


DOCLING_IMPORT = "docling"

PARSER_RESOURCE_FILES = (
    "docling-project--docling-layout-heron/config.json",
    "docling-project--docling-layout-heron/preprocessor_config.json",
    "docling-project--docling-layout-heron/model.safetensors",
    "docling-project--docling-models/model_artifacts/tableformer/accurate/tm_config.json",
    "docling-project--docling-models/model_artifacts/tableformer/accurate/tableformer_accurate.safetensors",
    "RapidOcr/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
    "RapidOcr/onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
    "RapidOcr/onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
)


def verify_parser_resources(root: Path, expected_sha256: str) -> None:
    """Bind the prepared layout, table and OCR bytes before a live run."""
    try:
        data = (root / "resource-manifest.json").read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_sha256:
            raise ValueError("manifest identity differs")
        manifest = json.loads(data)
        entries = manifest["files"]
        if (manifest["docling_version"] != DOCLING_REQUESTED_VERSION
                or len(entries) != len(PARSER_RESOURCE_FILES)
                or {item["path"] for item in entries} != set(PARSER_RESOURCE_FILES)):
            raise ValueError("resource set differs")
        for item in entries:
            path = root / item["path"]
            if any(_path_is_linklike(p) for p in (path, *path.parents)):
                raise ValueError("resource path is a link")
            if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError("resource bytes differ")
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise Stage1DoclingError("Prepared PDF parser resources are missing or differ from their frozen identity.") from error


DOCILING_IMPORT = DOCLING_IMPORT


DEFAULT_SECTIONS = (
    "title",
    "abstract",
    "introduction",
    "method",
    "approach",
    "experiments",
    "conclusion",
)


DEFAULT_MAX_CHARS = 30_000


PARSER_STATUSES = frozenset({"skipped", "succeeded", "unavailable", "failed"})


FALLBACK_STATUSES = frozenset({"not_used", "not_allowed", "used"})


class Stage1DoclingError(ArtifactValidationError):
    """A fail-closed Docling configuration or parse failure."""


class DoclingUnavailableError(Stage1DoclingError):
    """Docling active mode could not produce usable local text."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _path_is_linklike(path: Path) -> bool:
    """Reject symlinks/reparse points anywhere in a local input path."""
    try:
        if path.is_symlink():
            return True
        stat_result = path.lstat()
        return bool(
            getattr(stat_result, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        )
    except FileNotFoundError:
        return False
    except OSError as error:
        raise Stage1DoclingError("Docling input path metadata cannot be inspected.") from error


def _assert_local_pdf(path: Path, anchors_dir: Path | None = None) -> Path:
    """Resolve a PDF and ensure it is a regular, run-local file."""
    candidate = path.expanduser()
    if not candidate.is_absolute():
        candidate = candidate.resolve()
    else:
        candidate = Path(os.path.abspath(os.fspath(candidate)))
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise DoclingUnavailableError("Docling PDF input is unavailable.") from error
    if not resolved.is_file() or _path_is_linklike(candidate):
        raise DoclingUnavailableError("Docling PDF input is not a regular local file.")
    if anchors_dir is not None:
        root = anchors_dir.resolve(strict=True)
        try:
            resolved.relative_to(root)
        except ValueError as error:
            raise Stage1DoclingError(
                "Docling PDF input must remain inside the run anchors directory."
            ) from error
        current = resolved
        while current != root:
            if _path_is_linklike(current):
                raise Stage1DoclingError(
                    "Docling PDF input path cannot contain links or junctions."
                )
            current = current.parent
    return resolved


def _normalise_section(value: str) -> str:
    value = re.sub(r"^[\s\d.)(:-]+", "", value.casefold())
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    aliases = {
        "abstract": "abstract",
        "summary": "abstract",
        "intro": "introduction",
        "introduction": "introduction",
        "method": "method",
        "methods": "method",
        "methodology": "method",
        "approach": "approach",
        "experiments": "experiments",
        "experiment": "experiments",
        "evaluation": "experiments",
        "results": "experiments",
        "conclusion": "conclusion",
        "conclusions": "conclusion",
        "title": "title",
    }
    if value in aliases:
        return aliases[value]
    for key, alias in aliases.items():
        if value.startswith(key + " "):
            return alias
    return value


def select_sections(text: str, sections: Iterable[str]) -> str:
    """Select requested Markdown sections without rewriting source characters.

    Docling normally emits Markdown headings.  For plain text or heading-less
    fixture output the full text is retained; the exact-source Gate still
    validates every atom quote against this returned string.
    """
    if not isinstance(text, str):
        raise Stage1DoclingError("Docling document text must be a string.")
    requested = {_normalise_section(item) for item in sections if isinstance(item, str)}
    requested.discard("")
    if not requested or not text.strip():
        return text
    lines = text.splitlines(keepends=True)
    heading_indices: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        match = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if match:
            heading_indices.append((index, _normalise_section(match.group(1))))
    if not heading_indices:
        return text
    selected: list[str] = []
    for position, (start, heading) in enumerate(heading_indices):
        end = heading_indices[position + 1][0] if position + 1 < len(heading_indices) else len(lines)
        if heading in requested:
            selected.extend(lines[start:end])
    result = "".join(selected)
    # A configured section set must not silently turn a valid document into an
    # empty source.  If no requested heading exists, retain the full export.
    return result if result.strip() else text


def _clip_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars]


def _stage_ascii_native_pdf(candidate: Path, data: bytes) -> tuple[Path, Path | None]:
    """Stage non-ASCII Windows paths for docling-parse's native layer.

    docling-parse 7.9.0 receives UTF-8 paths through a Windows native boundary
    and cannot resolve non-ASCII paths.  The staged file is byte-for-byte
    identical; the manifest continues to bind the original input path/hash.
    """
    try:
        os.fspath(candidate).encode("ascii")
        return candidate, None
    except UnicodeEncodeError:
        pass
    temp_root = Path(tempfile.gettempdir())
    try:
        os.fspath(temp_root).encode("ascii")
    except UnicodeEncodeError as error:
        raise Stage1DoclingError("Docling native staging directory must be ASCII on Windows.") from error
    staging_dir = Path(tempfile.mkdtemp(prefix="edara-docling-", dir=temp_root))
    staged = staging_dir / "input.pdf"
    try:
        staged.write_bytes(data)
    except OSError as error:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise Stage1DoclingError("Docling native PDF staging failed.") from error
    return staged, staging_dir


@dataclass
class DoclingConfig:
    mode: str = "active"
    max_chars: int = DEFAULT_MAX_CHARS
    sections: tuple[str, ...] = DEFAULT_SECTIONS
    allow_fallback: bool = False
    fallback_parser: str | None = None
    explicit: bool = True

    def __post_init__(self) -> None:
        if self.mode != "active":
            raise Stage1DoclingError("Stage 1 requires Docling active mode.")
        if self.allow_fallback or self.fallback_parser is not None:
            raise Stage1DoclingError("Stage 1 parser fallback is not supported.")

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | None) -> "DoclingConfig":
        if not isinstance(config, Mapping):
            raise Stage1DoclingError("Stage 1 configuration must be an object.")
        # Accept either the full application config or a direct docling
        # mapping for small offline callers/tests.
        if "mode" in config and "stage1" not in config:
            config = {"stage1": {"paper_reading": {"docling": config}}}
        stage1 = config.get("stage1", {})
        if stage1 is None:
            stage1 = {}
        if not isinstance(stage1, Mapping):
            raise Stage1DoclingError("stage1 configuration must be an object.")
        reading = stage1.get("paper_reading", {})
        if reading is None:
            reading = {}
        if not isinstance(reading, Mapping):
            raise Stage1DoclingError("stage1.paper_reading must be an object.")
        raw = reading.get("docling")
        if raw is None:
            return cls()
        if not isinstance(raw, Mapping):
            raise Stage1DoclingError("stage1.paper_reading.docling must be an object.")
        mode = raw.get("mode", "active")
        if mode != "active":
            raise Stage1DoclingError("Stage 1 requires Docling active mode.")
        max_chars = raw.get("max_chars", DEFAULT_MAX_CHARS)
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 1 <= max_chars <= 1_000_000:
            raise Stage1DoclingError("Docling max_chars is invalid.")
        sections_value = raw.get("sections", list(DEFAULT_SECTIONS))
        if not isinstance(sections_value, list) or not sections_value or any(
            not isinstance(item, str) or not item.strip() for item in sections_value
        ):
            raise Stage1DoclingError("Docling sections must be a non-empty string list.")
        sections = tuple(dict.fromkeys(item.strip().casefold() for item in sections_value))
        if "allow_fallback" in raw or "fallback" in raw or "fallback_parser" in raw:
            raise Stage1DoclingError("Stage 1 parser fallback is not supported.")
        return cls(
            mode=mode,
            max_chars=max_chars,
            sections=sections,
            explicit=True,
        )

    from_mapping = from_config

    def to_payload(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "max_chars": self.max_chars,
            "sections": list(self.sections),
            "allow_fallback": self.allow_fallback,
            "fallback_parser": self.fallback_parser,
        }


@dataclass
class DoclingParseResult:
    input_path: str
    input_sha256: str = ""
    parser: str = DOCLING_PARSER_NAME
    parser_version: str = ""
    requested_parser_version: str = DOCLING_REQUESTED_VERSION
    status: str = "unavailable"
    sections: tuple[str, ...] = DEFAULT_SECTIONS
    max_chars: int = DEFAULT_MAX_CHARS
    actual_chars: int = 0
    text: str = ""
    error: str | None = None
    fallback_status: str = "not_used"
    fallback_parser: str | None = None
    fallback_reason: str | None = None
    source_text_sha256: str = ""
    source_evidence_sha256: str = ""
    document_text_sha256: str = ""
    _raw_document_chars: int = field(default=0, repr=False)

    def __post_init__(self) -> None:
        if self.status not in PARSER_STATUSES:
            raise Stage1DoclingError("Invalid Docling parser status.")
        if self.fallback_status not in FALLBACK_STATUSES:
            raise Stage1DoclingError("Invalid Docling fallback status.")
        if not self.source_text_sha256 and self.text:
            self.source_text_sha256 = _sha256_text(self.text)
        if not self.source_evidence_sha256 and self.text:
            self.source_evidence_sha256 = self.source_text_sha256
        if not self.actual_chars:
            self.actual_chars = len(self.text)

    @property
    def usable(self) -> bool:
        return self.status == "succeeded" and bool(self.text)

    def to_manifest_entry(self) -> dict[str, Any]:
        return {
            "actual_chars": self.actual_chars,
            "document_text_sha256": self.document_text_sha256,
            "error": self.error,
            "fallback_parser": self.fallback_parser,
            "fallback_reason": self.fallback_reason,
            "fallback_status": self.fallback_status,
            "input_path": self.input_path,
            "input_pdf_sha256": self.input_sha256,
            "max_chars": self.max_chars,
            "parser": self.parser,
            "parser_status": self.status,
            "parser_version": self.parser_version,
            "requested_parser_version": self.requested_parser_version,
            "sections": list(self.sections),
            "source_evidence_sha256": self.source_evidence_sha256,
            "source_text_sha256": self.source_text_sha256,
        }


def _docling_version(module: Any) -> str:
    version = getattr(module, "__version__", None)
    if isinstance(version, str) and version.strip():
        return version.strip()
    try:
        return importlib.metadata.version(DOCILING_IMPORT)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
    except Exception:
        return "unknown"


def _import_converter() -> tuple[Any | None, str, str | None]:
    try:
        module = importlib.import_module(DOCILING_IMPORT)
        converter_module = importlib.import_module("docling.document_converter")
        converter = getattr(converter_module, "DocumentConverter")
    except ModuleNotFoundError:
        return None, "", "dependency_missing"
    except (ImportError, AttributeError):
        return None, "", "dependency_invalid"
    except Exception:
        return None, "", "dependency_import_failed"
    version = _docling_version(module)
    if version != DOCLING_REQUESTED_VERSION:
        return None, version, "dependency_version_mismatch"
    resource = os.environ.get("EDARA_DOCLING_ARTIFACTS_PATH", "")
    if not resource or not Path(resource).is_absolute() or not Path(resource).is_dir():
        return None, version, "resources_missing"
    if any(not (Path(resource) / name).is_file() for name in PARSER_RESOURCE_FILES):
        return None, version, "resources_missing"
    # Docling uses explicit local artifacts instead of its download path.
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.datamodel.accelerator_options import AcceleratorOptions
    options = PdfPipelineOptions(artifacts_path=Path(resource), enable_remote_services=False,
        ocr_options=RapidOcrOptions(backend="onnxruntime"),
        accelerator_options=AcceleratorOptions(device="cpu", num_threads=4),
        ocr_batch_size=1, layout_batch_size=1, table_batch_size=1, queue_max_size=2)
    return lambda: converter(format_options={
        InputFormat.PDF: converter_module.PdfFormatOption(pipeline_options=options)
    }), version, None


def _export_document(converted: Any) -> str:
    document = getattr(converted, "document", converted)
    for method_name in ("export_to_markdown", "export_to_text", "to_markdown", "to_text"):
        method = getattr(document, method_name, None)
        if callable(method):
            result = method()
            if isinstance(result, str):
                return result
    for attr_name in ("markdown", "text", "content"):
        result = getattr(document, attr_name, None)
        if isinstance(result, str):
            return result
    if isinstance(document, str):
        return document
    raise Stage1DoclingError("Docling document has no supported text export.")


def _display_path(path: Path, run_dir: Path | None = None) -> str:
    if run_dir is not None:
        try:
            return path.resolve().relative_to(run_dir.resolve()).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def parse_local_pdf(
    path: Path,
    config: DoclingConfig | Mapping[str, Any] | None = None,
    *,
    run_dir: Path | None = None,
) -> DoclingParseResult:
    """Parse one local PDF with Docling, never fetching missing resources."""
    cfg = config if isinstance(config, DoclingConfig) else DoclingConfig.from_config(config or {})
    display = _display_path(Path(path), run_dir)
    try:
        candidate = _assert_local_pdf(Path(path))
    except DoclingUnavailableError as error:
        return DoclingParseResult(
            input_path=display,
            status="unavailable",
            sections=cfg.sections,
            max_chars=cfg.max_chars,
            error="input_unavailable",
        )
    try:
        data = candidate.read_bytes()
    except OSError:
        return DoclingParseResult(
            input_path=display,
            status="failed",
            sections=cfg.sections,
            max_chars=cfg.max_chars,
            error="input_read_failed",
        )
    input_sha = _sha256_bytes(data)
    if not data:
        return DoclingParseResult(
            input_path=display,
            input_sha256=input_sha,
            status="failed",
            sections=cfg.sections,
            max_chars=cfg.max_chars,
            error="empty_pdf",
        )
    converter, version, import_error = _import_converter()
    if converter is None:
        return DoclingParseResult(
            input_path=display,
            input_sha256=input_sha,
            parser_version=version,
            status="unavailable",
            sections=cfg.sections,
            max_chars=cfg.max_chars,
            error=import_error or "dependency_missing",
        )
    native_path, staging_dir = _stage_ascii_native_pdf(candidate, data)
    try:
        converted = converter().convert(str(native_path))
        conversion_status = getattr(converted, "status", None)
        if getattr(conversion_status, "value", conversion_status) != "success":
            return DoclingParseResult(
                input_path=display, input_sha256=input_sha, parser_version=version,
                status="failed", sections=cfg.sections, max_chars=cfg.max_chars,
                error="conversion_incomplete",
            )
        raw_text = _export_document(converted)
    except Exception as error:
        return DoclingParseResult(
            input_path=display,
            input_sha256=input_sha,
            parser_version=version,
            status="failed",
            sections=cfg.sections,
            max_chars=cfg.max_chars,
            error=f"parse_failed:{type(error).__name__}",
        )
    finally:
        if staging_dir is not None:
            shutil.rmtree(staging_dir, ignore_errors=True)
    if not raw_text.strip():
        return DoclingParseResult(
            input_path=display,
            input_sha256=input_sha,
            parser_version=version,
            status="failed",
            sections=cfg.sections,
            max_chars=cfg.max_chars,
            error="empty_document",
        )
    selected = select_sections(raw_text, cfg.sections)
    text = _clip_text(selected, cfg.max_chars)
    if not text.strip():
        return DoclingParseResult(
            input_path=display,
            input_sha256=input_sha,
            parser_version=version,
            status="failed",
            sections=cfg.sections,
            max_chars=cfg.max_chars,
            error="empty_selected_sections",
            document_text_sha256=_sha256_text(raw_text),
            _raw_document_chars=len(raw_text),
        )
    return DoclingParseResult(
        input_path=display,
        input_sha256=input_sha,
        parser_version=version,
        status="succeeded",
        sections=cfg.sections,
        max_chars=cfg.max_chars,
        actual_chars=len(text),
        text=text,
        source_text_sha256=_sha256_text(text),
        source_evidence_sha256=_sha256_text(text),
        document_text_sha256=_sha256_text(raw_text),
        _raw_document_chars=len(raw_text),
    )
