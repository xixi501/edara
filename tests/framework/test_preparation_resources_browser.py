"""Resource registration and resource-gap controls against local UI fixtures."""
import json
import os
from pathlib import Path

import pytest
pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect

from tests.framework.test_workbench_browser import browser, page, workbench


def screenshot(page, name):
    if os.environ.get("EDARA_UI_SCREENSHOT_ROOT"):
        root = Path(os.environ["EDARA_UI_SCREENSHOT_ROOT"])
        root.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(root / name), full_page=True)


def test_runtime_shows_one_task_control_projection(page,workbench):
    page.route('**/experiment-state',lambda route:route.fulfill(json={
        'mandate':{'allowed_artifact_kinds':['experiment_plan'],'preparation_plan_version_id':'plan'},
        'plans':[],'resources':[],'preparations':[],'ui_actions':[],
        'preparation_tasks':[{'task_id':'task-demo','effective_state':'paused','state':'waiting','wait_reason':'technical'}]}))
    page.goto(workbench.url+'/#/runtime')
    panel=page.get_by_test_id('experiment-section-runtime')
    expect(panel).to_contain_text('task-demo')
    expect(panel).to_contain_text('等待技术处理')
    expect(panel.get_by_role('button',name='查看原任务与运行控制')).to_be_visible()


def test_initial_resources_page_works_without_topic_and_registers_public_source(page, workbench):
    page.route("**/api/runs", lambda route: route.fulfill(json={"runs": []}))
    page.goto(workbench.url + "/#/resources")
    expect(page.get_by_test_id("global-resources-page")).to_be_visible()
    expect(page.get_by_test_id("workspace-list")).to_contain_text("暂无课题")
    page.get_by_test_id("register-resource-configuration").click()
    page.get_by_label("配置名称", exact=True).fill("public-materials")
    page.get_by_test_id("add-preparation-source").click()
    page.get_by_label("材料名称 1", exact=True).fill("dataset")
    page.get_by_label("公开 HTTPS 地址 1", exact=True).fill("https://example.org/dataset.json")
    page.get_by_label("材料用途 1", exact=True).fill("用于未来实验准备的候选材料")
    page.get_by_test_id("validate-profile").click()
    expect(page.get_by_test_id("save-profile")).to_be_enabled()
    page.get_by_test_id("save-profile").click()
    expect(page.locator("#drawer-content")).to_contain_text("配置版本已保存")
    page.get_by_test_id("close-drawer").click()
    page.get_by_role("button", name="刷新当前状态").click()
    expect(page.get_by_test_id("global-resources-page")).to_contain_text("dataset")
    expect(page.get_by_test_id("global-resources-page")).to_contain_text("已登记，尚未获取")
    assert not page.request.get(workbench.url + "/api/resource-inventory").json()["entries"][1]["authorized"]
    screenshot(page, "resources-register.png")


def test_resource_gap_panel_has_explicit_supply_and_design_choice(page, workbench):
    captured = []
    run = workbench.alpha["run"]
    base = "/api/runs/" + run
    def fulfill_inventory(route):
        route.fulfill(json={"entries": [], "resource_binding_revision": 2,
            "execution": {"execution_id": "exec-wait", "status": "waiting", "desired_control": "run", "control_revision": 4}})
    page.route("**" + base + "/resource-inventory?execution_id=exec-wait", fulfill_inventory)
    def collect(route):
        captured.append({"url": route.request.url, "body": route.request.post_data_json})
        route.fulfill(json={"status": "needs_resources", "resumed": False, "can_continue": False,
                            "remaining": [{"need_id": "model-set", "missing_count": 1}]})
    page.route("**" + base + "/research-requests/gap/resources", collect)
    page.route("**" + base + "/research-requests/gap/responses", collect)
    page.route("**" + base + "/executions/exec-wait/controls", collect)
    page.goto(workbench.url + "/#/resources")
    expect(page.get_by_test_id("global-resources-page")).to_be_visible()
    page.evaluate("""async ({run}) => {
      const {resourceInventoryPanel}=await import('/static/resource_inventory.js');
      const panel=await resourceInventoryPanel({runId:run,executionId:'exec-wait',resourceRequest:{
        request_id:'gap',expected_mandate_version:'mandate-fixture',requirements:[{need_id:'model-set',kind:'model',
          reason:'缺少不同身份的模型',count:3,distinct_models:true,minimum:{}}]}});
      document.querySelector('#content').replaceChildren(panel);
    }""", {"run": run})
    expect(page.get_by_test_id("choose-resource-plan-revision")).to_be_enabled()
    page.get_by_label("补充资源使用的配置版本").select_option(index=1)
    page.get_by_test_id("supply-resources-and-continue").click()
    expect(page.get_by_test_id("resource-inventory")).to_contain_text("部分资源已保存")
    assert captured[0]["body"]["expected_revision"] == 2
    assert captured[0]["body"]["expected_control_revision"] == 4
    screenshot(page, "resource-gap.png")
    page.get_by_test_id("choose-resource-plan-revision").click()
    expect(page.get_by_test_id("resource-inventory")).to_contain_text("科学版本尚未修改")
    page.wait_for_function("() => document.querySelector('[data-testid=choose-resource-plan-revision]').disabled === false")
    assert captured[1]["body"]["answer"]["resolution"] == "revise_plan"
    assert captured[2]["body"]["action"] == "resume"


def test_overview_routes_structured_resource_request_to_resource_controls(page, workbench):
    """Exercise the real overview renderer, rather than mounting the component."""
    run = workbench.alpha["run"]
    base = "/api/runs/" + run
    requests = []
    def pending_resource(route):
        original = route.fetch()
        snapshot = original.json()
        snapshot["policy"]["requests"] = [{"request_id": "overview-resource-gap", "execution_id": "exec-resource-wait",
            "status": "needs_resources", "answered": False, "question": "请补充所需计算资源或选择调整方案",
            "reason": "当前资源尚未满足准备要求", "expected_mandate_version": "mandate-fixture",
            "requirements": [{"need_id": "gpu", "kind": "compute", "count": 1,
                "reason": "需要可验证的计算能力", "minimum": {"gpu_count": 1}, "require_verified": True}]}]
        route.fulfill(response=original, json=snapshot)
    page.route("**" + base + "/workbench-state", pending_resource)
    page.route("**" + base + "/resource-inventory?execution_id=exec-resource-wait", lambda route: route.fulfill(json={
        "entries": [], "resource_binding_revision": 1,
        "execution": {"execution_id": "exec-resource-wait", "status": "waiting", "desired_control": "run", "control_revision": 2}}))
    def supply(route):
        requests.append(route.request.post_data_json)
        route.fulfill(json={"status": "needs_validation", "resumed": True, "can_continue": False,
                            "validation_required": [{"need_id": "gpu", "resource_id": "compute-fixture"}], "remaining": []})
    page.route("**" + base + "/research-requests/overview-resource-gap/resources", supply)
    page.goto(workbench.route("overview"))
    expect(page.get_by_test_id('resource-inventory')).to_have_count(0)
    page.get_by_test_id('open-resource-inventory').click()
    panel = page.get_by_test_id("resource-inventory")
    expect(panel).to_be_visible()
    expect(panel).to_contain_text("需要可验证的计算能力")
    expect(panel.get_by_test_id("supply-resources-and-continue")).to_be_enabled()
    expect(panel.get_by_test_id("choose-resource-plan-revision")).to_be_enabled()
    expect(page.get_by_test_id("research-answer")).to_have_count(0)
    expect(page.get_by_test_id("save-research-answer")).to_have_count(0)
    panel.get_by_label("补充资源使用的配置版本").select_option(index=1)
    screenshot(page, "overview-resource-gap.png")
    panel.get_by_test_id("supply-resources-and-continue").click()
    page.wait_for_function("() => !document.querySelector('[data-testid=supply-resources-and-continue]')?.disabled")
    assert len(requests) == 1
    assert requests[0]["execution_id"] == "exec-resource-wait"
    assert requests[0]["expected_revision"] == 1 and requests[0]["expected_control_revision"] == 2


def test_runtime_uses_current_plan_requirement_states_without_historical_diagnosis(page,workbench):
    run=workbench.alpha['run'];base='/api/runs/'+run
    def current(route):
        original=route.fetch();snapshot=original.json()
        snapshot['policy']['current_task']={'projection':'current-task/v1','plan_version_id':'plan-current-fixture',
            'qualification':{'qualification':'eligible'},'requirements':[{'original_requirement_id':'original-obligation',
                'design_status':'satisfied','preparation_status':'pending','execution_status':'pending_authorization'}]}
        route.fulfill(response=original,json=snapshot)
    page.route('**'+base+'/workbench-state',current)
    page.goto(workbench.route('runtime'))
    current=page.get_by_test_id('current-preparation-state')
    expect(current).to_be_visible()
    expect(current).to_contain_text('plan-current-fixture')
    expect(current).to_contain_text('已满足')
    expect(current).to_contain_text('待验收')
    expect(current).to_contain_text('待执行授权')
