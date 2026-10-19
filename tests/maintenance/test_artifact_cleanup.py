from __future__ import annotations

import hashlib
import json
import os
import subprocess
import pytest
from tools import artifact_cleanup as cleanup
from tools import test_runner

def _session(tmp_path, monkeypatch, name="a" * 12, exit_code=0):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    test_root = tmp_path / "test-sessions"
    session = test_runner.create_test_session(repo_root=repo, test_root=test_root, session_id=name)
    (session.basetemp / "scratch.txt").write_text("reproducible scratch", encoding="utf-8")
    test_runner.finish_test_session(session, exit_code=exit_code)
    monkeypatch.setattr(cleanup, "_pid_active", lambda pid: False)
    return repo, test_root, session


def _proposal(tmp_path, repo, rows):
    report = {"schema_version": cleanup.INVENTORY_SCHEMA, "repo_root": str(repo), "entries": rows}
    payload = cleanup.proposal(report)
    raw = cleanup.canonical_bytes(payload)
    path = tmp_path / "proposal.json"
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def test_inventory_never_authorizes_unowned_or_failed_artifacts(tmp_path, monkeypatch):
    repo, root, session = _session(tmp_path, monkeypatch, exit_code=1)
    failed = cleanup.inspect_entry(repo, session.path, test_root=root)
    assert failed["recommendation"] == "preserve"
    other = tmp_path / "old-run"
    other.mkdir()
    (other / "negative-result.json").write_text('{"result": "negative"}')
    unowned = cleanup.inspect_entry(repo, other)
    assert unowned["recommendation"] == "review_required"
    _, digest = _proposal(tmp_path, repo, [failed, unowned])
    assert digest
    assert json.loads((tmp_path / "proposal.json").read_bytes())["entries"] == []
    assert session.path.exists() and other.exists()


def test_only_explicit_approved_subset_is_removed(tmp_path, monkeypatch):
    repo, root, first = _session(tmp_path, monkeypatch)
    _, _, second = _session(tmp_path, monkeypatch, name="b" * 12)
    rows = [cleanup.inspect_entry(repo, item.path, test_root=root) for item in (first, second)]
    proposal, digest = _proposal(tmp_path, repo, rows)
    receipt = cleanup.execute_approved(proposal, manifest_sha256=digest,
                                      approved_ids=[rows[0]["entry_id"]], receipt_path=tmp_path / "receipt.json")
    assert not first.path.exists() and second.path.exists()
    assert [row["entry_id"] for row in receipt["results"]] == [rows[0]["entry_id"]]
    assert receipt["results"][0]["status"] == "deleted"
    assert receipt["results"][0]["logical_bytes_removed"] == rows[0]["logical_bytes"]


@pytest.mark.parametrize("drift", ["contents", "empty_directory", "active_owner", "unknown_owner", "approval_hash"])
def test_drift_or_uncertain_ownership_refuses_before_deletion(tmp_path, monkeypatch, drift):
    repo, root, session = _session(tmp_path, monkeypatch)
    row = cleanup.inspect_entry(repo, session.path, test_root=root)
    proposal, digest = _proposal(tmp_path, repo, [row])
    if drift == "contents":
        (session.basetemp / "scratch.txt").write_text("changed")
    elif drift == "empty_directory":
        (session.path / "new-empty").mkdir()
    elif drift == "active_owner":
        monkeypatch.setattr(cleanup, "_pid_active", lambda pid: True)
    elif drift == "unknown_owner":
        monkeypatch.setattr(cleanup, "_pid_active", lambda pid: None)
    else:
        digest = "0" * 64
    with pytest.raises(cleanup.CleanupError):
        cleanup.execute_approved(proposal, manifest_sha256=digest,
                                 approved_ids=[row["entry_id"]], receipt_path=tmp_path / "receipt.json")
    assert session.path.exists()
    assert not (tmp_path / "receipt.json").exists()


def test_nested_git_and_reparse_points_are_not_candidates(tmp_path, monkeypatch):
    repo, root, session = _session(tmp_path, monkeypatch)
    (session.path / ".git").mkdir()
    entry = cleanup.inspect_entry(repo, session.path, test_root=root)
    assert not entry["complete"]
    assert entry["tree_sha256"] is None
    assert entry["recommendation"] != "propose_delete"
    assert ".git" in entry["protected_subtrees"]


def test_partial_failure_is_logged_without_claiming_full_removal(tmp_path, monkeypatch):
    repo, root, session = _session(tmp_path, monkeypatch)
    row = cleanup.inspect_entry(repo, session.path, test_root=root)
    proposal, digest = _proposal(tmp_path, repo, [row])
    receipt_path = tmp_path / "receipt.json"

    def interrupted(path):
        assert json.loads(receipt_path.read_bytes())["results"][0]["status"] == "started"
        (session.basetemp / "scratch.txt").unlink()
        raise OSError("simulated partial deletion")

    monkeypatch.setattr(test_runner, "_remove_owned_tree", interrupted)
    receipt = cleanup.execute_approved(proposal, manifest_sha256=digest,
                                      approved_ids=[row["entry_id"]], receipt_path=receipt_path)
    assert receipt["results"][0]["status"] == "failed"
    assert receipt["results"][0]["logical_bytes_removed"] is None
    assert session.path.exists()


def test_receipt_cannot_be_placed_in_candidate(tmp_path, monkeypatch):
    repo, root, session = _session(tmp_path, monkeypatch)
    row = cleanup.inspect_entry(repo, session.path, test_root=root)
    proposal, digest = _proposal(tmp_path, repo, [row])
    with pytest.raises(cleanup.CleanupError, match="Receipt"):
        cleanup.execute_approved(proposal, manifest_sha256=digest,
                                 approved_ids=[row["entry_id"]], receipt_path=session.path / "receipt.json")
    assert session.path.exists()


def test_duplicate_pdf_report_does_not_authorize_deletion(tmp_path):
    for name in ("first.pdf", "second.pdf"):
        (tmp_path / name).write_bytes(b"same original bytes")
    (tmp_path / "verdict.json").write_text('{"verdict":"rejected"}', encoding="utf-8")
    report = cleanup.duplicate_pdf_inventory(tmp_path)
    assert report["files_scanned"] == 2
    assert report["unique_content_count"] == 1
    assert report["duplicate_logical_bytes"] == len(b"same original bytes")
    assert report["estimated_reclaimable_bytes"] is None
    assert report["reference_closure"] == "not_verified"
    assert report["deletion_authorized"] is False
    assert (tmp_path / "first.pdf").exists() and (tmp_path / "second.pdf").exists()


def test_failed_scratch_requires_separate_exact_review_and_does_not_change_gc(tmp_path, monkeypatch):
    repo, root, session = _session(tmp_path, monkeypatch, exit_code=1)
    ordinary = cleanup.inspect_entry(repo, session.path, test_root=root)
    assert ordinary["recommendation"] == "preserve"
    assert test_runner.build_gc_manifest(repo_root=repo, test_root=root)["candidates"] == []
    row = cleanup.review_terminal_test_session(repo, session.path, test_root=root)
    assert row["recommendation"] == "propose_delete"
    assert row["terminal_state"] == "failed" and row["exit_code"] == 1
    assert row["diagnostic_loss"]
    path, digest = _proposal(tmp_path, repo, [row])
    assert session.path.exists()
    receipt = cleanup.execute_approved(path, manifest_sha256=digest,
        approved_ids=[row["entry_id"]], receipt_path=tmp_path / "receipt.json")
    assert receipt["results"][0]["status"] == "deleted"
    assert not session.path.exists()


@pytest.mark.parametrize("unsafe", ["active", "unknown_process", "protected", "foreign_root", "drift"])
def test_terminal_scratch_review_preserves_unsafe_or_changed_sessions(tmp_path, monkeypatch, unsafe):
    repo, root, session = _session(tmp_path, monkeypatch, exit_code=1)
    row = cleanup.review_terminal_test_session(repo, session.path, test_root=root)
    path, digest = _proposal(tmp_path, repo, [row])
    if unsafe in {"active", "unknown_process"}:
        monkeypatch.setattr(cleanup, "_pid_active", lambda pid: True if unsafe == "active" else None)
    elif unsafe == "protected":
        (session.basetemp / ".git").mkdir()
    elif unsafe == "foreign_root":
        marker = session.path / test_runner.MARKER_NAME
        value = json.loads(marker.read_bytes())
        value["repo_root_identity"] = "foreign repository"
        marker.write_bytes(cleanup.canonical_bytes(value))
    else:
        (session.basetemp / "scratch.txt").write_text("another attempt")
    with pytest.raises(cleanup.CleanupError):
        cleanup.execute_approved(path, manifest_sha256=digest,
            approved_ids=[row["entry_id"]], receipt_path=tmp_path / "receipt.json")
    assert session.path.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory-junction boundary")
def test_real_junction_refuses_review_without_following_external_target(tmp_path, monkeypatch):
    repo, root, session = _session(tmp_path, monkeypatch, exit_code=1)
    outside = tmp_path / "retained-source"
    outside.mkdir()
    (outside / "original.txt").write_text("retain original bytes")
    link = session.basetemp / "junction"
    assert link.absolute().is_relative_to(session.path.absolute())
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                            capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    try:
        row = cleanup.review_terminal_test_session(repo, session.path, test_root=root)
        assert row["recommendation"] == "preserve"
        assert row["complete"] is False
        assert (outside / "original.txt").read_text() == "retain original bytes"
    finally:
        # Remove only the newly-created junction entry, never recurse into it.
        assert link.absolute().parent == session.basetemp.absolute()
        os.rmdir(cleanup.filesystem_path(link))
