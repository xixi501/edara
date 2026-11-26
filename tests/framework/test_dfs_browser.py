"""An isolated browser displays persisted routes separately from version history."""
from playwright.sync_api import expect

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.policy import tree_store
from edara.framework.policy.tree_engine import build_world_state_summary, compute_stage_dependency_digest
from edara.framework.research.service import ResearchService
from edara.framework.storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from tests.framework.test_dfs_entrypoints import config
from tests.framework.test_workbench_browser import browser, workbench, page, _ready, _screen


def test_tree_renders_active_and_unexplored_routes_without_starting_work(page, workbench, tmp_path):
    db = Database(workbench.alpha['path']/'research.db')
    try:
        rt = RuntimeService(db.conn)
        rt.initialize()
        tree_store.ensure_tree_schema(db.conn)
        contract = ResearchService(db.conn).current_contract()
        summary = build_world_state_summary(topic_contract_version=contract['version_id'])
        dep = compute_stage_dependency_digest(contract['version_id'], 'sha-ui')
        good = workbench.alpha['good']
        with execution_scope(db, kind='tree-ui-fixture', config=config(), budget_microusd=1000) as execution:
            eid = execution['execution_id']
            br_a = tree_store.insert_branch(
                db.conn, branch_id='br-ui-a', execution_id=eid, artifact_id=good['artifact_id'],
                origin_version_id=good['version_id'], kind='idea', fork_reason='initial',
            )
            br_b = tree_store.insert_branch(
                db.conn, branch_id='br-ui-b', execution_id=eid, artifact_id='art-ui-unexplored',
                kind='idea', fork_reason='divergent_candidate',
            )
            ckpt_a = tree_store.insert_checkpoint(
                db.conn, checkpoint_id='ckpt-ui-a', execution_id=eid, branch_id=br_a['branch_id'],
                stage='stage_3', stage_status='active', version_id=good['version_id'],
                evidence_bundle_sha256='sha-ui', stage_dependency_digest=dep, world_state_summary=summary,
            )
            rt.update_tree_cursor(
                eid, active_branch_id=br_a['branch_id'], active_checkpoint_id=ckpt_a['checkpoint_id'],
                tree_status='active', branch_states={br_a['branch_id']: 'active', br_b['branch_id']: 'unexplored'},
                priority={br_a['branch_id']: 1, br_b['branch_id']: 2},
            )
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
        assert LegacyReadOnlyAdapter(db.conn).research_tree_projection()['status'] == 'active'
    finally:
        db.close()
