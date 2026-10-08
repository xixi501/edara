from copy import deepcopy

import pytest
import control_fixture as f
from edara.agent import run_control as control
from edara.agent import research_work_policy as work
from edara.agent.store_v2 import StateStoreError


def test_full_report_reuses_accounting_and_standalone_results_match(tmp_path, monkeypatch):
    with f.open_store(tmp_path, create=True) as store:
        f.setup(store, initialize=True)
        view = store.view()
        expected_usage = control.run_usage(view)
        expected_remaining = control.remaining_budget(view)
        expected_admission = work.admission_report(view)
        counts = dict(models=0, cost=0, usage=0)
        for name, key in [('model_budget_usage', 'models'), ('run_model_cost', 'cost'), ('run_usage', 'usage')]:
            original = getattr(control, name)
            def counted(*args, _original=original, _key=key, **kwargs):
                counts[_key] += 1
                return _original(*args, **kwargs)
            monkeypatch.setattr(control, name, counted)
        # Exercise the admission consumer even in fixtures without a work policy.
        monkeypatch.setattr(work, 'effective', lambda *args: {'mode': 'fixture'})
        report = control.run_status(view)
        assert report['usage'] == expected_usage
        assert report['remaining'] == expected_remaining
        assert report['work_admission'] == expected_admission | {'work_policy': {'mode': 'fixture'}}
        assert counts == dict(models=1, cost=1, usage=1)
        control.run_status(view)
        assert counts == dict(models=2, cost=2, usage=2)


def test_same_state_ref_preview_cannot_share_accounting(tmp_path):
    with f.open_store(tmp_path, create=True) as store:
        f.setup(store, initialize=True)
        view = store.view()
        preview = view.preview_updates(())
        assert preview.state_ref == view.state_ref
        assert preview is not view
        accounting = control._ReportBudget(view)
        for compute in (control.run_usage, control.remaining_budget, control.run_model_cost, work.admission_report):
            with pytest.raises(StateStoreError, match='different view'):
                compute(preview, _budget=accounting)


def test_report_returned_values_do_not_alias_and_new_state_recomputes(tmp_path, monkeypatch):
    with f.open_store(tmp_path, create=True) as store:
        loop, *_ = f.setup(store, initialize=True)
        view = store.view()
        calls = []
        original = control.model_budget_usage
        def counted(view):
            calls.append(view.state_ref)
            return original(view)
        monkeypatch.setattr(control, 'model_budget_usage', counted)
        accounting = control._ReportBudget(view)
        usage = accounting.usage()
        saved = deepcopy(usage)
        usage['calls'] = -1
        assert accounting.usage() == saved
        roles = accounting.models()
        roles.clear()
        assert accounting.models()
        assert len(calls) == 1
        loop.pause(created_at=f.NOW, reason_code='user_paused')
        after_pause = len(calls)
        report = control.run_status(store.view())
        assert len(calls) == after_pause + 1
        assert report['state_ref'] != view.state_ref.as_dict()
