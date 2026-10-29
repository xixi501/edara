"""Selected unread sources, not newest rejected hits, own the bounded window."""
import hashlib
import json

import pytest

from edara.framework.execution.context import execution_scope,job_scope
from edara.framework.execution.output_contract import OutputContract
from edara.framework.execution.service import RuntimeService
from edara.framework.execution.store import canonical
from edara.framework.p1a.client import LiveModelClient
from edara.framework.p1a.db import now
from edara.framework.p1b.models import WorkItem
from edara.framework.policy import topic_core,research_rounds
from edara.framework.policy.entrypoints import start_job,finish_job
from edara.framework.policy.offers import offers_from_view
from edara.framework.policy.research_observation import _material_views,material_page,snapshot
from edara.framework.policy.topic_core_materials import reading_priority
from edara.framework.policy.topic_core_contracts import output_schema
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_research_loop import ObservingPolicy,decision_for,run_policy
from tests.framework.test_research_rounds import research,make_round_request,start_round,policy_config,CAP
from tests.framework.test_topic_core_gate import _prepare_sources


class Search:
    def search(self,query,*,max_results=None,exclude_title=None):
        selected=query=='selected source mechanisms'
        return [WorkItem(source='fixture',external_id=('selected-' if selected else 'rejected-')+str(i),
            title=('Selected ' if selected else 'Rejected ')+str(i),authors='Fixture',year='2026',
            url='https://example.invalid/'+('selected-' if selected else 'rejected-')+str(i),
            abstract='A bounded source observation.') for i in range(13 if selected else 20)]


@pytest.fixture
def selected_sources(research,monkeypatch):
    db,service,contract=research
    _prepare_sources(db)
    text='An unread source method section.';stamp=now()
    db.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) VALUES(?,?,?,?,?,?,1,0,?)",
        ('p-unread','p',4,'Unread selected method',text,hashlib.sha256(text.encode()).hexdigest(),stamp))
    extra=[]
    for i in range(16):
        identity='unrelated-paper-'+str(i);extra.append(identity)
        db.execute('INSERT INTO papers VALUES(?,?,?,?,?,?,?,?)',(identity,identity,'fixture','raw-'+identity,'fixture','fake','parsed',stamp))
        db.execute("INSERT INTO sections(section_id,paper_id,ordinal,title,text,text_sha256,selected,atomized,created_at) VALUES(?,?,?,?,?,?,1,0,?)",
            (identity+':section',identity,1,'Unrelated section',text,hashlib.sha256(text.encode()).hexdigest(),stamp))
    db.conn.commit()
    record=start_round(db,research_rounds.preview(db.conn,make_round_request(db,service,contract,paper_ids=('p',*extra))))
    def search(view):
        problem=next(x['problem_id'] for x in view['problems'] if x.get('family_id')=='topic')
        return decision_for(view,'seek_evidence',problem_ids=[problem],parameters={'queries':['selected source mechanisms','unrelated source candidates'],'max_results':20})
    searched,_=run_policy(db,ObservingPolicy(search),steps=1,scout_search=Search(),policy_config=policy_config(record))
    packet=topic_core.action_packet(db.conn,'paper_selection')
    result={'items':[{'candidate_id':x['candidate_id'],
        'verdict':'accepted' if x['title'].startswith('Selected ') or x['candidate_id']=='carried-paper:p' else 'rejected',
        'reason':'Frozen relevant source' if x['title'].startswith('Selected ') or x['candidate_id']=='carried-paper:p' else 'Unrelated source',
        'limitations':[]} for x in packet['review_packet']['artifact']['candidates']]}
    sends=[]
    async def send(prepared,profile):
        sends.append(prepared)
        return _raw(prepared,content=canonical(result),model=profile.model)
    monkeypatch.setenv('DEEPSEEK_API_KEY','offline-source-window')
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    with execution_scope(db,kind='core-window-fixture',config=policy_config(record),budget_microusd=CAP) as execution:
        job=start_job(db,kind='topic_paper_selection',phase='topic_core',payload={'packet':packet})
        with job_scope(db,job):
            client=LiveModelClient(db,_profile(),budget_microusd=CAP)
            actual=client.complete_json(topic_core.SYSTEMS['paper_selection'],canonical(packet),job_id=job,
                kind='topic_paper_selection',output_contract=OutputContract(role='topic_paper_selection',
                schema=output_schema('paper_selection',packet),semantic_validator='topic_paper_selection/v1'))
            saved=topic_core.record_output(db.conn,operation='paper_selection',packet=packet,result=actual,job_id=job,call_id=client.last_call_id)
            finish_job(db,job,result=saved)
        RuntimeService(db.conn).finish(execution['execution_id'],result={'selection_saved':True})
    return {'db':db,'service':service,'contract':contract,'record':record,'packet':packet,'result':result,'sends':sends,'predecessor':searched['execution_id']}


def test_older_selected_sources_and_unread_sections_occupy_bounded_default_window(selected_sources):
    c=selected_sources;db=c['db'];verdict={x['candidate_id']:x['verdict'] for x in c['result']['items']}
    newest=[x['hit_id'] for x in db.fetchall('SELECT hit_id FROM scout_hits ORDER BY rowid DESC LIMIT 12')]
    assert all(verdict[x]=='rejected' for x in newest)
    before=list(db.conn.iterdump());changes=db.conn.total_changes
    visible,pages=_material_views(db.conn,compact=True)
    assert len(visible['literature_hits'])==12
    assert all(verdict[x['hit_id']]=='accepted' for x in visible['literature_hits'])
    assert visible['sources'][0]['paper_id']=='p' and len(visible['sources'])==12
    assert visible['sections'][0]['section_id']=='p-unread' and len(visible['sections'])==12
    view=snapshot(db.conn,budget_microusd=CAP)
    readable={o.parameters['hit_id'] for o in offers_from_view(view) if o.enabled and o.action=='admit_evidence' and o.parameters.get('hit_id')}
    assert {x['hit_id'] for x in visible['literature_hits']}<=readable
    page=material_page(db.conn,'literature_hits',cursor=pages['literature_hits']['next_cursor'],limit=12)
    assert any(verdict[x['hit_id']]=='accepted' for x in page['items'])
    assert pages['literature_hits']['total']==len(verdict)-17
    assert db.conn.total_changes==changes and list(db.conn.iterdump())==before and len(c['sends'])==1


def test_completed_admission_moves_next_selected_source_into_window(selected_sources):
    c=selected_sources;db=c['db'];before,_=_material_views(db.conn,compact=True)
    initial=[x['hit_id'] for x in before['literature_hits']];priority=reading_priority(db.conn)
    next_identity=priority['hit_ids'][12];first=initial[0]
    source=db.path.parent/'selected-window-source.txt';source.write_text('# Method\n\nA fixed source reports that measured capacity depends on the declared condition.\n\n# Results\n\nThe response remained bounded in the observed condition.\n')
    policy=ObservingPolicy(lambda view:decision_for(view,'admit_evidence',target=first,parameters={'hit_id':first}))
    result,dispatcher=run_policy(db,policy,steps=1,policy_config=policy_config(c['record']),supplement_document=source)
    hit=db.fetchone('SELECT admission_status,admitted_paper_id FROM scout_hits WHERE hit_id=?',(first,))
    assert hit['admission_status']=='admitted',result
    assert research_rounds.allows_paper(db.conn,hit['admitted_paper_id'])
    after,_=_material_views(db.conn,compact=True)
    identities=[x['hit_id'] for x in after['literature_hits']]
    assert len(identities)==12 and next_identity in identities and first not in identities
    assert topic_core.records(db.conn,kind='paper_selection')[-1]['result']==c['result']
    assert db.fetchone('SELECT COUNT(*) n FROM scout_hits')['n']==33


def test_current_round_priority_does_not_adopt_prior_round_selection(selected_sources):
    c=selected_sources;db=c['db'];old=reading_priority(db.conn)
    assert len(old['hit_ids'])==13
    request=make_round_request(db,c['service'],c['service'].current_contract(),predecessor=c['predecessor'])
    later=start_round(db,research_rounds.preview(db.conn,request),key='next-window-round')
    assert later['round_id']!=old['round_id']
    current=reading_priority(db.conn)
    assert current['selection_id'] is None and current['hit_ids']==[]
    visible,_=_material_views(db.conn,compact=True)
    assert visible['literature_hits']==[]
    with research_rounds.historical_scope(db.conn,old['round_id']):
        assert reading_priority(db.conn)==old
    assert len(topic_core.records(db.conn,round_id=old['round_id'],kind='paper_selection'))==1
