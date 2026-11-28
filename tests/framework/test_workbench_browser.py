"""Real local browser checks. Screenshots are evidence for human visual review."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import threading
import time
from urllib.parse import urlencode, urlsplit
import urllib.request

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")
pytest.importorskip("playwright.sync_api")
import uvicorn
import httpx
from playwright.sync_api import Error as BrowserError, expect, sync_playwright

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope
from edara.framework.execution.operations import OperationService
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database, now
from edara.framework.policy.bootstrap import _ensure_mandate
from edara.framework.research.fake import FakeStageClient, fake_reviewers
from edara.framework.research.models import ReviewRequest
from edara.framework.research.reviews import Reviewer, run_bundle
from edara.framework.research.service import ResearchService
from edara.framework.ui.profiles import ProfileStore
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_execution_operations import _prepare
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_versions import idea_request, approve, promotion


SECRET = "browser-fixture-secret-never-render"
QUOTE = '固定夹具原文：证据🐼文本 <img src=x onerror="window.__injected=1"> 只能作为文本展示。'


def _seed(root, name, title):
    workspace = root / "topics" / name
    (workspace / "blobs").mkdir(parents=True)
    section = "前文😀。" + QUOTE + " 后文𠮷：该离线片段不构成真实研究结论。"
    raw = ("# 固定来源\n\n## 结果\n\n" + section).encode()
    sha = hashlib.sha256(raw).hexdigest()
    blob = workspace / "blobs" / (sha + ".md")
    blob.write_bytes(raw)
    (workspace / "topic.json").write_text(json.dumps({"topic": title, "mode": "scout", "documents": []}, ensure_ascii=False), encoding="utf-8")
    db = Database(workspace / "research.db")
    try:
        service = ResearchService(db.conn)
        service.initialize()
        contract = service.register_contract({"topic": title, "rq_ids": ["rq-1", "rq-2"],
            "research_questions": ["预测与资源分配是否匹配？", "哪些条件会改变该关系？"],
            "required_rq_ids_by_stage": {stage: ["rq-1"] for stage in ("idea", "method", "proposal")}})
        with db.transaction() as conn:
            conn.execute("INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)", ("p", title + " · 来源", str(blob), sha, blob.name, "fake", "parsed", now()))
            conn.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                         ("s", "p", 1, "来源原文", section, hashlib.sha256(section.encode()).hexdigest(), now()))
            for identity in ("e1", "e2"):
                conn.execute("INSERT INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,quote_start,quote_end,status,review_status,created_at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (identity, "p", "s", "statement", QUOTE, "{}", QUOTE,
                             section.index(QUOTE), section.index(QUOTE) + len(QUOTE), "admitted", "accepted", now()))
            gap_data = {"gap_id": "g", "motif": "missing_bridge", "claim": "该对照仍需检验",
                        "evidence_ids": ["e1", "e2"], "mechanism_ids": [], "conditions": [],
                        "reason": "固定材料提出可检验的问题", "rq_ids": ["rq-1"]}
            from edara.framework.execution.store import canonical, digest
            conn.execute(
                "INSERT OR IGNORE INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) VALUES(?,?,?,?,?,?)",
                ("material:gap:g", digest(gap_data), "research_material", "test", canonical({"material_kind": "gap", "material_id": "g", "data": gap_data}), now()),
            )
        good = service.create_version(idea_request(contract, payload={**idea_request(contract).payload,
            "title": title + " · 基准候选", "prediction": "预留资源会随声明的风险条件改变。"}))
        approve(db, service, good)
        service.promote(promotion(service, good))
        blocked = service.create_version(idea_request(contract, artifact="idea-b", key="candidate-b",
            payload={**good["payload"], "title": title + " · 待修订候选", "prediction": "群体预测的资源偏差需要独立检查。"}))
        reviewers = fake_reviewers(db)
        reviewers[0].client.overrides["rq:rq-1"] = "partial"
        arbiter = Reviewer("fixture-arbiter", "fixture", "a" * 64, FakeStageClient(db, arbiter_decision="upheld"))
        policy = service.review_policy(blocked["version_id"], reviewers=[r.descriptor() for r in reviewers], arbiter=arbiter.descriptor())
        bundle = service.prepare_review(ReviewRequest(version_id=blocked["version_id"], expected_head=blocked["version_id"],
            expected_topic_contract_version=contract["version_id"], idempotency_key="blocked-review", mode="fake",
            execution_context={"source": "test", "actor": "fixture-review-operator"}), policy)
        run_bundle(db, bundle["bundle_id"], reviewers, arbiter)
        runtime = RuntimeService(db.conn)
        runtime.initialize()
        OperationService(db.conn).initialize()
        runtime.open_budget(1_000_000, idempotency_key="budget", actor="fixture")
        db.execute("INSERT INTO jobs(job_id,paper_id,kind,phase,status,payload,created_at) VALUES('ledger-fixture','fixture','fixture','p1a','done','{}',?)", (now(),))
        from edara.framework.execution.store import canonical, digest
        op_payload = {"operation_id": "cost-fixture", "job_id": "ledger-fixture", "kind": "fixture", "provider": "fake", "model": "fixture"}
        db.execute(
            "INSERT INTO execution_operations(operation_id,job_id,execution_id,action_scope_id,work_key,request_hash,"
            "request_json,prepared_json,profile_json,recovery_policy_json,created_at,kind,provider,model) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("cost-fixture", "ledger-fixture", "exec-fixture", "scope-1", "work-1", digest(op_payload),
             "{}", "{}", "{}", "{}", now(), "fixture", "fake", "fixture"),
        )
        db.execute(
            "INSERT INTO execution_attempts(operation_id,number,execution_id,action_scope_id,job_id,owner_json,"
            "quote_microusd,cost_microusd,held_microusd,transport_status,billing_status,retry_at,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("cost-fixture", 1, "exec-fixture", "scope-1", "ledger-fixture", "{}", 250000, 250000, 0, "received_raw", "settled", None, now()),
        )
        db.conn.commit()
        _ensure_mandate(db.conn, contract["version_id"])
        return {"path": workspace, "run": Workspace(workspace).run_id, "topic": title,
                "good": good, "blocked": blocked, "contract": contract, "bundle": bundle["bundle_id"]}
    finally:
        db.close()


@dataclass
class Workbench:
    url: str
    root: Path
    alpha: dict
    beta: dict
    app: object

    def route(self, page="overview", topic=None, version=None):
        topic = self.alpha if topic is None else topic
        params = {"run": topic["run"]}
        if version:
            params["version"] = version
        return self.url + "/#/" + page + "?" + urlencode(params)


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setenv("EDARA_UI_BROWSER_CREDENTIAL", SECRET)
    denied = []
    def no_live(*args, **kwargs):
        denied.append("model")
        raise AssertionError("Browser acceptance may only use journaled fixed fixtures")
    async def no_send(*args, **kwargs):
        denied.append("transport")
        raise AssertionError("Browser acceptance cannot send a live model request")
    monkeypatch.setattr("edara.framework.p1a.client.LiveModelClient.complete_json", no_live)
    monkeypatch.setattr("edara.framework.providers.live.send_raw", no_send)
    def local_request(url):
        if urlsplit(str(url)).hostname not in {"127.0.0.1", "localhost", "::1"}:
            denied.append("external-http")
            raise AssertionError("Browser fixture backends may only reach the local test server")
    actual_urlopen, actual_send, actual_async_send = urllib.request.urlopen, httpx.Client.send, httpx.AsyncClient.send
    def guarded_urlopen(request, *args, **kwargs):
        local_request(getattr(request, "full_url", request))
        return actual_urlopen(request, *args, **kwargs)
    def guarded_send(client, request, *args, **kwargs):
        local_request(request.url)
        return actual_send(client, request, *args, **kwargs)
    async def guarded_async_send(client, request, *args, **kwargs):
        local_request(request.url)
        return await actual_async_send(client, request, *args, **kwargs)
    monkeypatch.setattr(urllib.request, "urlopen", guarded_urlopen)
    monkeypatch.setattr(httpx.Client, "send", guarded_send)
    monkeypatch.setattr(httpx.AsyncClient, "send", guarded_async_send)
    root = tmp_path / "workbench-data"
    alpha = _seed(root, "alpha", "低频故障中的维护资源分配")
    beta = _seed(root, "beta", "供电中断中的备用容量分配")
    store = ProfileStore(root)
    store.save_model("browser-model", {**_profile().model_dump(mode="json"), "profile_id": "browser-model",
        "credential_env": "EDARA_UI_BROWSER_CREDENTIAL"}, expected_version=None, idempotency_key="model")
    store.save_execution("离线固定配置", {"mode": "fake", "roles": {}}, expected_version=None, idempotency_key="execution")
    app = create_app([alpha["path"], beta["path"]], data_root=root)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False, lifespan="off"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), name="workbench-browser-fixture", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started, "The isolated FastAPI fixture did not start"
    try:
        yield Workbench(f"http://127.0.0.1:{port}", root, alpha, beta, app)
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive(), "The temporary UI server did not stop"
        assert denied == [], "A browser workflow attempted a nonfixture model call"


@pytest.fixture(scope="module")
def browser():
    # A preinstalled channel (for example msedge) avoids browser downloads in
    # offline acceptance. Otherwise use Playwright's installed Chromium.
    with sync_playwright() as driver:
        channel = os.environ.get("EDARA_UI_BROWSER_CHANNEL")
        instance = driver.chromium.launch(headless=True, **({"channel": channel} if channel else {}))
        try:
            yield instance
        finally:
            instance.close()


@pytest.fixture
def page(browser, workbench):
    context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN", reduced_motion="reduce", service_workers="block")
    unexpected, errors = [], []
    def local_only(route):
        url = urlsplit(route.request.url)
        if url.scheme in {"http", "https"} and (url.hostname != "127.0.0.1" or url.port != urlsplit(workbench.url).port):
            unexpected.append(route.request.url)
            route.abort()
        else:
            route.continue_()
    context.route("**/*", local_only)
    value = context.new_page()
    value.set_default_timeout(7000)
    value.add_init_script("window.__browserTestErrors=[];window.addEventListener('error',event=>window.__browserTestErrors.push({message:event.message,source_url:event.filename,line:event.lineno,column:event.colno}));")
    value.on("pageerror", lambda error: errors.append(getattr(error, "stack", None) or str(error)))
    try:
        yield value
    finally:
        if errors and not value.is_closed():
            errors.extend(value.evaluate("window.__browserTestErrors || []"))
        context.close()
        assert not unexpected, "The browser attempted an external request"
        assert not errors, "Unhandled browser JavaScript errors: " + repr(errors)


def _ready(page, workbench, name="reader", topic=None, version=None):
    expected = topic or workbench.alpha
    page.goto(workbench.route(name, topic, version))
    expect(page.get_by_test_id(f"topic-card-{expected['run']}")).to_have_attribute("aria-current", "true")
    expect(page.locator("#topic-title")).to_have_text(expected["topic"])
    expect(page.get_by_test_id("scientific-status")).to_be_visible()


def _json(page, path):
    response = page.request.get(path)
    assert response.ok, response.text()
    return response.json()


def _screen(page, tmp_path, name):
    folder = Path(os.environ.get("EDARA_UI_SCREENSHOTS", str(tmp_path / "screenshots")))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name + ".png")
    page.screenshot(path=str(path), full_page=True, animations="disabled")
    return path


@pytest.mark.parametrize("width,height", [(1440, 900), (1280, 800), (390, 844)])
def test_workbench_viewport_smoke_and_screenshots(page, workbench, tmp_path, width, height):
    page.set_viewport_size({"width": width, "height": height})
    _ready(page, workbench, "reader")
    expect(page.get_by_test_id("quick-start-btn")).to_be_visible()
    expect(page.get_by_test_id("topic-search")).to_be_visible()
    expect(page.get_by_test_id("stage-card-idea")).to_be_visible()
    expect(page.get_by_test_id("open-bibliography-drawer")).to_be_visible()
    expect(page.get_by_test_id("open-export-drawer")).to_be_visible()
    expect(page.get_by_test_id("pnav-process")).to_be_visible()
    expect(page.get_by_test_id("nav-overview")).to_have_count(0)
    expect(page.get_by_test_id("budget-status")).to_contain_text("$0.2500")
    # Empty 0-count epistemic progress bar is omitted on prospective designs without observed tags
    expect(page.locator(".epistemic-progress")).to_have_count(0)
    page.get_by_test_id("settings-menu-toggle").click()
    for nav_id in ("profiles-nav", "pnav-batches", "pnav-resources"):
        expect(page.get_by_test_id(nav_id)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), "The page overflows the viewport horizontally"
    _screen(page, tmp_path, f"reader-{width}x{height}")
    page.get_by_test_id("pnav-process").click()
    expect(page.get_by_test_id("branch-lineage-graph")).to_be_visible()
    page.get_by_test_id("process-tab-evidence").click()
    expect(page.get_by_test_id("candidate-card")).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    _screen(page, tmp_path, f"candidates-{width}x{height}")


def test_draft_survives_reload_and_conflict(page, workbench, tmp_path):
    topic = workbench.alpha
    original = topic["good"]
    _ready(page, workbench, "design", version=original["version_id"])
    draft = "人工草稿：在固定风险条件下重新分配预留资源。"
    page.get_by_test_id("edit-prediction").fill(draft)
    page.get_by_test_id("revision-reason").fill("补充可检验的资源分配预测")
    expect(page.get_by_test_id("draft-status")).to_contain_text("草稿已保存")
    page.reload()
    expect(page.get_by_test_id("edit-prediction")).to_have_value(draft)
    page.get_by_test_id("preview-version").click()
    expect(page.get_by_test_id("publish-version")).to_be_visible()
    body = {"artifact_id": original["artifact_id"], "kind": "idea", "payload": {**original["payload"], "prediction": "另一个窗口已经修改了同一预测。"},
            "expected_head": original["version_id"], "topic_contract_version": topic["contract"]["version_id"],
            "idempotency_key": "concurrent-browser-edit", "reason": "真实并发编辑触发 CAS 冲突", "execution_context": {"source": "human", "actor": "another-editor"}}
    endpoint = workbench.url + f"/api/runs/{topic['run']}/artifacts/{original['artifact_id']}/versions"
    assert page.request.post(endpoint, data=body).ok
    with page.expect_response(lambda response: response.url == endpoint and response.request.method == "POST") as refused:
        page.get_by_test_id("publish-version").click()
    assert refused.value.status == 409
    expect(page.get_by_test_id("edit-prediction")).to_have_value(draft)
    expect(page.get_by_test_id("conflict-prediction")).to_be_visible()
    _screen(page, tmp_path, "draft-conflict")
    page.get_by_test_id("conflict-prediction").select_option("mine")
    page.get_by_test_id("resolve-conflicts").click()
    page.get_by_test_id("preview-version").click()
    with page.expect_response(lambda response: response.url == endpoint and response.request.method == "POST") as saved:
        page.get_by_test_id("publish-version").click()
    assert saved.value.status == 200
    actual = saved.value.json()
    assert actual["payload"]["prediction"] == draft and actual["revision_number"] == 3
    state = _json(page, workbench.url + f"/api/runs/{topic['run']}/research-state")
    assert next(a for a in state["artifacts"] if a["version_id"] == actual["version_id"])["eligibility"]["qualification"] == "undetermined"


def test_topic_switch_ignores_late_response_from_previous_workspace(page, workbench):
    _ready(page, workbench, topic=workbench.beta)
    pending = []
    path = f"**/api/runs/{workbench.alpha['run']}/workbench-state"
    def delayed(route):
        response = route.fetch()
        pending.append((route, response))
    page.route(path, delayed)
    page.get_by_test_id(f"topic-card-{workbench.alpha['run']}").click()
    deadline = time.monotonic() + 5
    while not pending and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert pending, "The delayed Alpha request was not observed"
    page.get_by_test_id(f"topic-card-{workbench.beta['run']}").click()
    expect(page.locator("#topic-title")).to_have_text(workbench.beta["topic"])
    for route, response in pending:
        try:
            route.fulfill(response=response)
        except BrowserError:
            pass  # Correct AbortController cancellation may already have closed it.
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    expect(page.get_by_test_id(f"topic-card-{workbench.beta['run']}")).to_have_attribute("aria-current", "true")
    expect(page.get_by_test_id("page-content")).to_contain_text(workbench.beta["topic"])
    expect(page.get_by_test_id("page-content")).not_to_contain_text(workbench.alpha["topic"])


def test_network_failure_keeps_draft_and_last_known_budget(page, workbench):
    _ready(page, workbench, "design", version=workbench.alpha["good"]["version_id"])
    draft = "网络中断时仍需保留的本地研究草稿。"
    page.get_by_test_id("edit-prediction").fill(draft)
    page.get_by_test_id("revision-reason").fill("保持本地输入并明确读取错误")
    expect(page.get_by_test_id("draft-status")).to_contain_text("草稿已保存")
    before = page.get_by_test_id("budget-status").inner_text()
    path = f"**/api/runs/{workbench.alpha['run']}/workbench-state"
    page.route(path, lambda route: route.abort("failed"))
    page.get_by_role("button", name="刷新当前状态").click()
    expect(page.locator("#notice [role=alert]")).to_be_visible()
    expect(page.get_by_test_id("edit-prediction")).to_have_value(draft)
    assert page.get_by_test_id("budget-status").inner_text() == before
    page.unroute(path)
    page.reload()
    expect(page.get_by_test_id("edit-prediction")).to_have_value(draft)


def test_evidence_drawer_renders_verified_quote_as_safe_text_and_restores_focus(page, workbench, tmp_path):
    _ready(page, workbench, "candidates")
    hist = page.get_by_test_id("historical-candidates")
    expect(hist).to_be_visible()
    if hist.get_attribute("open") is None:
        hist.locator("summary").click()
    trigger = page.get_by_test_id("evidence-link").first
    trigger.focus()
    trigger.press("Enter")
    expect(page.locator("#drawer")).to_be_visible()
    expect(page.get_by_test_id("located-quote")).to_have_text(QUOTE)
    expect(page.locator("#drawer-close")).to_be_focused()
    assert page.locator("#drawer-content img").count() == 0
    assert page.evaluate("typeof window.__injected") == "undefined"
    _screen(page, tmp_path, "evidence-drawer")
    page.keyboard.press("Escape")
    expect(page.locator("#drawer")).to_be_hidden()
    expect(trigger).to_be_focused()


def test_reviews_keep_three_original_votes_and_blocking_arbiter(page, workbench, tmp_path):
    _ready(page, workbench, "reviews", version=workbench.alpha["blocked"]["version_id"])
    expect(page.get_by_test_id("reviewer-vote")).to_have_count(3)
    expect(page.get_by_test_id("arbiter-review")).to_have_count(1)
    for identity in range(3):
        expect(page.get_by_role("heading", name=f"fixture-reviewer-{identity}", exact=True)).to_be_visible()
    expect(page.get_by_test_id("page-content")).to_contain_text("仍然阻断下一阶段")
    expect(page.get_by_test_id("page-content")).to_contain_text("部分满足")
    _screen(page, tmp_path, "original-review-votes")


class ControlledOperation:
    def __init__(self, path):
        self.path, self.ready, self.make_unknown, self.unknown, self.release = path, threading.Event(), threading.Event(), threading.Event(), threading.Event()
        self.execution_id = None
        self.error = None
        self.thread = threading.Thread(target=self.work, daemon=True)

    def work(self):
        db = Database(self.path)
        try:
            with execution_scope(db, kind="fixture_control", budget_microusd=100_000) as execution:
                self.execution_id = execution["execution_id"]
                operations, _ = _prepare(db, identity="browser-operation", job="browser-operation-job")
                operations.claim("browser-operation")
                self.ready.set()
                self.make_unknown.wait(20)
                operations.record_failure("browser-operation", 1, FrameworkError("outcome_unknown", "Offline fixture transport outcome is unknown"))
                RuntimeService(db.conn).acknowledge(self.execution_id)
                self.unknown.set()
                self.release.wait(20)
        except BaseException as error:
            self.error = error
            self.ready.set()
            self.unknown.set()
        finally:
            db.close()


def test_control_receipt_drains_before_pause_and_unknown_has_no_resend(page, workbench, tmp_path):
    worker = ControlledOperation(workbench.alpha["path"] / "research.db")
    worker.thread.start()
    assert worker.ready.wait(5) and worker.error is None
    try:
        _ready(page, workbench, "runtime")
        card = page.get_by_test_id("execution-card").filter(has_text=worker.execution_id)
        expect(card.get_by_test_id("control-pause")).to_be_enabled()
        with page.expect_response(lambda response: response.url.endswith("/controls") and response.request.method == "POST") as accepted:
            card.get_by_test_id("control-pause").click()
        assert accepted.value.status == 202
        expect(card).to_contain_text("等待在途请求收尾")
        assert "已暂停" not in card.inner_text()
        worker.make_unknown.set()
        assert worker.unknown.wait(5) and worker.error is None
        worker.release.set()
        worker.thread.join(timeout=5)
        page.get_by_role("button", name="刷新当前状态").click()
        expect(card).to_contain_text("已暂停")
        expect(card.get_by_test_id("control-resume")).to_be_disabled()
        expect(page.get_by_test_id("page-content")).to_contain_text("结果未知，费用预留保留")
        assert page.get_by_role("button", name=re.compile("重发|重新发送")).count() == 0
        _screen(page, tmp_path, "unknown-operation")
        db = Database(workbench.alpha["path"] / "research.db")
        try:
            assert db.fetchone("SELECT COUNT(*) n FROM execution_attempts WHERE operation_id='browser-operation'")["n"] == 1
            assert RuntimeService(db.conn).budget()["unknown_hold_microusd"] > 0
        finally:
            db.close()
    finally:
        worker.make_unknown.set()
        worker.release.set()
        worker.thread.join(timeout=5)
        assert not worker.thread.is_alive() and worker.error is None


def test_profile_validation_and_topic_creation_are_explicit_zero_model_actions(page, workbench):
    _ready(page, workbench)
    page.get_by_test_id("settings-menu-toggle").click()
    page.get_by_test_id("profiles-nav").click()
    page.get_by_test_id("edit-model-profile").first.click()
    with page.expect_response(lambda response: response.url.endswith("/model-profiles/validate")) as response:
        page.get_by_test_id("validate-profile").click()
    validation = response.value.json()
    assert validation["credential"] == {"configured": True} and validation["network_checked"] is False
    assert SECRET not in response.value.text() and SECRET not in page.content()
    page.keyboard.press("Escape")
    page.get_by_test_id("quick-start-btn").click()
    adv = page.get_by_test_id("quickstart-advanced")
    expect(adv).to_be_visible()
    if adv.get_attribute("open") is None:
        page.get_by_test_id("quickstart-advanced-summary").click()
    page.get_by_test_id("open-manual-contract-btn").click()
    page.get_by_test_id("new-topic-title").fill("新增离线研究课题")
    page.get_by_label("研究问题内容", exact=True).fill("哪种可检验的资源分配对照最合适？")
    with page.expect_response(lambda response: response.url.endswith("/topic-contract/versions") and response.request.method == "POST") as saved:
        page.get_by_test_id("create-topic-contract").click()
    assert saved.value.status == 200
    expect(page.locator("#topic-title")).to_have_text("新增离线研究课题")
    active_card = page.locator("#workspace-list .topic-card[aria-current='true']")
    expect(active_card).to_be_visible()
    run = active_card.get_attribute("data-run-id")
    assert run
    state = _json(page, workbench.url + f"/api/runs/{run}/workbench-state")
    assert state["research"]["topic_contract"] and not state["research"]["artifacts"]
    assert state["runtime"]["executions"] == [] or all(execution["config"].get("mode") == "local" for execution in state["runtime"]["executions"])
    ledger = _json(page, workbench.url + f"/api/runs/{run}/ledger")
    assert ledger["calls"] == []


def _browser_records(page, store):
    return page.evaluate("""name => new Promise((resolve,reject) => {
      const opening=indexedDB.open('edara-workbench');
      opening.onerror=()=>reject(opening.error);
      opening.onsuccess=()=>{const db=opening.result,tx=db.transaction(name,'readonly');
        const reading=tx.objectStore(name).getAll();let result;
        reading.onsuccess=()=>result=reading.result;tx.oncomplete=()=>{db.close();resolve(result);};
        tx.onerror=()=>{db.close();reject(tx.error);};};
    })""", store)


def _lose_committed_response(page, pattern):
    observed = {"requests": []}
    def lose_once(route):
        if route.request.method != "POST":
            route.continue_()
            return
        observed["requests"].append({"path": route.request.url, "body": route.request.post_data_json})
        if "receipt" in observed:
            route.continue_()
            return
        response = route.fetch()
        observed.update(status=response.status, receipt=response.json(), url=route.request.url)
        if response.status == 200:
            route.abort("failed")
        else:
            route.fulfill(response=response)
    page.route(pattern, lose_once)
    return observed


def test_committed_version_response_loss_replays_same_command_and_unlocks_draft(page, workbench):
    topic, original = workbench.alpha, workbench.alpha["good"]
    _ready(page, workbench, "design", version=original["version_id"])
    changed = "服务端已经保存，但客户端丢失回执时应保留的唯一修订。"
    page.get_by_test_id("edit-prediction").fill(changed)
    page.get_by_test_id("revision-reason").fill("验证已提交命令的幂等回执恢复")
    expect(page.get_by_test_id("draft-status")).to_contain_text("草稿已保存")
    endpoint = workbench.url + f"/api/runs/{topic['run']}/artifacts/{original['artifact_id']}/versions"
    lost = _lose_committed_response(page, endpoint)
    page.get_by_test_id("preview-version").click()
    page.get_by_test_id("publish-version").click()
    expect(page.get_by_test_id("replay-command")).to_be_visible()
    expect(page.get_by_test_id("replay-command")).to_be_enabled()
    assert lost["status"] == 200
    assert len(_json(page, endpoint)["versions"]) == 2
    stored = _browser_records(page, "commands")
    assert len(stored) == 1
    assert stored[0]["path"] == urlsplit(endpoint).path
    assert stored[0]["body"] == lost["requests"][0]["body"]
    assert _browser_records(page, "drafts")[0]["pendingCommand"]["body"]["idempotency_key"] == stored[0]["body"]["idempotency_key"]
    page.reload()
    expect(page.get_by_test_id("replay-command")).to_be_visible()
    with page.expect_response(lambda response: response.url == endpoint and response.request.method == "POST") as replayed:
        page.get_by_test_id("replay-command").click()
    assert replayed.value.status == 200
    assert replayed.value.json()["version_id"] == lost["receipt"]["version_id"]
    expect(page.get_by_test_id("replay-command")).to_have_count(0)
    expect(page.get_by_test_id("edit-prediction")).to_have_value(changed)
    expect(page.get_by_test_id("edit-prediction")).to_be_enabled()
    expect(page.get_by_test_id("draft-status")).to_have_text("未修改")
    assert _browser_records(page, "commands") == []
    assert _browser_records(page, "drafts") == []
    versions = _json(page, endpoint)["versions"]
    assert len(versions) == 2
    assert sum(value["payload"]["prediction"] == changed for value in versions) == 1
    assert len(lost["requests"]) == 2 and lost["requests"][0] == lost["requests"][1]


def test_committed_budget_response_loss_replays_same_grant_once(page, workbench):
    topic = workbench.alpha
    _ready(page, workbench, "runtime")
    endpoint = workbench.url + f"/api/runs/{topic['run']}/budget/grants"
    before = _json(page, workbench.url + f"/api/runs/{topic['run']}/budget")
    lost = _lose_committed_response(page, re.compile(re.escape(endpoint) + r"(?:\?.*)?$"))
    page.get_by_role("button", name="追加授权额度", exact=True).click()
    page.get_by_label("追加额度（美元）", exact=True).fill("0.75")
    page.get_by_label("预算授权原因", exact=True).fill("为下一轮诊断明确追加一次预算")
    page.get_by_test_id("grant-budget").click()
    expect(page.get_by_test_id("replay-command")).to_be_visible()
    expect(page.get_by_test_id("replay-command")).to_be_enabled()
    assert lost["status"] == 200
    after_commit = _json(page, workbench.url + f"/api/runs/{topic['run']}/budget")
    assert after_commit["limit_microusd"] == before["limit_microusd"] + 750_000
    pending = _browser_records(page, "commands")
    assert len(pending) == 1 and pending[0]["body"] == lost["requests"][0]["body"]
    assert pending[0]["path"] == urlsplit(lost["url"]).path + "?" + urlsplit(lost["url"]).query
    page.reload()
    expect(page.get_by_test_id("replay-command")).to_be_visible()
    with page.expect_response(lambda response: response.url == lost["url"] and response.request.method == "POST") as replayed:
        page.get_by_test_id("replay-command").click()
    assert replayed.value.status == 200 and replayed.value.json() == lost["receipt"]
    expect(page.get_by_test_id("replay-command")).to_have_count(0)
    assert _browser_records(page, "commands") == []
    after_replay = _json(page, workbench.url + f"/api/runs/{topic['run']}/budget")
    assert after_replay["limit_microusd"] == after_commit["limit_microusd"]
    with sqlite3.connect((topic["path"] / "research.db").as_uri() + "?mode=ro", uri=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM execution_grants WHERE scope_id='topic' AND opening_json IS NULL").fetchone()[0] == 1
    assert len(lost["requests"]) == 2 and lost["requests"][0] == lost["requests"][1]


_CONTRAST_SCRIPT = r"""() => {
 const rgb=value=>{const numbers=(value.match(/[\d.]+/g)||[]).map(Number);return [numbers[0]||0,numbers[1]||0,numbers[2]||0,numbers.length>3?numbers[3]:1];};
 const blend=(front,back)=>[0,1,2].map(i=>front[i]*front[3]+back[i]*(1-front[3])).concat(1);
 const luminance=color=>color.slice(0,3).map(v=>{v/=255;return v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4;}).reduce((s,v,i)=>s+v*[0.2126,0.7152,0.0722][i],0);
 const ratio=(a,b)=>{const x=luminance(a),y=luminance(b);return (Math.max(x,y)+0.05)/(Math.min(x,y)+0.05);};
 const background=element=>{const chain=[];for(let e=element;e;e=e.parentElement)chain.push(e);let colors=[[255,255,255,1]];
   for(const e of chain.reverse()){const style=getComputedStyle(e),base=rgb(style.backgroundColor);colors=colors.map(c=>blend(base,c));
     if(style.backgroundImage!=='none'){const stops=style.backgroundImage.match(/rgba?\([^)]*\)/g)||[];if(stops.length)colors=colors.flatMap(c=>stops.map(stop=>blend(rgb(stop),c)));}}
   return colors;};
 const samples=[];const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
 for(let node=walker.nextNode();node;node=walker.nextNode()){const element=node.parentElement,text=node.textContent.trim();
   if(!element||!/[\p{L}\p{N}]/u.test(text)||!element.closest('#content,.notice,.main-footer')||element.closest('[hidden],[disabled],[aria-hidden="true"],script,style'))continue;
   const style=getComputedStyle(element),range=document.createRange();range.selectNodeContents(node);
   if(style.display==='none'||style.visibility==='hidden'||!range.getClientRects().length)continue;
   const foreground=rgb(style.color),backgrounds=background(element),minimum=Math.min(...backgrounds.map(bg=>ratio(blend(foreground,bg),bg)));
   samples.push({text:text.slice(0,70),tag:element.tagName,className:element.className,color:style.color,backgrounds,ratio:minimum});}
 return samples;
}"""


def test_main_text_notices_and_footer_meet_wcag_contrast(page, workbench):
    _ready(page, workbench, "reader")
    expect(page.get_by_test_id("stage-card-idea")).to_be_visible()
    samples = page.evaluate(_CONTRAST_SCRIPT)
    assert len(samples) >= 12 and any("main-footer" in item["className"] for item in samples)
    assert all(item["ratio"] >= 4.5 for item in samples), [item for item in samples if item["ratio"] < 4.5]
    _ready(page, workbench, "process")
    expect(page.get_by_test_id("branch-lineage-graph")).to_be_visible()
    samples = page.evaluate(_CONTRAST_SCRIPT)
    assert all(item["ratio"] >= 4.5 for item in samples), [item for item in samples if item["ratio"] < 4.5]
    path = f"**/api/runs/{workbench.alpha['run']}/workbench-state"
    page.route(path, lambda route: route.abort("failed"))
    page.get_by_role("button", name="刷新当前状态").click()
    expect(page.locator("#notice [role=alert]")).to_be_visible()
    notices = page.locator("#notice .notice").count()
    assert notices
    samples = page.evaluate(_CONTRAST_SCRIPT)
    assert all(item["ratio"] >= 4.5 for item in samples), [item for item in samples if item["ratio"] < 4.5]


def test_retired_audit_pages_redirect_cleanly_with_zero_console_errors(page, workbench):
    console_errors = []
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    run_id = workbench.alpha["run"]
    ver_id = workbench.alpha["good"]["version_id"]
    for legacy_page, expected_tab, extra_ver in (
        ("overview", "timeline", None),
        ("candidates", "evidence", None),
        ("design", "design", ver_id),
        ("reviews", "reviews", workbench.alpha["blocked"]["version_id"]),
        ("runtime", "runtime", None),
    ):
        page.goto(workbench.route(legacy_page, version=extra_ver))
        expect(page.get_by_test_id("process-view")).to_be_visible()
        expect(page.get_by_test_id("process-tab-" + expected_tab)).to_have_class(re.compile(r"\bactive\b"))
        assert "#/process?" in page.url
        assert f"run={run_id}" in page.url
        if extra_ver:
            assert f"version={extra_ver}" in page.url
    assert console_errors == []
