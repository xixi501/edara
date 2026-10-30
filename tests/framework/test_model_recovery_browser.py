"""Real local Workbench controls; no real model or research execution starts."""
from playwright.sync_api import expect

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from tests.framework.test_workbench_browser import browser,workbench,page
from tests.framework.test_execution_operations import _prepare
from tests.framework.test_model_transport_recovery import http


def test_recovery_preview_apply_preserves_pause_and_shows_attempts(page,workbench):
    db=Database(workbench.alpha['path']/'research.db')
    try:
        with execution_scope(db,kind='policy',config={'mode':'fake','recovery_policy':{}},budget_microusd=100_000) as execution:
            operations,prepared=_prepare(db)
            operations.claim('op-1');operations.capture_raw('op-1',1,http(prepared))
            RuntimeService(db.conn).finish(execution['execution_id'],'paused',error='Saved fixture HTTP 500')
    finally:db.close()
    requests=[];page.on('request',lambda request:requests.append(request))
    page.goto(workbench.route('runtime'))
    page.get_by_test_id('execution-detail').click()
    page.get_by_test_id('model-recovery-preview').click()
    expect(page.get_by_test_id('model-recovery-apply')).to_be_visible()
    expect(page.get_by_text('1 / 4',exact=True)).to_be_visible()
    assert not any(r.method=='POST' for r in requests)
    page.get_by_test_id('model-recovery-apply').click()
    expect(page.get_by_text('恢复策略已保存；执行仍暂停，可从原执行详情恢复运行。',exact=True)).to_be_visible()
    db=Database(workbench.alpha['path']/'research.db')
    try:
        state=RuntimeService(db.conn).get_execution(execution['execution_id'])
        assert state['status']=='paused' and state['desired_control']=='pause' and state['inflight']==0
        assert db.fetchone('SELECT COUNT(*) n FROM execution_attempts')['n']==1
    finally:db.close()
    assert len([r for r in requests if r.method=='POST'])==1
