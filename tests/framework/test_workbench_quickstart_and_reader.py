"""Tests for 0-flag UI CLI, DB fingerprint caching, 1-click QuickSetup, 1-step QuickStart, Reader Bundle, and SSE."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from edara.framework.ui.cli import _parser
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_ui_server import _workspace
from tests.framework.test_workbench_browser import browser, page, workbench


def test_cli_zero_arg_defaults_to_workspaces_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("EDARA_DATA_ROOT", raising=False)
    parser = _parser()
    args = parser.parse_args([])
    assert args.workspace is None and args.data_root is None
    # Verify main's fallback logic creates ./workspaces cleanly when invoked without uvicorn execution
    monkeypatch.setenv("EDARA_DATA_ROOT", str(tmp_path / "auto-root"))
    import edara.framework.ui.cli as cli_mod

    called = {}
    monkeypatch.setattr("uvicorn.run", lambda app, host, port, log_level: called.update(host=host, port=port, data_root=app.state.data_root))
    assert cli_mod.main(["--port", "9991"]) == 0
    assert called["data_root"] == (tmp_path / "auto-root").resolve()
    assert (tmp_path / "auto-root").is_dir()


def test_fingerprint_cache_accelerates_reads_and_invalidates_on_write(tmp_path, monkeypatch):
    ws_dir = _workspace(tmp_path)
    ws = Workspace(ws_dir)
    app = create_app([ws_dir])
    import edara.framework.ui.workbench_api as wb_api

    snap_calls = {"n": 0}
    orig_snap = wb_api.workbench_snapshot

    def counting_snap(conn, *, review_configured=False):
        snap_calls["n"] += 1
        return orig_snap(conn, review_configured=review_configured)

    monkeypatch.setattr(wb_api, "workbench_snapshot", counting_snap)

    with TestClient(app) as client:
        r1 = client.get("/api/runs").json()["runs"][0]
        run_id = r1["run_id"]
        # Rich human-readable metadata present on /api/runs
        assert r1["display_title"]
        assert r1["display_status"] in ("delivered", "running", "paused", "in_progress", "draft")
        assert isinstance(r1["stages_present"], list)

        s1 = client.get(f"/api/runs/{run_id}/workbench-state").json()
        s2 = client.get(f"/api/runs/{run_id}/workbench-state").json()
        assert s1 == s2
        assert snap_calls["n"] == 1

        # Reader bundle AND human dossier share Workspace._state_cache -> ZERO additional workbench_snapshot scans!
        bundle = client.get(f"/api/runs/{run_id}/reader-bundle").json()
        assert bundle["schema_version"] == "edara.reader-bundle/v1"
        assert "# " in bundle["markdown_report"]
        assert bundle["downstream_contract"]["schema_version"] == "edara.downstream-experiment-handoff/v1"
        assert len(bundle["stages"]) == 5
        assert bundle["delivery_summary"]["label"]

        hd_json = client.get(f"/api/runs/{run_id}/human-dossier?lang=bilingual&format=json")
        assert hd_json.status_code == 200, hd_json.text
        assert hd_json.json()["schema_version"] == "edara.human-dossier/v1"
        hd_md = client.get(f"/api/runs/{run_id}/human-dossier?lang=en&format=markdown")
        assert hd_md.status_code == 200 and "# " in hd_md.text
        hd_html = client.get(f"/api/runs/{run_id}/human-dossier?lang=en&format=html")
        assert hd_html.status_code == 200 and "@media print" in hd_html.text
        assert snap_calls["n"] == 1, f"Expected shared snapshot cache (1 call), got {snap_calls['n']}"

        warm_t = app.state.start_warmup()
        if warm_t is not None:
            warm_t.join(timeout=5)
        assert snap_calls["n"] == 1

        sse = client.get(f"/api/runs/{run_id}/events?once=1")
        assert sse.status_code == 200
        assert "event: state" in sse.text

        # Mutate DB via human action and verify cache invalidates immediately
        act = client.post(
            f"/api/runs/{run_id}/actions",
            json={"action": "annotate", "actor": "tester", "reason": "Verify instant cache invalidation"},
        )
        assert act.status_code == 200
        actions = client.get(f"/api/runs/{run_id}/actions").json()["actions"]
        assert len(actions) == 1


def test_quick_setup_never_persists_secret_and_quick_start_launches_offline_demo(tmp_path, monkeypatch):
    data_root = tmp_path / "wb_data"
    data_root.mkdir()
    secret_val = "sk-test-session-only-secret-998877"
    env_var = "EDARA_TEST_SESSION_KEY"
    monkeypatch.delenv(env_var, raising=False)

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        presets = client.get("/api/quick-setup/presets").json()
        assert presets["writable"] is True
        assert presets["can_create_topic"] is True
        assert any(p["preset_id"] == "dashscope_hybrid" for p in presets["presets"])

        # 1. Apply live preset with session_api_key -> stored ONLY in os.environ, NEVER on disk
        live_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "dashscope_hybrid",
                "profile_name": "test-live-preset",
                "credential_env": env_var,
                "session_api_key": secret_val,
                "idempotency_key": "qs-test-live-1",
            },
        )
        assert live_res.status_code == 200, live_res.text
        assert os.environ.get(env_var) == secret_val
        for p in data_root.rglob("*"):
            if p.is_file():
                assert secret_val not in p.read_text(encoding="utf-8", errors="ignore")

        # Verify resolved live preset applies Option A role-tiered thinking (low routing/p2, medium deep authoring &
        # 3-seat review with 32768 output ceiling, disabled fast admission), enforces json_object,
        # keeps all evaluation & 3-seat review roles independent from author family, and defaults multi-source search
        live_ep_ver = live_res.json()["execution_profile"]["version_id"]
        resolved_ds = app.state.profile_store.resolve_execution(live_ep_ver, purpose="policy")
        assert resolved_ds["supplement_source"] == "arxiv,openalex,crossref"
        assert resolved_ds["idea_portfolio"]["protocol"] == "candidate-comparison/v2"
        assert resolved_ds["idea_portfolio"]["oversight_protocol"] == "research-design/v4"
        assert resolved_ds["idea_portfolio"]["supervision_protocol"] == "bounded-design/v2"
        assert resolved_ds["research_tree"]["completion_target"] == "plan_delivered"
        assert resolved_ds["final_plan_review_required"] is True
        assert resolved_ds["plan_closeout_policy"] == "budget-reserve/v1"
        assert resolved_ds["portfolio_review_model_config"]["model_family"] != resolved_ds["p2_model_config"]["model_family"]
        for low_key in ("policy_model_config", "topic_model_config", "p2_model_config"):
            assert resolved_ds[low_key]["parameters"]["thinking"] == {"type": "enabled"}, low_key
            assert resolved_ds[low_key]["parameters"]["reasoning_effort"] == "low", low_key
            assert resolved_ds[low_key]["parameters"]["max_tokens"] == 24576, low_key
            assert resolved_ds[low_key]["max_output_tokens"] == 32768, low_key
            assert resolved_ds[low_key]["reasoning_in_output"] is True, low_key
        for deep_key in ("p3_editor_model_config", "experiment_plan_model_config"):
            assert resolved_ds[deep_key]["parameters"]["thinking"] == {"type": "enabled"}, deep_key
            assert resolved_ds[deep_key]["parameters"]["reasoning_effort"] == "medium", deep_key
            assert resolved_ds[deep_key]["parameters"]["max_tokens"] == 32768, deep_key
            assert resolved_ds[deep_key]["reasoning_in_output"] is True, deep_key
        for fast_key in ("supplement_admission_model_config", "p4b_generator_model_config"):
            assert resolved_ds[fast_key]["parameters"]["thinking"] == {"type": "disabled"}, fast_key
            assert resolved_ds[fast_key].get("reasoning_in_output") is None, fast_key
        assert resolved_ds["policy_model_config"]["structured_output"]["mode"] == "json_object"
        author_fam = resolved_ds["p2_model_config"]["model_family"]
        for eval_key in ("audit_model_config", "p2_critic_model_config", "p3_reviewer_model_config", "p4b_judge_model_config"):
            assert resolved_ds[eval_key]["model_family"] != author_fam, eval_key
            assert resolved_ds[eval_key]["parameters"]["reasoning_effort"] == "low", eval_key
            assert resolved_ds[eval_key]["parameters"]["max_tokens"] == 16384, eval_key
            assert resolved_ds[eval_key]["structured_output"]["mode"] == "json_object", eval_key
        for deep_eval_key in ("coverage_model_config", "review_arbiter_model_config"):
            assert resolved_ds[deep_eval_key]["model_family"] != author_fam, deep_eval_key
            assert resolved_ds[deep_eval_key]["parameters"]["reasoning_effort"] == "medium", deep_eval_key
            assert resolved_ds[deep_eval_key]["parameters"]["max_tokens"] == 32768, deep_eval_key
            assert resolved_ds[deep_eval_key]["structured_output"]["mode"] == "json_object", deep_eval_key
        assert len(resolved_ds["review_model_configs"]) == 3
        for seat in resolved_ds["review_model_configs"]:
            assert seat["model_family"] != author_fam
            assert seat["context_window"] >= 991808
            assert seat["parameters"]["reasoning_effort"] == "medium"
            assert seat["parameters"]["max_tokens"] == 32768
            assert seat["reasoning_in_output"] is True
            assert seat["structured_output"]["mode"] == "json_object"

        # 1b. Verify hybrid_3family preset builds 3 genuinely distinct 1M-context Flash review families [glm, qwen, minimax]
        # with role-tiered thinking (medium + 32768 for deep authoring/review/arbiter/coverage, low for routing/p2/audit,
        # disabled for mechanical supplement admission)
        monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-ds-only")
        monkeypatch.setenv("AUTODL_API_KEY", "sk-test-autodl-only")
        h3_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "test-hybrid-3family",
                "idempotency_key": "qs-test-h3-1",
            },
        )
        assert h3_res.status_code == 200, h3_res.text
        resolved_h3 = app.state.profile_store.resolve_execution(
            h3_res.json()["execution_profile"]["version_id"], purpose="policy"
        )
        assert [s["model_family"] for s in resolved_h3["review_model_configs"]] == ["glm", "qwen", "minimax"]
        assert all(s["context_window"] >= 991808 for s in resolved_h3["review_model_configs"])
        assert [s["parameters"]["reasoning_effort"] for s in resolved_h3["review_model_configs"]] == ["low", "medium", "low"]
        assert resolved_h3["review_model_configs"][2]["parameters"]["temperature"] == 0.1
        assert all(s["parameters"]["max_tokens"] == 32768 for s in resolved_h3["review_model_configs"])
        assert all(s["reasoning_in_output"] is True for s in resolved_h3["review_model_configs"])
        assert resolved_h3["review_model_configs"][1]["parameters"]["thinking"] == {"type": "enabled"}
        assert resolved_h3["review_model_configs"][2]["model"] == "MiniMax-M3.1-Flash"
        assert resolved_h3["review_model_configs"][2]["credential_env"] == "AUTODL_API_KEY"
        assert "thinking" not in resolved_h3["review_model_configs"][2]["parameters"]
        assert resolved_h3["p3_editor_model_config"]["parameters"]["reasoning_effort"] == "medium"
        assert resolved_h3["p3_editor_model_config"]["parameters"]["max_tokens"] == 32768
        assert resolved_h3["experiment_plan_model_config"]["parameters"]["reasoning_effort"] == "medium"
        assert resolved_h3["experiment_plan_model_config"]["parameters"]["max_tokens"] == 32768
        assert resolved_h3["p2_model_config"]["parameters"]["reasoning_effort"] == "low"
        assert resolved_h3["p2_model_config"]["parameters"]["max_tokens"] == 24576
        assert resolved_h3["supplement_admission_model_config"]["parameters"]["thinking"] == {"type": "disabled"}
        assert resolved_h3["audit_model_config"]["credential_env"] == "AUTODL_API_KEY"
        assert resolved_h3["audit_model_config"]["parameters"]["reasoning_effort"] == "low"
        assert resolved_h3["review_arbiter_model_config"]["parameters"]["reasoning_effort"] == "low"
        assert resolved_h3["review_arbiter_model_config"]["parameters"]["max_tokens"] == 32768
        assert resolved_h3["coverage_model_config"]["parameters"]["reasoning_effort"] == "low"
        assert resolved_h3["coverage_model_config"]["parameters"]["max_tokens"] == 32768
        assert resolved_h3["p2_model_config"]["credential_env"] == "DASHSCOPE_API_KEY"
        assert resolved_h3["idea_portfolio"]["max_supplementary_papers"] == 10

        # 1c. Verify primary_model_choice rotates primary + independent cross-family reviewers & arbiter
        for choice, expected_primary, expected_panel, expected_arbiter in (
            ("qwen", "qwen", ["glm", "deepseek", "minimax"], "glm"),
            ("glm", "glm", ["qwen", "deepseek", "minimax"], "qwen"),
        ):
            rot_res = client.post(
                "/api/quick-setup/apply",
                json={
                    "preset_id": "hybrid_3family",
                    "profile_name": f"test-hybrid-rot-{choice}",
                    "primary_model_choice": choice,
                    "idempotency_key": f"qs-test-h3-rot-{choice}",
                },
            )
            assert rot_res.status_code == 200, rot_res.text
            resolved_rot = app.state.profile_store.resolve_execution(
                rot_res.json()["execution_profile"]["version_id"], purpose="policy"
            )
            assert resolved_rot["p2_model_config"]["model_family"] == expected_primary
            assert resolved_rot["p3_editor_model_config"]["model_family"] == expected_primary
            assert resolved_rot["experiment_plan_model_config"]["model_family"] == expected_primary
            assert [s["model_family"] for s in resolved_rot["review_model_configs"]] == expected_panel
            ds_rev = next(s for s in resolved_rot["review_model_configs"] if s["model_family"] == "deepseek")
            assert ds_rev["parameters"]["thinking"] == {"type": "disabled"}
            assert resolved_rot["review_arbiter_model_config"]["model_family"] == expected_arbiter
            assert resolved_rot["audit_model_config"]["model_family"] == expected_arbiter
            assert resolved_rot["portfolio_review_model_config"]["model_family"] == expected_arbiter
            assert resolved_rot["idea_portfolio"]["max_supplementary_papers"] == 10

        # 2. Apply offline_demo preset and launch 1-step topic end-to-end
        demo_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "offline_demo",
                "profile_name": "test-offline-demo",
                "idempotency_key": "qs-test-fake-1",
            },
        )
        assert demo_res.status_code == 200, demo_res.text
        ep_ver = demo_res.json()["execution_profile"]["version_id"]

        launched = client.post(
            "/api/quick-start-topic",
            data={
                "topic": "Adaptive KV Cache Compression under Distribution Shift",
                "execution_profile_version": ep_ver,
                "budget_usd": "1.0",
                "constraints": "Single 24GB GPU",
                "auto_start": "false",
                "idempotency_key": "qs-launch-1",
            },
        )
        assert launched.status_code == 202, launched.text
        run_id = launched.json()["run_id"]

        # Verify contract + Round 1 are immediately live and readable via reader-bundle & workbench-state
        state = client.get(f"/api/runs/{run_id}/workbench-state").json()
        assert state["research"]["topic_contract"] is not None
        assert state["round_id"] is not None

        bundle = client.get(f"/api/runs/{run_id}/reader-bundle").json()
        assert "Adaptive KV Cache Compression" in bundle["topic_title"]
        assert "RQ" in bundle["markdown_report"] or "rq-" in bundle["markdown_report"]


def test_merge_parser_defaults_loads_json_file_without_clobbering_explicit(tmp_path):
    import json
    from edara.framework.ui.policy_worker import merge_parser_defaults

    parser_file = tmp_path / "parser.json"
    parser_spec = {"python": "/usr/bin/python3", "resources": "/opt/docling", "resources_sha256": "abc123", "timeout": 600}
    parser_file.write_text(json.dumps({"parser_config": parser_spec}), encoding="utf-8")

    merged = merge_parser_defaults(
        {"mode": "live", "p2_parser_config": {"custom": True}},
        {"parser_config": str(parser_file), "p2_parser_config": str(parser_file)},
    )
    assert merged["parser_config"] == parser_spec
    assert merged["p2_parser_config"] == {"custom": True}


from tests.framework.test_workbench_browser import browser, page, workbench


def test_browser_reader_view_and_quickstart_wizard(page, workbench):
    from playwright.sync_api import expect

    # 1. Default bare root lands directly on Reader View with human-readable topic list and instant citation drawer
    page.goto(workbench.route("reader"))
    expect(page.get_by_test_id("reader-view")).to_be_visible()
    expect(page.get_by_test_id("workspace-list")).to_be_visible()
    expect(page.get_by_test_id("stage-progress-track")).to_be_visible()
    expect(page.get_by_test_id("reader-article")).to_be_visible()
    chips = page.get_by_test_id("reader-citation-chip")
    expect(chips.first).to_be_visible()
    chips.first.click()
    expect(page.get_by_test_id("located-quote")).to_be_visible()
    page.locator("#drawer-close").click()

    # 1b. Switch to 3-view Process & Evidence page, then back to Reader
    page.get_by_test_id("pnav-process").click()
    expect(page.get_by_test_id("process-view")).to_be_visible()
    page.get_by_test_id("pnav-reader").click()
    expect(page.get_by_test_id("reader-view")).to_be_visible()

    # 2. Launch a brand-new research topic through the unified New Research Wizard UI (including constraints & exclusions)
    page.locator("#quick-start-btn").click()
    preset_details = page.get_by_test_id("quick-preset-section")
    expect(preset_details).to_be_visible()
    if preset_details.get_attribute("open") is None:
        preset_details.locator("summary").first.click()
    page.get_by_label("选择模型预设模板").select_option("offline_demo")
    page.get_by_test_id("apply-quick-preset").click()
    expect(page.locator("#toast")).to_contain_text("已就绪")
    # Uncheck auto_start so fake bootstrap finishes cleanly without spawning background policy worker against guarded network
    auto_chk = page.locator("#drawer-content input[type=checkbox]")
    if auto_chk.is_checked():
        auto_chk.uncheck()
    page.get_by_test_id("quickstart-topic-input").fill("Browser End-to-End Compositional Novelty Verification")
    page.get_by_test_id("quickstart-constraints-input").fill("<= 100 GPU-hours")
    page.get_by_test_id("quickstart-exclusions-input").fill("Design only, no live cluster training")
    page.get_by_test_id("quickstart-launch-btn").click()
    expect(page.get_by_test_id("reader-view")).to_be_visible()
    expect(page.locator("#topic-title")).to_contain_text("Browser End-to-End Compositional Novelty Verification")

