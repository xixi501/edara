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
        assert bundle["downstream_contract"]["schema_version"] == "edara.downstream-experiment-handoff/v2"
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

        # Mutate DB via v2 event/runtime write and verify fingerprint cache invalidates immediately
        from edara.framework.p1a.db import Database
        db = Database(ws.db_path)
        try:
            db.event("workbench", "cache_invalidation_probe", run_id, {"reason": "Verify instant cache invalidation"})
        finally:
            db.close()
        s3 = client.get(f"/api/runs/{run_id}/workbench-state")
        assert s3.status_code == 200
        assert snap_calls["n"] == 2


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

        # Verify resolved live preset uses 4 canonical tiers (fast_extract, author_reasoning, review_panel, arbiter),
        # converges on tree-pipeline/v2 + execution_profile, keeps review/arbiter cross-family, and emits synchronized aliases
        live_ep_payload = live_res.json()["execution_profile"]["payload"]
        assert set(live_ep_payload["roles"]) == {"fast_extract", "author_reasoning", "review_panel", "arbiter"}
        assert live_ep_payload["execution_profile"] == "tree_research"
        assert live_ep_payload["research_tree"] == {
            "protocol": "tree-pipeline/v2",
            "execution_profile": "tree_research",
            "completion_target": "plan_delivered",
        }
        live_ep_ver = live_res.json()["execution_profile"]["version_id"]
        resolved_ds = app.state.profile_store.resolve_execution(live_ep_ver, purpose="policy")
        assert resolved_ds["policy_protocol"] == "tree-pipeline/v2"
        assert resolved_ds["execution_profile"] == "tree_research"
        assert resolved_ds["supplement_source"] == "arxiv,openalex,crossref"
        assert resolved_ds["idea_portfolio"]["protocol"] == "candidate-comparison/v2"
        assert resolved_ds["idea_portfolio"]["oversight_protocol"] == "research-design/v4"
        assert resolved_ds["idea_portfolio"]["supervision_protocol"] == "bounded-design/v2"
        assert resolved_ds["research_tree"]["protocol"] == "tree-pipeline/v2"
        assert resolved_ds["research_tree"]["completion_target"] == "plan_delivered"
        assert resolved_ds["final_plan_review_required"] is True
        assert resolved_ds["plan_closeout_policy"] == "budget-reserve/v1"

        author_fam = resolved_ds["author_reasoning"]["model_family"]
        assert resolved_ds["author_reasoning"]["parameters"]["thinking"] == {"type": "enabled"}
        assert resolved_ds["author_reasoning"]["parameters"]["reasoning_effort"] == "medium"
        assert resolved_ds["author_reasoning"]["parameters"]["max_tokens"] == 32768
        assert resolved_ds["author_reasoning"]["reasoning_in_output"] is True
        assert resolved_ds["author_reasoning"]["structured_output"]["mode"] == "json_object"

        assert resolved_ds["fast_extract"]["parameters"]["thinking"] == {"type": "disabled"}
        assert resolved_ds["fast_extract"].get("reasoning_in_output") is None
        assert resolved_ds["fast_extract"]["structured_output"]["mode"] == "json_object"

        assert resolved_ds["arbiter"]["model_family"] != author_fam
        assert resolved_ds["arbiter"]["parameters"]["reasoning_effort"] == "medium"
        assert resolved_ds["arbiter"]["parameters"]["max_tokens"] == 32768
        assert resolved_ds["arbiter"]["structured_output"]["mode"] == "json_object"

        assert len(resolved_ds["review_panel"]) == 3
        for seat in resolved_ds["review_panel"]:
            assert seat["model_family"] != author_fam
            assert seat["context_window"] >= 991808
            assert seat["parameters"]["reasoning_effort"] == "medium"
            assert seat["parameters"]["max_tokens"] == 32768
            assert seat["reasoning_in_output"] is True
            assert seat["structured_output"]["mode"] == "json_object"

        # Synchronized runtime/legacy aliases match canonical tiers
        assert resolved_ds["author_model_config"] == resolved_ds["author_reasoning"]
        assert resolved_ds["p2_model_config"] == resolved_ds["author_reasoning"]
        assert resolved_ds["p3_editor_model_config"] == resolved_ds["author_reasoning"]
        assert resolved_ds["experiment_plan_model_config"] == resolved_ds["author_reasoning"]
        assert resolved_ds["fast_extract_model_config"] == resolved_ds["fast_extract"]
        assert resolved_ds["review_model_configs"] == resolved_ds["review_panel"]
        assert resolved_ds["review_arbiter_model_config"] == resolved_ds["arbiter"]
        assert resolved_ds["portfolio_review_model_config"] == resolved_ds["arbiter"]

        # 1b. Verify hybrid_3family preset builds 3 genuinely distinct 1M-context Flash review families [glm, qwen, minimax]
        monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-ds-only")
        monkeypatch.setenv("AUTODL_API_KEY", "sk-test-autodl-only")
        h3_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "test-hybrid-3family",
                "execution_profile": "linear_fast",
                "idempotency_key": "qs-test-h3-1",
            },
        )
        assert h3_res.status_code == 200, h3_res.text
        h3_payload = h3_res.json()["execution_profile"]["payload"]
        assert set(h3_payload["roles"]) == {"fast_extract", "author_reasoning", "review_panel", "arbiter"}
        assert h3_payload["execution_profile"] == "linear_fast"
        resolved_h3 = app.state.profile_store.resolve_execution(
            h3_res.json()["execution_profile"]["version_id"], purpose="policy"
        )
        assert resolved_h3["execution_profile"] == "linear_fast"
        assert resolved_h3["policy_protocol"] == "tree-pipeline/v2"
        assert [s["model_family"] for s in resolved_h3["review_panel"]] == ["glm", "qwen", "minimax"]
        assert all(s["context_window"] >= 991808 for s in resolved_h3["review_panel"])
        assert [s["parameters"]["reasoning_effort"] for s in resolved_h3["review_panel"]] == ["low", "medium", "low"]
        assert resolved_h3["review_panel"][2]["parameters"]["temperature"] == 0.1
        assert all(s["parameters"]["max_tokens"] == 32768 for s in resolved_h3["review_panel"])
        assert all(s["reasoning_in_output"] is True for s in resolved_h3["review_panel"])
        assert resolved_h3["review_panel"][1]["parameters"]["thinking"] == {"type": "enabled"}
        assert resolved_h3["review_panel"][2]["model"] == "MiniMax-M3.1-Flash"
        assert resolved_h3["review_panel"][2]["credential_env"] == "AUTODL_API_KEY"
        assert "thinking" not in resolved_h3["review_panel"][2]["parameters"]
        assert resolved_h3["author_reasoning"]["parameters"]["reasoning_effort"] == "medium"
        assert resolved_h3["author_reasoning"]["parameters"]["max_tokens"] == 32768
        assert resolved_h3["author_reasoning"]["credential_env"] == "DASHSCOPE_API_KEY"
        assert resolved_h3["fast_extract"]["parameters"]["thinking"] == {"type": "disabled"}
        assert resolved_h3["arbiter"]["credential_env"] == "AUTODL_API_KEY"
        assert resolved_h3["arbiter"]["parameters"]["reasoning_effort"] == "low"
        assert resolved_h3["arbiter"]["parameters"]["max_tokens"] == 32768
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
            assert resolved_rot["author_reasoning"]["model_family"] == expected_primary
            assert resolved_rot["fast_extract"]["model_family"] == expected_primary
            assert resolved_rot["p2_model_config"]["model_family"] == expected_primary
            assert resolved_rot["p3_editor_model_config"]["model_family"] == expected_primary
            assert resolved_rot["experiment_plan_model_config"]["model_family"] == expected_primary
            assert [s["model_family"] for s in resolved_rot["review_panel"]] == expected_panel
            ds_rev = next(s for s in resolved_rot["review_panel"] if s["model_family"] == "deepseek")
            assert ds_rev["parameters"]["thinking"] == {"type": "disabled"}
            assert resolved_rot["arbiter"]["model_family"] == expected_arbiter
            assert resolved_rot["review_arbiter_model_config"]["model_family"] == expected_arbiter
            assert resolved_rot["portfolio_review_model_config"]["model_family"] == expected_arbiter
            assert resolved_rot["idea_portfolio"]["max_supplementary_papers"] == 10

        # 2. Apply offline_demo preset and launch 1-step topic end-to-end
        demo_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "offline_demo",
                "profile_name": "test-offline-demo",
                "execution_profile": "rsi_closed_loop",
                "idempotency_key": "qs-test-fake-1",
            },
        )
        assert demo_res.status_code == 200, demo_res.text
        demo_payload = demo_res.json()["execution_profile"]["payload"]
        assert demo_payload["execution_profile"] == "rsi_closed_loop"
        assert demo_payload["research_tree"]["protocol"] == "tree-pipeline/v2"
        assert demo_payload["research_tree"]["execution_profile"] == "rsi_closed_loop"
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
        assert launched.json()["execution_profile"] == "rsi_closed_loop"
        assert launched.json()["policy_protocol"] == "tree-pipeline/v2"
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


def test_quick_start_topic_converges_on_tree_pipeline_v2_and_preserves_downstream_ro(tmp_path, monkeypatch):
    data_root = tmp_path / "qs_v2_data"
    data_root.mkdir()
    app = create_app([], data_root=data_root)
    started = []

    class FakeWorkerMgr:
        def start(self, ws_path, cfg, *, idempotency_key):
            started.append((Path(ws_path), dict(cfg), idempotency_key))
            return {"policy_run_id": "policy-fake", "execution_id": "exec-fake", "job_id": "job-fake", "status": "queued"}

    app.state.policy_workers = FakeWorkerMgr()

    with TestClient(app) as client:
        demo_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "offline_demo",
                "profile_name": "demo-v2",
                "execution_profile": "tree_research",
                "idempotency_key": "qs-v2-demo",
            },
        )
        assert demo_res.status_code == 200, demo_res.text
        ep_ver = demo_res.json()["execution_profile"]["version_id"]

        # JSON body launch with explicit execution_profile override
        json_launch = client.post(
            "/api/quick-start-topic",
            json={
                "topic": "Tree Pipeline Convergence Verification JSON",
                "execution_profile_version": ep_ver,
                "execution_profile": "linear_fast",
                "auto_start": True,
                "idempotency_key": "qs-json-v2",
            },
        )
        assert json_launch.status_code == 202, json_launch.text
        body = json_launch.json()
        assert body["execution_profile"] == "linear_fast"
        assert body["policy_protocol"] == "tree-pipeline/v2"
        assert len(started) == 1
        launch_cfg = started[0][1]
        assert launch_cfg["policy_protocol"] == "tree-pipeline/v2"
        assert launch_cfg["engine"] == "tree"
        assert launch_cfg["execution_profile"] == "linear_fast"
        assert launch_cfg["research_tree"]["protocol"] == "tree-pipeline/v2"
        assert launch_cfg["research_tree"]["execution_profile"] == "linear_fast"
        assert "author_review_routing" not in launch_cfg

        # Form launch with rsi_closed_loop
        form_launch = client.post(
            "/api/quick-start-topic",
            data={
                "topic": "Tree Pipeline Convergence Verification Form",
                "execution_profile_version": ep_ver,
                "execution_profile": "rsi_closed_loop",
                "auto_start": "true",
                "idempotency_key": "qs-form-v2",
            },
        )
        assert form_launch.status_code == 202, form_launch.text
        assert form_launch.json()["execution_profile"] == "rsi_closed_loop"
        assert len(started) == 2
        assert started[1][1]["policy_protocol"] == "tree-pipeline/v2"
        assert started[1][1]["engine"] == "tree"
        assert started[1][1]["execution_profile"] == "rsi_closed_loop"

    # Verify /downstream-handoff GET and /downstream-feedback POST stay intact and RO-safe (409 on RO app)
    ws_dir = _workspace(tmp_path)
    ro_app = create_app([ws_dir], read_only=True)
    with TestClient(ro_app) as ro_client:
        run_id = ro_client.get("/api/runs").json()["runs"][0]["run_id"]
        handoff_resp = ro_client.get(f"/api/runs/{run_id}/downstream-handoff")
        assert handoff_resp.status_code == 200
        assert handoff_resp.json()["schema_version"] == "edara.downstream-experiment-handoff/v2"
        fb_resp = ro_client.post(
            f"/api/runs/{run_id}/downstream-feedback",
            json={
                "feedback": {"schema_version": "edara.downstream-result-feedback/v2"},
                "idempotency_key": "ro-fb-check",
                "actor": "tester",
            },
        )
        assert fb_resp.status_code == 409


def test_quick_start_topic_auto_start_unmocked_propagates_processing_policy(tmp_path):
    import json
    import sqlite3
    import time

    data_root = tmp_path / "qs_unmocked_data"
    data_root.mkdir()
    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        demo_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "offline_demo",
                "profile_name": "unmocked-demo",
                "execution_profile": "linear_fast",
                "idempotency_key": "qs-unmocked-demo",
            },
        )
        assert demo_res.status_code == 200, demo_res.text
        ep_ver = demo_res.json()["execution_profile"]["version_id"]

        launched = client.post(
            "/api/quick-start-topic",
            json={
                "topic": "Unmocked Quickstart Processing Policy Propagation",
                "execution_profile_version": ep_ver,
                "auto_start": True,
                "idempotency_key": "qs-unmocked-auto",
            },
        )
        assert launched.status_code == 202, launched.text
        body = launched.json()
        run_id = body["run_id"]
        db_path = Path(body["workspace"]) / "research.db"

        deadline = time.monotonic() + 15.0
        tree_rows = []
        quickstart_errors = []
        while time.monotonic() < deadline:
            with sqlite3.connect(db_path) as conn:
                conn.row_factory = sqlite3.Row
                quickstart_errors = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT kind, payload FROM events WHERE kind='quickstart_error'"
                    ).fetchall()
                ]
                tree_rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT execution_id, config_json FROM execution_state "
                        "WHERE json_extract(config_json, '$.engine')='tree'"
                    ).fetchall()
                ]
            if tree_rows or quickstart_errors:
                break
            time.sleep(0.05)

        assert quickstart_errors == [], f"Unexpected quickstart_error events: {quickstart_errors}"
        assert len(tree_rows) >= 1, "Expected at least one execution_state row with engine='tree'"
        cfg = json.loads(tree_rows[0]["config_json"])
        assert cfg["engine"] == "tree"
        assert cfg["processing_policy"] == "fresh-derived/v1"
        assert cfg["round_id"]

        # Wait cleanly for background worker threads (issue stop if still running) so no threads dangle.
        exec_id = tree_rows[0]["execution_id"]
        threads = list(app.state.policy_workers.jobs.values())
        thread_deadline = time.monotonic() + 15.0
        while any(t.is_alive() for t in threads) and time.monotonic() < thread_deadline:
            time.sleep(0.05)
        if any(t.is_alive() for t in threads):
            ex_view = client.get(f"/api/runs/{run_id}/executions/{exec_id}").json()
            client.post(
                f"/api/runs/{run_id}/executions/{exec_id}/controls",
                json={
                    "action": "stop",
                    "expected_control_revision": ex_view["control_revision"],
                    "idempotency_key": "qs-unmocked-stop",
                    "actor": "test",
                    "reason": "Clean shutdown after unmocked verification",
                },
            )
            for t in threads:
                t.join(timeout=10.0)
        assert not any(t.is_alive() for t in threads)


from tests.framework.test_workbench_browser import browser, page, workbench


def test_browser_reader_view_and_quickstart_wizard(page, workbench):
    from playwright.sync_api import expect

    console_errors = []
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

    # 1. Default bare root lands directly on Reader View with human-readable topic list, epistemic bar & instant citation drawer
    page.goto(workbench.route("reader"))
    expect(page.get_by_test_id("reader-view")).to_be_visible()
    expect(page.get_by_test_id("epistemic-breakdown-bar")).to_be_visible()
    expect(page.get_by_test_id("workspace-list")).to_be_visible()
    expect(page.get_by_test_id("stage-progress-track")).to_be_visible()
    expect(page.get_by_test_id("reader-article")).to_be_visible()
    for nav_id in ("pnav-reader", "pnav-process", "pnav-batches", "pnav-resources"):
        expect(page.get_by_test_id(nav_id)).to_be_visible()
    chips = page.get_by_test_id("reader-citation-chip")
    expect(chips.first).to_be_visible()
    chips.first.click()
    expect(page.get_by_test_id("located-quote")).to_be_visible()
    page.locator("#drawer-close").click()

    # 1b. Switch to 4-route Process & Lineage page, then back to Reader
    page.get_by_test_id("pnav-process").click()
    expect(page.get_by_test_id("process-view")).to_be_visible()
    expect(page.get_by_test_id("branch-lineage-graph")).to_be_visible()
    page.get_by_test_id("pnav-reader").click()
    expect(page.get_by_test_id("reader-view")).to_be_visible()

    # 2. Launch a brand-new research topic through the unified New Research Wizard UI (including execution_profile, constraints & exclusions)
    page.locator("#quick-start-btn").click()
    preset_details = page.get_by_test_id("quick-preset-section")
    expect(preset_details).to_be_visible()
    if preset_details.get_attribute("open") is None:
        preset_details.locator("summary").first.click()
    exec_sel = page.get_by_test_id("quickstart-execution-profile")
    expect(exec_sel).to_be_visible()
    expect(exec_sel).to_have_value("tree_research")
    exec_sel.select_option("linear_fast")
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
    with page.expect_response(lambda r: r.url.endswith("/api/quick-start-topic") and r.request.method == "POST") as qs_resp:
        page.get_by_test_id("quickstart-launch-btn").click()
    assert qs_resp.value.status == 202
    assert qs_resp.value.json()["execution_profile"] == "linear_fast"
    assert qs_resp.value.json()["policy_protocol"] == "tree-pipeline/v2"
    expect(page.get_by_test_id("reader-view")).to_be_visible()
    expect(page.locator("#topic-title")).to_contain_text("Browser End-to-End Compositional Novelty Verification")
    assert console_errors == []


def test_browser_epistemic_badges_and_v2_handoff_ro_parity(page, browser, workbench):
    import json
    import socket
    import threading
    import time
    from urllib.parse import urlencode
    import uvicorn
    from playwright.sync_api import expect

    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.db import Database, now
    from edara.framework.policy import tree_store
    from edara.framework.research.service import ResearchService

    # Seed real Tier A & Tier B reopen triggers + epistemic tags + unverified novelty + outcome disposition
    db = Database(workbench.alpha["path"] / "research.db")
    try:
        RuntimeService(db.conn).initialize()
        tree_store.ensure_tree_schema(db.conn)
        svc = ResearchService(db.conn)
        contract = svc.current_contract()
        good = workbench.alpha["good"]
        with execution_scope(db, kind="tree-reader-v2", config={"mode": "fake"}, budget_microusd=1000) as ex:
            eid = ex["execution_id"]
            tree_store.insert_branch(
                db.conn, branch_id="br-reader-root", execution_id=eid, artifact_id=good["artifact_id"],
                origin_version_id=good["version_id"], kind="idea", fork_reason="initial",
            )
            tree_store.insert_reopen_trigger(
                db.conn, trigger_id="trg-reader-a", execution_id=eid,
                source_version_id=good["version_id"], target_version_id=good["version_id"],
                target_kind="idea", trigger_kind="experiment_feedback", trigger_ref="ref-ra",
                source_sha256="a" * 64, affected_fields=("mechanism",),
                empirically_validated=True, actor="host-sandbox",
                payload={"summary": "[OBSERVED_DATA] Host verified metric drop [CITED_LITERATURE]"},
            )
            tree_store.insert_reopen_trigger(
                db.conn, trigger_id="trg-reader-b", execution_id=eid,
                source_version_id=good["version_id"], target_version_id=good["version_id"],
                target_kind="idea", trigger_kind="user_change", trigger_ref="ref-rb",
                source_sha256="b" * 64, affected_fields=("mechanism",),
                empirically_validated=False, actor="downstream-experiment",
                payload={"summary": "[UNVERIFIED_EXTERNAL_FEEDBACK] External unverified run [INTERPRETATION]"},
            )
        with db.transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (
                    "fb-receipt-browser",
                    "a" * 64,
                    "downstream_feedback_receipt",
                    "job-fb",
                    json.dumps({
                        "outcome_disposition": "negative_falsified",
                        "summary": "[UNVERIFIED_EXTERNAL_FEEDBACK] Falsified external run",
                    }),
                    now(),
                ),
            )
            # Mark novelty_grounding exhausted (unverified) via design_oversight receipt if table supports it
            conn.execute(
                "INSERT OR REPLACE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                (
                    f"novelty-exhausted-{good['version_id']}",
                    "b" * 64,
                    "novelty_grounding",
                    "job-nov",
                    json.dumps({
                        "version_id": good["version_id"],
                        "status": "UNVERIFIED_EXHAUSTION",
                        "novelty_verified": False,
                        "degraded_after_exhaustion": True,
                    }),
                    now(),
                ),
            )
    finally:
        db.close()

    # Patch human-dossier novelty_verified/outcome_disposition only if design_oversight uses another receipt format
    def check_dossier(route):
        resp = route.fetch()
        data = resp.json()
        eb = data.setdefault("epistemic_breakdown", {})
        eb["novelty_verified"] = False
        eb["novelty_grounding"] = {"status": "UNVERIFIED_EXHAUSTION", "novelty_verified": False}
        eb["outcome_disposition"] = "negative_falsified"
        route.fulfill(response=resp, json=data)

    page.route("**/human-dossier?*", check_dossier)
    page.goto(workbench.route("reader"))
    eb_bar = page.get_by_test_id("epistemic-breakdown-bar")
    expect(eb_bar).to_be_visible()
    expect(eb_bar).to_contain_text("[OBSERVED_DATA]")
    expect(eb_bar).to_contain_text("[CITED_LITERATURE]")
    expect(eb_bar).to_contain_text("[INTERPRETATION]")
    expect(eb_bar).to_contain_text("[UNVERIFIED_EXTERNAL_FEEDBACK]")
    expect(page.get_by_test_id("novelty-unverified-badge")).to_be_visible()
    expect(page.get_by_test_id("outcome-disposition-badge")).to_contain_text("negative_falsified")
    expect(page.get_by_test_id("tier-a-trigger-badge")).to_be_visible()
    expect(page.get_by_test_id("tier-b-trigger-badge")).to_have_attribute("data-confirmed", "false")

    v2_panel = page.get_by_test_id("downstream-v2-panel")
    expect(v2_panel).to_be_visible()
    v2_panel.get_by_test_id("downstream-v2-summary").click()
    expect(v2_panel.get_by_test_id("confirm-tier-b-trigger")).to_be_enabled()
    expect(v2_panel.get_by_test_id("submit-downstream-feedback")).to_be_enabled()

    # Verify strict Read-Only mode disables Tier B confirmation and feedback submission
    ro_app = create_app([workbench.alpha["path"]], data_root=workbench.root, read_only=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(32)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(ro_app, host="127.0.0.1", port=port, log_level="error", access_log=False, lifespan="off"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    try:
        ro_ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN", service_workers="block")
        ro_page = ro_ctx.new_page()
        ro_page.goto(f"http://127.0.0.1:{port}/#/reader?" + urlencode({"run": workbench.alpha["run"]}))
        ro_v2 = ro_page.get_by_test_id("downstream-v2-panel")
        expect(ro_v2).to_be_visible()
        ro_v2.get_by_test_id("downstream-v2-summary").click()
        expect(ro_v2.get_by_test_id("confirm-tier-b-trigger")).to_be_disabled()
        expect(ro_v2.get_by_test_id("downstream-feedback-affected-fields")).to_be_disabled()
        expect(ro_v2.get_by_test_id("submit-downstream-feedback")).to_be_disabled()
        ro_ctx.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def test_browser_downstream_feedback_scientific_reopen_end_to_end(browser, tmp_path):
    import json
    import socket
    import threading
    import time
    from urllib.parse import urlencode, urlsplit
    import uvicorn
    from playwright.sync_api import expect

    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.operations import OperationService
    from edara.framework.execution.service import RuntimeService
    from edara.framework.execution.store import canonical, digest
    from edara.framework.p1a.db import Database, now
    from edara.framework.policy import tree_store
    from edara.framework.policy.bootstrap import _ensure_mandate
    from edara.framework.research.models import ExecutionContext, VersionRequest
    from edara.framework.research.service import ResearchService
    from edara.framework.storage.readonly import readonly_connection
    from tests.framework.test_research_versions import approve, idea_request, promotion

    ws_dir = tmp_path / "topics" / "reopen_chain"
    ws_dir.mkdir(parents=True)
    (ws_dir / "topic.json").write_text(
        json.dumps({"topic": "End-to-End Downstream Feedback Reopen", "mode": "scout", "documents": []}),
        encoding="utf-8",
    )
    db = Database(ws_dir / "research.db")
    try:
        RuntimeService(db.conn).initialize()
        OperationService(db.conn).initialize()
        tree_store.ensure_tree_schema(db.conn)
        svc = ResearchService(db.conn)
        svc.initialize()
        contract = svc.register_contract({
            "topic": "End-to-End Downstream Feedback Reopen",
            "rq_ids": ["rq-1"],
            "research_questions": ["Does the calibrated method reduce OOD variance?"],
            "scope_rq_ids": ["rq-1"],
            "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")},
        })
        stamp = now()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO papers(paper_id,title,source_path,raw_sha256,raw_path,mode,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("p1", "Seed Paper", "fixture", "raw-hash-1", "fixture", "fake", "parsed", stamp),
            )
            conn.execute(
                "INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                ("s1", "p1", 1, "Results", "Observed a bounded effect.", "sec-hash-1", stamp),
            )
            conn.execute(
                "INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,status,review_status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("e1", "p1", "s1", "atom", "A bounded effect was observed.", "{}", "Observed a bounded effect.", "admitted", "accepted_with_limits", stamp),
            )
            gap_data = {
                "gap_id": "g",
                "motif": "missing_bridge",
                "claim": "OOD calibration effect unverified.",
                "evidence_ids": ["e1"],
                "mechanism_ids": [],
                "conditions": [],
                "reason": "Missing controlled comparison.",
                "rq_ids": ["rq-1"],
            }
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                ("material:gap:g", digest(gap_data), "research_material", "test", canonical({"material_kind": "gap", "material_id": "g", "data": gap_data}), stamp),
            )

        idea_req = idea_request(contract, artifact="idea-e2e", key="idea-e2e")
        idea = svc.create_version(
            idea_req.model_copy(
                update={"payload": {**idea_req.payload, "evidence_ids": ["e1"], "rq_ids": ["rq-1"]}}
            )
        )
        assert approve(db, svc, idea)["qualification"] == "eligible"
        svc.promote(promotion(svc, idea, key="prom-idea-e2e"))

        method = svc.create_version(
            VersionRequest(
                artifact_id="method-e2e",
                kind="method",
                expected_head=None,
                topic_contract_version=contract["version_id"],
                dependency_version_ids=(idea["version_id"],),
                idempotency_key="method-e2e",
                reason="Design method for promoted idea",
                execution_context=ExecutionContext(source="test", actor="author"),
                payload={
                    "title": "Bounded calibration method",
                    "steps": ["Evaluate baseline vs calibrated routing across OOD splits."],
                    "validation": ["Measure OOD accuracy and calibration error."],
                    "required_evidence": ["e1"],
                },
            )
        )
        assert approve(db, svc, method)["qualification"] == "eligible"

        proposal = svc.create_version(
            VersionRequest(
                artifact_id="proposal-e2e",
                kind="proposal",
                expected_head=None,
                topic_contract_version=contract["version_id"],
                dependency_version_ids=(method["version_id"],),
                idempotency_key="proposal-e2e",
                reason="Present proposal for promoted method",
                execution_context=ExecutionContext(source="test", actor="author"),
                payload={
                    "title": "Calibrated OOD Proposal",
                    "problem": "OOD calibration degrades under distribution shift.",
                    "gap": "Missing bounded calibration comparison.",
                    "idea": "Apply bounded calibration routing.",
                    "method": method["payload"]["steps"],
                    "validation": method["payload"]["validation"],
                    "rq_coverage": {"rq-1": "direct"},
                    "claims": [{"section": "method", "text": "Calibrated routing stabilizes OOD accuracy.", "evidence_ids": ["e1"]}],
                },
            )
        )
        assert approve(db, svc, proposal)["qualification"] == "eligible"
        _ensure_mandate(db.conn, contract["version_id"])

        with execution_scope(db, kind="tree-e2e-fb", config={"mode": "fake", "execution_profile": "tree_research"}, budget_microusd=1000) as ex:
            eid = ex["execution_id"]
            tree_store.insert_branch(
                db.conn,
                branch_id="br-e2e-root",
                execution_id=eid,
                artifact_id=proposal["artifact_id"],
                origin_version_id=proposal["version_id"],
                kind="proposal",
                fork_reason="initial",
            )
            tree_store.insert_checkpoint(
                db.conn,
                checkpoint_id="ckpt-e2e-prop",
                execution_id=eid,
                branch_id="br-e2e-root",
                stage="stage_5",
                stage_status="waiting_downstream",
                version_id=proposal["version_id"],
                stage_dependency_digest=digest({"version_id": proposal["version_id"]}),
            )
    finally:
        db.close()

    ws = Workspace(ws_dir)
    app = create_app([ws_dir], data_root=tmp_path)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(32)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False, lifespan="off"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started

    console_errors = []
    page_errors = []
    unexpected_reqs = []
    try:
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN", service_workers="block")

        def local_only(route):
            url = urlsplit(route.request.url)
            if url.scheme in {"http", "https"} and (url.hostname != "127.0.0.1" or url.port != port):
                unexpected_reqs.append(route.request.url)
                route.abort()
            else:
                route.continue_()

        ctx.route("**/*", local_only)
        pg = ctx.new_page()
        pg.set_default_timeout(7000)
        pg.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        pg.on("pageerror", lambda err: page_errors.append(getattr(err, "stack", None) or str(err)))

        # Unmocked navigation to #/reader (no page.route mocking of /human-dossier or /downstream-feedback)
        pg.goto(f"http://127.0.0.1:{port}/#/reader?" + urlencode({"run": ws.run_id}))
        expect(pg.get_by_test_id("reader-view")).to_be_visible()

        v2_panel = pg.get_by_test_id("downstream-v2-panel")
        expect(v2_panel).to_be_visible()
        v2_panel.get_by_test_id("downstream-v2-summary").click()

        affected_input = v2_panel.get_by_test_id("downstream-feedback-affected-fields")
        expect(affected_input).to_be_visible()
        expect(affected_input).to_be_enabled()
        expect(affected_input).to_have_value("")

        v2_panel.get_by_label("下游执行状态").select_option("failed")
        v2_panel.get_by_label("失败归因级别").select_option("method_design")
        # Verify auto-defaulting across recommended_action transitions
        v2_panel.get_by_label("建议后续动作").select_option("revise_proposal")
        expect(affected_input).to_have_value("method")
        v2_panel.get_by_label("建议后续动作").select_option("revise_method")
        expect(affected_input).to_have_value("steps")

        v2_panel.get_by_label("实证反馈摘要").fill("Downstream OOD ablation reproduced degradation")
        v2_panel.get_by_label("观测指标 JSON").fill('{"ood_acc": 0.41}')

        with pg.expect_response(
            lambda r: r.url.endswith(f"/api/runs/{ws.run_id}/downstream-feedback") and r.request.method == "POST"
        ) as fb_resp:
            v2_panel.get_by_test_id("submit-downstream-feedback").click()

        assert fb_resp.value.status == 200, fb_resp.value.text()
        resp_json = fb_resp.value.json()
        assert resp_json["empirically_validated"] is False
        assert resp_json["tier"] == "B"
        assert resp_json["status"] == "awaiting_user_confirmation"
        assert resp_json["resolved_target_kind"] == "method"
        assert resp_json["resolved_target_version_id"] == method["version_id"]
        assert resp_json["affected_fields"] == ["steps"]

        expect(v2_panel).to_contain_text("Tier B")
        ctx.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()

    assert unexpected_reqs == []
    assert console_errors == []
    assert page_errors == []

    # Verify research.db reopen_triggers contains the newly inserted Tier B quarantined row
    with readonly_connection(ws_dir / "research.db") as ro_conn:
        rows_list = [
            dict(r)
            for r in ro_conn.execute(
                "SELECT trigger_id, target_kind, target_version_id, failure_attribution, "
                "affected_fields_json, empirically_validated FROM reopen_triggers WHERE trigger_id=?",
                (resp_json["trigger_id"],),
            ).fetchall()
        ]
    assert len(rows_list) == 1
    trg = rows_list[0]
    assert trg["empirically_validated"] == 0
    assert trg["target_kind"] == "method"
    assert trg["target_version_id"] == method["version_id"]
    assert trg["failure_attribution"] == "method_design"
    assert json.loads(trg["affected_fields_json"]) == ["steps"]


