"""Fixed standalone child executed only by DoclingParser in its isolated env."""
from __future__ import annotations

import difflib
import errno
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import socket
import sys
import threading
import time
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


def digital_source_view(text, provenance, pages, page_cells, *, key, kind):
    """Keep located cell characters, never infer words from Docling dehyphenation.

    This deliberately excludes ambiguous line layouts, including overlapping
    formula glyphs and columns inside one provenance box. Separate positioned
    provenance regions retain their recorded character order.
    """
    if kind not in {"text", "caption", "footnote"} or not text.strip():
        return None
    chunks, cells, mappings, differences, used = [], [], [], [], set()
    cursor, offset = 0, 0
    try:
        for prov in sorted(provenance, key=lambda item: item["charspan"]):
            start, end = prov["charspan"]
            if (type(start) is not int or type(end) is not int or not cursor <= start < end <= len(text)
                    or text[cursor:start].strip()):
                return None
            page = str(prov["page_no"])
            size = pages[page]["size"]
            box = _bounds(prov["bbox"], size)
            if box is None:
                return None
            selected = []
            for index, cell in enumerate(page_cells[page]):
                bounds = _bounds(cell["rect"], size, rectangle=True)
                if bounds is None:
                    return None
                if min(box[2], bounds[2]) <= max(box[0], bounds[0]) or min(box[3], bounds[3]) <= max(box[1], bounds[1]):
                    continue
                confidence = cell["confidence"]
                if (cell["from_ocr"] is not False or type(confidence) not in (int, float)
                        or not math.isfinite(confidence) or confidence != 1
                        or not isinstance(cell["text"], str) or not cell["text"].strip()
                        or any(bounds[i] < box[i] - 1e-6 for i in (0, 1))
                        or any(bounds[i] > box[i] + 1e-6 for i in (2, 3))
                        or (page, index) in used):
                    return None
                rect = cell["rect"]
                if len({(rect[f"r_x{i}"], rect[f"r_y{i}"]) for i in range(4)}) != 4:
                    return None
                # A rotated quadrilateral does not prove a horizontal text line.
                if len({rect[f"r_x{i}"] for i in range(4)}) != 2 or len({rect[f"r_y{i}"] for i in range(4)}) != 2:
                    return None
                selected.append((index, cell["text"], bounds))
                used.add((page, index))
            if not selected:
                return None
            selected.sort(key=lambda cell: (cell[2][1], cell[2][0]))
            # Require one positioned cell per line and a shared column. Do not
            # flatten formula fragments, tables or two side-by-side columns.
            if (any(right[2][1] < left[2][3] - 1e-6 for left, right in zip(selected, selected[1:]))
                    or max(cell[2][0] for cell in selected) >= min(cell[2][2] for cell in selected)):
                return None
            region = "\n".join(cell[1] for cell in selected)
            original = text[start:end]
            original_chars = "".join(original.split())
            digital_chars, removable, local = [], set(), 0
            for index, (_, line, _) in enumerate(selected):
                chars = "".join(line.split())
                digital_chars.extend(chars)
                if index < len(selected) - 1 and chars.endswith("-"):
                    removable.add(local + len(chars) - 1)
                local += len(chars)
            i = j = 0
            while i < len(digital_chars):
                if j < len(original_chars) and digital_chars[i] == original_chars[j]:
                    i, j = i + 1, j + 1
                elif i in removable:
                    i += 1
                else:
                    return None
            if j != len(original_chars):
                return None
            if chunks:
                offset += 2
            region_start = offset
            for index, line, bounds in selected:
                cells.append({"page": int(page), "cell_index": index, "bbox": list(bounds),
                    "view_start": offset, "view_end": offset + len(line)})
                offset += len(line) + 1
            offset -= 1
            # Exact interval mapping includes whitespace and removed characters;
            # equal ranges map one-to-one, all other ranges retain both strings.
            for operation, a, b, c, d in difflib.SequenceMatcher(None, original, region, autojunk=False).get_opcodes():
                entry = {"operation": operation, "original_start": start + a, "original_end": start + b,
                    "view_start": region_start + c, "view_end": region_start + d}
                mappings.append(entry)
                if operation != "equal":
                    differences.append({**entry, "original_text": original[a:b], "view_text": region[c:d]})
            chunks.append(region)
            cursor = end
        if not provenance or text[cursor:].strip():
            return None
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    value = "\n\n".join(chunks)
    return {"text": value, "source_view": {"kind": "verified_digital_cells", "version": 1,
        "original_key": key, "original_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "digital_sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
        "cells": cells, "character_mapping": mappings, "differences": differences,
        "line_breaks": "Position-proved cell lines; original cell characters and hyphens preserved."}}


@contextmanager
def parser_slot(directory, timeout=1800):
    """The child owns the slot until its own process exits, including orphans."""
    with (directory / "owner.lock").open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                if time.monotonic() >= deadline:
                    raise ParserBusy("The workspace parser queue exceeded its time limit") from exc
                time.sleep(min(0.1, max(0, deadline-time.monotonic())))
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


def _init_converter(request):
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
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
    return converter, ConversionStatus, ContentLayer


def _convert_with_converter(converter, ConversionStatus, ContentLayer, work, request):
    result = converter.convert(work / "input.pdf")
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
    contexts, source_views = {}, []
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
        view = digital_source_view(text, [p.model_dump(mode="json") for p in prov],
            structure["document"]["pages"], structure["page_cells"], key=item.self_ref,
            kind=label if label == "formula" else kind)
        if view is not None and (origin != "digital" or "".join(text.split()) != "".join(view["text"].split())):
            source_views.append((spans[-1], view))
        cursor += len(text) + 2
    structure["digital_source_views"] = {}
    for original, view in source_views:
        key = original["key"] + "/digital-cells-v1"
        chunks.append(view["text"])
        spans.append({**original, "key": key, "start": cursor, "end": cursor + len(view["text"]),
            "origin": "digital", "uncertain": False, "source_view": view["source_view"]})
        structure["digital_source_views"][key] = view
        contexts[key] = [original["key"], *contexts[original["key"]]]
        cursor += len(view["text"]) + 2
    keys = {span["key"] for span in spans}
    for index, span in enumerate(spans):
        neighbors = [item["key"] for item in spans[max(0, index-1):index+2] if item["key"] != span["key"]]
        span["context_keys"] = list(dict.fromkeys([*neighbors, *(key for key in contexts[span["key"]] if key in keys)]))
    if not spans:
        raise ValueError("Docling produced no located text")
    return {"parser": request["identity"], "text": "\n\n".join(chunks), "structure": structure, "spans": spans}


def convert(work):
    request = json.loads((work / "request.json").read_text(encoding="utf-8"))
    converter, ConversionStatus, ContentLayer = _init_converter(request)
    return _convert_with_converter(converter, ConversionStatus, ContentLayer, work, request)


def run_worker_loop(init_path: Path) -> int:
    """Persistent warm worker: loads Docling once, serves isolated per-PDF temp dirs over JSONL."""
    proto_out = sys.stdout
    sys.stdout = sys.stderr
    try:
        init_cfg = json.loads(init_path.read_text(encoding="utf-8"))
        slot_dir = Path(init_cfg["slot"])
        slot_dir.mkdir(parents=True, exist_ok=True)
        with parser_slot(slot_dir, init_cfg.get("queue_timeout", 1800)):
            converter, ConversionStatus, ContentLayer = _init_converter(init_cfg)
            proto_out.write(json.dumps({"status": "ready", "pid": os.getpid()}) + "\n")
            proto_out.flush()
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                msg = json.loads(line)
                if msg.get("cmd") == "shutdown":
                    break
                work = Path(msg["work"])
                try:
                    req = json.loads((work / "request.json").read_text(encoding="utf-8"))
                    verify_wrapper(req["identity"])
                    (work / "child.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
                    value = _convert_with_converter(converter, ConversionStatus, ContentLayer, work, req)
                except Exception as error:
                    value = {"error": "parse_failed", "detail": f"{type(error).__name__}: {error}"}
                (work / "result.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
                proto_out.write(json.dumps({"status": "done", "work": str(work), "has_error": "error" in value}) + "\n")
                proto_out.flush()
        return 0
    except ParserBusy as error:
        proto_out.write(json.dumps({"status": "error", "error": "parser_busy", "detail": str(error)}) + "\n")
        proto_out.flush()
        return 1
    except Exception as error:
        proto_out.write(json.dumps({"status": "error", "error": "parse_failed", "detail": f"{type(error).__name__}: {error}"}) + "\n")
        proto_out.flush()
        return 1


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":
        sys.exit(run_worker_loop(Path(sys.argv[2])))
    directory = Path(sys.argv[1])
    try:
        request = json.loads((directory / "request.json").read_text(encoding="utf-8"))
        threading.Thread(target=parent_lifetime, args=(request,), daemon=True).start()
        with parser_slot(Path(request["slot"]), request.get('queue_timeout',1800)):
            (directory / "child.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
            value = convert(directory)
    except ParserBusy as error:
        value = {"error": "parser_busy", "detail": str(error)}
    except Exception as error:
        value = {"error": "parse_failed", "detail": f"{type(error).__name__}: {error}"}
    (directory / "result.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    sys.exit(1 if "error" in value else 0)
