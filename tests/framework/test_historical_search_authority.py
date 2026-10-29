"""Completed searches retain original authority when today's menu changes."""
from copy import deepcopy
import json

import httpx
import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1b.search import ArxivSearchClient
from edara.framework.policy.dispatch import Dispatcher
from edara.framework.policy.model import PolicyModel
from edara.framework.policy.offers import offer_to_decision
from edara.framework.policy import offers as offer_api,research_rounds
from edara.framework.policy.run_requirements import completion
from edara.framework.policy.science import PolicyScienceService
from edara.framework.policy.selection_packet import verify_executed_selection,verify_saved_selection
from tests.framework.policy_test_control import ControlledPolicyLoop
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_research_rounds import research,make_round_request,start_round,policy_config


@pytest.fixture
def searched_round(research,monkeypatch):
    db,service,contract=research
    record=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract)))
    profile=_profile();sent=[];requests=[]
    monkeypatch.setenv(profile.credential_env,'offline-historical-search')
    def http(request):
        requests.append(str(request.url))
        return httpx.Response(200,content=b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Search results</title></feed>',request=request)
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content']);sent.append(packet)
        if 'offers' in packet:
            offer=next(x for x in packet['offers'] if x['action']=='seek_evidence' and x['enabled'])
            problem=next(k for k,v in packet['references'].items() if v['kind']=='problem')
            value={'offer_id':offer['offer_id'],'reason':'Read bounded source metadata for this Topic.',
                'research_task':{'problem_refs':[problem],'queries':['bounded source query'],'max_results':2,
                'expected_information':'Record returned sources or a zero-hit receipt.','approach':'Use the configured literature provider.'}}
        else:
            value={'verdict':'approve','reason':'The exact search obtains metadata without granting scientific acceptance.'}
        return _raw(prepared,content=json.dumps(value))
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    search=ArxivSearchClient(transport=httpx.MockTransport(http),min_interval_seconds=0)
    model=PolicyModel(LiveModelClient(db,profile,budget_microusd=100000,phase='policy'))
    loop=ControlledPolicyLoop(db.path.parent,model,Dispatcher(db.path.parent,mode='live',scout_search=search),
        mode='live',audit_model=model,max_steps=1,budget_microusd=100000,
        config={**policy_config(record),'policy_model_config':profile.model_dump(mode='json')})
    result=loop.run()
    mandate=PolicyScienceService(db.conn).mandate()
    proof=completion(db.conn,mandate,mode='live');assert proof['search_completed'],result
    step=dict(db.fetchone("SELECT * FROM policy_steps WHERE action='seek_evidence' ORDER BY rowid DESC LIMIT 1"))
    origin=json.loads(db.fetchone('SELECT payload FROM jobs WHERE job_id=?',(step['decision_job_id'],))['payload'])
    call=db.fetchone("SELECT o.request_json FROM execution_operations o JOIN calls c ON c.call_id=o.operation_id WHERE c.job_id=? AND c.kind='policy_selection'",(step['decision_job_id'],))
    return {'db':db,'service':service,'record':record,'run':result,'mandate':mandate,'proof':proof,
        'step':step,'origin':origin,'request':json.loads(call['request_json']),'sent':sent,'requests':requests}


@pytest.mark.parametrize('changed',['unselected','selected'])
def test_completed_search_survives_menu_evolution_but_cannot_dispatch_disabled_action(searched_round,monkeypatch,changed):
    c=searched_round;db=c['db'];actual=offer_api.offers_from_view
    chosen=json.loads(c['step']['offer_json']);selection=json.loads(c['step']['selection_json'])
    def evolved(view):
        values=actual(view);target=chosen['offer_id'] if changed=='selected' else next(x.offer_id for x in values if x.offer_id!=chosen['offer_id'])
        return [x.model_copy(update={'enabled':False,'blocking_reasons':('current_phase_requires_source_reading',),
                                    'offer_id':'offer-current-rule-'+x.offer_id[6:]}) if x.offer_id==target else x for x in values]
    monkeypatch.setattr(offer_api,'offers_from_view',evolved)
    before=list(db.conn.iterdump());changes=db.conn.total_changes;sent=len(c['sent']);requests=len(c['requests'])
    assert completion(db.conn,c['mandate'],mode='live')==c['proof']
    now=evolved(c['origin']['observation'])
    with pytest.raises(FrameworkError):verify_saved_selection(c['request'],now,c['origin']['observation'],c['origin'].get('repair_error'))
    if changed=='selected':
        current=next(x for x in now if x.action==chosen['action'] and x.operation==chosen['operation'])
        with pytest.raises(FrameworkError):offer_to_decision(current,{**selection,'offer_id':current.offer_id})
    assert db.conn.total_changes==changes and list(db.conn.iterdump())==before
    assert len(c['sent'])==sent and len(c['requests'])==requests


@pytest.mark.parametrize('defect',['parameters','catalog','observation','delivered_offer'])
def test_completed_selection_rejects_changed_original_bindings(searched_round,defect):
    c=searched_round;offer=json.loads(c['step']['offer_json']);observation=deepcopy(c['origin']['observation']);request=deepcopy(c['request'])
    if defect=='parameters':offer['parameters']['search_limits']['max_queries']+=1
    elif defect=='catalog':
        alias=next(iter(offer['catalog']));offer['catalog'][alias]['id']='foreign-scope-identity'
    elif defect=='observation':observation['observation_id']='obs-replaced-after-dispatch'
    else:
        packet=json.loads(request['user']);next(x for x in packet['offers'] if x['offer_id']==offer['offer_id'])['budget_microusd']+=1;request['user']=json.dumps(packet)
    changes=c['db'].conn.total_changes;sent=len(c['sent'])
    with pytest.raises(FrameworkError):verify_executed_selection(request,offer,observation,c['origin'].get('repair_error'))
    assert c['db'].conn.total_changes==changes and len(c['sent'])==sent


def test_completed_search_from_another_round_never_meets_current_topic_requirement(searched_round):
    c=searched_round;db=c['db'];service=c['service'];calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    request=make_round_request(db,service,service.current_contract(),predecessor=c['run']['execution_id'])
    newer=start_round(db,research_rounds.preview(db.conn,request),key='separate-search-round')
    assert newer['round_id']!=c['record']['round_id']
    before=db.conn.total_changes
    proof=completion(db.conn,PolicyScienceService(db.conn).mandate(),mode='live')
    assert not proof['search_completed'] and proof['searches']==[]
    assert db.conn.total_changes==before and db.fetchone('SELECT COUNT(*) n FROM calls')['n']==calls
