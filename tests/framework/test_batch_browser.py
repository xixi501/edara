"""An isolated workbench displays the real durable batch and Topic links."""
import re

from playwright.sync_api import expect

from edara.framework.execution.batch import BatchService
from tests.framework.test_dfs_entrypoints import config
from tests.framework.test_workbench_browser import browser, workbench, page, _screen, _json


def test_batch_view_has_independent_controls_and_opens_the_topic_tree(page, workbench, tmp_path, monkeypatch):
    workbench.app.state.policy_defaults = config()
    saved = workbench.app.state.profile_store.save_execution('dfs-browser',
        {key: value for key, value in config().items() if key != 'budget_microusd'},
        expected_version=None, idempotency_key='dfs-browser-profile')
    manager = workbench.app.state.policy_workers
    active = set()
    monkeypatch.setattr(manager, '_start_thread', lambda workspace, run, execution: active.add(run))
    monkeypatch.setattr(manager, 'active', lambda run: run in active)
    monkeypatch.setattr(BatchService, 'start', lambda self: None)
    page.goto(workbench.route('batches'))
    expect(page.get_by_test_id('pnav-batches')).to_have_attribute('aria-current', 'page')
    expect(page.get_by_text('尚无批次', exact=True)).to_be_visible()
    assert not (workbench.root/'batch-registry.db').exists()
    limits = {name: _json(page, workbench.url+'/api/runs/'+topic['run']+'/budget')['limit_microusd']
              for name, topic in [('alpha', workbench.alpha), ('beta', workbench.beta)]}
    page.get_by_test_id('create-batch').click()
    for name, topic in [('alpha', workbench.alpha), ('beta', workbench.beta)]:
        checkbox = page.get_by_label('加入批次 '+topic['topic'], exact=True)
        expect(checkbox).not_to_be_checked()
        checkbox.check()
        page.get_by_label('课题预算 '+topic['run'], exact=True).fill(str(limits[name]/1000000))
        page.get_by_label('课题配置 '+topic['run'], exact=True).select_option(saved['version_id'])
    page.get_by_label('批次名称', exact=True).fill('two-explicit-topics')
    page.get_by_label('批次授权总额 USD', exact=True).fill(str(sum(limits.values())/1000000))
    page.get_by_label('最大活跃课题数', exact=True).fill('1')
    page.get_by_test_id('preview-batch').click()
    expect(page.get_by_test_id('submit-batch')).to_be_enabled()
    assert not (workbench.root/'batch-registry.db').exists()
    page.get_by_test_id('submit-batch').click()
    batch = page.get_by_test_id('batch-card')
    expect(batch).to_have_count(1)
    expect(batch.get_by_test_id('batch-open-topic')).to_have_count(2)
    expect(batch.get_by_text(workbench.alpha['topic'], exact=True)).to_be_visible()
    expect(batch.get_by_text(workbench.beta['topic'], exact=True)).to_be_visible()
    _screen(page, tmp_path, 'parallel-topic-batch')
    batch.get_by_test_id('batch-open-topic').first.click()
    expect(page.get_by_test_id('pnav-process')).to_have_attribute('aria-current', 'page')
    expect(page.get_by_test_id('process-tab-evidence')).to_have_class(re.compile(r'\bactive\b'))
    expect(page.get_by_test_id('process-tab-evidence')).to_have_text('候选方向与文献证据')
    assert 'run='+workbench.alpha['run'] in page.url
    assert 'tab=evidence' in page.url
    expect(page.get_by_role('heading', name='候选方向', exact=True)).to_be_visible()
    expect(page.get_by_test_id('evidence-quote').first).to_be_visible()
    status = _json(page, workbench.url+'/api/batches/two-explicit-topics')
    assert len(status['entries']) == 2
    assert status['entries'][1]['status'] == 'queued'
