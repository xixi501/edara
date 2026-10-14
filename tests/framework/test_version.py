import shutil
from types import SimpleNamespace

import pytest

from edara.framework import version


@pytest.fixture
def runtime_identity(tmp_path, monkeypatch):
    root = tmp_path / "edara"
    (root / "framework").mkdir(parents=True)
    for name in ("framework/version.py", "framework/worker.py",
                 "artifacts.py", "path_utils.py", "errors.py"):
        (root / name).write_text("original source\n", encoding="utf-8")
    monkeypatch.setattr(version, "__file__", str(root / "framework/version.py"))
    installed = dict.fromkeys(("langgraph", "langchain", "langgraph-checkpoint-sqlite",
                              "pydantic", "packaging", "langchain-core", "shared-dep"), "1.0")
    declared = {
        "langchain": ["LangChain_Core>=1", "pytest>=8; extra == 'test'",
                      "inactive-package>=1; python_version < '1.0'"],
        "langchain-core": ["Shared_Dep>=1", "setuptools>=60; extra == 'build'"],
        "langgraph": ["shared-dep>=1", "packaging>=1"],
        "shared-dep": ["langgraph>=1"],
    }
    def installed_version(name):
        try:
            return installed[name]
        except KeyError as error:
            raise version.PackageNotFoundError(name) from error

    monkeypatch.setattr(version, "version", installed_version)
    monkeypatch.setattr(version, "requires", lambda name: declared.get(name))
    return root, installed, declared


@pytest.mark.parametrize("name", ["framework/worker.py", "artifacts.py",
                                 "path_utils.py", "errors.py"])
def test_source_identity_binds_framework_and_shared_code(runtime_identity, name):
    root, _, _ = runtime_identity
    original = version.source_version()
    (root / name).write_text("changed source\n", encoding="utf-8")
    assert version.source_version() != original


def test_source_identity_tracks_default_transitive_runtime_dependencies(runtime_identity):
    _, installed, declared = runtime_identity
    original = version.source_version()
    assert version._runtime_dependencies() == installed
    installed["shared-dep"] = "2.0"
    assert version.source_version() != original
    installed["shared-dep"] = "1.0"
    declared["shared-dep"].append("additional-runtime>=1")
    installed["additional-runtime"] = "1.0"
    assert version.source_version() != original


def test_source_identity_excludes_unrelated_and_inactive_dependencies(runtime_identity):
    _, installed, _ = runtime_identity
    original = version.source_version()
    installed.update({"pytest": "99.0", "setuptools": "99.0", "inactive-package": "99.0"})
    assert version.source_version() == original


def test_source_identity_binds_optional_docker_and_its_dependencies(runtime_identity):
    _, installed, declared = runtime_identity
    without_docker = version.source_version()
    installed.update({"docker": "7.2.0", "requests": "2.32.0"})
    declared["docker"] = ["requests>=2.26"]
    with_docker = version.source_version()
    assert with_docker != without_docker
    installed["requests"] = "2.33.0"
    assert version.source_version() != with_docker


def test_source_identity_is_portable_and_binds_python_patch(runtime_identity, tmp_path, monkeypatch):
    root, _, _ = runtime_identity
    original = version.source_version()
    other = tmp_path / "other" / "edara"
    shutil.copytree(root, other)
    monkeypatch.setattr(version, "__file__", str(other / "framework/version.py"))
    assert version.source_version() == original
    current = version.sys.version_info
    monkeypatch.setattr(version, "sys", SimpleNamespace(
        version_info=(current.major, current.minor, current.micro + 1)))
    assert version.source_version() != original
