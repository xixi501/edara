"""An isolated browser displays persisted Branch Lineage Graph routes & Tier B controls."""
from playwright.sync_api import expect

from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.db import Database
from edara.framework.policy import tree_store
from edara.framework.policy.tree_engine import build_world_state_summary, compute_stage_dependency_digest
from edara.framework.research.service import ResearchService
from edara.framework.storage.legacy_ro_adapter import LegacyReadOnlyAdapter
from edara.framework.ui.server import create_app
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
        ops = db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n']
        console_errors = []
        page.on('console', lambda msg: console_errors.append(msg.text) if msg.type == 'error' else None)
        _ready(page, workbench, name='process')
        graph = page.get_by_test_id('branch-lineage-graph')
        expect(graph).to_be_visible()
        nodes = graph.get_by_test_id('research-branch')
        expect(nodes).to_have_count(2)
        expect(graph.get_by_test_id('active-branch-cursor')).to_have_count(1)
        expect(nodes.filter(has_text='当前路径')).to_have_count(1)
        expect(nodes.filter(has_text='未探索')).to_have_count(1)
        expect(graph).to_contain_text('stage_3 · active')
        _screen(page, tmp_path, 'dfs-research-tree')
        assert db.fetchone('SELECT COUNT(*) n FROM execution_operations')['n'] == ops
        assert LegacyReadOnlyAdapter(db.conn).research_tree_projection()['status'] == 'active'
        assert console_errors == []
    finally:
        db.close()


def test_branch_lineage_graph_renders_fork_triggers_confirm_and_ro_parity(page, browser, workbench, tmp_path):
    import socket, threading, time, uvicorn
    from urllib.parse import urlencode

    db = Database(workbench.alpha['path']/'research.db')
    try:
        rt = RuntimeService(db.conn)
        rt.initialize()
        tree_store.ensure_tree_schema(db.conn)
        contract = ResearchService(db.conn).current_contract()
        summary = build_world_state_summary(topic_contract_version=contract['version_id'])
        dep = compute_stage_dependency_digest(contract['version_id'], 'sha-ui-2')
        good = workbench.alpha['good']
        with execution_scope(db, kind='tree-ui-lineage', config=config(), budget_microusd=2000) as execution:
            eid = execution['execution_id']
            br_root = tree_store.insert_branch(
                db.conn, branch_id='br-root', execution_id=eid, artifact_id=good['artifact_id'],
                origin_version_id=good['version_id'], kind='idea', fork_reason='initial',
            )
            tree_store.insert_checkpoint(
                db.conn, checkpoint_id='ckpt-root', execution_id=eid, branch_id='br-root',
                stage='stage_3', stage_status='completed', version_id=good['version_id'],
                evidence_bundle_sha256='sha-ui-2', stage_dependency_digest=dep, world_state_summary=summary,
                score_metrics={'review_score': 4.5, 'elo_score': 1540, 'novelty_verified': True},
            )
            tree_store.insert_reopen_trigger(
                db.conn, trigger_id='trg-tier-a', execution_id=eid,
                source_version_id=good['version_id'], target_version_id=good['version_id'],
                target_kind='idea', trigger_kind='experiment_feedback', trigger_ref='ref-a',
                source_sha256='a'*64, affected_fields=('mechanism',),
                empirically_validated=True, actor='host-sandbox',
            )
            tree_store.insert_reopen_trigger(
                db.conn, trigger_id='trg-tier-b', execution_id=eid,
                source_version_id=good['version_id'], target_version_id=good['version_id'],
                target_kind='idea', trigger_kind='user_change', trigger_ref='ref-b',
                source_sha256='b'*64, affected_fields=('mechanism',),
                empirically_validated=False, actor='downstream-experiment',
            )
            br_fork = tree_store.insert_branch(
                db.conn, branch_id='br-fork', parent_branch_id='br-root', execution_id=eid,
                artifact_id='art-fork-1', origin_version_id=good['version_id'], kind='idea',
                fork_reason='experiment_feedback',
            )
            tree_store.insert_checkpoint(
                db.conn, checkpoint_id='ckpt-fork', execution_id=eid, branch_id='br-fork',
                parent_checkpoint_id='ckpt-root', stage='stage_4', stage_status='active',
                version_id=good['version_id'], evidence_bundle_sha256='sha-ui-2',
                stage_dependency_digest=dep, world_state_summary=summary,
                reopen_trigger_id='trg-tier-a',
            )
            rt.update_tree_cursor(
                eid, active_branch_id='br-fork', active_checkpoint_id='ckpt-fork',
                tree_status='active',
            )
    finally:
        db.close()

    # 1. Read-only app parity: renders identical graph, Tier B confirm button is disabled
    ro_app = create_app([workbench.alpha['path']], data_root=workbench.root, read_only=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    sock.listen(32)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(ro_app, host='127.0.0.1', port=port, log_level='error', access_log=False, lifespan='off'))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    try:
        ro_ctx = browser.new_context(viewport={'width': 1440, 'height': 900}, locale='zh-CN', service_workers='block')
        ro_page = ro_ctx.new_page()
        ro_page.goto(f'http://127.0.0.1:{port}/#/process?' + urlencode({'run': workbench.alpha['run']}))
        ro_graph = ro_page.get_by_test_id('branch-lineage-graph')
        expect(ro_graph).to_be_visible()
        expect(ro_graph.get_by_test_id('research-branch')).to_have_count(2)
        expect(ro_graph.locator('svg.branch-connector')).to_have_count(1)
        expect(ro_graph.get_by_test_id('tier-a-trigger-badge').first).to_be_visible()
        expect(ro_graph.get_by_test_id('tier-b-trigger-badge').first).to_have_attribute('data-confirmed', 'false')
        expect(ro_graph.get_by_test_id('confirm-reopen-trigger').first).to_be_disabled()
        ro_ctx.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()

    # 2. Writable mode: confirm Tier B trigger inline via POST /reopen-triggers/{id}/confirm
    _ready(page, workbench, name='process')
    graph = page.get_by_test_id('branch-lineage-graph')
    expect(graph).to_be_visible()
    expect(graph.get_by_test_id('research-branch')).to_have_count(2)
    expect(graph.locator('[data-branch-id="br-fork"]')).to_contain_text('experiment_feedback')
    expect(graph).to_contain_text('Elo 1540')
    confirm_btn = graph.get_by_test_id('confirm-reopen-trigger').first
    expect(confirm_btn).to_be_enabled()
    with page.expect_response(lambda r: '/reopen-triggers/trg-tier-b/confirm' in r.url and r.request.method == 'POST') as resp:
        confirm_btn.click()
    assert resp.value.status == 200
    expect(graph.get_by_test_id('tier-b-trigger-badge').first).to_have_attribute('data-confirmed', 'true')
    expect(graph.get_by_test_id('confirm-reopen-trigger')).to_have_count(0)
