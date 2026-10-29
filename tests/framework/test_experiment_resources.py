from __future__ import annotations

import hashlib
import sqlite3

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.experiments.resources import ResourceService, validate_resource_grants
from tests.framework.test_experiment_effects import db, job


def grant(path, raw, visibility=None):
    return {"kind": "local", "path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest(),
            "visibility": visibility or ["executor"], "max_bytes": 1000}


def test_resource_queries_are_readonly_and_missing_grant_cannot_import(db, tmp_path):
    root = tmp_path / "not-created"
    service = ResourceService(db.conn, root)
    assert service.list() == [] and service.snapshot() == {"resources": []}
    assert not root.exists()
    source = tmp_path / "source.json"
    source.write_bytes(b'{"a":1}')
    service.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0):
        with pytest.raises(FrameworkError, match="frozen resource grant"):
            service.import_local(job(db), path=source, expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(), max_bytes=1000)
        assert service.list() == [] and not root.exists()


def test_content_frozen_and_evaluator_visibility_enforced(db, tmp_path):
    source = tmp_path / "truth.json"
    raw = b'{"hidden":7}'
    source.write_bytes(raw)
    authorization = grant(source, raw, ["evaluator"])
    service = ResourceService(db.conn, tmp_path / "frozen")
    service.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0, config={"resource_grants": [authorization]}):
        identity = job(db)
        admitted = service.import_local(identity, path=source, expected_sha256=authorization["sha256"], visibility=["evaluator"], max_bytes=1000)
        source.write_bytes(b"changed source")
        assert service.read(admitted["resource_id"], "evaluator") == raw
        with pytest.raises(FrameworkError, match="not visible"):
            service.read(admitted["resource_id"], "executor")
        with pytest.raises(FrameworkError, match="changed before admission"):
            service.import_local(identity, path=source, expected_sha256=authorization["sha256"], visibility=["evaluator"], max_bytes=1000)
        service._path(authorization["sha256"]).write_bytes(b"tampered")
        with pytest.raises(FrameworkError, match="content hash"):
            service.read(admitted["resource_id"], "evaluator")


def test_public_download_exact_grant_once_and_zero_hidden_redirect(db, tmp_path, monkeypatch):
    raw, urls = b"public fixture", []
    def handle(request):
        urls.append(str(request.url))
        return httpx.Response(200, content=raw)
    url = "https://public.example.invalid/frozen.dat"
    service = ResourceService(db.conn, tmp_path / "resources", transport=httpx.MockTransport(handle))
    service.initialize()
    monkeypatch.setattr(service, "_public_url", lambda value: None)
    authorization = {"kind": "public_http", "url": url, "sha256": hashlib.sha256(raw).hexdigest(), "visibility": ["subject"], "max_bytes": 1000, "license_basis": "CC0 fixture permission"}
    with execution_scope(db, kind="experiment", config={"resource_grants": [authorization]}, budget_microusd=0):
        identity = job(db)
        value = service.download(identity, url=url, expected_sha256=authorization["sha256"], visibility=["subject"], max_bytes=1000)
        assert service.download(identity, url=url, expected_sha256=authorization["sha256"], visibility=["subject"], max_bytes=1000) == value
        assert service.read(value["resource_id"], "subject") == raw and urls == [url]
        with pytest.raises(FrameworkError):
            service.download(identity, url=url + "?other=1", expected_sha256=authorization["sha256"], visibility=["subject"], max_bytes=1000)
        assert urls == [url]


@pytest.mark.parametrize("value", [True, "10", 10.5, -1])
def test_resource_grant_sizes_are_not_coerced(tmp_path, value):
    item = grant(tmp_path / "input", b"x") | {"max_bytes": value}
    with pytest.raises(ValueError):
        validate_resource_grants([item])


def test_revocation_is_append_only_and_prevents_further_consumption(db, tmp_path):
    source = tmp_path / "source.json"
    source.write_bytes(b'{"actual":1}')
    authorization = grant(source, source.read_bytes())
    service = ResourceService(db.conn, tmp_path / "frozen")
    service.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0, config={"resource_grants": [authorization]}):
        identity = job(db)
        resource = service.import_local(identity, path=source, expected_sha256=authorization["sha256"], max_bytes=1000)
        original = db.fetchone("SELECT payload_json FROM experiment_resources")["payload_json"]
        assert service.revoke(resource["resource_id"], job_id=identity, reason="Source license withdrawn")["status"] == "revoked"
        with pytest.raises(FrameworkError, match="no longer usable"):
            service.read(resource["resource_id"], "executor")
        with pytest.raises(FrameworkError):
            service.import_local(identity, path=source, expected_sha256=authorization["sha256"], max_bytes=1000)
        assert db.fetchone("SELECT payload_json FROM experiment_resources")["payload_json"] == original


def test_expired_grant_does_not_create_effect_or_copy(db, tmp_path):
    source = tmp_path / "expired.json"
    source.write_bytes(b"fixture")
    authorization = grant(source, source.read_bytes()) | {"expires_at": "2000-01-01T00:00:00Z"}
    service = ResourceService(db.conn, tmp_path / "frozen")
    service.initialize()
    with execution_scope(db, kind="experiment", budget_microusd=0, config={"resource_grants": [authorization]}):
        with pytest.raises(FrameworkError, match="expired"):
            service.import_local(job(db), path=source, expected_sha256=authorization["sha256"], max_bytes=1000)
        assert not service.list() and db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
