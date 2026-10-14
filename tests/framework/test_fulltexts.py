"""Full-text quota facts are independent of download attempts and scientific parsing."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.domain.workspace import Quote, ScopedBlob
from edara.framework.literature.parser import FixtureParser
from edara.framework.storage import fulltexts
from edara.framework.storage.resources import ResourceLedger
from edara.framework.storage.workspace import Workspace


CAMPAIGN = "fulltexts"


def pdf(text):
    stream = f"BT /F1 12 Tf 20 50 Td ({text}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    raw, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(raw))
        raw += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    start = len(raw)
    raw += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return raw + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(start).encode() + b"\n%%EOF\n"


PDF_A, PDF_B = pdf("Known first paper"), pdf("Known different paper")


def setup(tmp_path, *, max_fulltexts=15, max_searches=12):
    workspace = Workspace.create(tmp_path / "workspace")
    workspace.create_campaign(CAMPAIGN, 100000)
    workspace.configure_account("fake")
    with workspace.connection() as db:
        db.executescript(fulltexts.SQL)
    fulltexts.configure(workspace, CAMPAIGN, max_searches, max_fulltexts)
    return workspace.create_run("supported", CAMPAIGN)


def response(raw=PDF_A, *, source_id="source-a", url="https://papers.invalid/a.pdf", status="ok"):
    return {"payload": {"source_id": source_id, "requested_url": url, "final_url": url, "redirects": [],
        "status": status, "content_type": "application/pdf", "body_base64": base64.b64encode(raw).decode(),
        "sha256": hashlib.sha256(raw).hexdigest()}, "simulation_cost_microusd": 20}


def prepare(repo, identity, *, kind="fetch", source_id="source-a", url="https://papers.invalid/a.pdf"):
    body = {"source_id": source_id, "url": url} if kind == "fetch" else {"provider": "arxiv", "query": identity}
    ledger = ResourceLedger(repo)
    ledger.prepare(identity, repo.root_task(), {"provider_mode": "fake", "request": body},
        Quote(cost_bound_microusd=60, token_bound=1), kind=kind)
    return ledger


def capture(repo, identity, raw=PDF_A, *, status="ok", source_id="source-a", url="https://papers.invalid/a.pdf"):
    ledger = prepare(repo, identity, source_id=source_id, url=url)
    assert ledger.claim(identity).status == "granted"
    value = response(raw, status=status, source_id=source_id, url=url)
    ledger.capture(identity, value)
    return value


def usage(repo):
    with repo.workspace.connection() as db:
        return fulltexts.usage(db, CAMPAIGN)


def test_failed_fetches_and_same_pdf_do_not_increase_distinct_fulltexts(tmp_path):
    repo = setup(tmp_path)
    for identity, raw, status in (("failed", b"HTTP failure", "fetch_failed"),
                                  ("invalid", b"not a PDF", "ok")):
        fact = fulltexts.record(repo, identity, capture(repo, identity, raw, status=status))
        assert fact["outcome"] == "unavailable" and fact["content_sha256"] is None
        assert usage(repo)["used"] == 0
    first = capture(repo, "first")
    fact = fulltexts.record(repo, "first", first)
    assert fact == fulltexts.record(repo, "first", first)
    same = capture(repo, "same", url="https://papers.invalid/mirror.pdf")
    fulltexts.record(repo, "same", same)
    assert usage(repo)["completed_unique"] == 1 and usage(repo)["pending"] == 0
    other = capture(repo, "different", PDF_B)
    fulltexts.record(repo, "different", other)
    assert usage(repo)["completed_unique"] == 2


def test_oversized_bytes_are_unavailable_but_complete_unparsed_pdf_counts(tmp_path):
    assert fulltexts.classify(response()["payload"], "source-a", "https://papers.invalid/a.pdf",
        max_bytes=len(PDF_A) - 1)["outcome"] == "unavailable"
    repo = setup(tmp_path)
    fact = fulltexts.record(repo, "unparsed", capture(repo, "unparsed"))
    assert fact["outcome"] == "complete" and fact["content_sha256"] == hashlib.sha256(PDF_A).hexdigest()
    assert "parsed" not in fact and "review_status" not in fact
    # Parsing can fail later: the material already acquired remains counted.
    with pytest.raises(FrameworkError) as parse_failure:
        FixtureParser({}).parse(PDF_A)
    assert parse_failure.value.code == "parse_failed"
    with repo.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM documents WHERE run_id=?", (repo.run_id,)).fetchone()[0] == 0
    assert usage(repo)["completed_unique"] == 1


def test_response_must_be_captured_exactly_and_source_identity_cannot_release_a_slot(tmp_path):
    repo = setup(tmp_path)
    prepare(repo, "not-captured")
    with pytest.raises(FrameworkError) as absent:
        fulltexts.record(repo, "not-captured", response())
    assert absent.value.code == "unbound_response"
    saved = capture(repo, "bound")
    changed = deepcopy(saved)
    changed["payload"]["sha256"] = "0" * 64
    with pytest.raises(FrameworkError) as replaced:
        fulltexts.record(repo, "bound", changed)
    assert replaced.value.code == "unbound_response"
    ledger = prepare(repo, "mismatch")
    assert ledger.claim("mismatch").status == "granted"
    wrong = response(source_id="another-source", status="fetch_failed")
    ledger.capture("mismatch", wrong)
    with pytest.raises(FrameworkError) as mismatch:
        fulltexts.record(repo, "mismatch", wrong)
    assert mismatch.value.code == "source_mismatch"
    assert usage(repo)["pending"] == 2


def test_validation_does_not_hold_the_application_writer_transaction(tmp_path, monkeypatch):
    repo = setup(tmp_path)
    saved = capture(repo, "outside-transaction")
    original, entered = fulltexts.validate_pdf_response, []
    def validate(*args, **kwargs):
        with Workspace(repo.workspace.root).transaction() as db:
            entered.append(db.execute("SELECT 1").fetchone()[0])
        return original(*args, **kwargs)
    monkeypatch.setattr(fulltexts, "validate_pdf_response", validate)
    assert fulltexts.record(repo, "outside-transaction", saved)["outcome"] == "complete"
    assert entered == [1]


def test_campaign_limits_cannot_reset_and_search_operations_are_shared(tmp_path):
    repo = setup(tmp_path, max_searches=1)
    assert fulltexts.configure(repo.workspace, CAMPAIGN, 1, 15)["max_searches"] == 1
    with pytest.raises(FrameworkError) as changed:
        fulltexts.configure(repo.workspace, CAMPAIGN, 12, 15)
    assert changed.value.code == "identity_conflict"
    with repo.workspace.transaction() as db:
        assert fulltexts.check_search_admission(db, CAMPAIGN, "search-one") is None
    prepare(repo, "search-one", kind="search")
    another = repo.workspace.create_run("supported", CAMPAIGN)
    with another.workspace.transaction() as db:
        assert fulltexts.check_search_admission(db, CAMPAIGN, "search-one") is None
        assert fulltexts.check_search_admission(db, CAMPAIGN, "search-two") is not None
    assert usage(another)["search_operations"] == 1


def test_cross_run_counts_share_only_resource_facts_not_material_authority(tmp_path):
    repo = setup(tmp_path)
    saved = capture(repo, "first")
    fact = fulltexts.record(repo, "first", saved)
    another = repo.workspace.create_run("supported", CAMPAIGN)
    same = capture(another, "second", source_id="other-run-source")
    fulltexts.record(another, "second", same)
    assert usage(another) == {"completed_unique": 1, "pending": 0, "used": 1,
        "max_fulltexts": 15, "max_searches": 12, "search_operations": 0}
    with pytest.raises(FrameworkError) as foreign_operation:
        fulltexts.record(another, "first", saved)
    assert foreign_operation.value.code == "unauthorized"
    with pytest.raises(FrameworkError) as foreign_blob:
        another.blobs.get(ScopedBlob.model_validate_json(fact["response_ref"]))
    assert foreign_blob.value.code == "unauthorized"


def test_two_connections_competing_for_last_potential_fulltext_are_serialized(tmp_path):
    repo = setup(tmp_path, max_fulltexts=1)
    prepare(repo, "left"); prepare(repo, "right")
    barrier = Barrier(2)
    def claim(identity):
        workspace = Workspace(repo.workspace.root)
        barrier.wait(timeout=10)
        with workspace.transaction() as db:
            reason = fulltexts.check_fetch_admission(db, CAMPAIGN, identity)
            if reason is None:
                # The host ledger owns this update, in the same transaction as the check.
                db.execute("UPDATE operations SET phase='dispatching',send_count=1,hold=60,slot_active=1 WHERE operation_id=?", (identity,))
            return reason
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, ("left", "right")))
    assert sum(reason is None for reason in results) == 1
    assert usage(repo)["pending"] == usage(repo)["used"] == 1


def test_unknown_stays_reserved_while_prepared_and_not_sent_do_not_count(tmp_path):
    repo = setup(tmp_path, max_fulltexts=1)
    ledger = prepare(repo, "unknown")
    ledger.claim("unknown"); ledger.unknown("unknown", "Saved outcome remains unknown")
    prepare(repo, "prepared")
    prepare(repo, "not-sent")
    ledger.claim("not-sent"); ledger.not_sent("not-sent", "Confirmed before HTTP")
    before = ledger.row("unknown")
    assert usage(repo)["pending"] == 1
    fulltexts.backfill_saved(repo.workspace, CAMPAIGN)
    assert ledger.row("unknown") == before and before["reserved_microusd"] == 60 and before["slot_active"]
    with repo.workspace.transaction() as db:
        assert fulltexts.check_fetch_admission(db, CAMPAIGN, "prepared") is not None


CAPTURE_CHILD = r'''
import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
sys.path.insert(0,str(Path(sys.argv[1]).parent/'tests'/'framework'))
from offline_guard import install_network_guard
install_network_guard()
from edara.framework.storage.workspace import Workspace
from edara.framework.storage.resources import ResourceLedger
from test_fulltexts import response
repo=Workspace(sys.argv[2]).run(sys.argv[3])
ledger=ResourceLedger(repo)
assert ledger.claim('interrupted').status=='granted'
ledger.capture('interrupted',response())
os._exit(88)
'''


def test_saved_raw_exit_backfills_without_resending_or_changing_old_scientific_facts(tmp_path):
    repo = setup(tmp_path, max_fulltexts=1)
    prepare(repo, "interrupted")
    source = Path(__file__).resolve().parents[2] / "src"
    child = subprocess.run([sys.executable, "-c", CAPTURE_CHILD, str(source), str(repo.workspace.root), repo.run_id],
        capture_output=True, text=True, timeout=30)
    assert child.returncode == 88, child.stdout + child.stderr
    reopened = Workspace(repo.workspace.root).run(repo.run_id)
    assert usage(reopened)["pending"] == 1 and usage(reopened)["completed_unique"] == 0
    tables = ("operations", "attempts", "rate_events", "consumption", "materials", "reads", "commits",
              "decisions", "tasks", "sources", "documents", "science_reads")
    def retained():
        with reopened.workspace.connection() as db:
            return {name: [tuple(row) for row in db.execute("SELECT * FROM " + name + " ORDER BY rowid")] for name in tables}
    before = retained()
    classified = fulltexts.backfill_saved(reopened.workspace, CAMPAIGN)
    assert classified["classified"] == 1 and classified["usage"]["completed_unique"] == 1
    assert classified["usage"]["pending"] == 0
    assert fulltexts.backfill_saved(reopened.workspace, CAMPAIGN) == classified
    assert retained() == before
    assert ResourceLedger(reopened).row("interrupted")["send_count"] == 1
