"""Display-only acceptance; fixture responses never drive scientific execution."""
import pytest
from playwright.sync_api import expect
from tests.framework.test_workbench_browser import browser,workbench,page


def patch_current(page,*,status="running",lease=True):
    def response(route):
        actual=route.fetch()
        value=actual.json()
        value["research"].update(artifacts=[],candidates=[],current_selection=None)
        value["policy"].update(current_task=None,focus={"version_id":None},conclusions=[],
            search_obligations={"protocol":"topic-first-atom/v1","status":"ready","version_id":None,
                "topic_search":{"completed":True,"count":8,"status":"searched_with_results"},
                "atoms":{"required":0,"completed":0,"pending":0},"blocking_reasons":[],
                "scientific_sufficiency":"not_determined","support_gap_closed":False})
        value["runtime"]["executions"]=[{"execution_id":"fixture-execution","status":status,
            "desired_control":"run","worker":{"lease_valid":lease}}]
        route.fulfill(response=actual,json=value)
    page.route("**/workbench-state",response)


def patch_atom_detail(page):
    history=[{"job_id":"round-"+str(i),"ordinal":i,"status":"done" if i<3 else "running",
              "result":{"cards":[]}} for i in (1,2,3)]
    page.route("**/atom-evidence",lambda route:route.fulfill(json={"needs":[{
        "need_id":"fixture-need","target":{"atom_id":"fixture-atom","proposition":"An exact source proposition",
            "requested_need":"Check the stated condition"},"rounds":3,"queries":19,"reads":2,
        "stop_reason":"recover_original_round","history":history,"costs":{"settled_microusd":0}}]}))


def test_unselected_basis_does_not_claim_zero_completed_search_work(page,workbench):
    patch_current(page)
    requests=[]
    page.on("request",lambda request:requests.append(request))
    page.goto(workbench.route("overview"))
    expect(page.get_by_test_id("search-obligations-status")).to_have_text("Topic初检已完成；尚未选定技术依据")
    expect(page.get_by_test_id("atom-search-progress")).to_contain_text("当前绑定依据：尚未选定")
    expect(page.get_by_test_id("atom-search-progress")).not_to_contain_text("0 / 0")
    expect(page.get_by_test_id("search-obligations")).not_to_contain_text("检索义务已完成")
    assert not any("/atom-evidence" in request.url or "/evidence-browser" in request.url for request in requests)
    assert not any(request.method=="POST" for request in requests)


@pytest.mark.parametrize("status,lease,verified",[("running",True,True),("running",False,False),("waiting",True,False)])
def test_round_records_remain_neutral_and_need_counts_do_not_impersonate_library(page,workbench,status,lease,verified):
    patch_current(page,status=status,lease=lease)
    patch_atom_detail(page)
    requests=[]
    page.on("request",lambda request:requests.append(request))
    page.goto(workbench.route("overview"))
    page.get_by_test_id("open-search-evidence").click()
    expect(page.get_by_test_id("atom-need-round-counts")).to_have_text("1 个需求 · 1 个目标原子 · 3 轮记录：2 轮完成、1 轮记录未结束、0 轮其他状态")
    expect(page.get_by_test_id("atom-round-status")).to_contain_text("该轮尚未结束，继续使用原轮次")
    expect(page.get_by_test_id("atom-round-status")).not_to_contain_text("recover_original_round")
    expect(page.get_by_test_id("atom-round-status")).not_to_contain_text("运行中")
    expect(page.get_by_test_id("atom-library-scope")).to_contain_text("未提供全库可用原子总数")
    expect(page.get_by_test_id("atom-evidence-needs")).to_contain_text("轮次数不等于完成原子数")
    observation=page.get_by_test_id("atom-execution-observation")
    if verified:
        expect(observation).to_contain_text("已核对 1 项运行中的执行及有效租约")
        expect(observation).to_contain_text("未将执行绑定到具体原子轮次")
    else:
        expect(observation).to_contain_text("当前没有可核实的运行态")
        expect(observation).not_to_contain_text("运行中的执行")
    assert len([request for request in requests if "/atom-evidence" in request.url])==1
    assert not any("/evidence-browser" in request.url for request in requests)
    assert not any(request.method=="POST" for request in requests)
