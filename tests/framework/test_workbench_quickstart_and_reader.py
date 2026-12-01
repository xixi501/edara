"""Tests for 0-flag UI CLI, DB fingerprint caching, 1-click QuickSetup, 1-step QuickStart, Reader Bundle, and SSE."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from edara.framework.domain.live import ModelProfile
from edara.framework.execution.output_wire import channel_for
from edara.framework.research.policy import normalize_model_family
from edara.framework.ui.cli import _parser
from edara.framework.ui.reader_and_quickstart import QuickSetupApplyRequest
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
        caps = client.get("/api/workbench").json()
        assert caps["read_only"] is False
        assert caps["translation_configured"] is False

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
        assert isinstance(bundle["stage_reviews"], dict)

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
    extra_secret_val = "sk-test-extra-reviewer-secret-554433"
    env_var = "EDARA_TEST_SESSION_KEY"
    extra_env_var = "EDARA_TEST_EXTRA_KEY"
    monkeypatch.delenv(env_var, raising=False)
    monkeypatch.delenv(extra_env_var, raising=False)

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        presets = client.get("/api/quick-setup/presets").json()
        assert presets["writable"] is True
        assert presets["can_create_topic"] is True
        assert any(p["preset_id"] == "dashscope_hybrid" for p in presets["presets"])

        # 0. Bare 2-family dashscope_hybrid without additional_reviewers rejects atomically (422)
        incomplete_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "dashscope_hybrid",
                "profile_name": "test-incomplete-preset",
                "credential_env": env_var,
                "session_api_key": secret_val,
                "idempotency_key": "qs-test-incomplete-1",
            },
        )
        assert incomplete_res.status_code == 422, incomplete_res.text
        assert incomplete_res.json()["detail"]["code"] == "cross_family_panel_incomplete"
        assert incomplete_res.json()["detail"]["required_reviewer_families"] == 3
        assert incomplete_res.json()["detail"]["recommended_preset"] == "hybrid_3family"
        assert os.environ.get(env_var) is None
        assert app.state.profile_store.list_models() == []
        assert app.state.profile_store.list_executions() == []

        # 1. Apply dashscope_hybrid + explicit additional_reviewers with session_api_key ->
        # secrets stored ONLY in os.environ, NEVER on disk, 3 genuine non-synthetic reviewer families
        live_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "dashscope_hybrid",
                "profile_name": "test-live-preset",
                "credential_env": env_var,
                "session_api_key": secret_val,
                "additional_reviewers": [
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": extra_env_var,
                        "session_api_key": extra_secret_val,
                        "context_window": 1000000,
                        "max_output_tokens": 32768,
                        "parameters": {"max_tokens": 32768, "reasoning_effort": "low", "temperature": 1},
                    },
                    {
                        "model": "MiniMax-M3.1-Flash",
                        "model_family": "minimax",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": extra_env_var,
                        "context_window": 1000000,
                        "max_output_tokens": 32768,
                        "parameters": {"max_tokens": 32768, "reasoning_effort": "low", "temperature": 0.1},
                    },
                ],
                "idempotency_key": "qs-test-live-1",
            },
        )
        assert live_res.status_code == 200, live_res.text
        assert os.environ.get(env_var) == secret_val
        assert os.environ.get(extra_env_var) == extra_secret_val
        for p in data_root.rglob("*"):
            if p.is_file():
                text = p.read_text(encoding="utf-8", errors="ignore")
                assert secret_val not in text
                assert extra_secret_val not in text

        # Verify resolved live preset uses 4 canonical tiers (fast_extract, author_reasoning, review_panel, arbiter),
        # aligns structured_output.mode to json_schema, includes semantic_scholar, and keeps 3 genuine cross-family seats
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
        assert resolved_ds["supplement_source"] == "arxiv,openalex,crossref,semantic_scholar"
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
        assert resolved_ds["author_reasoning"]["structured_output"]["mode"] == "json_schema"
        assert ModelProfile.model_validate(resolved_ds["author_reasoning"]).supports_json_schema is True

        assert resolved_ds["fast_extract"]["parameters"]["thinking"] == {"type": "disabled"}
        assert resolved_ds["fast_extract"].get("reasoning_in_output") is None
        assert resolved_ds["fast_extract"]["structured_output"]["mode"] == "json_schema"
        assert ModelProfile.model_validate(resolved_ds["fast_extract"]).supports_json_schema is True

        assert normalize_model_family(resolved_ds["arbiter"]["model_family"]) != normalize_model_family(author_fam)
        assert resolved_ds["arbiter"]["parameters"]["reasoning_effort"] == "medium"
        assert resolved_ds["arbiter"]["parameters"]["max_tokens"] == 32768
        assert resolved_ds["arbiter"]["structured_output"]["mode"] == "json_schema"
        assert ModelProfile.model_validate(resolved_ds["arbiter"]).supports_json_schema is True

        assert len(resolved_ds["review_panel"]) == 3
        ds_panel_families = [normalize_model_family(seat["model_family"]) for seat in resolved_ds["review_panel"]]
        assert len(set(ds_panel_families)) == 3
        for seat in resolved_ds["review_panel"]:
            norm_seat_fam = normalize_model_family(seat["model_family"])
            assert norm_seat_fam != normalize_model_family(author_fam)
            assert not norm_seat_fam.endswith(("-ind", "-rev2"))
            assert seat["context_window"] >= 991808
            assert seat["parameters"]["max_tokens"] == 32768
            assert seat["reasoning_in_output"] is True
            assert seat["structured_output"]["mode"] == "json_schema"
            prof = ModelProfile.model_validate(seat)
            assert prof.supports_json_schema is True
            assert channel_for(prof)["mode"] == "json_schema"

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
        assert resolved_h3["supplement_source"] == "arxiv,openalex,crossref,semantic_scholar"
        assert [s["model_family"] for s in resolved_h3["review_panel"]] == ["glm", "qwen", "minimax"]
        assert all(not normalize_model_family(s["model_family"]).endswith(("-ind", "-rev2")) for s in resolved_h3["review_panel"])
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
        for role_profile in (
            resolved_h3["author_reasoning"],
            resolved_h3["fast_extract"],
            resolved_h3["arbiter"],
            *resolved_h3["review_panel"],
        ):
            assert role_profile["structured_output"]["mode"] == "json_schema"
            mp = ModelProfile.model_validate(role_profile)
            assert mp.supports_json_schema is True
            assert channel_for(mp)["mode"] == "json_schema"

        for stored_model in app.state.profile_store.list_models():
            fam = normalize_model_family((stored_model.get("payload") or {}).get("model_family"))
            assert not fam.endswith(("-ind", "-rev2")), f"Synthetic family suffix leaked into store: {fam}"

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


def test_quick_setup_rejects_two_family_presets_atomically_without_fake_suffixes(tmp_path, monkeypatch):
    data_root = tmp_path / "wb_reject"
    data_root.mkdir()
    monkeypatch.delenv("EDARA_ATOMIC_SECRET_A", raising=False)
    monkeypatch.delenv("EDARA_ATOMIC_SECRET_B", raising=False)

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        presets_by_id = {p["preset_id"]: p for p in client.get("/api/quick-setup/presets").json()["presets"]}
        assert "三评委" not in presets_by_id["dashscope_hybrid"]["description"] or "不伪造" in presets_by_id["dashscope_hybrid"]["description"]
        assert "additional_reviewers" in presets_by_id["dashscope_hybrid"]["description"]
        assert "additional_reviewers" in presets_by_id["openai_compatible"]["description"]

        for preset_id, env_name in (("dashscope_hybrid", "EDARA_ATOMIC_SECRET_A"), ("openai_compatible", "EDARA_ATOMIC_SECRET_B")):
            resp = client.post(
                "/api/quick-setup/apply",
                json={
                    "preset_id": preset_id,
                    "profile_name": f"reject-{preset_id}",
                    "credential_env": env_name,
                    "session_api_key": f"sk-atomic-secret-{preset_id}",
                    "idempotency_key": f"qs-reject-{preset_id}",
                },
            )
            assert resp.status_code == 422, resp.text
            detail = resp.json()["detail"]
            assert detail["code"] == "cross_family_panel_incomplete"
            assert detail["required_reviewer_families"] == 3
            assert detail["recommended_preset"] == "hybrid_3family"
            assert os.environ.get(env_name) is None
            assert app.state.profile_store.list_models() == []
            assert app.state.profile_store.list_executions() == []

        # Synthetic -ind / -rev2 suffixes or duplicate/author-colliding additional_reviewers must also fail atomically
        bad_suffix_res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "dashscope_hybrid",
                "profile_name": "reject-synthetic-suffix",
                "credential_env": "EDARA_ATOMIC_SECRET_A",
                "session_api_key": "sk-atomic-should-not-stick",
                "additional_reviewers": [
                    {
                        "model": "qwen3.8-flash",
                        "model_family": "qwen-ind",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "EDARA_ATOMIC_SECRET_B",
                        "session_api_key": "sk-atomic-extra-should-not-stick",
                    },
                    {
                        "model": "MiniMax-M3.1-Flash",
                        "model_family": "minimax",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "EDARA_ATOMIC_SECRET_B",
                    },
                ],
                "idempotency_key": "qs-reject-suffix",
            },
        )
        assert bad_suffix_res.status_code == 422, bad_suffix_res.text
        assert bad_suffix_res.json()["detail"]["code"] == "cross_family_panel_incomplete"
        assert os.environ.get("EDARA_ATOMIC_SECRET_A") is None
        assert os.environ.get("EDARA_ATOMIC_SECRET_B") is None
        assert app.state.profile_store.list_models() == []
        assert app.state.profile_store.list_executions() == []

        for p in data_root.rglob("*"):
            if p.is_file():
                text = p.read_text(encoding="utf-8", errors="ignore")
                assert "sk-atomic-" not in text


def test_quick_setup_default_preset_is_hybrid_3family_and_custom_author_family_enforced(tmp_path, monkeypatch):
    assert QuickSetupApplyRequest().preset_id == "hybrid_3family"
    data_root = tmp_path / "wb_default"
    data_root.mkdir()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-ds-default")
    monkeypatch.setenv("AUTODL_API_KEY", "sk-autodl-default")

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        # Colliding custom_primary_model_family ("qwen" collides with reviewer slot) must be rejected instead of masked as "primary-0"
        collide_res = client.post(
            "/api/quick-setup/apply",
            json={
                "profile_name": "custom-author-collide",
                "custom_primary_model": "qwen3.8-max",
                "custom_primary_model_family": "qwen",
                "idempotency_key": "qs-custom-collide",
            },
        )
        assert collide_res.status_code == 422, collide_res.text
        assert collide_res.json()["detail"]["code"] == "cross_family_panel_incomplete"
        assert app.state.profile_store.list_models() == []

        # Genuine independent custom_primary_model_family succeeds without synthetic "primary-0"
        ok_res = client.post(
            "/api/quick-setup/apply",
            json={
                "profile_name": "custom-author-ok",
                "custom_primary_model": "claude-sonnet-4-20250514",
                "custom_primary_model_family": "anthropic",
                "idempotency_key": "qs-custom-ok",
            },
        )
        assert ok_res.status_code == 200, ok_res.text
        resolved = app.state.profile_store.resolve_execution(
            ok_res.json()["execution_profile"]["version_id"], purpose="policy"
        )
        assert resolved["author_reasoning"]["model_family"] == "anthropic"
        assert resolved["fast_extract"]["model_family"] == "anthropic"
        assert [s["model_family"] for s in resolved["review_panel"]] == ["glm", "qwen", "minimax"]
        assert resolved["supplement_source"] == "arxiv,openalex,crossref,semantic_scholar"
        for stored_model in app.state.profile_store.list_models():
            fam = normalize_model_family((stored_model.get("payload") or {}).get("model_family"))
            assert fam != "primary-0"
            assert not fam.endswith(("-ind", "-rev2"))


def test_quick_setup_hybrid_3family_preserves_autodl_credential_env_under_reader_js_payload(tmp_path, monkeypatch):
    data_root = tmp_path / "wb_h3_cred"
    data_root.mkdir()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-ds-reader-js")
    monkeypatch.delenv("AUTODL_API_KEY", raising=False)

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        # Exact payload shape sent by ui/static/reader_view.js:923-934
        res = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "preset-hybrid_3family-deepseek",
                "primary_model_choice": "deepseek",
                "custom_base_url": None,
                "custom_primary_model": None,
                "credential_env": "DASHSCOPE_API_KEY",
                "session_api_key": None,
                "execution_profile": "tree_research",
                "completion_target": "plan_delivered",
                "idempotency_key": "qs-reader-js-h3-1",
            },
        )
        assert res.status_code == 200, res.text
        ep_payload = res.json()["execution_profile"]["payload"]

        # Without AUTODL_API_KEY configured, policy/tree_pipeline/review_legacy MUST report unready
        val_missing_autodl = app.state.profile_store.validate_execution(ep_payload, purpose="policy")
        assert val_missing_autodl["ready"] is False
        assert "review_panel" in val_missing_autodl["unready_roles"]
        assert val_missing_autodl["roles"]["arbiter"]["ready"] is False
        assert val_missing_autodl["purposes"]["review_legacy"]["ready"] is False
        assert "arbiter" in val_missing_autodl["purposes"]["review_legacy"]["unready_roles"]

        # Stored GLM and MiniMax models must retain AUTODL_API_KEY rather than being clobbered by DASHSCOPE_API_KEY
        models_by_id = {m["profile_id"]: m["payload"] for m in app.state.profile_store.list_models()}
        assert models_by_id["qs-hybrid-deepseek-fast"]["credential_env"] == "DASHSCOPE_API_KEY"
        assert models_by_id["qs-hybrid-deepseek-deep"]["credential_env"] == "DASHSCOPE_API_KEY"
        assert models_by_id["qs-hybrid-dashscope-qwen-deep"]["credential_env"] == "DASHSCOPE_API_KEY"
        assert models_by_id["qs-hybrid-autodl-glm-deep"]["credential_env"] == "AUTODL_API_KEY"
        assert models_by_id["qs-hybrid-autodl-minimax"]["credential_env"] == "AUTODL_API_KEY"

        monkeypatch.setenv("AUTODL_API_KEY", "sk-autodl-reader-js")
        ep_ver = res.json()["execution_profile"]["version_id"]
        val_ready = app.state.profile_store.validate_execution(ep_payload, purpose="policy")
        assert val_ready["ready"] is True
        resolved = app.state.profile_store.resolve_execution(ep_ver, purpose="policy")
        assert resolved["author_reasoning"]["credential_env"] == "DASHSCOPE_API_KEY"
        assert resolved["fast_extract"]["credential_env"] == "DASHSCOPE_API_KEY"
        assert resolved["arbiter"]["credential_env"] == "AUTODL_API_KEY"
        assert [s["credential_env"] for s in resolved["review_panel"]] == [
            "AUTODL_API_KEY",
            "DASHSCOPE_API_KEY",
            "AUTODL_API_KEY",
        ]


def test_quick_setup_openai_compatible_uses_shared_openai_family_and_requires_three_non_openai_reviewers(
    tmp_path, monkeypatch
):
    data_root = tmp_path / "wb_openai"
    data_root.mkdir()
    monkeypatch.delenv("EDARA_OAI_KEY", raising=False)
    monkeypatch.delenv("EDARA_OAI_EXTRA", raising=False)

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        presets_by_id = {p["preset_id"]: p for p in client.get("/api/quick-setup/presets").json()["presets"]}
        oai_models = presets_by_id["openai_compatible"]["models"]
        assert [m["model_family"] for m in oai_models] == ["openai", "openai"]

        # Only 2 additional_reviewers must fail with 422 because gpt-4o-mini is also openai
        res_two = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "openai_compatible",
                "profile_name": "oai-two-extra",
                "credential_env": "EDARA_OAI_KEY",
                "session_api_key": "sk-oai-should-not-stick",
                "additional_reviewers": [
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                    },
                    {
                        "model": "qwen3.8-flash",
                        "model_family": "qwen",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                    },
                ],
                "idempotency_key": "qs-oai-two",
            },
        )
        assert res_two.status_code == 422, res_two.text
        assert res_two.json()["detail"]["code"] == "cross_family_panel_incomplete"
        assert os.environ.get("EDARA_OAI_KEY") is None
        assert app.state.profile_store.list_models() == []

        # 3 additional_reviewers with a duplicate family must also fail
        res_dup = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "openai_compatible",
                "profile_name": "oai-dup-extra",
                "credential_env": "EDARA_OAI_KEY",
                "additional_reviewers": [
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                    },
                    {
                        "model": "qwen3.8-flash",
                        "model_family": "qwen",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                    },
                    {
                        "model": "glm-4-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                    },
                ],
                "idempotency_key": "qs-oai-dup",
            },
        )
        assert res_dup.status_code == 422, res_dup.text
        assert res_dup.json()["detail"]["code"] == "cross_family_panel_incomplete"
        assert app.state.profile_store.list_models() == []

        # 3 genuinely distinct non-openai reviewer families succeed
        res_three = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "openai_compatible",
                "profile_name": "oai-three-extra",
                "credential_env": "EDARA_OAI_KEY",
                "session_api_key": "sk-oai-main-ok",
                "additional_reviewers": [
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                        "session_api_key": "sk-oai-extra-ok",
                    },
                    {
                        "model": "qwen3.8-flash",
                        "model_family": "qwen",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                    },
                    {
                        "model": "MiniMax-M3.1-Flash",
                        "model_family": "minimax",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "EDARA_OAI_EXTRA",
                    },
                ],
                "idempotency_key": "qs-oai-three",
            },
        )
        assert res_three.status_code == 200, res_three.text
        resolved = app.state.profile_store.resolve_execution(
            res_three.json()["execution_profile"]["version_id"], purpose="policy"
        )
        assert resolved["author_reasoning"]["model_family"] == "openai"
        assert [s["model_family"] for s in resolved["review_panel"]] == ["glm", "qwen", "minimax"]
        assert resolved["arbiter"]["model_family"] == "glm"


def test_quick_setup_idempotency_replay_and_atomic_conflict_handling(tmp_path, monkeypatch):
    data_root = tmp_path / "wb_idem"
    data_root.mkdir()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-idem-ds")
    monkeypatch.setenv("AUTODL_API_KEY", "sk-idem-autodl")
    monkeypatch.delenv("EDARA_IDEM_LEAK_TEST", raising=False)

    app = create_app([], data_root=data_root)
    with TestClient(app, raise_server_exceptions=False) as client:
        # 1. Exact replay on offline_demo returns 200 with identical version_id
        offline_body = {
            "preset_id": "offline_demo",
            "profile_name": "idem-offline",
            "execution_profile": "tree_research",
            "idempotency_key": "qs-idem-offline-1",
        }
        r_off_1 = client.post("/api/quick-setup/apply", json=offline_body)
        assert r_off_1.status_code == 200, r_off_1.text
        r_off_2 = client.post("/api/quick-setup/apply", json=offline_body)
        assert r_off_2.status_code == 200, r_off_2.text
        assert r_off_2.json()["execution_profile"]["version_id"] == r_off_1.json()["execution_profile"]["version_id"]

        # 2. Reusing offline_demo's idempotency_key for hybrid_3family returns 409 (never 500),
        # writes ZERO models, and leaves os.environ untouched
        r_cross = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "idem-cross-live",
                "credential_env": "EDARA_IDEM_LEAK_TEST",
                "session_api_key": "sk-leaked-into-env-on-partial-fail",
                "idempotency_key": "qs-idem-offline-1",
            },
        )
        assert r_cross.status_code == 409, r_cross.text
        assert r_cross.json()["detail"]["code"] == "idempotency_conflict"
        assert os.environ.get("EDARA_IDEM_LEAK_TEST") is None
        assert app.state.profile_store.list_models() == []

        # 3. Exact replay on live hybrid_3family returns 200 with identical version_id
        live_body = {
            "preset_id": "hybrid_3family",
            "profile_name": "idem-live",
            "credential_env": "DASHSCOPE_API_KEY",
            "execution_profile": "tree_research",
            "idempotency_key": "qs-idem-live-1",
        }
        r_live_1 = client.post("/api/quick-setup/apply", json=live_body)
        assert r_live_1.status_code == 200, r_live_1.text
        models_count_after_live_1 = len(app.state.profile_store.list_models())
        r_live_2 = client.post("/api/quick-setup/apply", json=live_body)
        assert r_live_2.status_code == 200, r_live_2.text
        assert r_live_2.json()["execution_profile"]["version_id"] == r_live_1.json()["execution_profile"]["version_id"]
        assert len(app.state.profile_store.list_models()) == models_count_after_live_1

        # 4. Mismatched reuse of live idempotency_key returns 409 with zero extra writes or env leaks
        r_mismatch = client.post(
            "/api/quick-setup/apply",
            json={
                **live_body,
                "execution_profile": "linear_fast",
                "credential_env": "EDARA_IDEM_LEAK_TEST",
                "session_api_key": "sk-mismatch-leak",
            },
        )
        assert r_mismatch.status_code == 409, r_mismatch.text
        assert r_mismatch.json()["detail"]["code"] == "idempotency_conflict"
        assert os.environ.get("EDARA_IDEM_LEAK_TEST") is None
        assert len(app.state.profile_store.list_models()) == models_count_after_live_1

        r_live_to_offline = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "offline_demo",
                "profile_name": "idem-live",
                "idempotency_key": "qs-idem-live-1",
            },
        )
        assert r_live_to_offline.status_code == 409, r_live_to_offline.text
        assert r_live_to_offline.json()["detail"]["code"] == "idempotency_conflict"


def test_quick_setup_blocks_model_override_and_family_alias_bypasses(tmp_path, monkeypatch):
    data_root = tmp_path / "wb_bypass"
    data_root.mkdir()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-bypass-ds")
    monkeypatch.setenv("AUTODL_API_KEY", "sk-bypass-autodl")
    monkeypatch.delenv("EDARA_BYPASS_SECRET", raising=False)

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        bypass_cases = [
            # Provider prefix & version suffix on custom_primary_model_family
            {
                "preset_id": "hybrid_3family",
                "profile_name": "bypass-prefix",
                "custom_primary_model": "qwen-max",
                "custom_primary_model_family": "qwen/qwen-max",
            },
            {
                "preset_id": "hybrid_3family",
                "profile_name": "bypass-version",
                "custom_primary_model": "qwen3.8-flash",
                "custom_primary_model_family": "qwen3.8",
            },
            # Omitted custom_primary_model_family with colliding model name
            {
                "preset_id": "hybrid_3family",
                "profile_name": "bypass-primary-no-fam",
                "custom_primary_model": "qwen3.8-flash",
            },
            {
                "preset_id": "hybrid_3family",
                "profile_name": "bypass-choice-qwen-glm-model",
                "primary_model_choice": "qwen",
                "custom_primary_model": "GLM-5.3-flash",
            },
            # Disguised family label contradicting model name
            {
                "preset_id": "hybrid_3family",
                "profile_name": "bypass-disguised-label",
                "custom_primary_model": "qwen3.8-flash",
                "custom_primary_model_family": "anthropic",
            },
            # custom_reviewer_model colliding with author family
            {
                "preset_id": "hybrid_3family",
                "profile_name": "bypass-rev-override",
                "custom_reviewer_model": "deepseek-v4.1-flash-1017",
            },
            # Alias / underscore synthetic suffixes in dashscope_hybrid additional_reviewers
            {
                "preset_id": "dashscope_hybrid",
                "profile_name": "bypass-ds-aliases",
                "credential_env": "EDARA_BYPASS_SECRET",
                "session_api_key": "sk-bypass-should-not-stick",
                "additional_reviewers": [
                    {
                        "model": "deepseek-chat",
                        "model_family": "deepseek-chat",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "DASHSCOPE_API_KEY",
                    },
                    {
                        "model": "qwen-plus",
                        "model_family": "dashscope/qwen",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "DASHSCOPE_API_KEY",
                    },
                ],
            },
            {
                "preset_id": "dashscope_hybrid",
                "profile_name": "bypass-underscore-ind",
                "credential_env": "EDARA_BYPASS_SECRET",
                "session_api_key": "sk-bypass-should-not-stick",
                "additional_reviewers": [
                    {
                        "model": "qwen-plus",
                        "model_family": "qwen_ind",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "DASHSCOPE_API_KEY",
                    },
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "AUTODL_API_KEY",
                    },
                ],
            },
        ]
        for idx, body in enumerate(bypass_cases):
            resp = client.post(
                "/api/quick-setup/apply",
                json={**body, "idempotency_key": f"qs-bypass-{idx}"},
            )
            assert resp.status_code == 422, f"Expected 422 for {body['profile_name']}, got {resp.status_code}: {resp.text}"
            assert resp.json()["detail"]["code"] == "cross_family_panel_incomplete"
            assert os.environ.get("EDARA_BYPASS_SECRET") is None
            assert app.state.profile_store.list_models() == []
            assert app.state.profile_store.list_executions() == []

        # Positive check: custom_primary_model without custom_primary_model_family infers independent family ("anthropic")
        inferred_ok = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "inferred-anthropic-ok",
                "custom_primary_model": "claude-sonnet-4-20250514",
                "idempotency_key": "qs-inferred-ok",
            },
        )
        assert inferred_ok.status_code == 200, inferred_ok.text
        resolved = app.state.profile_store.resolve_execution(
            inferred_ok.json()["execution_profile"]["version_id"], purpose="policy"
        )
        assert resolved["author_reasoning"]["model_family"] == "anthropic"
        assert [s["model_family"] for s in resolved["review_panel"]] == ["glm", "qwen", "minimax"]


def test_quick_setup_additional_reviewers_idempotency_parity_and_orphan_key_conflict(tmp_path, monkeypatch):
    from edara.framework.domain.contracts import FrameworkError

    data_root = tmp_path / "wb_extra_idem"
    data_root.mkdir()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-extra-ds")
    monkeypatch.setenv("AUTODL_API_KEY", "sk-extra-autodl")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-extra-oai")
    monkeypatch.delenv("EDARA_EXTRA_LEAK_1", raising=False)
    monkeypatch.delenv("EDARA_EXTRA_LEAK_2", raising=False)

    app = create_app([], data_root=data_root)
    extra_anthropic = {
        "model": "claude-3-7-sonnet",
        "model_family": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "credential_env": "EDARA_EXTRA_LEAK_1",
        "session_api_key": "sk-claude-should-not-leak",
    }
    extra_glm = {
        "model": "GLM-5.3-flash",
        "model_family": "glm",
        "base_url": "https://www.autodl.art/api/v1",
        "credential_env": "AUTODL_API_KEY",
    }
    extra_qwen = {
        "model": "qwen3.8-flash",
        "model_family": "qwen",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "credential_env": "DASHSCOPE_API_KEY",
    }
    extra_minimax = {
        "model": "MiniMax-M3.1-Flash",
        "model_family": "minimax",
        "base_url": "https://www.autodl.art/api/v1",
        "credential_env": "AUTODL_API_KEY",
    }
    extra_deepseek = {
        "model": "deepseek-v4.1-flash-1017",
        "model_family": "deepseek",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "credential_env": "EDARA_EXTRA_LEAK_2",
        "session_api_key": "sk-ds-should-not-leak",
    }

    with TestClient(app) as client:
        # 1. hybrid_3family 0 vs 1 additional_reviewers with same idempotency_key -> 409, zero env leak
        r_h0 = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "h3-0-vs-1",
                "idempotency_key": "qs-h3-0v1",
            },
        )
        assert r_h0.status_code == 200, r_h0.text
        r_h0_conflict = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "h3-0-vs-1",
                "additional_reviewers": [extra_anthropic],
                "idempotency_key": "qs-h3-0v1",
            },
        )
        assert r_h0_conflict.status_code == 409, r_h0_conflict.text
        assert r_h0_conflict.json()["detail"]["code"] == "idempotency_conflict"
        assert os.environ.get("EDARA_EXTRA_LEAK_1") is None

        # 2. hybrid_3family 1 vs 0 additional_reviewers with same idempotency_key -> 409
        r_h1 = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "h3-1-vs-0",
                "additional_reviewers": [{**extra_anthropic, "session_api_key": None}],
                "idempotency_key": "qs-h3-1v0",
            },
        )
        assert r_h1.status_code == 200, r_h1.text
        r_h1_conflict = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "h3-1-vs-0",
                "idempotency_key": "qs-h3-1v0",
            },
        )
        assert r_h1_conflict.status_code == 409, r_h1_conflict.text
        assert r_h1_conflict.json()["detail"]["code"] == "idempotency_conflict"

        # 3. openai_compatible 3 vs 4 additional_reviewers with same idempotency_key -> 409, zero env leak
        r_oa3 = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "openai_compatible",
                "profile_name": "oa-3-vs-4",
                "additional_reviewers": [extra_glm, extra_qwen, extra_minimax],
                "idempotency_key": "qs-oa-3v4",
            },
        )
        assert r_oa3.status_code == 200, r_oa3.text
        r_oa4_conflict = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "openai_compatible",
                "profile_name": "oa-3-vs-4",
                "additional_reviewers": [extra_glm, extra_qwen, extra_minimax, extra_deepseek],
                "idempotency_key": "qs-oa-3v4",
            },
        )
        assert r_oa4_conflict.status_code == 409, r_oa4_conflict.text
        assert r_oa4_conflict.json()["detail"]["code"] == "idempotency_conflict"
        assert os.environ.get("EDARA_EXTRA_LEAK_2") is None

        # 4. Partial live failure (save_execution fails leaving :m:* keys) followed by offline_demo -> 409
        orig_save_exec = app.state.profile_store.save_execution

        def fail_once(*args, **kwargs):
            raise FrameworkError("stale_snapshot", "Simulated execution save conflict")

        monkeypatch.setattr(app.state.profile_store, "save_execution", fail_once)
        r_part_fail = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "part-live-then-offline",
                "idempotency_key": "qs-part-offline",
            },
        )
        assert r_part_fail.status_code == 409, r_part_fail.text
        monkeypatch.setattr(app.state.profile_store, "save_execution", orig_save_exec)

        r_offline_after_partial = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "offline_demo",
                "profile_name": "part-live-then-offline",
                "idempotency_key": "qs-part-offline",
            },
        )
        assert r_offline_after_partial.status_code == 409, r_offline_after_partial.text
        assert r_offline_after_partial.json()["detail"]["code"] == "idempotency_conflict"


def test_quick_setup_blocks_colon_dot_model_id_bypasses_and_omitted_primary_model_contradiction(
    tmp_path, monkeypatch
):
    from edara.framework.ui.reader_and_quickstart import _infer_known_model_family

    # Verify version decimals stay intact while colon/dot provider & region prefixes are inferred
    assert _infer_known_model_family("qwen3.8") == "qwen"
    assert _infer_known_model_family("gpt-4.1-mini") == "openai"
    assert _infer_known_model_family("qwen-2.5-72b-instruct") == "qwen"
    assert _infer_known_model_family("ft:gpt-4o-mini:myorg::123") == "openai"
    assert _infer_known_model_family("us.anthropic.claude-3-5-sonnet-v2:0") == "anthropic"

    data_root = tmp_path / "wb_colon_dot"
    data_root.mkdir()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-cd-ds")
    monkeypatch.setenv("AUTODL_API_KEY", "sk-cd-autodl")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-cd-oai")

    app = create_app([], data_root=data_root)
    with TestClient(app) as client:
        # 1. ft:gpt-4o-mini disguised as my-custom-ft on openai_compatible -> 422
        r_ft = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "openai_compatible",
                "profile_name": "ft-openai-disguised",
                "additional_reviewers": [
                    {
                        "model": "ft:gpt-4o-mini:myorg::123",
                        "model_family": "my-custom-ft",
                        "base_url": "https://api.openai.com/v1",
                        "credential_env": "OPENAI_API_KEY",
                    },
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "AUTODL_API_KEY",
                    },
                    {
                        "model": "qwen3.8-flash",
                        "model_family": "qwen",
                        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                        "credential_env": "DASHSCOPE_API_KEY",
                    },
                ],
                "idempotency_key": "qs-ft-disguised",
            },
        )
        assert r_ft.status_code == 422, r_ft.text
        assert r_ft.json()["detail"]["code"] == "cross_family_panel_incomplete"

        # 2. us.anthropic.claude-3-5-sonnet-v2:0 disguised as my-unrelated-fam on dashscope_hybrid -> 422
        r_bedrock = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "dashscope_hybrid",
                "profile_name": "bedrock-disguised",
                "additional_reviewers": [
                    {
                        "model": "us.anthropic.claude-3-5-sonnet-v2:0",
                        "model_family": "my-unrelated-fam",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "AUTODL_API_KEY",
                    },
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "AUTODL_API_KEY",
                    },
                ],
                "idempotency_key": "qs-bedrock-disguised",
            },
        )
        assert r_bedrock.status_code == 422, r_bedrock.text
        assert r_bedrock.json()["detail"]["code"] == "cross_family_panel_incomplete"

        # 3. Omitted custom_primary_model with contradicting custom_primary_model_family -> 422
        r_omitted_contradict = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "hybrid_3family",
                "profile_name": "omitted-primary-contradict",
                "custom_primary_model": None,
                "custom_primary_model_family": "anthropic",
                "idempotency_key": "qs-omitted-contradict",
            },
        )
        assert r_omitted_contradict.status_code == 422, r_omitted_contradict.text
        assert r_omitted_contradict.json()["detail"]["code"] == "cross_family_panel_incomplete"
        assert app.state.profile_store.list_models() == []

        # 4. Legitimate us.anthropic.claude-3-5-sonnet-v2:0 with matching model_family="anthropic" succeeds
        r_bedrock_ok = client.post(
            "/api/quick-setup/apply",
            json={
                "preset_id": "dashscope_hybrid",
                "profile_name": "bedrock-legit-ok",
                "additional_reviewers": [
                    {
                        "model": "us.anthropic.claude-3-5-sonnet-v2:0",
                        "model_family": "anthropic",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "AUTODL_API_KEY",
                    },
                    {
                        "model": "GLM-5.3-flash",
                        "model_family": "glm",
                        "base_url": "https://www.autodl.art/api/v1",
                        "credential_env": "AUTODL_API_KEY",
                    },
                ],
                "idempotency_key": "qs-bedrock-legit",
            },
        )
        assert r_bedrock_ok.status_code == 200, r_bedrock_ok.text
        resolved = app.state.profile_store.resolve_execution(
            r_bedrock_ok.json()["execution_profile"]["version_id"], purpose="policy"
        )
        assert [s["model_family"] for s in resolved["review_panel"]] == ["qwen", "anthropic", "glm"]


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

    # 1. Default bare root lands directly on 4-stage collapsible card Reader View with review/bibliography/export drawers
    page.goto(workbench.route("reader"))
    expect(page.get_by_test_id("reader-view")).to_be_visible()
    expect(page.get_by_test_id("workspace-list")).to_be_visible()
    expect(page.get_by_test_id("stage-progress-track")).to_be_visible()
    expect(page.get_by_test_id("reader-article")).to_be_visible()
    expect(page.get_by_test_id("stage-card-idea")).to_be_visible()

    # Open per-stage independent peer review drawer from stage card header badge
    page.get_by_test_id("stage-review-badge-idea").click()
    expect(page.get_by_test_id("stage-review-drawer")).to_be_visible()
    expect(page.get_by_test_id("stage-reviewer-card")).to_have_count(3)
    page.locator("#drawer-close").click()

    # Open Bibliography drawer and inspect verbatim citation provenance
    page.get_by_test_id("open-bibliography-drawer").click()
    expect(page.get_by_test_id("bibliography-drawer")).to_be_visible()
    chips = page.get_by_test_id("reader-citation-chip")
    expect(chips.first).to_be_visible()
    chips.first.click()
    expect(page.get_by_test_id("located-quote")).to_be_visible()
    page.locator("#drawer-close").click()

    # Bottom collapsible settings menu exposes profiles, batches, and resources
    page.get_by_test_id("settings-menu-toggle").click()
    for nav_id in ("profiles-nav", "pnav-batches", "pnav-resources"):
        expect(page.get_by_test_id(nav_id)).to_be_visible()

    # 1b. Switch to Process & Lineage sub-view, then back to Reader
    page.get_by_test_id("pnav-process").click()
    expect(page.get_by_test_id("process-view")).to_be_visible()
    expect(page.get_by_test_id("branch-lineage-graph")).to_be_visible()
    page.get_by_test_id("pnav-reader").click()
    expect(page.get_by_test_id("reader-view")).to_be_visible()

    # 2. Launch a brand-new research topic through the simplified New Research Wizard UI
    page.locator("#quick-start-btn").click()
    expect(page.get_by_test_id("mode-card-linear_fast")).to_have_attribute("aria-pressed", "true")
    expect(page.get_by_test_id("mode-card-rsi_closed_loop")).to_be_disabled()
    expect(page.get_by_test_id("mode-card-rsi_closed_loop")).to_contain_text("待开发")
    page.get_by_test_id("mode-card-tree_research").click()
    expect(page.get_by_test_id("mode-card-tree_research")).to_have_attribute("aria-pressed", "true")
    page.get_by_test_id("mode-card-linear_fast").click()

    adv_details = page.get_by_test_id("quickstart-advanced")
    if adv_details.get_attribute("open") is None:
        page.get_by_test_id("quickstart-advanced-summary").click()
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
    expect(eb_bar.get_by_test_id("novelty-unverified-badge")).to_be_visible()
    expect(eb_bar.get_by_test_id("outcome-disposition-badge")).to_contain_text("negative_falsified")
    expect(eb_bar.get_by_test_id("tier-a-trigger-badge")).to_be_visible()
    expect(eb_bar.get_by_test_id("tier-b-trigger-badge")).to_have_attribute("data-confirmed", "false")

    page.get_by_test_id("open-export-drawer").click()
    v2_panel = page.get_by_test_id("downstream-v2-panel")
    expect(v2_panel).to_be_visible()
    v2_panel.get_by_test_id("downstream-v2-summary").click()
    expect(v2_panel.get_by_test_id("confirm-tier-b-trigger")).to_be_enabled()
    expect(v2_panel.get_by_test_id("submit-downstream-feedback")).to_be_enabled()

    # Verify strict Read-Only mode hides QuickStart CTA, displays readonly badge, and disables Tier B/feedback mutations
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
        expect(ro_page.get_by_test_id("quick-start-btn")).to_be_hidden()
        expect(ro_page.get_by_test_id("readonly-badge")).to_be_visible()
        ro_page.get_by_test_id("open-export-drawer").click()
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

        pg.get_by_test_id("open-export-drawer").click()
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


def test_browser_auto_translation_respects_capability_flag(page, workbench):
    from playwright.sync_api import expect

    translate_posts = []
    page.on(
        "request",
        lambda req: translate_posts.append(req.url)
        if req.method == "POST" and "/human-dossier/translate" in req.url
        else None,
    )

    # 1. With default translation_configured=False, opening Reader MUST NOT fire any background translate POST
    page.goto(workbench.route("reader"))
    expect(page.get_by_test_id("stage-card-idea")).to_be_visible()
    page.wait_for_timeout(200)
    assert translate_posts == []

    # 2. When /api/workbench reports translation_configured=True, background auto-translation fires ONCE and upgrades to Chinese
    def enable_trans_cap(route):
        resp = route.fetch()
        data = resp.json()
        data["translation_configured"] = True
        route.fulfill(response=resp, json=data)

    def mock_translate(route):
        dossier_resp = page.request.get(
            f"{workbench.url}/api/runs/{workbench.alpha['run']}/human-dossier?lang=bilingual&format=json"
        )
        data = dossier_resp.json()
        data["title_zh"] = "自动中文直译标题：低频故障维护资源分配"
        data["translation"] = {"available": True, "lang": "zh", "model": "mock-translator"}
        data["alignment_audit"] = {
            "passed": True,
            "translated_blocks": len(data.get("blocks") or []),
            "total_blocks": len(data.get("blocks") or []),
            "citation_anchors_matched": 0,
            "citation_anchors_expected": 0,
            "numeric_anchors_matched": 0,
            "numeric_anchors_expected": 0,
        }
        for blk in data.get("blocks") or []:
            blk["zh_text"] = "自动直译中文内容：" + str(blk.get("en_text") or "")[:40]
        route.fulfill(status=200, json=data)

    page.route("**/api/workbench", enable_trans_cap)
    page.route("**/human-dossier/translate", mock_translate)
    page.reload()
    expect(page.get_by_test_id("reader-article")).to_contain_text("自动中文直译标题：低频故障维护资源分配")
    assert len(translate_posts) == 1


def test_fresh_derived_round_supports_unified_evidence_admission_and_tree_gap_receipts(tmp_path):
    """Verify Workbench fresh-derived/v1 rounds integrate cleanly with unified_evidence + TreePipelineEngine."""
    import json
    from edara.framework.execution.context import execution_scope
    from edara.framework.execution.service import RuntimeService
    from edara.framework.execution.store import canonical, digest, now as _now
    from edara.framework.p1a.db import Database
    from edara.framework.policy import research_rounds
    from edara.framework.policy.unified_evidence import _register_scout_records
    from edara.framework.research.service import ResearchService
    from edara.framework.scout.admission import AdmissionRunner
    from edara.framework.storage.legacy_ro_adapter import _ro_allows_paper
    from edara.framework.ui.research_api import ensure_mandate_32t, round_preview_32t, round_start_32t

    ws = tmp_path / "fresh_round_ws"
    ws.mkdir()
    doc_path = ws / "seed_paper.md"
    doc_path.write_text(
        "# Adaptive Speculative Decoding\n\n## Abstract\nEntropy-gated speculative verification improves throughput by 1.8x without loss.\n\n## Results\nEvaluated across 4K to 32K context windows with matched acceptance thresholds.\n",
        encoding="utf-8",
    )
    (ws / "topic.json").write_text(
        json.dumps({"topic": "Adaptive Speculative Decoding", "mode": "scout", "documents": []}),
        encoding="utf-8",
    )

    db = Database(ws / "research.db")
    try:
        r_svc = ResearchService(db.conn)
        r_svc.initialize()
        rt_svc = RuntimeService(db.conn)
        rt_svc.initialize()

        boot_exec = rt_svc.submit(
            {"kind": "topic_bootstrap", "request": {"topic": "Adaptive Speculative Decoding", "mode": "fake"}},
            idempotency_key="fresh-test:boot",
            source="human",
            actor="user",
            budget_microusd=0,
            config={"mode": "fake"},
        )
        with execution_scope(db, kind="topic_bootstrap", execution_id=boot_exec["execution_id"]):
            contract = r_svc.register_contract({
                "topic": "Adaptive Speculative Decoding",
                "rq_ids": ["rq-1"],
                "research_questions": ["How does entropy-gated verification affect throughput?"],
                "scope_rq_ids": ["rq-1"],
                "required_rq_ids_by_stage": {s: ["rq-1"] for s in ("idea", "method", "proposal")},
            })
            mandate = ensure_mandate_32t(
                db.conn,
                contract["version_id"],
                require_supplementary_search=True,
                evidence_search_policy="idea-first-evidence/v3",
                job_id=boot_exec["execution_id"],
            )
            rt_svc.finish(boot_exec["execution_id"], result={"contract_version": contract["version_id"]})

        preview = round_preview_32t(db.conn, {
            "expected_round_id": None,
            "expected_topic_contract_version": contract["version_id"],
            "expected_mandate_version": mandate["mandate_version"],
            "evidence_search_policy": "idea-first-evidence/v3",
            "materials": {"papers": [], "documents": []},
            "original_inputs": [],
            "completion_target": "plan_delivered",
            "reason": "fresh round test",
        })
        assert preview["applicable"] is True
        assert preview["processing_policy"] == "fresh-derived/v1"

        r_exec = rt_svc.submit(
            {"kind": "research_round_start", "request": {"preview": preview}},
            idempotency_key="fresh-test:round1",
            source="human",
            actor="user",
            budget_microusd=0,
            config={"mode": "local"},
        )
        with execution_scope(db, kind="research_round_start", execution_id=r_exec["execution_id"]):
            started_round = round_start_32t(
                db.conn,
                preview,
                idempotency_key="fresh-test:round1",
                execution_context={"source": "human", "actor": "user", "execution_id": r_exec["execution_id"]},
            )
            round_id = started_round["round_id"]
            rc_payload = {
                "round_id": round_id,
                "contract_version": contract["version_id"],
                "execution_id": r_exec["execution_id"],
            }
            with db.transaction() as tx_conn:
                tx_conn.execute(
                    "INSERT OR IGNORE INTO research_commands(idempotency_key, request_hash, kind, job_id, result_json, created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        f"round-contract:{round_id}",
                        digest(rc_payload),
                        "research_round_contract",
                        r_exec["execution_id"],
                        canonical(rc_payload),
                        _now(),
                    ),
                )
            rt_svc.finish(r_exec["execution_id"], result=started_round)

        pol_exec = rt_svc.submit(
            {"kind": "policy", "policy_run_id": "policy-fresh-test"},
            idempotency_key="fresh-test:policy",
            source="human",
            actor="ui",
            budget_microusd=500_000,
            config={
                "mode": "fake",
                "engine": "tree",
                "policy_protocol": "tree-pipeline/v2",
                "round_id": round_id,
                "processing_policy": "fresh-derived/v1",
                "evidence_search_policy": "idea-first-evidence/v3",
            },
        )
        with execution_scope(db, kind="policy", execution_id=pol_exec["execution_id"]):
            from edara.framework.scout.db import ensure_schema as ensure_scout_schema
            ensure_scout_schema(db)
            works = [{
                "hit_id": "sh-raw-1",
                "dedupe_key": "arxiv:2501.00001",
                "source": "arxiv",
                "external_id": "2501.00001",
                "title": "Adaptive Speculative Decoding",
                "url": "https://arxiv.org/pdf/2501.00001.pdf",
                "document": str(doc_path),
            }]
            _register_scout_records(db.conn, "Adaptive Speculative Decoding", ["speculative decoding"], works)
            binding = json.loads(works[0]["dedupe_key"])
            assert binding["processing_scope"] == round_id
            assert binding["source_key"] == "arxiv:2501.00001"

            runner = AdmissionRunner(ws)
            try:
                admitted = runner.run(
                    works[0]["hit_id"],
                    document=doc_path,
                    mode="fake",
                    budget_microusd=200_000,
                    max_sections=3,
                )
            finally:
                runner.close()
            assert admitted["status"] == "admitted"
            paper_id = admitted["paper_id"]
            assert research_rounds.allows_paper(db.conn, paper_id) is True
            assert _ro_allows_paper(db.conn, paper_id, round_id=round_id) is True

            ev_rows = db.fetchall("SELECT evidence_id FROM evidence WHERE paper_id=? AND status='admitted'", (paper_id,))
            assert len(ev_rows) >= 1
            assert research_rounds.allows_evidence(db.conn, ev_rows[0]["evidence_id"]) is True
    finally:
        db.close()


def test_reader_bundle_marks_completed_tree_with_experiment_plan_delivered(tmp_path):
    """Completed tree-pipeline/v2 runs with an experiment_plan must report delivery_summary.status='delivered'."""
    import json
    from edara.framework.p1a.db import Database
    from edara.framework.storage.legacy_ro_adapter import LegacyReadOnlyAdapter

    ws_dir = _workspace(tmp_path)
    db = Database(ws_dir / "research.db")
    try:
        with db.transaction() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS research_tree_checkpoints ("
                "checkpoint_id TEXT PRIMARY KEY, stage_status TEXT, version_id TEXT, score_metrics_json TEXT)"
            )
            conn.execute(
                "INSERT INTO research_tree_checkpoints VALUES ('cp-1', 'active', NULL, '{}'), ('cp-2', 'completed', NULL, '{}')"
            )

        completed_snap = {"policy": {"research_tree": {"status": "completed"}}, "runtime": {"executions": []}, "budget": {}}
        b_no_plan = LegacyReadOnlyAdapter(db.conn).reader_bundle_projection("run-no-plan", state_snap=completed_snap)
        assert b_no_plan["delivery_summary"]["status"] == "in_progress"
        assert b_no_plan["delivery_summary"]["step_count"] == 2

        idea_row = db.fetchone("SELECT * FROM research_versions WHERE kind='idea' LIMIT 1")
        assert idea_row is not None
        cols = list(idea_row.keys())
        plan_vals = dict(idea_row)
        plan_vals["version_id"] = "rv-plan-delivered-test"
        plan_vals["artifact_id"] = "plan-delivered-test"
        plan_vals["kind"] = "experiment_plan"
        if "parent_version_id" in plan_vals:
            plan_vals["parent_version_id"] = idea_row["version_id"]
        plan_payload = json.dumps({"title": "Demo Plan", "objective": "Obj", "steps": ["S1"], "rq_ids": ["rq-1"], "evidence_ids": ["e1"]})
        if "payload_json" in plan_vals:
            plan_vals["payload_json"] = plan_payload
        elif "payload" in plan_vals:
            plan_vals["payload"] = plan_payload
        if "content_hash" in plan_vals:
            plan_vals["content_hash"] = "plan-hash-1"
        with db.transaction() as conn:
            placeholders = ",".join("?" for _ in cols)
            conn.execute(
                f"INSERT INTO research_versions({','.join(cols)}) VALUES({placeholders})",
                tuple(plan_vals[c] for c in cols),
            )
            head_row = conn.execute("SELECT * FROM research_heads WHERE artifact_id=?", (idea_row["artifact_id"],)).fetchone()
            assert head_row is not None
            head_cols = list(head_row.keys())
            head_vals = dict(head_row)
            head_vals["artifact_id"] = "plan-delivered-test"
            head_vals["version_id"] = "rv-plan-delivered-test"
            if "kind" in head_vals:
                head_vals["kind"] = "experiment_plan"
            conn.execute(
                f"INSERT INTO research_heads({','.join(head_cols)}) VALUES({','.join('?' for _ in head_cols)})",
                tuple(head_vals[c] for c in head_cols),
            )

        completed_snap_with_plan = {
            "policy": {
                "research_tree": {
                    "enabled": True,
                    "status": "completed",
                    "active_version_ids": [idea_row["version_id"], "rv-plan-delivered-test"],
                }
            },
            "runtime": {"executions": []},
            "budget": {},
        }
        b_delivered = LegacyReadOnlyAdapter(db.conn).reader_bundle_projection("run-delivered", state_snap=completed_snap_with_plan)
        assert b_delivered["delivery_summary"]["status"] == "delivered"
        assert b_delivered["delivery_summary"]["label"] == "完整方案已交付"
        assert "闭环交付" in b_delivered["delivery_summary"]["note"]
        assert b_delivered["delivery_summary"]["step_count"] == 2
        plan_stage = next(s for s in b_delivered["stages"] if s["id"] == "experiment_plan")
        assert plan_stage["qualification"] == "已交付"
    finally:
        db.close()


def test_active_chain_does_not_mix_older_branch_proposal_when_new_method_pending():
    from edara.framework.ui.reader_and_quickstart import _active_chain

    research = {
        "artifacts": [
            {"version_id": "rv-idea-1", "kind": "idea", "dependencies": []},
            {"version_id": "rv-method-1", "kind": "method", "dependencies": [{"version_id": "rv-idea-1"}]},
            {"version_id": "rv-prop-1", "kind": "proposal", "dependencies": [{"version_id": "rv-method-1"}]},
            {"version_id": "rv-idea-2", "kind": "idea", "dependencies": []},
        ],
        "current_selection": None,
    }
    chain = _active_chain(research, {"policy": {"research_tree": {"enabled": False}}})
    assert chain["idea"]["version_id"] == "rv-idea-2"
    assert chain["method"] is None
    assert chain["proposal"] is None
    assert chain["experiment_plan"] is None


def test_static_assets_use_importmap_modulepreload_and_immutable_versioned_cache(tmp_path):
    app = create_app([], data_root=tmp_path)
    with TestClient(app) as client:
        idx = client.get("/")
        assert idx.status_code == 200
        assert idx.headers.get("cache-control") == "no-cache"
        html = idx.text
        assert '<script type="importmap">' in html
        assert '<link rel="modulepreload" href="/static/reader_view.js?v=' in html
        import re
        m = re.search(r"/static/app\.js\?v=([0-9a-f]+)", html)
        assert m is not None
        ver = m.group(1)

        r_ver = client.get(f"/static/app.js?v={ver}")
        assert r_ver.status_code == 200
        assert "immutable" in (r_ver.headers.get("cache-control") or "")

        r_raw = client.get("/static/app.js")
        assert r_raw.status_code == 200
        assert r_raw.headers.get("cache-control") == "no-cache"


def test_reader_bundle_builds_tree_recent_activity_and_retroactive_ideation_explorer(tmp_path):
    """Reader bundle must expose real checkpoint timeline and reconstruct Stage 3a divergent candidates + Elo."""
    import base64
    import json
    from edara.framework.p1a.db import Database
    from edara.framework.storage.legacy_ro_adapter import LegacyReadOnlyAdapter

    ws_dir = _workspace(tmp_path)
    db = Database(ws_dir / "research.db")
    try:
        with db.transaction() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS research_tree_checkpoints ("
                "checkpoint_id TEXT PRIMARY KEY, branch_id TEXT, stage TEXT, stage_status TEXT, "
                "version_id TEXT, score_metrics_json TEXT, created_at TEXT)"
            )
            conn.execute(
                "INSERT INTO research_tree_checkpoints VALUES "
                "('cp-s2', 'br-1', 'stage_2', 'active', NULL, '{}', '2026-11-30T06:00:00+00:00'), "
                "('cp-s3', 'br-1', 'stage_3', 'active', NULL, '{\"elo_score\": 1516.0, \"review_score\": 5.0}', '2026-11-30T06:03:00+00:00')"
            )
            def _b64_msg(obj):
                body = json.dumps({"choices": [{"message": {"content": json.dumps(obj)}}]}).encode("utf-8")
                return json.dumps({"body_base64": base64.b64encode(body).decode("ascii")})

            c1 = {"title": "Direction Alpha", "operator": "novel", "mechanism": "Mech A", "prediction": "Pred A", "falsifier": "Fals A"}
            c2 = {"title": "Direction Beta", "operator": "compose", "mechanism": "Mech B", "prediction": "Pred B", "falsifier": "Fals B"}
            elo_req = json.dumps({"user": json.dumps({"candidate_A": c1, "candidate_B": c2})})
            elo_res = {"winner": "A", "rationale": "Alpha is sharper."}
            for idx, (oid, kind, req_j, raw_j) in enumerate([
                ("op-i1", "divergent_ideation", "{}", _b64_msg(c1)),
                ("op-i2", "divergent_ideation", "{}", _b64_msg(c2)),
                ("op-e1", "pairwise_elo", elo_req, _b64_msg(elo_res)),
            ]):
                conn.execute(
                    "INSERT INTO execution_operations(operation_id, job_id, execution_id, action_scope_id, work_key, request_hash, request_json, prepared_json, profile_json, recovery_policy_json, created_at, kind, provider, model) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (oid, f"job-{idx}", "exec-1", "scope-1", f"wk-{idx}", f"rh-{idx}", req_j, "{}", "{}", "{}", "2026-11-30T06:01:00+00:00", kind, "openai_compat", "test-model"),
                )
                conn.execute(
                    "INSERT INTO execution_raw_responses(raw_id, operation_id, attempt_number, raw_hash, raw_json, created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (f"raw-{idx}", oid, 1, f"h-{idx}", raw_j, "2026-11-30T06:01:05+00:00"),
                )
        bundle = LegacyReadOnlyAdapter(db.conn).reader_bundle_projection("run-ideation", state_snap={})
        acts = bundle["recent_activity"]
        assert len(acts) == 2
        assert acts[0]["action"] == "stage_3"
        assert "Elo 1516" in (acts[0].get("detail") or "")
        assert acts[1]["action"] == "stage_2"

        ie = bundle["ideation_explorer"]
        assert ie is not None
        assert ie["generated_count"] == 2
        assert ie["matches_count"] == 1
        assert ie["candidates"][0]["title"] == "Direction Alpha"
        assert ie["candidates"][0]["selected"] is True
        assert ie["candidates"][0]["wins"] == 1
        assert ie["candidates"][1]["title"] == "Direction Beta"
        assert ie["candidates"][1]["losses"] == 1
        assert ie["matches"][0]["rationale"] == "Alpha is sharper."

        # Verify read-only backfill when a pre-fix checkpoint stored null winner / empty titles
        legacy_sm = json.dumps({
            "elo_score": 1516.0,
            "ideation_summary": {
                "generated_count": 2,
                "dedup_kept_count": 2,
                "matches_count": 1,
                "evolved": False,
                "candidates": [
                    {"rank": 1, "selected": True, "title": "Direction Alpha", "elo": 1516.0, "wins": 0, "losses": 0, "ties": 0},
                    {"rank": 2, "selected": False, "title": "Direction Beta", "elo": 1484.0, "wins": 0, "losses": 0, "ties": 0},
                ],
                "matches": [
                    {"a_title": "", "b_title": "", "winner": None, "rationale": "Alpha is sharper."}
                ],
            },
        })
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO research_tree_checkpoints VALUES "
                "('cp-s3-legacy', 'br-1', 'stage_3', 'active', NULL, ?, '2026-11-30T06:04:00+00:00')",
                (legacy_sm,),
            )
        db.conn.execute("PRAGMA query_only=ON")
        bundle_bf = LegacyReadOnlyAdapter(db.conn).reader_bundle_projection("run-ideation", state_snap={})
        ie_bf = bundle_bf["ideation_explorer"]
        assert ie_bf["matches"][0]["a_title"] == "Direction Alpha"
        assert ie_bf["matches"][0]["b_title"] == "Direction Beta"
        assert ie_bf["matches"][0]["winner"] == "A"
        assert ie_bf["candidates"][0]["wins"] == 1 and ie_bf["candidates"][0]["losses"] == 0
        assert ie_bf["candidates"][1]["wins"] == 0 and ie_bf["candidates"][1]["losses"] == 1
    finally:
        db.close()


def test_quickstart_allows_duplicate_topic_name_and_reuses_uploaded_pdf(tmp_path):
    """Re-running an identical topic prompt must auto-suffix the workspace and support reusing original seed PDFs."""
    app = create_app([], data_root=tmp_path)
    with TestClient(app) as client:
        preset = client.post("/api/quick-setup/apply", json={"preset_id": "offline_demo"})
        assert preset.status_code == 200
        prof_ver = preset.json()["execution_profile"]["version_id"]

        pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
        topic_text = "Duplicate topic rerun test for preference optimization"
        r1 = client.post(
            "/api/quick-start-topic",
            data={
                "topic": topic_text,
                "execution_profile_version": prof_ver,
                "execution_profile": "linear_fast",
                "auto_start": "false",
            },
            files=[("files", ("seed.pdf", pdf_bytes, "application/pdf"))],
        )
        assert r1.status_code in (200, 202), r1.text
        run1 = r1.json()["run_id"]
        b1 = client.get(f"/api/runs/{run1}/reader-bundle").json()
        assert b1["uploaded_input_count"] == 1

        # Second launch with identical topic text and reuse_inputs_from_run_id must succeed without 409
        r2 = client.post(
            "/api/quick-start-topic",
            data={
                "topic": topic_text,
                "execution_profile_version": prof_ver,
                "execution_profile": "tree_research",
                "auto_start": "false",
                "reuse_inputs_from_run_id": run1,
            },
        )
        assert r2.status_code in (200, 202), r2.text
        run2 = r2.json()["run_id"]
        assert run2 != run1
        b2 = client.get(f"/api/runs/{run2}/reader-bundle").json()
        assert b2["uploaded_input_count"] == 1


def test_runs_sorted_newest_first_with_timestamps_and_sidecar_archive(tmp_path):
    """GET /api/runs must include created_at/updated_at/archived, sort newest-first, and archive via sidecar without mutating research.db."""
    import hashlib
    import json
    from edara.framework.p1a.db import Database

    ws_old = _workspace(tmp_path / "old")
    ws_new = _workspace(tmp_path / "new")
    # Pin distinct timestamps strictly append-only (events table is immutable by trigger)
    for ws_dir, ts_created in (
        (ws_old, "2026-11-28T08:00:00+00:00"),
        (ws_new, "2099-01-01T10:00:00+00:00"),
    ):
        tj = ws_dir / "topic.json"
        meta = json.loads(tj.read_text(encoding="utf-8")) if tj.is_file() else {}
        meta["created_at"] = ts_created
        tj.write_text(json.dumps(meta), encoding="utf-8")
    db_new = Database(ws_new / "research.db")
    try:
        with db_new.conn:
            db_new.conn.execute(
                "INSERT INTO events(paper_id, kind, reference, payload, created_at) VALUES(?,?,?,?,?)",
                ("topic", "sort_probe", "probe", "{}", "2099-01-01T11:30:00+00:00"),
            )
    finally:
        db_new.close()

    old_db_hash = hashlib.sha256((ws_old / "research.db").read_bytes()).hexdigest()
    data_root = tmp_path / "wb_data"
    data_root.mkdir()

    app = create_app([ws_old, ws_new], data_root=data_root)
    with TestClient(app) as client:
        runs = client.get("/api/runs").json()["runs"]
        assert len(runs) == 2
        assert Path(runs[0]["workspace"]).resolve() == ws_new.resolve()
        assert Path(runs[1]["workspace"]).resolve() == ws_old.resolve()
        assert runs[0]["created_at"] == "2099-01-01T10:00:00+00:00"
        assert runs[0]["updated_at"] == "2099-01-01T11:30:00+00:00"
        assert runs[1]["created_at"] == "2026-11-28T08:00:00+00:00"
        assert runs[0]["archived"] is False
        assert runs[1]["archived"] is False

        old_id = runs[1]["run_id"]
        res_arch = client.post(f"/api/runs/{old_id}/archive", json={"archived": True})
        assert res_arch.status_code == 200, res_arch.text
        assert res_arch.json() == {"run_id": old_id, "archived": True}

        # Sidecar JSON created; research.db untouched byte-for-byte
        assert (data_root / ".workbench" / "archived_runs.json").is_file()
        assert hashlib.sha256((ws_old / "research.db").read_bytes()).hexdigest() == old_db_hash

        # Persisted in GET /api/runs and GET /api/runs/{id}
        runs_after = client.get("/api/runs").json()["runs"]
        by_id = {r["run_id"]: r for r in runs_after}
        assert by_id[old_id]["archived"] is True
        assert client.get(f"/api/runs/{old_id}").json()["archived"] is True

    # Persists across restart
    app2 = create_app([ws_old, ws_new], data_root=data_root)
    with TestClient(app2) as client2:
        by_id2 = {r["run_id"]: r for r in client2.get("/api/runs").json()["runs"]}
        assert by_id2[old_id]["archived"] is True
        unarch = client2.post(f"/api/runs/{old_id}/archive", json={"archived": False})
        assert unarch.status_code == 200 and unarch.json()["archived"] is False
        assert client2.get(f"/api/runs/{old_id}").json()["archived"] is False

    # Read-only app rejects archive mutation
    ro_app = create_app([ws_old], data_root=data_root, read_only=True)
    with TestClient(ro_app) as ro_client:
        assert ro_client.post(f"/api/runs/{old_id}/archive", json={"archived": True}).status_code == 403


def test_stale_draining_execution_projects_as_stopped_without_mutating_db(tmp_path):
    """A stopped execution left in jobs.status='draining' after worker exit/restart must project as stopped, never stuck running."""
    import hashlib
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.db import Database

    ws_dir = _workspace(tmp_path / "stale-drain")
    db = Database(ws_dir / "research.db")
    try:
        rt = RuntimeService(db.conn)
        rt.initialize()
        rt.open_budget(100_000, idempotency_key="open-b")
        ex = rt.submit({"kind": "policy", "policy_run_id": "p-1"}, idempotency_key="sub-1", budget_microusd=50_000, config={"mode": "fake"})
        eid = ex["execution_id"]
        owner = rt.claim_owner("dead-worker", ttl_seconds=10)
        rt.start(eid, owner)
        # Simulate stop requested while worker died & lease expired (or owner released)
        with db.conn:
            db.conn.execute("UPDATE execution_state SET desired_control='stop', control_revision=1, acknowledged_revision=0 WHERE execution_id=?", (eid,))
            db.conn.execute("UPDATE jobs SET status='draining' WHERE job_id=?", (eid,))
            db.conn.execute("UPDATE execution_owner SET owner_id=NULL, expires_at=NULL WHERE singleton=1")
    finally:
        db.close()

    before_hash = hashlib.sha256((ws_dir / "research.db").read_bytes()).hexdigest()
    app = create_app([ws_dir])
    with TestClient(app) as client:
        runs = client.get("/api/runs").json()["runs"]
        assert runs[0]["display_status"] == "stopped"
        bundle = client.get(f"/api/runs/{runs[0]['run_id']}/reader-bundle").json()
        assert bundle["delivery_summary"]["status"] == "stopped"
    # Strictly read-only projection: DB bytes completely untouched
    assert hashlib.sha256((ws_dir / "research.db").read_bytes()).hexdigest() == before_hash


def test_browser_sidebar_timestamps_archive_and_always_available_rerun(page, workbench):
    """End-to-end browser verification: sidebar timestamps, archive/unarchive filtering, and always-accessible rerun button."""
    from playwright.sync_api import expect

    page.goto(workbench.route("reader", workbench.alpha))
    alpha_id = workbench.alpha["run"]
    beta_id = workbench.beta["run"]

    # Sidebar shows timestamps on topic cards and always-available rerun button in Reader toolbar
    expect(page.get_by_test_id(f"topic-time-{alpha_id}")).to_be_visible()
    expect(page.get_by_test_id("reader-rerun-btn")).to_be_visible()

    # Archive beta directly from sidebar without navigating away
    expect(page.get_by_test_id(f"topic-card-{beta_id}")).to_be_visible()
    page.get_by_test_id(f"topic-archive-{beta_id}").click()
    expect(page.get_by_test_id(f"topic-card-{beta_id}")).to_have_count(0)

    # Switch to Archived filter -> beta appears and can be restored
    page.get_by_test_id("topic-filter-archived").click()
    expect(page.get_by_test_id(f"topic-card-{beta_id}")).to_be_visible()
    page.get_by_test_id(f"topic-archive-{beta_id}").click()
    expect(page.get_by_test_id(f"topic-card-{beta_id}")).to_have_count(0)

    # Back to All -> both alpha and beta visible again
    page.get_by_test_id("topic-filter-all").click()
    expect(page.get_by_test_id(f"topic-card-{alpha_id}")).to_be_visible()
    expect(page.get_by_test_id(f"topic-card-{beta_id}")).to_be_visible()









