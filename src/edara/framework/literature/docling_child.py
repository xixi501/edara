"""Fixed standalone child executed only by DoclingParser in its isolated env."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import socket
import sys
import threading
from contextlib import contextmanager


def deny_network(*args, **kwargs):
    raise RuntimeError("Network is disabled during document parsing")


class ParserBusy(Exception):
    pass


def verify_wrapper(identity):
    if identity["config"].get("wrapper_sha256") != hashlib.sha256(Path(__file__).read_bytes()).hexdigest():
        raise ValueError("Parser wrapper identity changed")


def _bounds(value, size, *, rectangle=False):
    """Normalize a recorded box without guessing its coordinate origin."""
    width, height = size["width"], size["height"]
    xs = [value[f"r_x{i}"] for i in range(4)] if rectangle else [value["l"], value["r"]]
    ys = [value[f"r_y{i}"] for i in range(4)] if rectangle else [value["t"], value["b"]]
    if any(type(n) not in (int, float) or not math.isfinite(n) for n in [width, height, *xs, *ys]):
        return None
    if width <= 0 or height <= 0 or value["coord_origin"] not in {"TOPLEFT", "BOTTOMLEFT"}:
        return None
    if value["coord_origin"] == "BOTTOMLEFT":
        ys = [height - y for y in ys]
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    if not (0 <= left < right <= width and 0 <= top < bottom <= height):
        return None
    return left, top, right, bottom


def _digital_text(text, provenance, pages, page_cells):
    """Prove every non-whitespace character using located digital cells only."""
    cursor, used = 0, set()
    try:
        for prov in sorted(provenance, key=lambda item: item["charspan"]):
            start, end = prov["charspan"]
            if (type(start) is not int or type(end) is not int or not cursor <= start < end <= len(text)
                    or text[cursor:start].strip()):
                return False
            page = str(prov["page_no"])
            size = pages[page]["size"]
            box = _bounds(prov["bbox"], size)
            if box is None:
                return False
            selected = []
            for index, cell in enumerate(page_cells[page]):
                bounds = _bounds(cell["rect"], size, rectangle=True)
                if bounds is None:
                    return False  # An unlocated cell cannot be excluded from this span.
                if min(box[2], bounds[2]) <= max(box[0], bounds[0]) or min(box[3], bounds[3]) <= max(box[1], bounds[1]):
                    continue
                # A point-sized tolerance accommodates floating-point box export,
                # not partial-cell selection or OCR confidence thresholds.
                epsilon = 1e-6
                confidence = cell["confidence"]
                if (cell["from_ocr"] is not False or type(confidence) not in (int, float)
                        or not math.isfinite(confidence) or confidence != 1
                        or any(bounds[i] < box[i] - epsilon for i in (0, 1))
                        or any(bounds[i] > box[i] + epsilon for i in (2, 3))
                        or (page, index) in used):
                    return False
                selected.append(cell["text"])
                used.add((page, index))
            if not selected or " ".join(" ".join(selected).split()) != " ".join(text[start:end].split()):
                return False
            cursor = end
        return bool(provenance) and not text[cursor:].strip()
    except (KeyError, TypeError, ValueError):
        return False  # Missing provenance is not evidence of a digital source.


def span_origin(text, provenance, pages, page_cells, *, kind):
    """Retain page-level outcomes; only refine proved uncertain text spans."""
    origins = set()
    for page in {str(prov["page_no"]) for prov in provenance}:
        flags = {cell.get("from_ocr") for cell in page_cells.get(page, ())}
        origins.add("digital" if flags == {False} else "ocr" if flags == {True} else "mixed")
    origin = next(iter(origins)) if len(origins) == 1 else "mixed"
    if origin != "digital" and kind != "table" and _digital_text(text, provenance, pages, page_cells):
        return "digital"
    return origin


@contextmanager
def parser_slot(directory):
    """The child owns the slot until its own process exits, including orphans."""
    with (directory / "owner.lock").open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ParserBusy("Another Docling child owns the workspace parser slot") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def parent_lifetime(request):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.OpenEventW.restype = wintypes.HANDLE
        kernel.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
        kernel.WaitForMultipleObjects.restype = wintypes.DWORD
        parent = kernel.OpenProcess(0x00100000, False, request["parent_pid"])
        cancel = kernel.OpenEventW(0x00100000, False, request["cancel_event"])
        if parent and cancel:
            handles = (wintypes.HANDLE * 2)(parent, cancel)
            kernel.WaitForMultipleObjects(2, handles, False, 0xFFFFFFFF)
        os._exit(125)
    elif not os.read(sys.stdin.fileno(), 1):
        os._exit(125)


def convert(work):
    request = json.loads((work / "request.json").read_text(encoding="utf-8"))
    verify_wrapper(request["identity"])
    resources = Path(request["resources"])
    raw_manifest = (resources / "resource-manifest.json").read_bytes()
    if hashlib.sha256(raw_manifest).hexdigest() != request["manifest_sha256"]:
        raise ValueError("Parser resource identity changed")
    manifest = json.loads(raw_manifest)
    installed = {dist.metadata["Name"].lower().replace("_", "-"): dist.version for dist in importlib.metadata.distributions()}
    if installed != manifest["packages"] or sys.version.split()[0] != manifest["python"]:
        raise ValueError("Parser environment differs from its locked manifest")
    socket.create_connection = deny_network
    socket.socket.connect = deny_network
    socket.socket.connect_ex = deny_network
    socket.socket.sendto = deny_network
    socket.getaddrinfo = deny_network
    from docling.datamodel.base_models import InputFormat, ConversionStatus
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions, TableStructureOptions, TableFormerMode
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling_core.types.doc import ContentLayer

    options = PdfPipelineOptions(artifacts_path=resources, enable_remote_services=False,
        do_ocr=True, do_table_structure=True, generate_parsed_pages=True,
        ocr_options=RapidOcrOptions(backend="onnxruntime", lang=["english"]),
        table_structure_options=TableStructureOptions(mode=TableFormerMode.ACCURATE),
        accelerator_options=AcceleratorOptions(device="cpu", num_threads=4),
        ocr_batch_size=1, layout_batch_size=1, table_batch_size=1, queue_max_size=2)
    result = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}).convert(work / "input.pdf")
    if result.status != ConversionStatus.SUCCESS or result.errors:
        raise ValueError(f"Docling conversion is incomplete: {result.status}; {result.errors}")
    doc = result.document
    structure = {"document": doc.export_to_dict(), "markdown": doc.export_to_markdown(),
                 "status": str(result.status), "page_cells": {}}
    for page in result.pages:
        structure["page_cells"][str(page.page_no)] = [cell.model_dump(mode="json") for cell in page.cells]
    items, seen = [], set()
    for root in (doc.body, doc.furniture):
        for item, _ in doc.iterate_items(root=root, traverse_pictures=True, included_content_layers=set(ContentLayer)):
            if item.self_ref not in seen:
                seen.add(item.self_ref)
                items.append(item)
    # Preserve unlinked recognized text too; do not silently discard parser output.
    for item in [*doc.texts, *doc.tables]:
        if item.self_ref not in seen:
            seen.add(item.self_ref)
            items.append(item)
    chunks, spans, cursor = [], [], 0
    contexts = {}
    for item in items:
        label = str(getattr(item, "label", "")).split(".")[-1].lower()
        cells = []
        if label == "table":
            text = item.export_to_markdown(doc=doc)
            cells = [cell.model_dump(mode="json") for cell in item.data.table_cells]
            kind = "table"
        else:
            text = getattr(item, "text", "")
            kind = label if label in ("caption", "footnote") else "text"
        if not text.strip():
            continue
        prov = getattr(item, "prov", [])
        if not prov:
            raise ValueError("Recognized text has no verifiable page position")
        pages = sorted({p.page_no for p in prov})
        first = min(prov, key=lambda p: p.page_no)
        box = first.bbox.to_top_left_origin(page_height=doc.pages[first.page_no].size.height)
        origin = span_origin(text, [p.model_dump(mode="json") for p in prov],
            structure["document"]["pages"], structure["page_cells"], kind=kind)
        chunks.append(text)
        spans.append({"key": item.self_ref, "kind": kind, "page": pages[0], "end_page": pages[-1],
            "start": cursor, "end": cursor + len(text), "bbox": list(box.as_tuple()), "cells": cells,
            "context_keys": [], "origin": origin, "uncertain": origin != "digital"})
        contexts[item.self_ref] = [ref.cref for field in ("captions", "footnotes", "references")
                                  for ref in getattr(item, field, [])]
        cursor += len(text) + 2
    keys = {span["key"] for span in spans}
    for index, span in enumerate(spans):
        neighbors = [item["key"] for item in spans[max(0, index-1):index+2] if item["key"] != span["key"]]
        span["context_keys"] = list(dict.fromkeys([*neighbors, *(key for key in contexts[span["key"]] if key in keys)]))
    if not spans:
        raise ValueError("Docling produced no located text")
    return {"parser": request["identity"], "text": "\n\n".join(chunks), "structure": structure, "spans": spans}


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    try:
        request = json.loads((directory / "request.json").read_text(encoding="utf-8"))
        threading.Thread(target=parent_lifetime, args=(request,), daemon=True).start()
        with parser_slot(Path(request["slot"])):
            (directory / "child.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
            value = convert(directory)
    except ParserBusy as error:
        value = {"error": "parser_busy", "detail": str(error)}
    except Exception as error:
        value = {"error": "parse_failed", "detail": f"{type(error).__name__}: {error}"}
    (directory / "result.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    sys.exit(1 if "error" in value else 0)
