"""Live source entry verifies its own current Policy action, not a search-only role."""
import json

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.operations import OperationService
from edara.framework.p1a.client import LiveModelClient
from edara.framework.policy import research_rounds,topic_core
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.model import PolicyModel
from edara.framework.scout.admission import AdmissionRunner
from tests.framework.policy_test_control import ControlledPolicyLoop
from tests.framework.test_core_source_window import selected_sources,research
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_rounds import policy_config


TEXT='The observed procedure retains bounded capacity under the declared source condition.'


def test_live_current_round_unscreened_source_requires_exact_original_policy_action(selected_sources,monkeypatch):
    c=selected_sources;db=c['db'];profile=_profile();sent=[];authorizations=[]
    selected=[x['candidate_id'] for x in c['result']['items'] if x['verdict']=='accepted' and x['candidate_id'].startswith('sh-')]
    hit=selected[0];wrong=selected[1]
    title=db.fetchone('SELECT title FROM scout_hits WHERE hit_id=?',(hit,))['title']
    assert db.fetchone('SELECT status FROM scout_hits WHERE hit_id=?',(hit,))['status']=='reference'
    document=db.path.parent/'live-round-selected-source.md';document.write_text('## Method\n\n'+TEXT+'\n')
    original=AdmissionRunner._metadata_read_authorization
    def authorized(runner,identity,step_id):
        before=runner.db.conn.total_changes
        for invalid_hit,invalid_step in [(wrong,step_id),(identity,'foreign-policy-step')]:
            with pytest.raises(FrameworkError) as denied:original(runner,invalid_hit,invalid_step)
            assert denied.value.code=='metadata_read_not_authorized'
        assert runner.db.conn.total_changes==before
        proof=original(runner,identity,step_id)
        assert proof['authorization']=='policy_program_verified_source_read'
        assert not proof['audit_performed'] and not proof['scientific_acceptance']
        assert runner._hit(identity)['status']=='reference'
        authorizations.append(proof)
        return proof
    monkeypatch.setattr(AdmissionRunner,'_metadata_read_authorization',authorized)
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        if 'offers' in packet:
            alias=next(k for k,v in packet['references'].items() if v['kind']=='source' and v['label']==title)
            offer=next(o for o in packet['offers'] if o['action']=='admit_evidence' and o['enabled'] and o['target_ref']==alias)
            value={'offer_id':offer['offer_id'],'reason':'Read this selected source before drawing a core claim.',
                   'research_task':{'purpose':'Extract the exact selected source conditions and limitations.'}}
        elif 'section_text' in packet:
            value={'atoms':[{'claim':TEXT,'mechanism':'Retain the declared bounded capacity.',
                'conditions':['Only the declared source condition'],'effect':'Capacity remains bounded.',
                'quote':TEXT,'limitations':['No external generalization is established.']}],'statements':[]}
        elif 'atoms' in packet and 'statements' in packet:value={'relations':[]}
        elif 'sections' in packet:
            value={'section_ids':[x['section_id'] for x in packet['sections']], 'reason':'Read the fixed selected source method.'}
        else:raise AssertionError(('Unexpected fixed HTTP request',list(packet)))
        return _raw(prepared,content=json.dumps(value),model=configured.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    model=PolicyModel(LiveModelClient(db,profile,budget_microusd=100000,phase='policy'))
    config={**policy_config(c['record']),'policy_model_config':profile.model_dump(mode='json'),
            'supplement_admission_model_config':profile.model_dump(mode='json')}
    loop=ControlledPolicyLoop(db.path.parent,model,Dispatcher(db.path.parent,mode='live',
        admission_model_config=profile.model_dump(mode='json'),admission_mode='live',supplement_document=document),
        mode='live',audit_model=model,max_steps=1,budget_microusd=100000,config=config)
    result=loop.run()
    actual=db.fetchone('SELECT status,admission_status,admitted_paper_id FROM scout_hits WHERE hit_id=?',(hit,))
    assert actual['admission_status']=='admitted',result
    assert authorizations and research_rounds.allows_paper(db.conn,actual['admitted_paper_id'])
    action=db.fetchone("SELECT * FROM policy_steps WHERE policy_run_id=? AND action='admit_evidence'",(loop.run_id,))
    assert action['status']=='done' and not json.loads(action['audit_json'] or '{}')
    policy_call=db.fetchone("SELECT call_id FROM calls WHERE job_id=? AND kind='policy_selection'",(action['decision_job_id'],))
    operation=OperationService(db.conn).get(policy_call['call_id'])
    assert operation['attempts'][0]['billing_status']=='settled'
    assert operation['execution_id']==authorizations[0]['execution_id']==result['execution_id']
    assert json.loads(action['decision_json'])['target']==hit
    assert db.fetchone('SELECT COUNT(*) n FROM research_versions')['n']==0
    assert len(sent)>=2 and sum('offers' in packet for packet in sent)==1
    assert topic_core.approved_set(db.conn) is None
