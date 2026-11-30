"""Tests for closed-beta auth, Fernet-encrypted BYOK vault, zero cross-user/host key leakage, and concurrency queue."""
from __future__ import annotations

import os
from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient

from edara.framework.providers.credentials import resolve_credential, scoped_credentials
from edara.framework.topic import service as topic_service
from edara.framework.ui.beta_auth import BetaAuthStore, make_key_hint, parse_invite_specs
from edara.framework.ui.policy_worker import PolicyWorkerManager
from edara.framework.ui.server import create_app


MASTER_KEY = "unit-test-master-key-not-for-production-2026"


def _make_public_demo(tmp_path: Path) -> Path:
    root = tmp_path / "public_demos"
    root.mkdir(parents=True, exist_ok=True)
    created = topic_service.create(root, "Public Read-Only Demo Topic", mode="scout")
    return Path(created["workspace"])


def test_beta_auth_invite_codes_encryption_and_persistence(tmp_path: Path):
    db_path = tmp_path / ".workbench" / "platform_auth.db"
    store = BetaAuthStore(
        db_path,
        master_key=MASTER_KEY,
        invite_specs=parse_invite_specs("LAB-ONE:1,LAB-OPEN"),
    )
    assert (db_path.stat().st_mode & 0o777) == 0o600

    # Valid registration consumes limited invite code
    reg1 = store.register("alice", "strongpass123", "LAB-ONE")
    uid = reg1["user"]["user_id"]
    assert store.verify_session(reg1["token"])["username"] == "alice"

    # Exhausted invite code is rejected
    try:
        store.register("bob", "strongpass123", "LAB-ONE")
        raise AssertionError("Expected exhausted invite code rejection")
    except Exception as err:
        assert getattr(err, "code", None) == "invite_code_exhausted"

    # Encrypt secret; raw SQLite bytes must never contain plaintext
    secret_val = "demo-secret-key-alice-9876543210"
    saved = store.put_secret(uid, "AUTODL_API_KEY", secret_val)
    assert saved["configured"] is True
    assert saved["key_hint"] == make_key_hint(secret_val)
    assert secret_val not in db_path.read_bytes().decode("latin1")

    # Survives full store reload (restart persistence)
    reloaded = BetaAuthStore(db_path, master_key=MASTER_KEY)
    assert reloaded.decrypt_user_secrets(uid) == {"AUTODL_API_KEY": secret_val}
    assert reloaded.list_secrets(uid)[0]["key_hint"] == saved["key_hint"]
    assert "api_key" not in reloaded.list_secrets(uid)[0]


def test_beta_multi_user_isolation_zero_host_fallback_and_upload_guards(tmp_path: Path, monkeypatch):
    # Host environment has a decoy key that beta users MUST NEVER see or spend
    host_decoy = "host-decoy-key-must-never-be-resolved-9999"
    monkeypatch.setenv("AUTODL_API_KEY", host_decoy)
    monkeypatch.setenv("DASHSCOPE_API_KEY", host_decoy)

    demo_ws = _make_public_demo(tmp_path)
    data_root = tmp_path / "beta_data"
    data_root.mkdir()

    app = create_app(
        [demo_ws],
        data_root=data_root,
        beta_auth=True,
        invite_codes=["BETA-TEAM-2026"],
        secret_master_key=MASTER_KEY,
        max_global_runs=8,
        max_user_runs=2,
        max_upload_mb=1,
    )

    alice_client = TestClient(app)
    bob_client = TestClient(app)

    # Unauthenticated access is blocked on protected APIs
    wb_anon = alice_client.get("/api/workbench").json()
    assert wb_anon["auth_required"] is True
    assert wb_anon["authenticated"] is False
    assert wb_anon["translation_configured"] is False
    assert alice_client.get("/api/runs").status_code == 401

    # Register Alice and Bob
    r_a = alice_client.post(
        "/api/auth/register",
        json={"username": "alice", "password": "alicepassword123", "invite_code": "BETA-TEAM-2026"},
    )
    assert r_a.status_code == 200
    r_b = bob_client.post(
        "/api/auth/register",
        json={"username": "bob", "password": "bobpassword123", "invite_code": "BETA-TEAM-2026"},
    )
    assert r_b.status_code == 200

    # Even with host decoy env set, neither Alice nor Bob sees host keys!
    assert alice_client.get("/api/workbench").json()["translation_configured"] is False
    assert alice_client.get("/api/quick-setup/presets").json()["env_configured"]["AUTODL_API_KEY"] is False
    assert bob_client.get("/api/quick-setup/presets").json()["env_configured"]["AUTODL_API_KEY"] is False

    # Alice saves her own encrypted key via QuickSetup (NOT mutating global os.environ!)
    alice_key = "alice-personal-key-111122223333"
    qs_res = alice_client.post(
        "/api/quick-setup/apply",
        json={
            "preset_id": "autodl_single_key",
            "profile_name": "alice-autodl",
            "credential_env": "AUTODL_API_KEY",
            "session_api_key": alice_key,
            "execution_profile": "linear_fast",
            "completion_target": "plan_delivered",
            "idempotency_key": "idem-alice-1",
        },
    )
    assert qs_res.status_code == 200
    assert qs_res.json()["credential_configured"] is True
    assert os.environ["AUTODL_API_KEY"] == host_decoy  # Global os.environ untouched!

    # Alice now sees her key configured; Bob still sees NOTHING and cannot see Alice's profile
    assert alice_client.get("/api/workbench").json()["translation_configured"] is True
    assert bob_client.get("/api/workbench").json()["translation_configured"] is False
    assert bob_client.get("/api/auth/secrets").json()["secrets"] == []
    assert bob_client.get("/api/quick-setup/presets").json()["existing_execution_profiles"] == []

    # Alice creates a private topic; Bob cannot list or access it (403)
    created = alice_client.post(
        "/api/topics",
        data={"topic": "Alice Private Research Topic", "mode": "scout"},
    )
    assert created.status_code == 200
    alice_run_id = created.json()["run_id"]

    alice_runs = alice_client.get("/api/runs").json()["runs"]
    bob_runs = bob_client.get("/api/runs").json()["runs"]
    assert any(r["run_id"] == alice_run_id for r in alice_runs)
    assert any(r.get("is_public_demo") is True for r in alice_runs)
    assert all(r["run_id"] != alice_run_id for r in bob_runs)
    assert any(r.get("is_public_demo") is True for r in bob_runs)
    assert bob_client.get(f"/api/runs/{alice_run_id}").status_code == 403

    # Bob cannot translate without his own API key
    demo_run_id = next(r["run_id"] for r in bob_runs if r.get("is_public_demo"))
    t_res = bob_client.post(f"/api/runs/{demo_run_id}/human-dossier/translate", json={"force": True})
    assert t_res.status_code == 422

    # Upload guards: invalid PDF header -> 400; oversized >1MB -> 413
    bad_hdr = alice_client.post(
        "/api/topics",
        data={"topic": "Invalid Header Upload Test", "mode": "upload"},
        files={"files": ("fake.pdf", b"NOT-A-PDF-CONTENT", "application/pdf")},
    )
    assert bad_hdr.status_code == 400
    too_big = alice_client.post(
        "/api/topics",
        data={"topic": "Oversized Upload Test", "mode": "upload"},
        files={"files": ("big.pdf", b"%PDF-1.4\n" + b"x" * (1024 * 1024 + 128), "application/pdf")},
    )
    assert too_big.status_code == 413

    # Simulated full server restart: Alice's encrypted key & private workspace persist cleanly
    app2 = create_app(
        [demo_ws],
        data_root=data_root,
        beta_auth=True,
        invite_codes=["BETA-TEAM-2026"],
        secret_master_key=MASTER_KEY,
    )
    alice_restarted = TestClient(app2)
    login_res = alice_restarted.post("/api/auth/login", json={"username": "alice", "password": "alicepassword123"})
    assert login_res.status_code == 200
    assert len(login_res.json()["secrets"]) == 1
    assert login_res.json()["secrets"][0]["env_name"] == "AUTODL_API_KEY"
    assert alice_restarted.get("/api/workbench").json()["translation_configured"] is True
    assert any(r["run_id"] == alice_run_id for r in alice_restarted.get("/api/runs").json()["runs"])


def test_policy_worker_manager_fifo_queue_and_per_user_secret_isolation(tmp_path: Path):
    ws1 = Path(topic_service.create(tmp_path, "Queue Topic One", mode="scout")["workspace"])
    ws2 = Path(topic_service.create(tmp_path, "Queue Topic Two", mode="scout")["workspace"])
    ws3 = Path(topic_service.create(tmp_path, "Queue Topic Three", mode="scout")["workspace"])

    gate1 = threading.Event()
    started_order: list[tuple[str, str | None]] = []
    done_events = {str(ws1): threading.Event(), str(ws2): threading.Event(), str(ws3): threading.Event()}

    class StubEngine:
        def __init__(self, workspace, config, execution_id=None):
            self.workspace = str(Path(workspace).resolve())

        def run(self):
            seen_key = resolve_credential("USER_KEY")
            started_order.append((self.workspace, seen_key))
            if self.workspace == str(ws1.resolve()):
                gate1.wait(timeout=5.0)
            done_events[self.workspace].set()
            return {"status": "completed"}

        def close(self):
            pass

    secrets_by_user = {
        "u-alice": ({"USER_KEY": "alice-secret-val"}, False),
        "u-bob": ({"USER_KEY": "bob-secret-val"}, False),
    }
    mgr = PolicyWorkerManager(
        runtime_factory=StubEngine,
        max_global_concurrent=2,
        max_per_user_concurrent=1,
        secret_resolver=lambda uid: secrets_by_user.get(uid or "", ({}, False)),
    )

    base_cfg = {"mode": "fake", "budget_microusd": 100_000}
    mgr.start(ws1, base_cfg, idempotency_key="k1", owner_user_id="u-alice")
    # Wait briefly for ws1 to enter StubEngine.run
    deadline = time.monotonic() + 3.0
    while not started_order and time.monotonic() < deadline:
        time.sleep(0.02)

    # Second task for Alice must queue (per_user=1), while Bob's task runs immediately (global=2)
    mgr.start(ws2, base_cfg, idempotency_key="k2", owner_user_id="u-alice")
    mgr.start(ws3, base_cfg, idempotency_key="k3", owner_user_id="u-bob")
    assert done_events[str(ws3.resolve())].wait(timeout=3.0)
    assert not done_events[str(ws2.resolve())].is_set()
    assert mgr.queue_status("u-alice")["user_queued"] == 1

    # Release Alice's first task -> ws2 automatically drains from FIFO queue with Alice's secret!
    gate1.set()
    assert done_events[str(ws1.resolve())].wait(timeout=3.0)
    assert done_events[str(ws2.resolve())].wait(timeout=3.0)

    seen_map = dict(started_order)
    assert seen_map[str(ws1.resolve())] == "alice-secret-val"
    assert seen_map[str(ws2.resolve())] == "alice-secret-val"
    assert seen_map[str(ws3.resolve())] == "bob-secret-val"


def test_scoped_credentials_blocks_env_fallback_when_disabled(monkeypatch):
    monkeypatch.setenv("TEST_SCOPED_ENV", "host-value")
    assert resolve_credential("TEST_SCOPED_ENV") == "host-value"
    with scoped_credentials({}, allow_env_fallback=False):
        assert resolve_credential("TEST_SCOPED_ENV") is None
    with scoped_credentials({"TEST_SCOPED_ENV": "user-value"}, allow_env_fallback=False):
        assert resolve_credential("TEST_SCOPED_ENV") == "user-value"
    assert resolve_credential("TEST_SCOPED_ENV") == "host-value"


def test_quick_start_topic_with_idea_portfolio_accepts_focused_research_scope(tmp_path: Path):
    """Regression guard: quick_start_topic must not inject extra_forbidden max_parallel_tasks into FocusedResearchScope."""
    from edara.framework.domain.live import FocusedResearchScope

    scope = FocusedResearchScope.model_validate({"max_core_sources": 4})
    assert scope.max_core_sources == 4

    data_root = tmp_path / "qs_scope_data"
    data_root.mkdir()
    app = create_app(
        [],
        data_root=data_root,
        beta_auth=True,
        invite_codes=["SCOPE-2026"],
        secret_master_key=MASTER_KEY,
    )
    client = TestClient(app)
    assert client.post(
        "/api/auth/register",
        json={"username": "alice", "password": "alicepassword123", "invite_code": "SCOPE-2026"},
    ).status_code == 200
    demo = client.post(
        "/api/quick-setup/apply",
        json={
            "preset_id": "offline_demo",
            "profile_name": "scope-demo",
            "execution_profile": "linear_fast",
            "idempotency_key": "idem-scope-demo",
        },
    )
    assert demo.status_code == 200
    ep_ver = demo.json()["execution_profile"]["version_id"]
    launched = client.post(
        "/api/quick-start-topic",
        json={
            "topic": "Focused Scope Validation Regression Topic",
            "execution_profile_version": ep_ver,
            "execution_profile": "linear_fast",
            "auto_start": False,
            "idempotency_key": "idem-scope-launch",
        },
    )
    assert launched.status_code == 202, launched.text


def test_unified_role_config_per_role_keys_validation_and_isolation(tmp_path: Path):
    data_root = tmp_path / "role_cfg_data"
    data_root.mkdir()
    app = create_app(
        [],
        data_root=data_root,
        beta_auth=True,
        invite_codes=["ROLE-2026"],
        secret_master_key=MASTER_KEY,
    )
    alice = TestClient(app)
    bob = TestClient(app)
    assert alice.post(
        "/api/auth/register",
        json={"username": "alice", "password": "alicepassword123", "invite_code": "ROLE-2026"},
    ).status_code == 200
    assert bob.post(
        "/api/auth/register",
        json={"username": "bob", "password": "bobpassword1234", "invite_code": "ROLE-2026"},
    ).status_code == 200

    # 1. GET /api/role-config lists all 7 explicit roles and quick-fill templates
    init_cfg = alice.get("/api/role-config")
    assert init_cfg.status_code == 200
    body = init_cfg.json()
    assert body["ready"] is False
    assert [r["role_id"] for r in body["roles"]] == [
        "author_reasoning",
        "fast_extract",
        "reviewer_1",
        "reviewer_2",
        "reviewer_3",
        "arbiter",
        "standby",
    ]
    assert len(body["templates"]) >= 4

    # 2. Cross-family violation rejected with clear 422
    bad_roles = [
        {"role_id": "author_reasoning", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "model_family": "deepseek", "api_key": "sk-test-a1"},
        {"role_id": "fast_extract", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "model_family": "deepseek", "api_key": "sk-test-a2"},
        {"role_id": "reviewer_1", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-reasoner", "model_family": "deepseek", "api_key": "sk-test-a3"},
        {"role_id": "reviewer_2", "base_url": "https://www.autodl.art/api/v1", "model": "Kimi-K2.6", "model_family": "moonshot", "api_key": "sk-test-a4"},
        {"role_id": "reviewer_3", "base_url": "https://www.autodl.art/api/v1", "model": "Qwen3.5-397B-A17B", "model_family": "qwen", "api_key": "sk-test-a5"},
        {"role_id": "arbiter", "base_url": "https://www.autodl.art/api/v1", "model": "GLM-5.3-flash", "model_family": "glm", "api_key": "sk-test-a6"},
        {"role_id": "standby", "enabled": False, "base_url": "", "model": "", "model_family": ""},
    ]
    bad_res = alice.post("/api/role-config/apply", json={"execution_profile": "linear_fast", "roles": bad_roles})
    assert bad_res.status_code == 422
    assert bad_res.json()["detail"]["code"] == "cross_family_violation"

    # 3. 7 distinct per-role keys (multi-provider mix!) save cleanly, Fernet-encrypted, zero os.environ leak
    good_roles = [
        {"role_id": "author_reasoning", "base_url": "https://api.openai.com/v1", "model": "gpt-5", "model_family": "openai", "api_key": "sk-alice-author-1111"},
        {"role_id": "fast_extract", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus", "model_family": "qwen", "api_key": "sk-alice-extract-2222"},
        {"role_id": "reviewer_1", "base_url": "https://www.autodl.art/api/v1", "model": "GLM-5.3-flash", "model_family": "glm", "api_key": "sk-alice-rev1-3333"},
        {"role_id": "reviewer_2", "base_url": "https://www.autodl.art/api/v1", "model": "Kimi-K2.6", "model_family": "moonshot", "api_key": "sk-alice-rev2-4444"},
        {"role_id": "reviewer_3", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "model_family": "deepseek", "api_key": "sk-alice-rev3-5555"},
        {"role_id": "arbiter", "base_url": "https://www.autodl.art/api/v1", "model": "GLM-5.3-flash", "model_family": "glm", "api_key": "sk-alice-arb-6666"},
        {"role_id": "standby", "enabled": True, "base_url": "https://www.autodl.art/api/v1", "model": "MiniMax-M3.1-Flash", "model_family": "minimax", "api_key": "sk-alice-std-7777"},
    ]
    ok_res = alice.post("/api/role-config/apply", json={"execution_profile": "linear_fast", "roles": good_roles})
    assert ok_res.status_code == 200, ok_res.text
    assert ok_res.json()["role_config"]["ready"] is True
    for r in ok_res.json()["role_config"]["roles"]:
        assert r["key_configured"] is True
        assert "****" in r["key_hint"]
    assert "sk-alice-author-1111" not in ok_res.text
    assert "EDARA_KEY_AUTHOR" not in os.environ

    # Verify zero plaintext in platform_auth.db
    raw_auth_db = (data_root / ".workbench" / "platform_auth.db").read_bytes().decode("latin1")
    for tok in ("sk-alice-author-1111", "sk-alice-extract-2222", "sk-alice-std-7777"):
        assert tok not in raw_auth_db

    # 4. Updating 1 role while leaving other 6 api_key=None preserves existing encrypted keys!
    partial_update = [{**r, "api_key": None} for r in good_roles]
    partial_update[0]["model"] = "gpt-5-mini"
    upd_res = alice.post("/api/role-config/apply", json={"execution_profile": "tree_research", "roles": partial_update})
    assert upd_res.status_code == 200, upd_res.text
    assert upd_res.json()["role_config"]["roles"][0]["model"] == "gpt-5-mini"
    assert upd_res.json()["role_config"]["ready"] is True

    # 5. Workbench capabilities show ready & translation_configured for Alice, strictly False for Bob!
    wb_alice = alice.get("/api/workbench").json()
    wb_bob = bob.get("/api/workbench").json()
    assert wb_alice["role_config_ready"] is True
    assert wb_alice["translation_configured"] is True
    assert wb_bob["role_config_ready"] is False
    assert wb_bob["translation_configured"] is False
    bob_cfg = bob.get("/api/role-config").json()
    assert bob_cfg["ready"] is False
    assert all(r["key_configured"] is False for r in bob_cfg["roles"])


def test_openai_max_completion_tokens_and_safe_custom_defaults():
    """Verify GPT-5/o-series wire compatibility and official model output caps."""
    from langchain_core.messages import HumanMessage
    from edara.framework.domain.live import ModelProfile, PriceProfile
    from edara.framework.providers.live import prepare_call, verify_prepared_call
    from edara.framework.ui.reader_and_quickstart import _infer_custom_model_defaults

    # 1. Safe custom defaults for popular official endpoints
    gpt5 = _infer_custom_model_defaults("gpt-5", "https://api.openai.com/v1", "openai", "author_reasoning")
    assert "max_completion_tokens" in gpt5["parameters"]
    assert "max_tokens" not in gpt5["parameters"]
    assert "temperature" not in gpt5["parameters"]

    gpt4o = _infer_custom_model_defaults("gpt-4o", "https://api.openai.com/v1", "openai", "author_reasoning")
    assert gpt4o["parameters"]["max_tokens"] <= 16384
    assert gpt4o["max_output_tokens"] == 16384

    ds_chat = _infer_custom_model_defaults("deepseek-chat", "https://api.deepseek.com/v1", "deepseek", "author_reasoning")
    assert ds_chat["parameters"]["max_tokens"] <= 8192
    assert ds_chat["max_output_tokens"] == 8192

    glm4_old = _infer_custom_model_defaults("glm-4-plus", "https://open.bigmodel.cn/api/paas/v4", "glm", "reviewer_1")
    assert glm4_old["parameters"]["max_tokens"] <= 4095

    glm5 = _infer_custom_model_defaults("glm-5", "https://open.bigmodel.cn/api/paas/v4", "glm", "author_reasoning")
    assert glm5["parameters"]["max_tokens"] == 24576

    # 2. prepare_call + verify_prepared_call for GPT-5 (fixed + max_available/v1)
    pricing = PriceProfile(
        version="test-v1",
        input_microusd_per_million=500_000,
        output_microusd_per_million=1_500_000,
        source_url="https://api.openai.com/v1",
        checked_on="2026-11-30",
        verified=True,
    )
    gpt5_fixed = ModelProfile(
        profile_id="test-gpt5-fixed",
        account_id="acct-1",
        rate_group="rg-1",
        base_url="https://api.openai.com/v1",
        model="gpt-5",
        credential_env="EDARA_KEY_AUTHOR",
        model_family="openai",
        context_window=200000,
        max_output_tokens=32768,
        context_margin=4096,
        capability_source="https://api.openai.com/v1",
        capability_verified=True,
        capability_basis="endpoint",
        capability_checked_on="2026-11-30",
        reasoning_in_output=True,
        pricing=pricing,
        parameters={"max_completion_tokens": 8192, "temperature": 0},
    )
    msgs = [HumanMessage(content="Summarize this paper.")]
    prepared = prepare_call(gpt5_fixed, msgs, [])
    assert prepared.body["max_completion_tokens"] == 8192
    assert "max_tokens" not in prepared.body
    assert "temperature" not in prepared.body
    verify_prepared_call(gpt5_fixed, prepared, messages=msgs, tools=[])

    gpt5_max = gpt5_fixed.model_copy(update={"capacity_policy": "max_available/v1", "parameters": {}})
    budget_snap = {
        "schema_version": "edara.framework-capacity-budget/v1",
        "operation_id": "op-1",
        "run_id": "run-1",
        "task_id": "task-1",
        "campaign_id": "camp-1",
        "available_microusd": 5_000_000,
        "task_calls_remaining": 10,
    }
    prepared_max = prepare_call(gpt5_max, msgs, [], capacity_budget=budget_snap)
    assert "max_completion_tokens" in prepared_max.body
    assert "max_tokens" not in prepared_max.body
    verify_prepared_call(gpt5_max, prepared_max, messages=msgs, tools=[])

    # 3. Classic GLM-5 retains max_tokens identically
    glm_profile = gpt5_fixed.model_copy(update={
        "profile_id": "test-glm5",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-5",
        "model_family": "glm",
        "parameters": {"max_tokens": 8192, "temperature": 0.1},
    })
    prepared_glm = prepare_call(glm_profile, msgs, [])
    assert prepared_glm.body["max_tokens"] == 8192
    assert "max_completion_tokens" not in prepared_glm.body
    assert prepared_glm.body["temperature"] == 0.1
    verify_prepared_call(glm_profile, prepared_glm, messages=msgs, tools=[])


def test_role_config_connectivity_test_endpoint(tmp_path):
    """Verify POST /api/role-config/test probes with per-role vault keys, wire format, and SSRF guard."""
    import json

    data_root = tmp_path / "beta_test_root"
    data_root.mkdir()
    app = create_app(
        [],
        data_root=data_root,
        beta_auth=True,
        invite_codes=["TEST-2026"],
        secret_master_key=MASTER_KEY,
    )
    seen_calls: list[dict] = []

    async def fake_sender(endpoint: str, headers: dict, body: dict, timeout_s: float):
        seen_calls.append({"endpoint": endpoint, "auth": headers.get("Authorization"), "body": body})
        if "badkey" in (headers.get("Authorization") or ""):
            return 401, b'{"error": {"message": "Incorrect API key provided"}}'
        if body.get("model") == "missing-model":
            return 404, b'{"error": {"message": "model not found"}}'
        return 200, json.dumps({"model": body["model"], "choices": [{"message": {"content": "OK"}}]}).encode("utf-8")

    app.state._role_test_sender = fake_sender
    alice = TestClient(app)
    assert alice.post(
        "/api/auth/register",
        json={"username": "alice", "password": "AlicePass123!", "invite_code": "TEST-2026"},
    ).status_code == 200

    # Save Alice's role config first so vault has EDARA_KEY_AUTHOR
    save_roles = [
        {"role_id": "author_reasoning", "base_url": "https://api.openai.com/v1", "model": "gpt-5", "model_family": "openai", "api_key": "sk-alice-openai-vault"},
        {"role_id": "fast_extract", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "model_family": "deepseek", "api_key": "sk-alice-ds-vault"},
        {"role_id": "reviewer_1", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5", "model_family": "glm", "api_key": "sk-alice-glm-vault"},
        {"role_id": "reviewer_2", "base_url": "https://api.moonshot.cn/v1", "model": "kimi-k2.5", "model_family": "moonshot", "api_key": "sk-alice-kimi-vault"},
        {"role_id": "reviewer_3", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-max", "model_family": "qwen", "api_key": "sk-alice-qwen-vault"},
        {"role_id": "arbiter", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4.5", "model_family": "glm", "api_key": "sk-alice-glm-vault"},
        {"role_id": "standby", "enabled": False, "base_url": "", "model": "", "model_family": "", "api_key": None},
    ]
    assert alice.post("/api/role-config/apply", json={"execution_profile": "linear_fast", "roles": save_roles}).status_code == 200

    # Test with api_key=None (vault fallback) + mixed error scenarios + SSRF check
    test_res = alice.post(
        "/api/role-config/test",
        json={
            "roles": [
                {"role_id": "author_reasoning", "base_url": "https://api.openai.com/v1", "model": "gpt-5", "api_key": None},
                {"role_id": "reviewer_1", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5", "api_key": None},
                {"role_id": "reviewer_2", "base_url": "https://api.moonshot.cn/v1", "model": "kimi-k2.5", "api_key": "sk-badkey-999"},
                {"role_id": "reviewer_3", "base_url": "http://127.0.0.1:8000/v1", "model": "local-llm", "api_key": "sk-local"},
                {"role_id": "standby", "enabled": False, "base_url": "", "model": "", "api_key": None},
            ]
        },
    )
    assert test_res.status_code == 200, test_res.text
    payload = test_res.json()
    assert payload["all_ok"] is False
    assert payload["tested_count"] == 4
    assert payload["passed_count"] == 2
    assert "sk-alice-openai-vault" not in test_res.text
    by_id = {r["role_id"]: r for r in payload["results"]}
    assert by_id["author_reasoning"]["ok"] is True
    assert by_id["author_reasoning"]["token_param"] == "max_completion_tokens"
    assert by_id["reviewer_1"]["ok"] is True
    assert by_id["reviewer_1"]["token_param"] == "max_tokens"
    assert by_id["reviewer_2"]["ok"] is False and by_id["reviewer_2"]["http_status"] == 401
    assert by_id["reviewer_3"]["ok"] is False and "HTTPS" in by_id["reviewer_3"]["message"]
    assert by_id["standby"]["skipped"] is True

    # Confirm exact wire payloads sent to fake_sender (and SSRF never reached fake_sender)
    assert len(seen_calls) == 3
    by_ep = {c["endpoint"]: c for c in seen_calls}
    assert by_ep["https://api.openai.com/v1/chat/completions"]["auth"] == "Bearer sk-alice-openai-vault"
    assert by_ep["https://api.openai.com/v1/chat/completions"]["body"]["max_completion_tokens"] == 256
    assert "max_tokens" not in by_ep["https://api.openai.com/v1/chat/completions"]["body"]
    assert by_ep["https://open.bigmodel.cn/api/paas/v4/chat/completions"]["body"]["max_tokens"] == 256


def test_role_config_capability_auto_probe_adapts_generic_400_and_persists_on_apply(tmp_path):
    """Any arbitrary third-party provider returning generic 400 on json_schema/thinking/temp=0 is auto-probed and persisted."""
    import json

    data_root = tmp_path / "beta_probe_root"
    data_root.mkdir()
    app = create_app(
        [],
        data_root=data_root,
        beta_auth=True,
        invite_codes=["PROBE-2026"],
        secret_master_key=MASTER_KEY,
    )

    async def picky_vendor_sender(endpoint: str, headers: dict, body: dict, timeout_s: float):
        # Simulate a strict custom gateway that rejects json_schema, json_object, AND temperature=0 with a generic Chinese 400!
        rf_type = (body.get("response_format") or {}).get("type")
        if rf_type in {"json_schema", "json_object"} or body.get("temperature") == 0 or "thinking" in body:
            return 400, '{"error":{"message":"[invalid_params]: 请求参数不合法，请检查后重试"}}'.encode("utf-8")
        return 200, json.dumps({"model": body["model"], "choices": [{"message": {"content": '{"ok": true}'}}]}).encode("utf-8")

    app.state._role_test_sender = picky_vendor_sender
    alice = TestClient(app)
    assert alice.post(
        "/api/auth/register",
        json={"username": "alice", "password": "AlicePass123!", "invite_code": "PROBE-2026"},
    ).status_code == 200

    # 1. Probe arbitrary non-AutoDL custom vendor endpoint
    probe_res = alice.post(
        "/api/role-config/test",
        json={
            "probe_capabilities": True,
            "roles": [
                {
                    "role_id": "author_reasoning",
                    "base_url": "https://api.custom-vendor.example/v1",
                    "model": "vendor-alpha-70b",
                    "model_family": "vendoralpha",
                    "api_key": "sk-vendor-key-111",
                }
            ],
        },
    )
    assert probe_res.status_code == 200, probe_res.text
    r0 = probe_res.json()["results"][0]
    assert r0["ok"] is True
    assert r0["structured_mode"] == "prompt"
    assert "自动适配参数" in r0["message"]

    # 2. Save role config — the probed prompt mode & adapted temperature must be persisted into the saved ModelProfile!
    apply_roles = [
        {"role_id": "author_reasoning", "base_url": "https://api.custom-vendor.example/v1", "model": "vendor-alpha-70b", "model_family": "vendoralpha", "api_key": "sk-vendor-key-111"},
        {"role_id": "fast_extract", "base_url": "https://api.custom-vendor.example/v1", "model": "vendor-alpha-70b", "model_family": "vendoralpha", "api_key": "sk-vendor-key-111"},
        {"role_id": "reviewer_1", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5", "model_family": "glm", "api_key": "sk-glm-222"},
        {"role_id": "reviewer_2", "base_url": "https://api.moonshot.cn/v1", "model": "kimi-k2.5", "model_family": "moonshot", "api_key": "sk-kimi-333"},
        {"role_id": "reviewer_3", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3-max", "model_family": "qwen", "api_key": "sk-qwen-444"},
        {"role_id": "arbiter", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5", "model_family": "glm", "api_key": "sk-glm-222"},
        {"role_id": "standby", "enabled": False, "base_url": "", "model": "", "model_family": "", "api_key": None},
    ]
    save_res = alice.post("/api/role-config/apply", json={"execution_profile": "linear_fast", "roles": apply_roles})
    assert save_res.status_code == 200, save_res.text
    uid = alice.get("/api/auth/me").json()["user"]["user_id"]
    from edara.framework.ui.profiles import ProfileStore
    user_store = ProfileStore(data_root / "users" / uid)
    author_prof = next(m for m in user_store.list_models() if m["profile_id"] == "rc-author-reasoning" and m.get("current") is not False)
    assert author_prof["payload"]["structured_output"]["mode"] == "prompt"
    assert author_prof["payload"]["structured_output"]["evidence"] == "workbench-role-config-probed/v1"
    assert author_prof["payload"]["parameters"].get("temperature") != 0
    assert author_prof["payload"]["parameters"]["max_tokens"] == 16384



