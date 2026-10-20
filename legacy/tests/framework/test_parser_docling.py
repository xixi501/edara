"""Opt-in real parser evidence. Skips never count as real parsing acceptance."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.literature import DoclingParser
from edara.framework.domain.workspace import AdmissionWait
from edara.framework.runtime.ownership import own_run


@pytest.mark.skipif(not os.environ.get("EDARA_FRAMEWORK_PARSER_PYTHON"), reason="Requires explicit isolated parser environment and resources")
def test_real_docling_text_scan_table_cache(tmp_path):
    python = Path(os.environ["EDARA_FRAMEWORK_PARSER_PYTHON"])
    resources = Path(os.environ["EDARA_FRAMEWORK_PARSER_RESOURCES"])
    digest = os.environ["EDARA_FRAMEWORK_PARSER_RESOURCES_SHA256"]
    generator = Path(__file__).resolve().parents[2] / "tools" / "framework_parser_fixture.py"
    # tests/framework -> repository root is parents[2]
    pdf = tmp_path / "original-fixture.pdf"
    subprocess.run([str(python), str(generator), "--output", str(pdf)], check=True)
    parser = DoclingParser(python, resources, tmp_path, digest)
    parsed = parser.parse(pdf.read_bytes())
    text = parsed.text
    assert "TAIL COUNTEREVIDENCE" in text
    duplicates = [span for span in parsed.spans if "Repeated sentence" in text[span.start:span.end]]
    assert {span.page for span in duplicates} == {1, 2}
    scan = [span for span in parsed.spans if "SCAN FACT" in text[span.start:span.end]]
    assert scan and all(s.page == 3 and s.origin in ("ocr", "mixed") and s.uncertain for s in scan)
    tables = [span for span in parsed.spans if span.kind == "table"]
    assert tables and tables[0].page == 4 and tables[0].cells
    assert "C absent" in text[tables[0].start:tables[0].end]
    assert "Sample count" in text[tables[0].start:tables[0].end]
    assert "Table note" in text and "Footnote 1" in text
    assert all(s.bbox is not None and s.end <= len(text) for s in parsed.spans)
    assert all(s.bbox[0] < s.bbox[2] and s.bbox[1] < s.bbox[3] for s in parsed.spans)
    assert parsed.parser.name == "docling" and parsed.structure["document"]
    assert parser.parse(pdf.read_bytes()) == parsed
    evidence = {"pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
                "parser": parsed.parser.model_dump(mode="json"), "text_chars": len(text),
                "pages": sorted({s.page for s in parsed.spans}), "spans": len(parsed.spans),
                "ocr_spans": len(scan), "tables": len(tables)}
    from edara.framework.version import source_version
    evidence["source_version"] = source_version()
    (tmp_path / "docling-evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    (tmp_path / "parsed.json").write_text(parsed.model_dump_json(), encoding="utf-8")
    if os.environ.get("EDARA_FRAMEWORK_PARSER_EVIDENCE"):
        destination = Path(os.environ["EDARA_FRAMEWORK_PARSER_EVIDENCE"])
        destination.mkdir(parents=True, exist_ok=True)
        for name in ("original-fixture.pdf", "docling-evidence.json", "parsed.json"):
            shutil.copyfile(tmp_path / name, destination / name)


def test_parser_resource_mismatch_is_explicit(tmp_path):
    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "resource-manifest.json").write_text("{}")
    parser = DoclingParser(Path(__import__("sys").executable), resources, tmp_path, "0" * 64)
    with pytest.raises(FrameworkError, match="Resource manifest"):
        parser.parse(b"%PDF-1.4\n%%EOF")


@pytest.mark.skipif(not os.environ.get("EDARA_FRAMEWORK_PARSER_PYTHON"), reason="Requires explicit isolated parser environment and resources")
def test_parser_slot_is_shared_and_child_exits_when_parent_dies(tmp_path):
    config = dict(python=os.environ["EDARA_FRAMEWORK_PARSER_PYTHON"],
                  resources=os.environ["EDARA_FRAMEWORK_PARSER_RESOURCES"],
                  resources_sha256=os.environ["EDARA_FRAMEWORK_PARSER_RESOURCES_SHA256"])
    workspace = tmp_path / "workspace"
    first = DoclingParser(**config, workspace=workspace / "run-a", workspace_lock=workspace)
    second = DoclingParser(**config, workspace=workspace / "run-b", workspace_lock=workspace)
    assert first.root != second.root and first.slot == second.slot
    with own_run(first.slot), pytest.raises(AdmissionWait):
        second.parse(b"%PDF-1.4\n%%EOF")
    timed = DoclingParser(**config, workspace=workspace / "run-timeout", workspace_lock=workspace, timeout=0.01)
    with pytest.raises(FrameworkError) as error:
        timed.parse(b"%PDF-1.4\n%%EOF")
    assert error.value.code == "parse_timeout"
    with own_run(first.slot):
        pass
    config.update(workspace=str(first.root.parent), workspace_lock=str(workspace))
    script = ("import json,sys; from edara.framework.literature import DoclingParser; "
              "DoclingParser(**json.loads(sys.argv[1])).parse(b'%PDF-1.4\\n%%EOF')")
    process = subprocess.Popen([sys.executable, "-c", script, json.dumps(config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    parent_id = None
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            markers = list(first.root.glob("docling-*/child.json"))
            if markers:
                request = json.loads(markers[0].with_name("request.json").read_text(encoding="utf-8"))
                parent_id = request["parent_pid"]
                break
            assert process.poll() is None, "Parser parent exited before its child took the slot"
            time.sleep(0.02)
        assert parent_id is not None, "No parser child readiness barrier"
        with pytest.raises(FrameworkError, match="Another process"):
            with own_run(first.slot):
                pass
        os.kill(parent_id, signal.SIGTERM)
        process.wait(timeout=20)
        deadline = time.monotonic() + 15
        while True:
            try:
                with own_run(first.slot):
                    break
            except FrameworkError:
                assert time.monotonic() < deadline, "Orphan child retained the parser slot"
                time.sleep(0.02)
    finally:
        if process.poll() is None:
            if parent_id:
                os.kill(parent_id, signal.SIGTERM)
            else:
                process.kill()
            process.wait(timeout=20)
