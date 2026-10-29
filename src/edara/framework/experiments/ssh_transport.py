"""Explicit-key SSH Docker transport and immutable staging; no ambient SSH config."""
from __future__ import annotations

import hashlib
import os
from pathlib import PurePosixPath
import stat
from urllib.parse import urlsplit

from pydantic import Field, model_validator
from ..domain.contracts import Contract, FrameworkError


class SSHSettings(Contract):
    key_file_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    host_key: str = Field(min_length=10)
    remote_root: str = Field(min_length=2)
    passphrase_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")

    @model_validator(mode="after")
    def explicit(self):
        path = PurePosixPath(self.remote_root)
        if (not path.is_absolute() or str(path) == "/" or any(p in {".", ".."} for p in self.remote_root.split("/"))
                or "\\" in self.remote_root or "\x00" in self.remote_root):
            raise ValueError("SSH staging needs an explicit absolute non-root directory")
        import base64
        parts = self.host_key.split()
        if len(parts) != 2 or not parts[0].startswith(("ssh-", "ecdsa-")):
            raise ValueError("SSH requires one explicit public host key")
        try:
            base64.b64decode(parts[1], validate=True)
        except ValueError as error:
            raise ValueError("Invalid public host key encoding") from error
        return self


def adapter(config):
    """Reuse Docker's channel transport, replacing ambient key/config discovery."""
    import paramiko
    from docker.transport.sshconn import SSHHTTPAdapter
    address = urlsplit(config.endpoint)
    settings = config.ssh
    key_path = os.environ.get(settings.key_file_env)
    if not key_path:
        raise FrameworkError("credential_unavailable", "The selected SSH key reference is not configured")
    passphrase = os.environ.get(settings.passphrase_env) if settings.passphrase_env else None

    class ExplicitSSHAdapter(SSHHTTPAdapter):
        def _create_paramiko_client(self, base_url):
            self.ssh_client = paramiko.SSHClient()
            host = address.hostname if address.port in (None, 22) else f"[{address.hostname}]:{address.port}"
            entry = paramiko.hostkeys.HostKeyEntry.from_line(host + " " + settings.host_key)
            if entry is None:
                raise FrameworkError("ssh_host_key_invalid", "Configured SSH host key is invalid")
            self.ssh_client.get_host_keys().add(host, entry.key.get_name(), entry.key)
            self.ssh_client.set_missing_host_key_policy(paramiko.RejectPolicy())
            self.ssh_params = {"hostname": address.hostname, "port": address.port or 22,
                "username": address.username, "key_filename": key_path, "passphrase": passphrase,
                "look_for_keys": False, "allow_agent": False, "timeout": config.timeout_seconds,
                "auth_timeout": config.timeout_seconds, "banner_timeout": config.timeout_seconds}

    try:
        return ExplicitSSHAdapter(config.endpoint, timeout=config.timeout_seconds, pool_connections=1, max_pool_size=1)
    except paramiko.AuthenticationException as error:
        raise FrameworkError('credential_unavailable', 'The selected SSH credentials were rejected') from error
    except paramiko.BadHostKeyException as error:
        raise FrameworkError('ssh_host_key_mismatch', 'Remote host identity differs from the authorized key') from error
    except paramiko.SSHException as error:
        raise FrameworkError('environment_unavailable', 'The authorized SSH Docker connection is unavailable') from error


def stage(client, settings, relative_root, files, *, verify_only=False):
    """Copy only frozen bytes below the user-selected SFTP root, never execute code."""
    sftp = client.open_sftp()
    root = PurePosixPath(settings.remote_root)
    try:
        if not stat.S_ISDIR(sftp.lstat(str(root)).st_mode):
            raise FrameworkError("ssh_staging_unavailable", "Selected remote staging root is not a directory")
        destination = root / relative_root
        for name, raw in files.items():
            path = destination / name
            for parent in list(path.parents)[::-1]:
                if parent == root or root not in parent.parents:
                    continue
                try:
                    info = sftp.lstat(str(parent))
                except FileNotFoundError:
                    if verify_only:
                        raise FrameworkError("input_missing", "Remote frozen directory is missing")
                    sftp.mkdir(str(parent), mode=0o700)
                    info = sftp.lstat(str(parent))
                if not stat.S_ISDIR(info.st_mode):
                    raise FrameworkError("unsafe_path", "Remote staging includes a non-directory or link")
            try:
                info = sftp.lstat(str(path))
            except FileNotFoundError:
                if verify_only:
                    raise FrameworkError("input_missing", "Original remote staged file is missing")
                with sftp.open(str(path), "wx") as handle:
                    handle.write(raw)
                info = sftp.lstat(str(path))
            if not stat.S_ISREG(info.st_mode) or info.st_size != len(raw):
                raise FrameworkError("input_identity_conflict", "Remote frozen input is not the expected regular file")
            with sftp.open(str(path), "rb") as handle:
                actual = hashlib.sha256()
                remaining = len(raw)
                while remaining:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise FrameworkError("input_identity_conflict", "Remote input is truncated")
                    actual.update(chunk)
                    remaining -= len(chunk)
                if actual.hexdigest() != hashlib.sha256(raw).hexdigest():
                    raise FrameworkError("input_identity_conflict", "Remote frozen bytes differ")
        return str(destination)
    finally:
        sftp.close()
