"""Conservative mixed-page refinement without Docling models or PDF parsing."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.science import ParsedDocument, ParsedSpan
from edara.framework.literature import docling_child, parser as parser_module
from edara.framework.literature.docling_child import span_origin


def bbox(left=10, top=10, right=90, bottom=30, *, height=200, origin="TOPLEFT"):
    return {"l": left, "t": top if origin == "TOPLEFT" else height - top,
            "r": right, "b": bottom if origin == "TOPLEFT" else height - bottom,
            "coord_origin": origin}


def cell(text, *, top=10, bottom=20, ocr=False, origin="TOPLEFT", height=200):
    box = bbox(top=top, bottom=bottom, origin=origin, height=height)
    return {"text": text, "from_ocr": ocr, "confidence": 1.0,
            "rect": {"r_x0": box["l"], "r_x1": box["r"], "r_x2": box["r"], "r_x3": box["l"],
                     "r_y0": box["b"], "r_y1": box["b"], "r_y2": box["t"], "r_y3": box["t"],
                     "coord_origin": origin}}


def inputs():
    text = "First line. Second line."
    provenance = [{"page_no": 1, "charspan": [0, len(text)], "bbox": bbox()}]
    pages = {"1": {"size": {"width": 100, "height": 200}}}
    cells = {"1": [cell("First line."), cell("Second line.", top=20, bottom=30),
                   cell("Unrelated OCR", top=100, bottom=110, ocr=True)]}
    return text, provenance, pages, cells


def test_digital_caption_on_mixed_page_is_proved_without_mutating_sources():
    args = inputs()
    before = deepcopy(args)
    assert span_origin(*args, kind="caption") == "digital"
    assert args == before


@pytest.mark.parametrize("kind", ["text", "caption", "footnote"])
@pytest.mark.parametrize("origin", ["TOPLEFT", "BOTTOMLEFT"])
def test_coordinate_origins_and_text_kinds_use_the_same_digital_proof(kind, origin):
    text, provenance, pages, cells = inputs()
    provenance[0]["bbox"] = bbox(origin=origin)
    cells["1"][0] = cell("First line.", origin=origin)
    assert span_origin(text, provenance, pages, cells, kind=kind) == "digital"


@pytest.mark.parametrize("change", [
    "ocr", "unknown_origin", "missing_origin", "low_confidence", "nan_confidence", "boolean_confidence",
    "partial_cell", "missing_cell", "reversed_order", "extra_text", "changed_punctuation",
    "missing_position", "unknown_coordinates", "nonfinite_coordinates", "outside_page",
    "uncovered_text", "overlong_charspan", "empty_charspan", "invalid_charspan",
])
def test_incomplete_or_nondigital_provenance_cannot_refine_uncertainty(change):
    text, provenance, pages, cells = inputs()
    first = cells["1"][0]
    if change == "ocr": first["from_ocr"] = True
    elif change == "unknown_origin": first["from_ocr"] = None
    elif change == "missing_origin": del first["from_ocr"]
    elif change == "low_confidence": first["confidence"] = 0.99
    elif change == "nan_confidence": first["confidence"] = float("nan")
    elif change == "boolean_confidence": first["confidence"] = True
    elif change == "partial_cell": provenance[0]["bbox"]["l"] += 1
    elif change == "missing_cell": cells["1"].pop(0)
    elif change == "reversed_order": cells["1"][:2] = reversed(cells["1"][:2])
    elif change == "extra_text": first["text"] += " extra"
    elif change == "changed_punctuation": first["text"] = "First line!"
    elif change == "missing_position": del first["rect"]
    elif change == "unknown_coordinates": first["rect"]["coord_origin"] = "UNKNOWN"
    elif change == "nonfinite_coordinates": first["rect"]["r_x0"] = float("inf")
    elif change == "outside_page": first["rect"]["r_x0"] = -1
    elif change == "uncovered_text": provenance[0]["charspan"][1] -= 1
    elif change == "overlong_charspan": provenance[0]["charspan"][1] += 2
    elif change == "empty_charspan": provenance[0]["charspan"] = [0, 0]
    elif change == "invalid_charspan": provenance[0]["charspan"][0] = False
    assert span_origin(text, provenance, pages, cells, kind="text") != "digital"


def test_overlapping_ocr_vetoes_even_an_exact_digital_text_match():
    text, provenance, pages, cells = inputs()
    cells["1"].append(cell("First line.", ocr=True))
    assert span_origin(text, provenance, pages, cells, kind="text") == "mixed"


def test_ocr_only_and_missing_page_provenance_remain_uncertain():
    text, provenance, pages, cells = inputs()
    for value in cells["1"]: value["from_ocr"] = True
    assert span_origin(text, provenance, pages, cells, kind="text") == "ocr"
    assert span_origin(text, provenance, pages, {}, kind="text") == "mixed"
    assert span_origin(text, [], pages, cells, kind="text") == "mixed"


def cross_page():
    text = "Alpha Beta"
    # Provenance order and page order need not match charspan order.
    provenance = [{"page_no": 1, "charspan": [6, 10], "bbox": bbox(origin="BOTTOMLEFT")},
                  {"page_no": 2, "charspan": [0, 5], "bbox": bbox(height=300, origin="BOTTOMLEFT")}]
    pages = {str(page): {"size": {"width": 100, "height": height}} for page, height in ((1, 200), (2, 300))}
    cells = {"1": [cell("Beta"), cell("OCR", top=100, bottom=110, ocr=True)],
             "2": [cell("Alpha", height=300, origin="BOTTOMLEFT"), cell("OCR", top=100, bottom=110, ocr=True)]}
    return text, provenance, pages, cells


def test_cross_page_provenance_uses_each_own_height_and_all_text_coverage():
    assert span_origin(*cross_page(), kind="text") == "digital"


@pytest.mark.parametrize("change", ["ocr", "missing_page", "wrong_height", "nonwhitespace_gap", "overlap"])
def test_any_unproved_cross_page_segment_keeps_the_whole_span_uncertain(change):
    text, provenance, pages, cells = cross_page()
    if change == "ocr": cells["2"][0]["from_ocr"] = True
    elif change == "missing_page": del pages["2"]
    elif change == "wrong_height": pages["2"]["size"]["height"] = 200
    elif change == "nonwhitespace_gap": text = "Alpha!Beta"
    elif change == "overlap": provenance[0]["charspan"][0] = 4
    assert span_origin(text, provenance, pages, cells, kind="text") == "mixed"


def test_whitespace_only_normalization_does_not_guess_hyphenation():
    text, provenance, pages, cells = inputs()
    cells["1"][0]["text"] = " First\tline.\n"
    assert span_origin(text, provenance, pages, cells, kind="text") == "digital"
    cells["1"][0]["text"] = "First li-"
    cells["1"][1]["text"] = "ne. Second line."
    assert span_origin(text, provenance, pages, cells, kind="text") == "mixed"


def test_one_digital_cell_cannot_prove_two_distinct_provenance_segments():
    text = "Alpha Alpha"
    _, _, pages, cells = inputs()
    cells["1"] = [cell("Alpha"), cell("OCR", top=100, bottom=110, ocr=True)]
    provenance = [{"page_no": 1, "charspan": pair, "bbox": bbox()} for pair in ([0, 5], [6, 11])]
    assert span_origin(text, provenance, pages, cells, kind="text") == "mixed"


@pytest.mark.parametrize("kind", ["text", "table"])
def test_existing_all_digital_page_behavior_is_preserved(kind):
    text, provenance, pages, cells = inputs()
    cells["1"].pop()
    if kind == "table": provenance[0]["charspan"] = [0, 0]
    assert span_origin(text, provenance, pages, cells, kind=kind) == "digital"


def test_mixed_page_table_does_not_gain_unproved_digital_status():
    assert span_origin(*inputs(), kind="table") == "mixed"


def test_wrapper_identity_and_old_cache_are_kept_separate(tmp_path, monkeypatch):
    wrapper = tmp_path / "docling_child.py"
    wrapper.write_bytes(b"original wrapper")
    monkeypatch.setattr(parser_module, "__file__", str(tmp_path / "parser.py"))
    resources = tmp_path / "resources"
    resources.mkdir()
    manifest = b"{}"
    (resources / "resource-manifest.json").write_bytes(manifest)
    options = dict(python=Path(sys.executable), resources=resources, workspace=tmp_path / "workspace",
                   resources_sha256=hashlib.sha256(manifest).hexdigest())
    first = parser_module.DoclingParser(**options)
    old_identity = first.identity.model_copy(update={"config": {
        key: value for key, value in first.identity.config.items() if key != "wrapper_sha256"} | {"adapter": "positions/v2"}})
    raw = b"explicit synthetic PDF bytes; no conversion"
    old_key = hashlib.sha256(raw + json.dumps(old_identity.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    old_cache = first.root / (old_key + ".json")
    old_cache.write_bytes(b"old cache must not be opened or overwritten")
    before = old_cache.read_bytes()
    converted = []

    def convert(self, original, identity, cached):
        assert original == raw and cached != old_cache
        converted.append(cached)
        document = ParsedDocument(parser=self.identity, text="digital", structure={},
            spans=(ParsedSpan(key="one", page=1, start=0, end=7),))
        cached.write_text(document.model_dump_json(), encoding="utf-8")
        return document

    monkeypatch.setattr(parser_module.DoclingParser, "_verify_resources", lambda *args: None)
    monkeypatch.setattr(parser_module.DoclingParser, "_verify_environment", lambda *args: None)
    monkeypatch.setattr(parser_module.DoclingParser, "_convert", convert)
    parsed = first.parse(raw)
    assert first.parse(raw) == parsed and len(converted) == 1
    assert parsed.parser.config["adapter"] == "positions/v3"
    assert parsed.parser.config["wrapper_sha256"] == hashlib.sha256(wrapper.read_bytes()).hexdigest()
    wrapper.write_bytes(b"changed wrapper")
    with pytest.raises(FrameworkError, match="wrapper changed"):
        first.parse(raw)
    second = parser_module.DoclingParser(**options)
    assert second.identity != first.identity
    second.parse(raw)
    assert len(converted) == 2 and converted[0] != converted[1]
    assert old_cache.read_bytes() == before


def test_child_refuses_an_identity_not_bound_to_its_actual_bytes(tmp_path, monkeypatch):
    wrapper = tmp_path / "docling_child.py"
    wrapper.write_bytes(b"child source bytes")
    monkeypatch.setattr(docling_child, "__file__", str(wrapper))
    identity = {"config": {"wrapper_sha256": hashlib.sha256(wrapper.read_bytes()).hexdigest()}}
    docling_child.verify_wrapper(identity)
    wrapper.write_bytes(b"different child source bytes")
    with pytest.raises(ValueError, match="wrapper identity changed"):
        docling_child.verify_wrapper(identity)
