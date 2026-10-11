import json

import pytest

from edara.agent.campaign_budget import CampaignLedger
from edara.agent.store_v2 import StateStoreError
from evaluation import policy_context_shadow as shadow
from test_policy_context_comparison import setup


def test_real_feedback_bytes_judge_shadow_replay_and_tamper(tmp_path,monkeypatch):
    _,config,sent=setup(tmp_path,monkeypatch)
    spec=tmp_path/'spec.json';spec.write_text('{"entry":"prepare.py","independent_review":true}',encoding='utf-8')
    out=tmp_path/'stdout.txt';out.write_bytes(b'prepared 12 records\n')
    err=tmp_path/'stderr.txt';err.write_bytes(b'Traceback: missing local helper module\n')
    snapshot=shadow.capture(objective='Prepare the fixed data using the reviewed multi-file program.',
        specification_path=spec,feedback_paths={'stdout':out,'stderr':err},
        source_bindings={'program_sha256':'a'*64})
    assert shadow.payload(snapshot)['state']['specification']==spec.read_text(encoding='utf-8')
    root=tmp_path/'shadow'
    with CampaignLedger(config['campaign'],scope_id='p222-m2-context') as ledger:
        report=shadow.run(snapshot,config=config,ledger=ledger,root=root)
        assert len(sent)==2
        assert all(r['status']=='completed' and r['readback_exact'] for r in report['results'])
        assert all(r['oracle'] is None for r in report['results'])
        shadow.run(snapshot,config=config,ledger=ledger,root=root)
        assert len(sent)==2
    changed=json.loads(json.dumps(snapshot))
    changed['candidates']['f0']['source']['text']+='tamper'
    with pytest.raises(StateStoreError):shadow.validate(changed)


def test_shadow_never_truncates_the_complete_specification(tmp_path,monkeypatch):
    _,config,sent=setup(tmp_path,monkeypatch)
    spec=tmp_path/'spec.txt';spec.write_text('complete specification '*2000,encoding='utf-8')
    log=tmp_path/'log.txt';log.write_text('failure',encoding='utf-8')
    snapshot=shadow.capture(objective='Read complete requirements.',specification_path=spec,feedback_paths={'log':log})
    with pytest.raises(StateStoreError,match='no truncation'):
        shadow.preview(snapshot,config,config['billing_policy'])
    assert not sent
