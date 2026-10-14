"""Pinned compiler boundaries, local receipts and an opt-in real offline PDF."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import zipfile

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.reporting import compiler
from edara.framework.reporting.render import render_report
from test_report_render import fixture_report


def environment(root):
    root.mkdir()
    def record(name, raw, **fields):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {"path": name, "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw), **fields}
    executable = record("bin/tectonic.exe", b"fixture executable", version="0.17.0")
    members = {"SHA256SUM": b"a" * 64, "latex.ltx": b"fixture package"}
    bundle_path = root / "bundle.zip"
    with zipfile.ZipFile(bundle_path, "w") as archive:
        for name, raw in members.items():
            archive.writestr(name, raw)
    bundle = {"path": "bundle.zip", "sha256": hashlib.sha256(bundle_path.read_bytes()).hexdigest(),
              "size_bytes": bundle_path.stat().st_size,
              "files": [{"path": name, "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)} for name, raw in members.items()]}
    fonts = [record(name, b"fixture font", stage_path=name) for name in sorted(compiler.FONT_NAMES)]
    license = record("LICENSE.txt", b"fixture license")
    result = {"schema_version": compiler.SCHEMA, "root": str(root), "compiler": executable, "bundle": bundle,
              "fonts": fonts, "licenses": [license], "limits": {"timeout_seconds": 30, "max_output_bytes": 1024}}
    result["environment_sha256"] = compiler.environment_fingerprint(result)
    return result


def fake_process(calls, result=0, pdf=b"%PDF-1.5\nfixture\n%%EOF"):
    def execute(command, **kwargs):
        calls.append((command, kwargs))
        output = Path(command[command.index("--outdir") + 1])
        (output / "report.pdf").write_bytes(pdf)
        kwargs["stdout"].write(b"compiler fixture\n")
        return SimpleNamespace(returncode=result)
    return execute


def test_fixed_command_local_bundle_and_saved_receipt_reuse(tmp_path, monkeypatch):
    env = environment(tmp_path / "resources")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "TEXINPUTS", "BIBINPUTS", "TEXMFHOME", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "must-not-reach-compiler")
    calls = []
    monkeypatch.setattr(compiler.subprocess, "run", fake_process(calls))
    sources = {"report.tex": b"trusted renderer output", "references.bib": b""}
    first = compiler.compile_report(sources, env, tmp_path / "work")
    assert first["status"] == "succeeded"
    assert compiler.compile_report(sources, env, tmp_path / "work") == first
    assert len(calls) == 1
    command, options = calls[0]
    assert "--only-cached" in command and "--untrusted" in command
    assert command[command.index("--bundle") + 1].startswith("file://")
    assert "shell" not in options
    assert Path(options["env"]["TEMP"]).is_relative_to(tmp_path / "work")
    assert Path(options["env"]["FONTCONFIG_FILE"]).is_relative_to(tmp_path / "work")
    assert (tmp_path / "work" / "source" / "fonts").as_posix() in Path(options["env"]["FONTCONFIG_FILE"]).read_text()
    assert options["env"]["TECTONIC_UNTRUSTED_MODE"] == "1"
    assert not {"OPENAI_API_KEY", "ANTHROPIC_API_KEY", "TEXINPUTS", "BIBINPUTS", "TEXMFHOME", "HTTPS_PROXY"} & options["env"].keys()
    assert {key.upper() for key in options["env"]} <= compiler._SYSTEM_ENV | {
        "TECTONIC_CACHE_DIR", "XDG_CACHE_HOME", "SOURCE_DATE_EPOCH", "TECTONIC_UNTRUSTED_MODE",
        "FONTCONFIG_FILE", "FONTCONFIG_PATH", "TEMP", "TMP", "TMPDIR"}
    changed = compiler.compile_report({**sources, "report.tex": b"changed"}, env, tmp_path / "work")
    assert changed["status"] == "failed" and len(calls) == 1


def test_missing_resource_and_escape_paths_are_rejected_before_process(tmp_path, monkeypatch):
    env = environment(tmp_path / "resources")
    calls = []
    monkeypatch.setattr(compiler.subprocess, "run", fake_process(calls))
    (Path(env["root"]) / env["fonts"][0]["path"]).write_bytes(b"changed")
    result = compiler.compile_report({"report.tex": b"draft", "references.bib": b""}, env, tmp_path / "work")
    assert result["status"] == "failed" and not calls
    with pytest.raises(FrameworkError):
        compiler.compile_report({"../report.tex": b"escape", "references.bib": b""}, env, tmp_path / "work")


def test_compile_failure_is_separate_and_has_no_hidden_retry(tmp_path, monkeypatch):
    env = environment(tmp_path / "resources")
    calls = []
    monkeypatch.setattr(compiler.subprocess, "run", fake_process(calls, result=2))
    sources = {"report.tex": b"accepted text", "references.bib": b""}
    result = compiler.compile_report(sources, env, tmp_path / "work")
    assert result["status"] == "failed" and "report.pdf" not in result["files"]
    assert result["files"]["compile.stdout.log"] == b"compiler fixture\n"
    assert compiler.compile_report(sources, env, tmp_path / "work") == result
    assert len(calls) == 1 and sources["report.tex"] == b"accepted text"


def test_output_collection_bound_and_unowned_directory(tmp_path, monkeypatch):
    env = environment(tmp_path / "resources")
    calls = []
    monkeypatch.setattr(compiler.subprocess, "run", fake_process(calls, pdf=b"%PDF-1.5" + b"x" * 2048))
    sources = {"report.tex": b"draft", "references.bib": b""}
    result = compiler.compile_report(sources, env, tmp_path / "work")
    assert result["status"] == "failed" and result["files"] == {}
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "user-file").write_text("preserve")
    assert compiler.compile_report(sources, env, foreign)["status"] == "failed"
    assert (foreign / "user-file").read_text() == "preserve" and len(calls) == 1


def test_timeout_and_tampered_completed_output_are_not_success(tmp_path, monkeypatch):
    env = environment(tmp_path / "resources")
    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])
    monkeypatch.setattr(compiler.subprocess, "run", timeout)
    sources = {"report.tex": b"draft", "references.bib": b""}
    assert compiler.compile_report(sources, env, tmp_path / "timeout")["status"] == "failed"
    calls = []
    monkeypatch.setattr(compiler.subprocess, "run", fake_process(calls))
    assert compiler.compile_report(sources, env, tmp_path / "success")["status"] == "succeeded"
    (tmp_path / "success" / "output" / "report.pdf").write_bytes(b"changed")
    assert compiler.compile_report(sources, env, tmp_path / "success")["status"] == "failed"
    assert len(calls) == 1


@pytest.mark.parametrize("language,metric", [("zh-CN", "mse"), ("en", "brier")])
def test_real_pinned_bilingual_offline_compiler(tmp_path, language, metric):
    location = os.environ.get("EDARA_REPORT_COMPILER_ENV")
    if not location:
        pytest.skip("The explicit pinned Tectonic environment is not configured")
    env = json.loads(Path(location).read_text(encoding="utf-8"))
    snapshot, content = fixture_report(language, metric)
    sources = render_report(snapshot, content)
    assert snapshot.as_of in sources["report.tex"].decode()
    assert r"\Delta_i=\overline{L}_{i,b}-\overline{L}_{i,c}" in sources["report.tex"].decode()
    assert json.loads(sources["claim-evidence.json"])["formulas"][0]["metric"] == metric
    result = compiler.compile_report(sources, env, tmp_path / "real")
    assert result["status"] == "succeeded", result["diagnostic"]
    assert result["files"]["report.pdf"].startswith(b"%PDF-")
    assert len(result["files"]["report.pdf"]) > 1000
    assert compiler.compile_report(sources, env, tmp_path / "real") == result
