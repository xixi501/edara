"""Fast pre-parse PDF size and page-count guard (zero mutation to docling_child.py)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from ..domain.contracts import FrameworkError

DEFAULT_SCOUT_PDF_MAX_BYTES = 25 * 1024 * 1024
DEFAULT_SCOUT_PDF_MAX_PAGES = 55

# Fast regexes for uncompressed PDF page trees.
_PAGE_LEAF_RE = re.compile(rb"/Type\s*/Page(?![a-zA-Z0-9_])")
_PAGES_COUNT_RE = re.compile(rb"/Type\s*/Pages\b.{0,400}?/Count\s+(\d+)", re.S)
_OBJSTM_RE = re.compile(rb"/Type\s*/ObjStm\b")
_ENCRYPT_RE = re.compile(rb"/Encrypt\b")


def estimate_pdf_pages_pure_python(raw: bytes) -> int | None:
    """Estimate PDF page count in <5ms without external libraries.

    Returns None when compressed object streams (/ObjStm) or encryption prevent a
    confident structural count so callers can fall back to pypdfium2 if configured.
    """
    if not raw or not raw.startswith(b"%PDF-"):
        return None
    if _ENCRYPT_RE.search(raw[:4096]) or _ENCRYPT_RE.search(raw[-8192:]):
        return None
    counts = [int(m.group(1)) for m in _PAGES_COUNT_RE.finditer(raw)]
    if counts:
        return max(counts)
    if _OBJSTM_RE.search(raw):
        return None
    leaves = len(_PAGE_LEAF_RE.findall(raw))
    return leaves if leaves > 0 else None


def count_pdf_pages_with_pypdfium(path: Path, parser_python: str | Path) -> int | None:
    """Count pages via pypdfium2 in the isolated parser interpreter (<80ms, no OCR)."""
    interpreter = Path(parser_python).absolute()
    if not interpreter.is_file():
        return None
    code = (
        "import json, sys, pypdfium2 as pdfium\n"
        "with pdfium.PdfDocument(sys.argv[1]) as doc:\n"
        "    print(json.dumps({'pages': len(doc)}))\n"
    )
    try:
        proc = subprocess.run(
            [str(interpreter), "-I", "-c", code, str(Path(path).resolve())],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
            env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP") if k in os.environ},
        )
        data = json.loads(proc.stdout)
        pages = int(data.get("pages", 0))
        return pages if pages > 0 else None
    except Exception:
        return None


def count_pdf_pages(path: str | Path, *, parser_python: str | Path | None = None) -> int | None:
    """Return PDF page count using fast pure-Python scan, falling back to pypdfium2 when available."""
    pdf_path = Path(path)
    if not pdf_path.is_file():
        return None
    try:
        raw = pdf_path.read_bytes()
    except OSError:
        return None
    estimated = estimate_pdf_pages_pure_python(raw)
    if estimated is not None:
        return estimated
    if parser_python:
        return count_pdf_pages_with_pypdfium(pdf_path, parser_python)
    return None


def screen_pdf_limits(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_SCOUT_PDF_MAX_BYTES,
    max_pages: int = DEFAULT_SCOUT_PDF_MAX_PAGES,
    parser_python: str | Path | None = None,
) -> dict[str, Any]:
    """Enforce pre-Docling byte size and page-count guards for scout-discovered PDFs."""
    pdf_path = Path(path)
    if not pdf_path.is_file():
        raise FrameworkError("document_missing", "Admission document does not exist")
    size_bytes = pdf_path.stat().st_size
    if max_bytes > 0 and size_bytes > max_bytes:
        raise FrameworkError(
            "pdf_too_large",
            f"PDF size ({size_bytes} bytes) exceeds scout limit ({max_bytes} bytes)",
        )
    pages: int | None = None
    if pdf_path.suffix.casefold() == ".pdf" and max_pages > 0:
        pages = count_pdf_pages(pdf_path, parser_python=parser_python)
        if pages is not None and pages > max_pages:
            raise FrameworkError(
                "pdf_page_limit_exceeded",
                f"PDF page count ({pages}) exceeds scout limit ({max_pages} pages); skipping oversized document",
            )
    return {"size_bytes": size_bytes, "pages": pages}
