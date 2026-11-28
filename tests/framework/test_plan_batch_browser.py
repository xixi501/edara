"""Fixed browser checks for plan-only configuration and batch preview."""
from playwright.sync_api import expect

from tests.framework.test_workbench_browser import browser, workbench, page, _json
from tests.framework.test_plan_batch_ui import plan_config
from tests.framework.test_dfs_entrypoints import config as preparation_config


def test_plan_profile_scope_is_explicit_and_clears_executable_authority(page, workbench):
    saved = workbench.app.state.profile_store.save_execution("old-preparation",
        {key:value for key,value in preparation_config().items() if key != "budget_microusd"},
        expected_version=None, idempotency_key="old-preparation")
    page.goto(workbench.route("reader"))
    page.get_by_test_id("settings-menu-toggle").click()
    page.get_by_test_id("profiles-nav").click()
    page.locator(".card").filter(has=page.get_by_role("heading", name="old-preparation", exact=True)).get_by_role("button", name="查看 / 编辑组合", exact=True).click()
    expect(page.get_by_test_id("profile-execution-profile")).to_be_visible()
    page.get_by_label("研究推进范围", exact=True).select_option("research_plan")
    expect(page.get_by_label("配置自主准备范围", exact=True)).not_to_be_visible()
    expect(page.get_by_label("配置实验执行环境", exact=True)).not_to_be_visible()
    expect(page.get_by_text("到实验计划评审只需要前置研究", exact=False)).to_be_visible()
    with page.expect_response(lambda response: response.url.endswith("/execution-profiles/validate")) as checked:
        page.get_by_test_id("validate-profile").click()
    assert checked.value.json()["valid"] is True
    with page.expect_response(lambda response: response.url.endswith("/execution-profiles") and response.request.method == "POST") as written:
        page.get_by_test_id("save-profile").click()
    result = written.value.json()
    assert result["payload"]["authorization_scope"] == "research_plan"
    assert result["payload"]["research_tree"]["protocol"] == "tree-pipeline/v2"
    assert result["payload"]["research_tree"]["completion_target"] == "plan_reviewed"
    assert not result["payload"].get("preparation") and not result["payload"].get("experiment")
    assert result["version_id"] != saved["version_id"]
    original = workbench.app.state.profile_store._read(saved["version_id"], "execution", workbench.app.state.profile_store._index())
    assert original["payload"]["authorization_scope"] == "research_preparation"
    assert original["payload"]["preparation"]


def test_plan_batch_preview_shows_target_and_needs_no_compute_configuration(page, workbench):
    saved = workbench.app.state.profile_store.save_execution("plan-browser",
        {key:value for key,value in plan_config().items() if key != "budget_microusd"},
        expected_version=None, idempotency_key="plan-browser")
    page.goto(workbench.route("batches"))
    page.get_by_test_id("create-batch").click()
    topic = workbench.alpha
    page.get_by_label("加入批次 " + topic["topic"], exact=True).check()
    amount = _json(page, workbench.url+"/api/runs/"+topic["run"]+"/budget")["limit_microusd"]
    page.get_by_label("课题预算 "+topic["run"], exact=True).fill(str(amount/1000000))
    page.get_by_label("批次授权总额 USD", exact=True).fill(str(amount/1000000))
    page.get_by_label("最大活跃课题数", exact=True).fill("1")
    page.get_by_label("课题配置 "+topic["run"], exact=True).select_option(saved["version_id"])
    page.get_by_test_id("preview-batch").click()
    expect(page.get_by_test_id("submit-batch")).to_be_enabled()
    expect(page.get_by_test_id("batch-preview-target")).to_contain_text("实验计划独立评审通过")
    expect(page.get_by_text("计划评审目标不要求Docker环境", exact=False)).to_be_visible()
    assert not (workbench.root/"batch-registry.db").exists()
