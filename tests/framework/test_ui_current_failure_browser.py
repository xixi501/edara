"""Current failure is rendered from the first response, with no eager detail request."""
from playwright.sync_api import expect

from edara.framework.p1a.db import Database
from tests.framework.test_workbench_browser import browser,workbench,page
from tests.framework.test_ui_current_failure import seed_failed


def test_failed_execution_and_unconfirmed_billing_are_visible_before_opening_details(page,workbench):
    database=Database(workbench.alpha["path"]/"research.db")
    try:
        identity,held=seed_failed(database)
    finally:
        database.close()
    requests=[]
    page.on("request",lambda request:requests.append(request))
    page.goto(workbench.route("overview"))
    expect(page.get_by_test_id("runtime-status")).to_contain_text("失败")
    expect(page.get_by_test_id("current-execution-failure")).to_contain_text("dispatch_failed")
    expect(page.get_by_test_id("current-execution-failure")).to_contain_text("HTTP 400")
    expect(page.get_by_test_id("current-execution-failure")).to_contain_text("上下文超限")
    expect(page.get_by_test_id("failure-billing-state")).to_contain_text("计费未确认，占用继续保留")
    expect(page.get_by_test_id("failed-execution-detail")).to_be_visible()
    expect(page.get_by_test_id("failed-operation-detail")).to_be_visible()
    assert not any("/operations/" in request.url or "/executions/" in request.url for request in requests)
    assert not any("view=full" in request.url for request in requests)
    assert not any(request.method=="POST" for request in requests)
