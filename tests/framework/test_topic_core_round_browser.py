"""Read-only round switching and draft/reading isolation over actual HTTP routes."""
from dataclasses import dataclass
import socket
import threading
import time
from urllib.parse import urlencode

import pytest

pytest.importorskip("playwright.sync_api")
pytest.importorskip("uvicorn")
import uvicorn
from playwright.sync_api import expect

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.ui.research_api import round_preview_32t
from edara.framework.ui.server import Workspace, create_app
from tests.framework.test_research_rounds import CAP, initialize, make_round_request, research, start_round
from tests.framework.test_research_versions import approve, idea_request, promotion
from tests.framework.test_workbench_browser import browser, page


@dataclass
class FixtureServer:
    url: str
    run: str
    record: dict
    old: dict
    db: object

    def route(self, round_id=None):
        params = {"run": self.run}
        if round_id:
            params["round_id"] = round_id
        return self.url + "/#/overview?" + urlencode(params)


@pytest.fixture
def workbench(research, tmp_path, monkeypatch):
    db, service, contract = research
    runtime, _ = initialize(db, service, contract)
    old = service.create_version(idea_request(contract))
    approve(db, service, old)
    service.promote(promotion(service, old))
    with execution_scope(
        db,
        kind="policy",
        source="cli",
        actor="fixture-user",
        config={"mode": "fake"},
        budget_microusd=CAP,
    ) as execution:
        runtime.finish(execution["execution_id"], "waiting", result={"status": "needs_user_decision"})
    proposal = round_preview_32t(
        db.conn,
        make_round_request(db, service, contract, predecessor=execution["execution_id"]),
    )
    record = start_round(db, proposal)

    def forbidden(*args, **kwargs):
        raise AssertionError("The browser cannot call a real scientific model")

    monkeypatch.setattr("edara.framework.p1a.client.LiveModelClient.complete_json", forbidden)
    app = create_app([db.path.parent], data_root=tmp_path / "ui-data")
    monkeypatch.setattr(app.state.policy_workers, "start", forbidden)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False, lifespan="off")
    )
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    try:
        yield FixtureServer("http://127.0.0.1:" + str(port), Workspace(db.path.parent).run_id, record, old, db)
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()
        assert not thread.is_alive()


def test_round_switch_keeps_old_reading_and_drafts_out_of_current_round(page, workbench):
    count = workbench.db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"]
    page.goto(workbench.route())
    page.get_by_test_id("process-audit-summary").click()
    expect(page.get_by_test_id("research-round-id")).to_have_text(workbench.record["round_id"])
    expect(page.get_by_test_id("research-round-title")).to_have_text("当前研究轮次")
    expect(page.get_by_test_id("continue-reading")).to_have_count(0)
    values = page.evaluate(
        """async ({run,round})=>{
      const {state,drafts,draftKey,readPosition,rememberReading}=await import('/static/state.js');
      const currentKey=draftKey(run,'idea-a');
      state.round_id='legacy';state.data={round_id:null};
      const oldKey=draftKey(run,'idea-a');
      await drafts.put({key:oldKey,payload:{prediction:'OLD_SCIENTIFIC_DRAFT'},run});
      rememberReading(run,'design',{version_id:'old-scientific-version',payload:{title:'OLD_READ_MARKER'}});
      state.round_id=null;state.data={round_id:round};
      return {currentKey,oldKey,draft:await drafts.get(currentKey),reading:readPosition(run)};
    }""",
        {"run": workbench.run, "round": workbench.record["round_id"]},
    )
    assert values["currentKey"] != values["oldKey"]
    assert values.get("draft") is None and values["reading"] is None
    page.get_by_test_id("choose-round").click()
    page.get_by_label("选择研究轮次").select_option("legacy")
    page.get_by_test_id("view-round").click()
    expect(page.get_by_test_id("research-round-title")).to_have_text("历史轮次 · 只读")
    expect(page.get_by_test_id("new-round")).to_be_disabled()
    expect(page.get_by_test_id("start-round-research")).to_have_count(0)
    assert "round_id=legacy" in page.url
    expect(page.get_by_test_id("continue-reading")).to_be_visible()
    page.get_by_test_id("choose-round").click()
    page.get_by_label("选择研究轮次").select_option(workbench.record["round_id"])
    page.get_by_test_id("view-round").click()
    page.get_by_test_id("process-audit-summary").click()
    expect(page.get_by_test_id("research-round-title")).to_have_text("当前研究轮次")
    expect(page.get_by_test_id("continue-reading")).to_have_count(0)
    assert "OLD_READ_MARKER" not in page.locator("#content").inner_text()
    assert workbench.db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == count
