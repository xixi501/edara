"""An isolated browser displays persisted routes separately from version history."""
from playwright.sync_api import expect

from edara.framework.execution.context import execution_scope
from edara.framework.p1a.db import Database
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy import research_tree
from tests.framework.test_dfs_entrypoints import config
from tests.framework.test_workbench_browser import browser, workbench, page, _ready, _screen


def test_tree_renders_active_and_unexplored_routes_without_starting_work(page, workbench, tmp_path):
    db = Database(workbench.alpha['path']/'research.db')
    try:
        with execution_scope(db, kind='tree-ui-fixture', config=config(), budget_microusd=1000) as execution:
            service = PolicyScienceService(db.conn)
            service.configure_research_tree(config(), execution['execution_id'])
            research_tree.activate(db.conn, workbench.alpha['good']['version_id'],
                reason='Advance the explicitly prioritized fixture route', idempotency_key='initial-route')
        calls = db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        _ready(page, workbench, name='candidates')
        page.get_by_test_id('open-research-tree').click()
        nodes = page.get_by_test_id('research-branch')
        expect(nodes).to_have_count(2)
        expect(nodes.filter(has_text='当前路径')).to_have_count(1)
        expect(nodes.filter(has_text='未探索')).to_have_count(1)
        expect(page.get_by_text('按优先级深度推进；第一条准备完成的路线即停止。', exact=False)).to_be_visible()
        _screen(page, tmp_path, 'dfs-research-tree')
        assert db.fetchone('SELECT COUNT(*) n FROM calls')['n'] == calls
        assert research_tree.view(db.conn)['status'] == 'active'
    finally:
        db.close()
