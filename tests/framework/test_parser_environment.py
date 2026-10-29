"""The isolated parser must retain the selected virtual environment."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import venv

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.parser import DoclingParser


@pytest.mark.skipif(os.name == "nt", reason="POSIX virtualenv executable symlinks")
def test_parser_checks_packages_in_selected_symlink_virtualenv(tmp_path):
    environment = tmp_path / "parser-env"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
    python = environment / "bin" / "python"
    assert python.is_symlink()
    result = subprocess.run(
        [str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        capture_output=True, text=True, check=True, timeout=30,
    )
    distribution = Path(result.stdout.strip()) / "parser_environment_fixture-1.0.dist-info"
    distribution.mkdir()
    (distribution / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: parser-environment-fixture\nVersion: 1.0\n",
        encoding="utf-8",
    )
    resources = tmp_path / "resources"
    resources.mkdir()
    parser = DoclingParser(python, resources, tmp_path / "workspace", "0" * 64)
    manifest = {"python": sys.version.split()[0],
                "packages": {"parser-environment-fixture": "1.0"}}

    parser._verify_environment(manifest)
    with pytest.raises(FrameworkError, match="environment differs"):
        parser._verify_environment({**manifest, "packages": {}})


def test_parser_rejects_missing_explicit_interpreter(tmp_path):
    resources = tmp_path / "resources"
    resources.mkdir()
    with pytest.raises(FileNotFoundError):
        DoclingParser(tmp_path / "missing-python", resources, tmp_path / "workspace", "0" * 64)
