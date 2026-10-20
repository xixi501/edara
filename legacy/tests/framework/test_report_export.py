"""Real publication crash windows and immutable output-directory boundaries."""
import hashlib
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.reporting import export


FILES = {"report.md": "已审报告 / Reviewed report\n".encode(), "assets/observations.json": b'{"n":4}\n',
         "source/report.tex": b"reviewed source", "report.pdf": b"%PDF-fixture"}


def times(directory):
    return {path.relative_to(directory).as_posix(): path.stat().st_mtime_ns
            for path in directory.rglob("*") if path.is_file()}


def test_inventory_is_complete_fsynced_and_repeated_publication_never_rewrites(tmp_path, monkeypatch):
    root = tmp_path / "exports"
    syncs = []
    real_sync = export.os.fsync
    def sync(descriptor):
        syncs.append(descriptor)
        return real_sync(descriptor)
    monkeypatch.setattr(export.os, "fsync", sync)
    checkpoints = []
    def fault(point):
        checkpoints.append(point)
        if point == "before_publish":
            assert not (root / "delivery-a").exists()
            assert len(syncs) >= len(FILES) + 1
    result = export.publish_bundle(root, "delivery-a", FILES, fault)
    assert checkpoints == ["before_publish", "after_publish"]
    assert len(result) == len(FILES) + 1
    inventory = json.loads((root / "delivery-a" / export.INVENTORY).read_bytes())
    assert {entry["path"] for entry in inventory["files"]} == set(FILES)
    assert export.INVENTORY not in {entry["path"] for entry in inventory["files"]}
    inventory_entry = next(item for item in result if item.path == export.INVENTORY)
    assert inventory_entry.sha256 == hashlib.sha256((root / "delivery-a" / export.INVENTORY).read_bytes()).hexdigest()
    before = times(root / "delivery-a")
    assert export.publish_bundle(root, "delivery-a", dict(reversed(list(FILES.items())))) == result
    assert export.verify_bundle(root / "delivery-a") == result
    assert before == times(root / "delivery-a")
    assert not list(root.glob(".*.staging-*"))
    with pytest.raises(FrameworkError):
        export.publish_bundle(root, "delivery-a", {**FILES, "report.md": b"different"})
    assert before == times(root / "delivery-a")


@pytest.mark.parametrize("point", ["before_publish", "after_publish"])
def test_real_process_exit_resumes_the_original_complete_files(tmp_path, point):
    root = tmp_path / "exports"
    code = r'''
import json,os,sys
from pathlib import Path
from edara.framework.reporting.export import publish_bundle
root=Path(sys.argv[1]);point=sys.argv[2]
files={"report.md":"已审报告 / Reviewed report\n".encode(),"assets/observations.json":b'{"n":4}\n',"source/report.tex":b"reviewed source","report.pdf":b"%PDF-fixture"}
def crash(boundary):
    if boundary==point: os._exit(73)
publish_bundle(root,"delivery-a",files,crash)
'''
    child = subprocess.run([sys.executable, "-c", code, str(root), point], capture_output=True, timeout=30)
    assert child.returncode == 73, child.stderr.decode(errors="replace")
    final = root / "delivery-a"
    if point == "before_publish":
        assert not final.exists()
        stage, = root.glob(".delivery-a.staging-*")
        original = times(stage)
    else:
        assert final.is_dir()
        assert len(export.verify_bundle(final)) == len(FILES) + 1
        original = times(final)
    result = export.publish_bundle(root, "delivery-a", FILES)
    assert result == export.verify_bundle(final)
    assert times(final) == original
    assert not list(root.glob(".delivery-a.staging-*"))


def test_prepared_identity_cannot_be_reused_for_different_content(tmp_path):
    def stop(point):
        if point == "before_publish":
            raise InterruptedError("saved staging boundary")
    root = tmp_path / "exports"
    with pytest.raises(InterruptedError):
        export.publish_bundle(root, "delivery-a", FILES, stop)
    with pytest.raises(FrameworkError):
        export.publish_bundle(root, "delivery-a", {**FILES, "report.md": b"changed"})
    assert not (root / "delivery-a").exists()
    assert export.publish_bundle(root, "delivery-a", FILES) == export.verify_bundle(root / "delivery-a")


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/absolute", r"..\escape", "a/../escape",
                                  "a/./file", "a//file", "a/file:stream", "CON", "nul.txt", "trailing.",
                                  "trailing ", "a\x00b", "bundle-inventory.json", ".bundle-publication.json"])
def test_unsafe_members_are_rejected_before_writing(tmp_path, name):
    with pytest.raises(FrameworkError):
        export.publish_bundle(tmp_path / "exports", "delivery-a", {name: b"payload"})
    assert not (tmp_path / "exports").exists()


@pytest.mark.parametrize("names", [("A.txt", "a.txt"), ("a", "a/b.txt")])
def test_alias_and_file_directory_collisions_fail_before_writing(tmp_path, names):
    with pytest.raises(FrameworkError):
        export.publish_bundle(tmp_path / "exports", "delivery-a", {name: b"payload" for name in names})


def test_existing_user_directory_and_publication_race_are_never_overwritten(tmp_path):
    root = tmp_path / "exports"
    final = root / "delivery-a"
    final.mkdir(parents=True)
    with pytest.raises(FrameworkError):
        export.publish_bundle(root, "delivery-a", FILES)
    assert list(final.iterdir()) == []
    final.rmdir()
    def race(point):
        if point == "before_publish":
            final.mkdir()
            (final / "user-file.txt").write_bytes(b"preserve user bytes")
    with pytest.raises(FrameworkError):
        export.publish_bundle(root, "delivery-a", FILES, race)
    assert (final / "user-file.txt").read_bytes() == b"preserve user bytes"
    assert not (final / export.INVENTORY).exists()


@pytest.mark.parametrize("change", ["missing", "changed", "extra", "empty_directory", "inventory"])
def test_missing_modified_and_unlisted_files_cannot_verify(tmp_path, change):
    root = tmp_path / "exports"
    export.publish_bundle(root, "delivery-a", FILES)
    directory = root / "delivery-a"
    if change == "missing":
        (directory / "report.md").unlink()
    elif change == "changed":
        (directory / "report.md").write_bytes(b"changed")
    elif change == "extra":
        (directory / "extra.txt").write_bytes(b"unlisted")
    elif change == "empty_directory":
        (directory / "unlisted").mkdir()
    else:
        (directory / export.INVENTORY).write_bytes(b"{}\n")
    with pytest.raises(FrameworkError):
        export.verify_bundle(directory)


def make_directory_link(link, target, temporary):
    if os.name == "nt":
        script = temporary / "make-junction.ps1"
        script.write_text("param([string]$Link,[string]$Target)\nNew-Item -ItemType Junction -Path $Link -Target $Target -ErrorAction Stop | Out-Null\n", encoding="utf-8")
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-File", str(script), str(link), str(target)],
                       check=True, capture_output=True, timeout=30)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_output_root_and_nested_junctions_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel").write_bytes(b"private original")
    link = tmp_path / "linked-root"
    make_directory_link(link, outside, tmp_path)
    with pytest.raises(FrameworkError):
        export.publish_bundle(link, "delivery-a", FILES)
    assert set(path.name for path in outside.iterdir()) == {"sentinel"}
    root = tmp_path / "exports"
    export.publish_bundle(root, "delivery-a", FILES)
    make_directory_link(root / "delivery-a" / "unlisted-link", outside, tmp_path)
    with pytest.raises(FrameworkError):
        export.verify_bundle(root / "delivery-a")
    assert (outside / "sentinel").read_bytes() == b"private original"


def test_same_id_concurrent_publisher_returns_the_original_without_replacement(tmp_path):
    root = tmp_path / "exports"
    # The second publisher resumes and publishes the complete staged closure
    # while the first is stopped just before its own rename.
    concurrent = []
    def race(point):
        if point == "before_publish":
            concurrent.append(export.publish_bundle(root, "delivery-a", FILES))
    result = export.publish_bundle(root, "delivery-a", FILES, race)
    assert result == concurrent[0] == export.verify_bundle(root / "delivery-a")


def test_prepared_publication_does_not_read_scan_hash_or_write_payloads(tmp_path, monkeypatch):
    root = tmp_path / "exports"
    prepared = export.prepare_bundle(root, "delivery-a", FILES)
    assert prepared.stage is not None and not prepared.destination.exists()
    def forbidden(*args, **kwargs):
        raise AssertionError("Slow payload IO crossed into publication")
    with monkeypatch.context() as guarded:
        for name in ("_verify", "_read_inventory", "_tree", "_write", "_record"):
            guarded.setattr(export, name, forbidden)
        guarded.setattr(Path, "read_bytes", forbidden)
        guarded.setattr(export.hashlib, "sha256", forbidden)
        result = export.publish_prepared_bundle(prepared)
        assert export.publish_prepared_bundle(prepared) == result
    assert result == export.verify_bundle(prepared.destination)
    already_published = export.prepare_bundle(root, "delivery-a", FILES)
    assert already_published.stage is None
    with monkeypatch.context() as guarded:
        guarded.setattr(Path, "read_bytes", forbidden)
        guarded.setattr(export.hashlib, "sha256", forbidden)
        assert export.publish_prepared_bundle(already_published) == result


def test_replaced_prepared_directory_or_inventory_requires_new_preparation(tmp_path):
    root = tmp_path / "exports"
    prepared = export.prepare_bundle(root, "delivery-a", FILES)
    with pytest.raises(FrameworkError):
        export.publish_prepared_bundle(replace(prepared, bundle_id="../escape", destination=root / "../escape"))
    with pytest.raises(FrameworkError):
        export.publish_prepared_bundle(replace(prepared, owner_pid=os.getpid() + 1))
    original = prepared.stage
    moved = original.with_name(original.name + "-preserved")
    original.rename(moved)
    original.mkdir()
    (original / export.INVENTORY).write_bytes((moved / export.INVENTORY).read_bytes())
    with pytest.raises(FrameworkError):
        export.publish_prepared_bundle(prepared)
    assert not prepared.destination.exists()
    other = export.prepare_bundle(root, "delivery-b", FILES)
    (other.stage / export.INVENTORY).write_bytes(b"changed")
    with pytest.raises(FrameworkError):
        export.publish_prepared_bundle(other)
    assert not other.destination.exists()


def test_authorized_project_metadata_can_be_included_as_payload(tmp_path):
    files = {**FILES, "code/pyproject.toml": b'[project]\nname="reproduction"\n'}
    result = export.publish_bundle(tmp_path / "exports", "delivery-a", files)
    assert result == export.verify_bundle(tmp_path / "exports" / "delivery-a")
    assert any(item.path == "code/pyproject.toml" for item in result)
