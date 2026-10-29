from __future__ import annotations

import hashlib

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.experiments.environment import EnvironmentService
from edara.framework.experiments.resources import ResourceService
from tests.framework.test_experiment_effects import db, job

IMAGE = "sha256:" + "a" * 64


def _wheel(tmp_path, name="demo-1.0-py3-none-any.whl", raw=b"wheel-bytes"):
    path = tmp_path / name
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def _grant(path, digest):
    return {"kind": "local", "path": str(path.resolve()), "sha256": digest,
            "visibility": ["executor"], "max_bytes": 10000}


def _prepare(db, tmp_path, *, limit=10000, wheels=None, image=IMAGE, request_image=None,
             identity="experiment-job"):
    path, digest = _wheel(tmp_path)
    authorization = _grant(path, digest)
    resources = ResourceService(db.conn, tmp_path / "resources")
    resources.initialize()
    config = {"experiment": {"image_id": image, "dependency_bytes_limit": 10000},
              "resource_grants": [authorization]}
    with execution_scope(db, kind="experiment", budget_microusd=0, config=config):
        identity = job(db, identity)
        resource = resources.import_local(identity, path=path, expected_sha256=digest,
                                          visibility=["executor"], max_bytes=10000)
        service = EnvironmentService(db.conn, tmp_path / "resources")
        payload = {"base_image_id": request_image or image, "dependency_bytes_limit": limit,
                   "wheels": wheels or [{"filename": path.name, "resource_id": resource["resource_id"]}]}
        return service.prepare(identity, payload)


def test_environment_prepares_pinned_offline_wheels_without_host_install(db, tmp_path):
    value = _prepare(db, tmp_path)
    assert value["installation_verified"] is False
    assert value["prepared"] is True
    assert value["requirements"].startswith("demo==1.0 --hash=sha256:")
    assert "pip install --no-index" not in str(value)
    materialized = EnvironmentService(db.conn, tmp_path / "resources").materialize(value["id"])
    assert list(materialized["wheels"]) == ["demo-1.0-py3-none-any.whl"]
    assert materialized["size_bytes"] == 10000


def test_environment_rejects_unfrozen_image_and_missing_capacity(db, tmp_path):
    with pytest.raises(FrameworkError, match="exact frozen local base image"):
        _prepare(db, tmp_path, request_image="sha256:" + "b" * 64)
    with pytest.raises(FrameworkError, match="explicit dependency tmpfs bound"):
        _prepare(db, tmp_path, limit=0, identity="experiment-job-2")


def test_environment_rejects_duplicate_package_and_unsafe_wheel_name(db, tmp_path):
    path, digest = _wheel(tmp_path)
    resources = ResourceService(db.conn, tmp_path / "resources")
    resources.initialize()
    config = {"experiment": {"image_id": IMAGE, "dependency_bytes_limit": 10000},
              "resource_grants": [_grant(path, digest)]}
    with execution_scope(db, kind="experiment", budget_microusd=0, config=config):
        identity = job(db)
        resource = resources.import_local(identity, path=path, expected_sha256=digest,
                                          visibility=["executor"], max_bytes=10000)
        service = EnvironmentService(db.conn, tmp_path / "resources")
        with pytest.raises(FrameworkError, match="exactly one pinned wheel"):
            service.prepare(identity, {
                "base_image_id": IMAGE, "dependency_bytes_limit": 10000,
                "wheels": [{"filename": path.name, "resource_id": resource["resource_id"]},
                           {"filename": "demo-2.0-py3-none-any.whl", "resource_id": resource["resource_id"]}]})
        with pytest.raises(FrameworkError, match="cannot contain directories"):
            service.prepare(identity, {
                "base_image_id": IMAGE, "dependency_bytes_limit": 10000,
                "wheels": [{"filename": "nested/" + path.name, "resource_id": resource["resource_id"]}]})
