"""Pinned local Docker SDK transport without ambient config or credentials."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from pydantic import Field, model_validator

from edara.artifacts import atomic_write_bytes
from ..domain.contracts import Contract, FrameworkError
from ..storage.blobs import canonical, check_root


class DockerConfig(Contract):
    endpoint: str
    image_id: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    environment_id: str
    api_version: str = "1.56"
    timeout_seconds: int = Field(default=15, gt=0, le=60)

    @model_validator(mode="after")
    def local_only(self):
        pipe = re.fullmatch(r"npipe:////\./pipe/[A-Za-z0-9_.-]+", self.endpoint)
        unix = self.endpoint.startswith("unix:///") and ".." not in self.endpoint.split("/")
        if not (pipe or unix) or not self.environment_id:
            raise ValueError("An explicit local Docker pipe/socket and environment identity are required")
        return self


def local_client(endpoint: str, api_version: str = "1.56", timeout: int = 15):
    """Use SDK methods/adapters, bypassing its implicit ~/.docker configuration.

    docker.APIClient.__init__ unconditionally loads auth and proxy config. This
    small pinned transport constructor supplies every field those methods use;
    no global monkeypatch or temporary process environment is involved.
    """
    import docker
    from docker.auth import AuthConfig
    from docker.utils.proxy import ProxyConfig
    import requests

    if not (re.fullmatch(r"npipe:////\./pipe/[A-Za-z0-9_.-]+", endpoint)
            or endpoint.startswith("unix:///")):
        raise FrameworkError("unauthorized_endpoint", "Only an explicit local Docker socket is allowed.")
    client = docker.APIClient.__new__(docker.APIClient)
    requests.Session.__init__(client)
    client.trust_env = False
    client.timeout = timeout
    client.headers["User-Agent"] = "edara-local/docker-sdk-7.2.0"
    client._version = api_version
    client._general_configs = {}
    client._proxy_configs = ProxyConfig.from_dict({})
    client._auth_configs = AuthConfig({})
    client.credstore_env = {}
    if endpoint.startswith("npipe:"):
        from docker.transport import NpipeHTTPAdapter
        adapter = NpipeHTTPAdapter(endpoint, timeout, pool_connections=1, max_pool_size=1)
        client.base_url = "http+docker://localnpipe"
    else:
        from docker.transport import UnixHTTPAdapter
        adapter = UnixHTTPAdapter(endpoint.replace("unix://", "http+unix://", 1), timeout,
                                  pool_connections=1, max_pool_size=1)
        client.base_url = "http+docker://localhost"
    client._custom_adapter = adapter
    client.mount("http+docker://", adapter)
    client._unmount("http://", "https://")
    return client


def prepare_environment(endpoint: str, image_reference: str, destination: Path, *,
                        pull: bool = False, api_version: str = "1.56") -> dict:
    """Explicit preparation only. Experiment execution never invokes this helper."""
    import docker
    destination = check_root(destination)
    client = local_client(endpoint, api_version)
    try:
        if pull:
            for event in client.pull(image_reference, stream=True, decode=True):
                if event.get("error"):
                    raise FrameworkError("image_prepare_failed", event["error"])
        image = client.inspect_image(image_reference)
        if image.get("Os") != "linux" or image.get("Architecture") not in {"amd64", "arm64"}:
            raise FrameworkError("unsupported_environment", "A Linux CPU image is required.")
        runner = Path(__file__).parents[1] / "experiments" / "runner.py"
        identity = {"image_id": image["Id"], "repo_digests": image.get("RepoDigests", []),
                    "os": image["Os"], "architecture": image["Architecture"],
                    "sdk_version": docker.__version__, "runner_sha256": hashlib.sha256(runner.read_bytes()).hexdigest(),
                    "dependency_lock": "python-standard-library-only"}
        environment_id = "environment-" + hashlib.sha256(canonical(identity)).hexdigest()
        receipt = {"environment_id": environment_id, "identity": identity, "purpose": "environment_preparation",
                   "checks": ["local_image_present", "linux_cpu", "immutable_image_id", "runner_hashed"],
                   "ready": True, "config": DockerConfig(endpoint=endpoint, image_id=image["Id"],
                       environment_id=environment_id, api_version=api_version).model_dump(mode="json")}
        raw = canonical(receipt)
        if destination.exists() and destination.read_bytes() != raw:
            raise FrameworkError("identity_conflict", "Environment receipts cannot be overwritten.")
        atomic_write_bytes(destination, raw)
        return receipt
    finally:
        client.close()
