"""Deferring repair-pause audits cannot defer the first-result delivery audit."""
from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize('defer,status,reason,audited', [
    (False,'paused','user_paused',True),
    (True,'paused','user_paused',False),
    (True,'paused','first_result_decision_saved',True),
    (True,'completed','direction_control_finish_exploration',True),
])
def test_audit_deferral_only_applies_to_intermediate_pauses(tmp_path, monkeypatch, defer, status, reason, audited):
    from evaluation import p222_m4_pilot as pilot
    from edara.agent import cooperative_pause
    (tmp_path/'source-binding.json').write_text(json.dumps({'package_sources':{'fixture':'source'}}))
    (tmp_path/'config.json').write_text(json.dumps({'control':{'limits':{'max_steps':1}}}))
    monkeypatch.setattr(pilot.runtime,'package_sources',lambda:{'fixture':'source'})
    checks = []
    class Task:
        store = SimpleNamespace(run_id='fixture',verify=lambda **_:pytest.fail('Live runtime must close before final audit.'),
            head=lambda:SimpleNamespace(as_dict=lambda:{'sequence':1}))
        loop = SimpleNamespace(step=lambda **_:dict(status=status,reason_code=reason))
        policy = None
        def __enter__(self):return self
        def __exit__(self,*_):checks.append('live ports closed')
    def replay(root,*,run_dir):
        assert checks==['live ports closed']
        checks.append('full offline audit')
        result={'verification':{'verdict':'passed'}}
        pilot.freeze(root/'replay-result.json',result)
        return result
    @contextmanager
    def scope(*_,**__):yield lambda:False
    monkeypatch.setattr(cooperative_pause,'interrupt_scope',scope)
    monkeypatch.setattr(pilot.runtime,'resume_run',lambda _:Task())
    monkeypatch.setattr(pilot,'replay',replay)
    pilot.run(tmp_path,run_dir=tmp_path/'run',recover=True,defer_intermediate_audit=defer)
    assert checks==(['live ports closed','full offline audit'] if audited else ['live ports closed'])
    assert (tmp_path/'run-result.json').exists() is audited
    assert (tmp_path/'replay-result.json').exists() is audited
    assert (tmp_path/'run-pause.json').exists() is (not audited)
