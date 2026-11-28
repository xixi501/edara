"""Offline unit tests for v2.2 successor handover tools."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

import prepare_parser_resources as ppr  # noqa: E402
import quickstart_live as qsl  # noqa: E402
from edara.framework.p1a.parser import DoclingParser  # noqa: E402


def test_prepare_parser_resources_offline_manifest_and_symlink_rejection(tmp_path: Path):
    res_dir = tmp_path / "weights"
    for rel in ppr.EXPECTED_MODEL_FILES:
        target = res_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"fixture-model-bytes:{rel}".encode("utf-8"))

    cfg_out = tmp_path / "parser_config.json"
    result = ppr.prepare_parser_resources(
        parser_python=Path(sys.executable),
        resources_dir=res_dir,
        skip_download=True,
        skip_version_check=True,
        max_slots=3,
        write_config=cfg_out,
    )
    assert result["status"] == "verified"
    assert result["file_count"] == len(ppr.EXPECTED_MODEL_FILES)
    assert cfg_out.is_file()

    cfg = json.loads(cfg_out.read_text(encoding="utf-8"))
    assert cfg["resources_sha256"]
    assert cfg["max_slots"] == 3
    assert cfg["warm_pool"] is True

    # Verify the generated manifest passes DoclingParser's real runtime checks
    manifest = json.loads((res_dir / "resource-manifest.json").read_text(encoding="utf-8"))
    dp = DoclingParser(
        python=cfg["python"],
        resources=cfg["resources"],
        workspace=tmp_path / "ws",
        resources_sha256=cfg["resources_sha256"],
        max_slots=cfg["max_slots"],
        warm_pool=cfg["warm_pool"],
    )
    dp._verify_resources(manifest)
    dp._verify_environment(manifest)

    # Reject symlinks inside resources_dir
    first_file = res_dir / ppr.EXPECTED_MODEL_FILES[0]
    real_target = tmp_path / "external_file.bin"
    real_target.write_bytes(b"outside")
    first_file.unlink()
    first_file.symlink_to(real_target)
    with pytest.raises(ValueError, match="symlinks or junctions"):
        ppr.collect_resource_files(res_dir)


def test_live_config_template_freezes_cleanly_and_seeds_workbench_profile(tmp_path: Path):
    template_path = REPO_ROOT / "tools" / "live_config_template.json"
    assert template_path.is_file()
    raw_text = template_path.read_text(encoding="utf-8")
    assert "sk-" not in raw_text
    assert "/workspace/" not in raw_text

    template = qsl.load_live_template(template_path)
    assert "_guide" not in template
    cfg = qsl.build_runtime_config(template)
    assert cfg["execution_profile"] == "linear_fast"
    assert len(cfg["review_panel"]) == 3
    assert len({m["model_family"] for m in cfg["review_panel"]}) == 3
    assert cfg["review_panel_resilience"] == "panel-resilience/v1"
    assert cfg["plan_closeout_policy"] == "budget-reserve/v1"

    envs = qsl.required_credential_envs(template)
    assert envs == ["AUTODL_API_KEY"]

    data_root = tmp_path / "wb_root"
    exec_ver = qsl.seed_workbench_profile(data_root, template)
    assert exec_ver.startswith("ep-")
    # Idempotent re-seed returns identical execution version
    assert qsl.seed_workbench_profile(data_root, template) == exec_ver


def test_quickstart_live_offline_smoke_end_to_end(tmp_path: Path):
    out = qsl.run_offline_smoke(tmp_path / "smoke")
    assert out["status"] == "plan_delivered"
    assert out["ledger_ok"] is True, out["ledger_issues"]
    assert out["handoff_schema"] == "edara.downstream-experiment-handoff/v2"
    handoff = json.loads(Path(out["handoff_path"]).read_text(encoding="utf-8"))
    phases = handoff.get("execution_phases") or {}
    assert isinstance(phases.get("pilot_probe"), dict)
    assert phases["pilot_probe"]["pilot_split_id"] == "smoke-pilot-cal-disjoint-v1"
    assert isinstance(phases.get("execution_tiers"), dict)
    assert phases["execution_tiers"]["core_decisive_test"]["gpu_hours"] == 45.0
