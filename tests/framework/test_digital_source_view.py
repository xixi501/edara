"""Digital alternatives require positioned characters; old text is not repaired."""
from copy import deepcopy
import hashlib

import pytest

from edara.framework.literature.docling_child import digital_source_view, span_origin


def _cell(text, top, *, left=10, right=90, height=8, ocr=False, confidence=1):
    return {"text": text, "from_ocr": ocr, "confidence": confidence,
        "rect": {"coord_origin": "TOPLEFT", "r_x0": left, "r_y0": top,
            "r_x1": right, "r_y1": top, "r_x2": right, "r_y2": top + height,
            "r_x3": left, "r_y3": top + height}}


def _fixture():
    text = "Natural language and visionlanguage models retain -1."
    cells = [_cell("Natural lan-", 10), _cell("guage and vision-", 20),
        _cell("language models retain -1.", 30),
        _cell("unrelated OCR", 70, ocr=True)]
    pages = {"1": {"size": {"width": 100, "height": 100}}}
    prov = [{"page_no": 1, "charspan": [0, len(text)],
        "bbox": {"coord_origin": "TOPLEFT", "l": 10, "r": 90, "t": 10, "b": 38}}]
    return text, prov, pages, {"1": cells}


def _view(values, *, kind="text"):
    return digital_source_view(*values, key="#/texts/22", kind=kind)


def test_keeps_cell_characters_hyphens_minus_and_proven_line_breaks():
    values = _fixture()
    before = deepcopy(values)
    view = _view(values)
    assert values == before
    assert view["text"] == "Natural lan-\nguage and vision-\nlanguage models retain -1."
    assert span_origin(*values, kind="text") == "mixed"
    proof = view["source_view"]
    assert proof["kind"] == "verified_digital_cells"
    assert proof["original_key"] == "#/texts/22"
    assert proof["original_sha256"] == hashlib.sha256(values[0].encode()).hexdigest()
    assert proof["digital_sha256"] == hashlib.sha256(view["text"].encode()).hexdigest()
    assert [cell["cell_index"] for cell in proof["cells"]] == [0, 1, 2]
    for cell in proof["cells"]:
        raw = values[3][str(cell["page"])][cell["cell_index"]]
        assert view["text"][cell["view_start"]:cell["view_end"]] == raw["text"]
    for mapping in proof["character_mapping"]:
        original = values[0][mapping["original_start"]:mapping["original_end"]]
        digital = view["text"][mapping["view_start"]:mapping["view_end"]]
        if mapping["operation"] == "equal":
            assert original == digital
        else:
            assert {**mapping, "original_text": original, "view_text": digital} in proof["differences"]
    assert any("-" in difference["view_text"] for difference in proof["differences"])


@pytest.mark.parametrize("failure", ["ocr", "confidence", "partial_cell", "missing_position",
    "incomplete_start", "incomplete_end", "overlap", "two_columns", "rotated", "lost_word", "empty_cells"])
def test_incomplete_or_ambiguous_evidence_does_not_create_reliable_view(failure):
    text, prov, pages, page_cells = _fixture()
    if failure == "ocr":
        page_cells["1"][1]["from_ocr"] = True
    elif failure == "confidence":
        page_cells["1"][1]["confidence"] = 0.999
    elif failure == "partial_cell":
        prov[0]["bbox"]["l"] = 11
    elif failure == "missing_position":
        del page_cells["1"][3]["rect"]["coord_origin"]
    elif failure == "incomplete_start":
        prov[0]["charspan"][0] = 1
    elif failure == "incomplete_end":
        prov[0]["charspan"][1] -= 1
    elif failure == "overlap":
        page_cells["1"][1] = _cell("guage and vision-", 16)
    elif failure == "two_columns":
        page_cells["1"][:3] = [_cell("Natural lan-", 10, left=10, right=40),
            _cell("guage and vision-", 20, left=60, right=90),
            _cell("language models retain -1.", 30, left=10, right=40)]
    elif failure == "rotated":
        page_cells["1"][1]["rect"]["r_x0"] = 11
    elif failure == "lost_word":
        text = text.replace("models ", "")
        prov[0]["charspan"][1] = len(text)
    elif failure == "empty_cells":
        page_cells["1"] = []
    assert _view((text, prov, pages, page_cells)) is None


@pytest.mark.parametrize("kind", ["table", "formula", "picture"])
def test_non_text_layouts_are_not_generically_released(kind):
    assert _view(_fixture(), kind=kind) is None


def test_separately_proven_columns_keep_recorded_provenance_order():
    text = "Natural language and visionlanguage models retain -1. Other text."
    _, prov, pages, page_cells = _fixture()
    first_end = text.index(" Other")
    prov[0]["charspan"][1] = first_end
    page_cells["1"].append(_cell("Other text.", 10, left=92, right=99))
    prov.append({"page_no": 1, "charspan": [first_end + 1, len(text)],
        "bbox": {"coord_origin": "TOPLEFT", "l": 92, "r": 99, "t": 10, "b": 18}})
    view = _view((text, prov, pages, page_cells))
    assert view["text"].endswith("-1.\n\nOther text.")
    assert [cell["cell_index"] for cell in view["source_view"]["cells"]] == [0, 1, 2, 4]


def test_provenance_cannot_reuse_cells_or_hide_non_whitespace_gap():
    text, prov, pages, cells = _fixture()
    duplicate = {**deepcopy(prov[0]), "charspan": [len(text) + 1, 2 * len(text) + 1]}
    assert _view((text + " " + text, [*prov, duplicate], pages, cells)) is None
    prov[0]["charspan"][0] = text.index("language")
    assert _view((text, prov, pages, cells)) is None
