"""Browser tests use only the fixed local HTTP workbench and temporary SQLite."""
from playwright.sync_api import expect

from edara.framework.policy import search_obligations, research_rounds
from tests.framework.test_workbench_browser import browser,workbench,page
from tests.framework.test_search_obligations_ui import obligation_fixture


def test_new_profile_enables_search_policy_and_legacy_editor_retains_absence(page,workbench):
    page.goto(workbench.route("overview"))
    page.get_by_test_id("profiles-nav").click()
    page.get_by_test_id("new-execution-profile").click()
    expect(page.get_by_label("证据检索策略",exact=True)).to_have_value(search_obligations.CANDIDATE_PROTOCOL)
    page.get_by_label("配置名称",exact=True).fill("search-default")
    page.get_by_label("执行模式",exact=True).select_option("fake")
    page.get_by_test_id("validate-profile").click()
    expect(page.get_by_test_id("save-profile")).to_be_enabled()
    with page.expect_response(lambda r:r.url.endswith("/execution-profiles") and r.request.method=="POST") as written:
        page.get_by_test_id("save-profile").click()
    saved=written.value.json()
    assert saved["payload"]["evidence_search_policy"] == search_obligations.CANDIDATE_PROTOCOL
    page.locator("#drawer-close").click()
    expect(page.get_by_test_id("profile-evidence-search")).to_contain_text("候选")
    page.locator(".card").filter(has=page.get_by_role("heading",name="离线固定配置",exact=True)).get_by_role("button",name="查看 / 编辑组合",exact=True).click()
    expect(page.get_by_label("证据检索策略",exact=True)).to_have_value("")


def test_obligations_counts_are_lightweight_and_evidence_opens_only_on_request(page,workbench,monkeypatch):
    monkeypatch.setattr(search_obligations,"projection",lambda conn,**kwargs:obligation_fixture())
    requests=[]
    page.on("request",lambda request:requests.append(request.url))
    page.goto(workbench.route("overview"))
    expect(page.get_by_test_id("search-obligations-status")).to_have_text("关键技术原子待定向补搜")
    expect(page.get_by_test_id("topic-search-progress")).to_contain_text("已完成")
    expect(page.get_by_test_id("atom-search-progress")).to_have_text("当前绑定依据的关键技术原子：1 / 3 已完成定向检索 · 2 待补搜")
    expect(page.get_by_test_id("search-obligations")).to_contain_text("不表示科学充分")
    assert not any("/atom-evidence" in url for url in requests)
    page.get_by_test_id("open-search-evidence").click()
    expect(page.get_by_text("尚无原子补搜记录",exact=True)).to_be_visible()
    assert len([url for url in requests if "/atom-evidence" in url]) == 1
    assert not (workbench.root/"batch-registry.db").exists()


def test_new_topic_form_submits_explicit_search_policy_without_execution(page,workbench):
    from pathlib import Path
    from edara.framework.topic.service import read
    from edara.framework.execution.service import RuntimeService
    from edara.framework.p1a.db import Database
    page.goto(workbench.route("overview"))
    expect(page.get_by_test_id("scientific-status")).to_be_visible()
    page.get_by_test_id("new-topic").click()
    page.get_by_test_id("new-topic-title").fill("Generic bounded comparison")
    page.get_by_label("研究问题内容",exact=True).fill("Which observable condition changes the comparison?")
    with page.expect_response(lambda r:r.url.endswith("/api/topics") and r.request.method=="POST") as created:
        page.get_by_test_id("create-topic-contract").click()
    response=created.value
    assert 'name="evidence_search_policy"' in response.request.post_data
    assert search_obligations.CANDIDATE_PROTOCOL in response.request.post_data
    value=response.json()
    assert read(Path(value["workspace"]))["evidence_search_policy"] == search_obligations.CANDIDATE_PROTOCOL
    expect(page.locator("#topic-title")).to_have_text("Generic bounded comparison")
    database=Database(Path(value["workspace"])/"research.db")
    try:
        assert all(item["config"].get("mode") == "local" for item in RuntimeService(database.conn).executions())
        assert database.conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0
    finally:
        database.close()
