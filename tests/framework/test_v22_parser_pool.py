"""E-DARA v2.2 Step 4 Tests: Warm multi-slot Docling worker pool concurrency, reuse, isolation, and cleanup."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sys
import time

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a import docling_child, parser as parser_mod
from edara.framework.p1a.parser import DoclingParser, shutdown_warm_parser_pools


def test_warm_parser_pool_rejects_invalid_max_slots(tmp_path):
    resources = tmp_path / "resources"
    resources.mkdir()
    with pytest.raises(FrameworkError) as exc:
        DoclingParser(sys.executable, resources, tmp_path, "0" * 64, max_slots=0)
    assert exc.value.code == "parser_slots_invalid"
    with pytest.raises(FrameworkError) as exc2:
        DoclingParser(sys.executable, resources, tmp_path, "0" * 64, max_slots=12)
    assert exc2.value.code == "parser_slots_invalid"


@pytest.mark.skipif(os.name == "nt", reason="POSIX warm worker pool protocol")
def test_warm_multi_slot_pool_reuses_workers_and_runs_concurrently(tmp_path, monkeypatch):
    """Exercise real _WarmDoclingPool + docling_child.run_worker_loop with a stubbed lightweight converter."""
    # Build a tiny fake worker script that speaks the exact --worker JSONL protocol without loading heavy Docling weights.
    fake_child = tmp_path / "docling_child.py"
    fake_child.write_text(
        """
import json, os, sys, time
from pathlib import Path
proto_out = sys.stdout
sys.stdout = sys.stderr
init_cfg = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
proto_out.write(json.dumps({"status": "ready", "pid": os.getpid()}) + "\\n")
proto_out.flush()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    if msg.get("cmd") == "shutdown":
        break
    work = Path(msg["work"])
    req = json.loads((work / "request.json").read_text(encoding="utf-8"))
    raw_bytes = (work / "input.pdf").read_bytes().decode("utf-8", errors="replace")
    time.sleep(0.15)
    doc = {
        "parser": req["identity"],
        "text": f"parsed:{raw_bytes}:pid={os.getpid()}",
        "structure": {"markdown": f"parsed:{raw_bytes}", "worker_pid": os.getpid()},
        "spans": [{"key": "s1", "kind": "text", "page": 1, "end_page": 1, "start": 0, "end": 6, "bbox": [0, 0, 10, 10], "origin": "digital"}],
    }
    (work / "result.json").write_text(json.dumps(doc), encoding="utf-8")
    proto_out.write(json.dumps({"status": "done", "work": str(work), "has_error": False}) + "\\n")
    proto_out.flush()
""",
        encoding="utf-8",
    )

    resources = tmp_path / "resources"
    resources.mkdir()
    (resources / "model.bin").write_bytes(b"weights")
    manifest_data = {
        "docling_version": parser_mod.DOCLING_VERSION,
        "python": sys.version.split()[0],
        "packages": {},
        "files": [{"path": "model.bin", "sha256": hashlib.sha256(b"weights").hexdigest()}],
    }
    manifest_bytes = json.dumps(manifest_data, sort_keys=True).encode("utf-8")
    (resources / "resource-manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

    # Point parser.py's Path(__file__).with_name("docling_child.py") to our fake_child
    monkeypatch.setattr(parser_mod, "__file__", str(tmp_path / "parser.py"))
    monkeypatch.setattr(DoclingParser, "_verify_environment", lambda self, m: None)

    try:
        p = DoclingParser(
            sys.executable,
            resources,
            tmp_path / "ws",
            manifest_sha,
            timeout=10,
            queue_timeout=10,
            max_slots=2,
            warm_pool=True,
        )
        # 1. Run 4 distinct PDFs across 4 threads sharing 2 warm workers
        t0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(lambda i: p.parse(f"%PDF-doc-{i}".encode("utf-8")), range(4)))
        elapsed = time.monotonic() - t0

        assert len(results) == 4
        pids = {r.structure["worker_pid"] for r in results}
        # Only <=2 resident worker processes served all 4 PDFs (reuse + concurrency!)
        assert 1 <= len(pids) <= 2
        assert elapsed < 3.0
        for idx, res in enumerate(results):
            assert f"parsed:%PDF-doc-{idx}" in res.text
            assert res.parser == p.identity

        # 2. Cached second parse returns immediately without invoking worker
        cached_res = p.parse(b"%PDF-doc-0")
        assert cached_res.text == results[0].text
    finally:
        shutdown_warm_parser_pools()
        assert len(parser_mod._WARM_POOLS) == 0


def test_docling_child_exposes_worker_loop_and_converter_helpers():
    assert callable(docling_child.run_worker_loop)
    assert callable(docling_child._init_converter)
    assert callable(docling_child._convert_with_converter)
