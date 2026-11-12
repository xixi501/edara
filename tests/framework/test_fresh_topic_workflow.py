"""Raw-PDF-only rounds run the actual scoped source/Core/DFS/R1/R2 chain.

Model transport for source extraction and Core/X92 is fixed HTTP; startup and
stage fixtures retain their actual journals. The parser converter and public
PDF response are explicit fixed boundaries, not old parsed/scientific results.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import threading
import time

import pytest

from edara.framework.execution.batch import BatchService
from edara.framework.execution.context import execution_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.p1a.client import LiveModelClient, heuristic_fake_linker
from edara.framework.p1a.db import Database
from edara.framework.p1a.parser import DoclingParser, FixtureParser
from edara.framework.p1b.models import WorkItem
from edara.framework.policy import research_rounds, research_scope, topic_core
from edara.framework.policy.bootstrap import bootstrap
from edara.framework.policy.loop import PolicyLoop
from edara.framework.policy.offers import OfferSelection
from edara.framework.policy.runtime import Runtime
from edara.framework.ui.policy_worker import PolicyWorkerManager
from tests.framework.test_execution_operations import _raw
from tests.framework.test_p1a_live_ledger import _profile
from tests.framework.test_policy_bootstrap import factories
from tests.framework.test_policy_offer_integration import reviewers
from tests.framework.test_policy_experiments import PlanAuthor
from tests.framework.test_policy_research_loop import TracingDispatcher
from tests.framework.test_research_plan_workflow import PlanWorkflowPolicy, verify_topic, write_proof
from tests.framework.test_research_rounds import research, make_round_request, start_round, CAP
from tests.framework.test_research_versions import idea_request, approve
from tests.framework.test_topic_core_workflow import OLD, MixedAuthor, MixedEvidence, config_for

OLD_SOURCE='OLD_DERIVED_SOURCE_MUST_NOT_ENTER_FRESH_ROUND'
SEED_RAW=b'%PDF-1.4 original retained source fixture %%EOF'
EXTRA_RAW=b'%PDF-1.4 newly retrieved cross-paper source fixture %%EOF'
QUOTES=[f'Source mechanism {i} has its own measured conditional effect.' for i in (1,2,3)]
SEED_TEXT='\n\n'.join('# Section '+str(i+1)+'\n\n'+q for i,q in enumerate(QUOTES))
QUOTE='The bounded effect reverses when the observation threshold changes.'
CAPTION='Figure 1. A comparison of the bounded response across conditions.'
EXTRA_TEXT='# Threshold measurement\n\n'+QUOTE+'\n\n'+CAPTION


def fixed_boundaries(monkeypatch,tmp_path,trace,*,relation_recovery=False,recover_sources=False,atom_source_recovery=False):
    profile=_profile();monkeypatch.setenv(profile.credential_env,'offline-fixture')
    resources=tmp_path/'parser-resources';resources.mkdir()
    manifest=resources/'resource-manifest.json';manifest.write_text('{}')
    parser_config={'python':sys.executable,'resources':str(resources),'resources_sha256':hashlib.sha256(manifest.read_bytes()).hexdigest()}
    monkeypatch.setattr(DoclingParser,'_verify_resources',lambda *a:None)
    monkeypatch.setattr(DoclingParser,'_verify_environment',lambda *a:None)
    def convert(parser,raw,identity,cached):
        assert raw in {SEED_RAW,EXTRA_RAW}
        value=FixtureParser({SEED_RAW:SEED_TEXT,EXTRA_RAW:EXTRA_TEXT}).parse(raw).model_copy(update={'parser':parser.identity})
        trace.append({'event':'parse','path':str(cached),'raw_sha256':hashlib.sha256(raw).hexdigest()})
        cached.write_bytes(value.model_dump_json().encode());return value
    monkeypatch.setattr(DoclingParser,'_convert',convert)
    def download(url,target,**kwargs):
        if (recover_sources or atom_source_recovery) and url=='https://example.org/unavailable.pdf':
            from edara.framework.domain.contracts import FrameworkError
            from edara.framework.scout.admission import public_http_receipt
            receipt=public_http_receipt(url,url,403,{'Content-Type':'text/html'})
            kwargs['receipt_sink'](receipt)
            trace.append({'event':'source_unavailable','url':url})
            raise FrameworkError('public_source_blocked','Fixed inaccessible source; do not retry')
        assert url=='https://example.org/direct.pdf'
        target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(EXTRA_RAW)
        trace.append({'event':'download','path':str(target)});return target
    monkeypatch.setattr('edara.framework.scout.admission.download_pdf',download)
    class FixedSourceClient:
        def __new__(cls,db,**kwargs):return LiveModelClient(db,profile,budget_microusd=CAP,phase='p1a')
    monkeypatch.setattr('edara.framework.scout.admission.FakeModelClient',FixedSourceClient)
    if relation_recovery:
        from edara.framework.execution import correction
        from tests.framework.test_target_relation_correction import legacy
        output_request=LiveModelClient._output_request
        def delivered_v1(self,system,user,kind,output_contract=None):
            if kind=='atom_evidence_relations':output_contract=legacy()
            if kind=='atom_evidence_screen':
                from edara.framework.policy.atom_evidence import CandidateScreen
                from edara.framework.execution.output_contract import OutputContract
                output_contract=OutputContract(role=kind,schema=CandidateScreen.model_json_schema(),
                    semantic_validator=kind+'/v1',wire_version='schema-only/v1')
            return output_request(self,system,user,kind,output_contract)
        monkeypatch.setattr(LiveModelClient,'_output_request',delivered_v1)
        child=correction._child
        def pause_before_correction(conn,origin,number,material,job_id):
            if (material.get('contract_evolution',{}).get('role')=='atom_evidence_relations'
                    and not any(x['event']=='correction_pause' for x in trace)):
                service=RuntimeService(conn);state=service.get_execution(origin['execution_id'])
                service.control(origin['execution_id'],'pause',expected_control_revision=state['control_revision'],
                    idempotency_key='fixture-pause-before-correction')
                trace.append({'event':'correction_pause','operation_id':origin['operation_id']})
            return child(conn,origin,number,material,job_id)
        monkeypatch.setattr(correction,'_child',pause_before_correction)
        processed = LiveModelClient._processed
        def old_core_interpretation(self, operations, operation_id, *, job_id, kind):
            event = {'topic_core_exploration':'core_local_pause', 'atom_evidence_relations':'source_empty_pause'}.get(kind)
            if event is None or any(x['event']==event for x in trace):
                return processed(self, operations, operation_id, job_id=job_id, kind=kind)
            from edara.framework.execution.output_contract import decode_output, OutputIssue
            with monkeypatch.context() as old:
                if event == 'core_local_pause':
                    old.setattr('edara.framework.execution.output._decode_proof',
                        lambda proof, contract, request=None: decode_output(proof['result'], contract))
                    # Reproduce the historical stop before generic field
                    # recovery existed, then resume under the current path.
                    old.setattr('edara.framework.execution.shape_recovery.eligible',lambda contract:False)
                else:
                    from edara.framework.domain.contracts import FrameworkError
                    def historical(*args, **kwargs):
                        raise FrameworkError('json_recovery_ineligible','Historical parser cannot interpret empty duplicates')
                    old.setattr('edara.framework.execution.operations.OperationService.recover_json',historical)
                try:
                    return processed(self, operations, operation_id, job_id=job_id, kind=kind)
                except OutputIssue:
                    service=RuntimeService(self.db.conn)
                    identity=operations.get(operation_id)['execution_id'];state=service.get_execution(identity)
                    service.control(identity,'pause',expected_control_revision=state['control_revision'],
                        idempotency_key='fixture-pause-'+event)
                    trace.append({'event':event,'operation_id':operation_id})
                    raise
        monkeypatch.setattr(LiveModelClient,'_processed',old_core_interpretation)
    async def send(prepared,configured):
        packet=json.loads(prepared.body['messages'][-1]['content'])
        assert OLD not in json.dumps(packet) and OLD_SOURCE not in json.dumps(packet)
        trace.append({'event':'fixed_http','packet':packet,'thread':threading.get_ident()})
        kind=packet.get('kind')
        if packet.get('mode') in {'source_draft', 'schema_repair'}:
            original=json.loads(packet['original_request']['user'])
            if 'hit_id' in original['candidates'][0]:
                value={'assessments':[{'hit_id':c['hit_id'],'relevant':True,
                    'reason':'The source measures this condition-dependent mechanism','limitations':[]} for c in original['candidates']]}
            else:
                value={'assessments':[{'evidence_id':c['evidence_id'],'actual_relation':'contradicts',
                    'reason':'The measured direction reverses under the bounded condition','conditions':['changed threshold'],
                    'limitations':['No independent replication claim']} for c in original['candidates']]}
            if packet.get('mode') == 'schema_repair':
                repairs=[]
                for spec in packet['repair_specification']:
                    patch={'field':spec['field'],'operation':spec['operation']}
                    if spec['operation']=='set':
                        selected=value
                        for part in spec['path']:selected=selected[part]
                        patch['value']=selected
                    repairs.append(patch)
                value={'repairs':repairs}
        elif kind in {'paper_selection','core_sources_draft','core_sources_review','core_draft','core_review','core_exploration'}:
            material=packet['review_packet']['artifact']
            if kind=='paper_selection':
                value={'items':[{'candidate_id':c['candidate_id'],'verdict':'accepted' if c['source']=='original_input' else 'supporting',
                    'reason':'Re-read the original source in this round' if c['source']=='original_input' else 'Retain discovered metadata without claiming source reading',
                    'limitations':[]} for c in material['candidates']]}
            elif kind=='core_sources_draft':
                selected=next(c for c in material['candidates'] if c['source']=='original_input')
                value={'items':[{'candidate_id':selected['candidate_id'],'role':'core',
                    'reason':'This synthetic source covers all three conditional mechanisms without redundancy',
                    'technical_approach':'Three separately measured source mechanisms',
                    'rq_ids':packet['review_packet']['allowed_rq_ids'],'limitations':[]}],'coverage_gaps':[]}
                if recover_sources and not material.get('source_recovery'):
                    unavailable=next(c for c in material['candidates'] if c.get('url')=='https://example.org/unavailable.pdf')
                    value['items'].append({**value['items'][0],'candidate_id':unavailable['candidate_id'],
                        'reason':'Independent candidate mechanism to compare with the original source'})
            elif kind=='core_sources_review':
                chosen=[item['candidate_id'] for item in material['core_sources']['items'] if item['role']=='core']
                value={'verdict':'accepted','findings':[{'criterion':criterion,'candidate_ids':chosen,
                    'verdict':'accepted','reason':'Independently compare full candidates for relevance, coverage and redundancy; fewer than twelve is sufficient in this fixture'}
                    for criterion in ('topic_relevance','technical_coverage','redundancy','selection_bound')]}
            elif kind=='core_draft':
                value={'items':[{'atom_id':a['atom_id'],'role':'core','reason':'A distinct conditional source mechanism',
                    'rq_ids':packet['review_packet']['allowed_rq_ids'],'limitations':[]} for a in material['atoms']],
                    'merges':[],'coverage_gaps':[]}
                portfolio=material.get('core_portfolio')
                if portfolio and len(material['atoms'])<portfolio['target_min_core_atoms']:
                    value['portfolio_gaps']=[{'dimension':'core_count',
                        'target_min':portfolio['target_min_core_atoms'],
                        'reason':'The fixed source fixture supports fewer nonredundant core atoms than the target floor'}]
            elif kind=='core_review':
                value={'verdict':'accepted','findings':[{'criterion':c,'atom_ids':[a['atom_id'] for a in material['atoms']],
                    'verdict':'accepted','reason':'Independently checked newly parsed exact source quotes and conditions',
                    'source_refs':[s['source_ref'] for s in material['sources']]}
                    for c in ('source_semantics','unit_conditions','relevance','deduplication','coverage')]}
            else:
                evidence=material['exploration']
                assert not evidence['pending'] and not evidence['unknown']
                if not evidence['facts']:
                    from edara.framework.policy.topic_core_contracts import exploration_unavailable_sources
                    assert exploration_unavailable_sources(material)
                value={'atom_id':material['target']['atom_id'],'verdict':'sufficient' if evidence['facts'] else 'gap',
                    'query_refs':[x['query_ref'] for x in evidence['queries']],
                    'read_refs':[x['read_ref'] for x in evidence['reads']],
                    'fact_refs':[x['fact_ref'] for x in evidence['facts']],
                    # Facts carry exact system-verified Review bindings; the
                    # independent model need not transcribe those IDs twice.
                    'review_refs':[],
                    'reason':'New-round source reads and independent relation assessments delimit this exact mechanism.',
                    'verdict_reason':'This supports only the measured mechanism; broader transfer remains unestablished.',
                    'developments':['The measured response changes with the observation threshold.'],
                    'applicability':['Only the explicit fixture conditions.'],'limitations':['No experiment or population effect established.'],
                    'gap':{'explored_scope':'The explicit fixture conditions',
                        'exploration_basis':'The cited search, reading and relation receipts',
                        'unresolved_question':'Whether the effect transfers beyond these conditions',
                        'not_established':['No population effect or transfer outcome is established']},
                    'next_searches':[]}
                if material.get('exploration_contract')=='core-exploration/v2':
                    fact_refs=[x['fact_ref'] for x in evidence['facts']]
                    value['relation_coverage']=[
                        {'relation':'support','status':'found' if fact_refs else 'insufficient',
                         'evidence_refs':fact_refs[:1],'reason':'Exact reviewed relation evidence for the mechanism'},
                        {'relation':'counterexample','status':'not_observed','evidence_refs':[],
                         'reason':'No reviewed counterexample in this bounded fixture'},
                        {'relation':'boundary','status':'found' if evidence['reads'] else 'insufficient','evidence_refs':[x['read_ref'] for x in evidence['reads'][:1]],
                         'reason':'Only the measured source conditions are supported'},
                        {'relation':'extension','status':'not_applicable','evidence_refs':[],
                         'reason':'The fixture does not establish transfer beyond its scope'},
                    ]
        elif 'section_text' in packet:
            text=packet['section_text'].strip()
            if packet.get('evidence_target'):
                atom_count=int(packet['evidence_target']['limits'].get('max_atoms_per_section',4))
                value={'atoms':[{'claim':'Evidence unit '+str(i),'mechanism':'Conditional variant '+str(i),
                    'conditions':['Changed threshold'],'effect':'A bounded reversal','limitations':['Fixed source unit'],'quote':QUOTE}
                    for i in range(atom_count)],'statements':[{'claim':text,'quote':text,'metric':'bounded response',
                        'conditions':['changed threshold']} for text in (QUOTE,CAPTION)]}
            else:
                value={'atoms':[{'claim':text,'mechanism':'Mechanism '+str(QUOTES.index(text)+1),
                    'conditions':['Condition '+str(QUOTES.index(text)+1)],'effect':'A measured conditional effect','limitations':['Fixed source'],'quote':text}],
                    'statements':[{'claim':text,'quote':text,'metric':'bounded response','conditions':['source-specific']}]}
        elif 'atoms' in packet and 'statements' in packet:
            value=heuristic_fake_linker(json.dumps(packet))
        elif 'sections' in packet:
            value={'section_ids':[s['section_id'] for s in packet['sections']][:1],'reason':'Read the exact measured threshold statement'}
        elif 'candidates' in packet and packet['candidates'] and 'hit_id' in packet['candidates'][0]:
            value={'assessments':[{'hit_id':c['hit_id'],'relevant':True,'reason':'The source measures this condition-dependent mechanism','limitations':[]} for c in packet['candidates']]}
            if relation_recovery and not any(x['event']=='screen_defect' for x in trace):
                value['assessments'].append({**value['assessments'][0],'hit_id':'foreign-source'})
                trace.append({'event':'screen_defect'})
        elif 'candidates' in packet:
            value={'assessments':[{'evidence_id':c['evidence_id'],'actual_relation':'contradicts',
                'reason':'The measured direction reverses under the bounded condition','conditions':['changed threshold'],
                'limitations':['No independent replication claim']} for c in packet['candidates']]}
            if relation_recovery and not any(x['event']=='relation_defect' for x in trace):
                value['assessments'].append({**value['assessments'][0],'evidence_id':'foreign-candidate'})
                trace.append({'event':'relation_defect'})
        elif packet.get('protocol') == 'cross-relation-review-batch/v1':
            assert all(item['target_kind']=='cross_relation' for item in packet['items'].values()),packet
            value={'assessments':{identity:{'verdict':'accepted_with_limits',
                'scores':{'support':4,'specificity':4},
                'findings':[{'code':'bounded','message':'Only the measured condition is supported'}],
                'reason':'The exact new source quote supports this scoped relation'}
                for identity in packet['items']}}
        else:
            assert packet['target_kind']=='cross_relation',packet
            value={'verdict':'accepted_with_limits','scores':{'support':4,'specificity':4},
                'findings':[{'code':'bounded','message':'Only the measured condition is supported'}],
                'reason':'The exact new source quote supports this scoped relation'}
        content=json.dumps(value)
        if relation_recovery and 'candidates' in packet and packet['candidates'] and 'evidence_id' in packet['candidates'][0] and not any(x['event']=='empty_members' for x in trace):
            content=content.replace('"limitations": [', '"limitations": "", "limitations": [', 1)
            trace.append({'event':'empty_members'})
        if (relation_recovery and 'candidates' in packet and packet['candidates'] and 'hit_id' in packet['candidates'][0]
                and not any(x['event']=='identical_fields' for x in trace)):
            content='```json\n'+content.replace('"relevant": true','"relevant": true, "relevant": true')+'\n```'
            trace.append({'event':'identical_fields'})
        return _raw(prepared,content=content,model=configured.model)
    monkeypatch.setattr('edara.framework.providers.live.send_raw',send)
    return profile,parser_config


def prepare_fresh_case(parent,profile,*,focused=False):
    parent.mkdir(parents=True)
    generator=research.__wrapped__(parent);db,service,contract=next(generator)
    try:
        db.execute("UPDATE papers SET title=? WHERE paper_id='p'",(OLD_SOURCE,));db.conn.commit()
        old=service.create_version(idea_request(contract).model_copy(update={'payload':{**idea_request(contract).payload,'prediction':OLD}}))
        approve(db,service,old)
        runtime=RuntimeService(db.conn)
        with execution_scope(db,kind='policy',config={'mode':'fake'},budget_microusd=CAP) as previous:
            runtime.finish(previous['execution_id'],'completed',result={'status':'historical_fixture'})
        workspace=db.path.parent;source=workspace/'original.pdf';source.write_bytes(SEED_RAW)
        topic=workspace/'topic.json';value=json.loads(topic.read_text());sha=hashlib.sha256(SEED_RAW).hexdigest()
        value['documents']=[{'path':str(source),'sha256':sha,'title':'Original source'}];topic.write_text(json.dumps(value))
        old_files={n:(workspace/n).read_bytes() for n in ('topic.json','bootstrap-request.json','bootstrap.json')}
        protected={t:[dict(x) for x in db.conn.execute('SELECT * FROM '+t+' ORDER BY rowid')]
            for t in ('papers','sections','evidence','relations','reviews','research_versions','research_review_bundles','research_review_attempts')}
        request=make_round_request(db,service,contract,predecessor=previous['execution_id'],paper_ids=())
        request.update(processing_policy=research_rounds.FRESH_PROCESSING,input_document_sha256s=[sha])
        if focused:
            request['research_scope'] = research_scope.focused()
        else:
            request['fresh_search_allowance'] = {'max_rounds':3,'max_sections':1,'max_atoms_per_section':16}
        receipt=start_round(db,research_rounds.preview(db.conn,request))
        before=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
        calls=[]
        boot=bootstrap(workspace.parent,contract['payload']['topic'],files=[source],mode='fake',round_id=receipt['round_id'],
            budget_microusd=CAP,evidence_search_policy=research_rounds.POLICY,**factories(calls))
        assert boot['status']=='bootstrapped' and len(calls)==2
        assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']==before+2
        assert service.snapshot()['artifacts']==[]
        assert not research_rounds.allows_paper(db.conn,'p')
        return workspace,receipt,{'old_version_id':old['version_id'],'protected':protected,'files':old_files,'startup':boot}
    finally:generator.close()


class Search:
    def __init__(self):self.requests=[]
    def search(self,query,**kwargs):
        self.requests.append(query)
        if query=='mechanism query':
            return [WorkItem(source='crossref',external_id='10.1000/direct',title='Threshold evidence',authors='Fixture',year='2026',
                url='https://example.org/direct.pdf',abstract='A condition-dependent reversal directly measures the target.')]
        return [WorkItem(source='fixture',external_id='seed-metadata',title='Original source',authors='Fixture',year='2026',
            url='https://example.org/seed.pdf',abstract='Three conditional mechanisms in the original input.')]


class FreshCoreThenPlan(PlanWorkflowPolicy):
    def __init__(self,db,**kwargs):super().__init__(**kwargs);self.db=db;self.core_entered=False
    def select(self,offers,observation,**kwargs):
        assert OLD not in json.dumps(observation) and OLD_SOURCE not in json.dumps(observation)
        if not self.core_entered:
            self.core_entered=True
            if self.barrier:self.barrier.wait(timeout=30)
            self.barrier=None
        enabled=[o for o in offers if o['enabled']];core=observation['topic_core']
        if not core['usable_for_idea']:
            assert not any(o['action']=='author_artifact' for o in enabled)
            self.observations.append(deepcopy(observation));assert len(self.observations)<55
            if not core['topic_search']['completed']:
                offer=next(o for o in enabled if o['action']=='seek_evidence' and o['operation']!='atom_evidence')
                task={'problem_refs':[k for k,v in offer['catalog'].items() if v['kind']=='problem'],'queries':['initial topic query'],'max_results':2,
                    'approach':'Search the Topic before any new core choice.','expected_information':'A current-round ordinary query receipt and actual result handling.'}
            elif core['stage'] in {'paper_selection','core_sources_selection','core_sources_review','core_sources_revision','core_selection','core_review','core_revision'}:
                operation={'paper_selection':'paper_selection','core_sources_selection':'core_sources_draft','core_sources_review':'core_sources_review','core_sources_revision':'core_sources_draft','core_selection':'core_draft','core_review':'core_review','core_revision':'core_draft'}[core['stage']]
                offer=next(o for o in enabled if o['action']=='organize_evidence' and o['parameters']['core_operation']==operation)
                task={'purpose':'Complete the independent new-round portfolio stage.'}
            elif core['stage']=='source_reading':
                batch=next((o for o in enabled if o['action']=='organize_evidence'
                            and o['parameters'].get('core_operation')=='process_core_sources'),None)
                if batch:
                    offer=batch
                    task={'purpose':'Process every independently reviewed core source in bounded parallel batches.'}
                else:
                    assert observation['staged_documents'], 'Frozen original PDFs must stay visible before fresh parsing'
                    matching=[o for o in enabled if o['action']=='admit_evidence' and o['parameters'].get('source')=='uploads']
                    assert matching, 'The frozen original PDF must have a source-admission Offer'
                    offer=matching[0]
                    task={'purpose':'Parse and extract the retained original PDF anew in this round.'}
            else:
                assessment=next((o for o in enabled if o['action']=='organize_evidence' and o['parameters']['core_operation']=='core_exploration'),None)
                if assessment:offer=assessment;task={'purpose':'Independently assess this exact core using new-round exploration.'}
                else:
                    pending={m['atom_id'] for m in core['members'] if m['state'] not in {'sufficient','gap'}}
                    batch=next((o for o in enabled if o['operation']=='atom_evidence_batch'),None)
                    if batch:
                        offer=batch;members=[]
                        aliases={item['id']:alias for alias,item in batch['catalog'].items() if item['kind']=='evidence'}
                        for target in batch['parameters']['targets']:
                            identity=target['atom_id']
                            if identity not in pending or len(members)>=3:continue
                            existing=target.get('existing_needs') or []
                            need=existing[0]['target']['requested_need'] if existing else (target['available_needs'][0] if target['available_needs'] else None)
                            if need is None:continue
                            scope=(existing[0]['target']['search_scope'] if existing
                                   else 'Explore the precise mechanism and its measured boundary across papers')
                            members.append({'target_ref':aliases[identity],'requested_need':need,
                                'search_scope':scope,
                                'queries':[f'mechanism query {index}' for index in range(4)],
                                'max_results':1,'problem_refs':[],
                                'approach':'Obtain fresh source readings and independent relationship assessments.',
                                'expected_information':'A source-bound cross-paper relation with explicit restrictions.'})
                        task={'members':members}
                    else:
                        offer=next(o for o in enabled if o['operation']=='atom_evidence' and o['parameters']['identity'] in pending)
                        task={'problem_refs':[],'queries':['mechanism query'],'max_results':2,'requested_need':'support',
                            'search_scope':'Explore the precise mechanism and its measured boundary across papers',
                            'approach':'Obtain fresh source readings and independent relationship assessments.',
                            'expected_information':'A source-bound cross-paper relation with explicit restrictions.'}
            selected=OfferSelection(offer_id=offer['offer_id'],reason='Rebuild every core before any new scientific draft.',research_task=task)
            self.selections.append(selected.model_dump(mode='json'));return selected
        selected=super().select(offers,observation,**kwargs)
        offer=next(o for o in offers if o['offer_id']==selected.offer_id)
        core_ids={m['atom_id'] for m in core['members']}
        if offer['action'] in {'author_artifact','assess_evidence'}:
            task=dict(selected.research_task)
            task['evidence_refs']=[a for a in task.get('evidence_refs',[]) if offer['catalog'][a]['id'] in core_ids]
            selected=selected.model_copy(update={'research_task':task});self.selections[-1]=selected.model_dump(mode='json')
        if offer['action']=='conclude':
            aliases={v['id']:k for k,v in offer['catalog'].items() if v['kind']=='search'}
            dispositions=[{'search_refs':[aliases[s['job_id']]],'outcome':'deferred','source_refs':[],
                'reason':'Keep metadata discovery distinct from exact Core/X92 source-reading and review receipts.'}
                for s in observation['run_requirements']['searches']]
            selected=selected.model_copy(update={'research_task':{**selected.research_task,'search_dispositions':dispositions}})
            self.selections[-1]=selected.model_dump(mode='json')
        return selected


def factory_for(profile,parser_config,trace,instances,*,parallel=False):
    barrier=threading.Barrier(2) if parallel else None
    def factory(workspace,config):
        workspace=Path(workspace);db=Database(workspace/'research.db')
        live=LiveModelClient(db,profile,budget_microusd=CAP,phase='p2')
        author=MixedAuthor(db,live)
        policy=FreshCoreThenPlan(db,trace=trace,case_id=workspace.name,barrier=barrier)
        actual_reviewers=reviewers(db)
        for reviewer in actual_reviewers:
            original=reviewer.client.response
            def safe(packet,original=original):
                assert OLD not in json.dumps(packet)
                return original(packet)
            reviewer.client.response=safe
        dispatcher=TracingDispatcher(workspace,mode='fake',scout_search=Search(),
            evidence_assessor=MixedEvidence(db,live),reviewers=actual_reviewers,
            p2_clients={'idea':author,'method':author,'cross':live,'critic':live},p3_editor=author,
            experiment_clients={'experiment_plan':PlanAuthor(db)},
            admission_mode='fake',admission_model_config=profile.model_dump(mode='json'),parser_config=parser_config)
        instances.append({'workspace':workspace,'db':db,'policy':policy,'dispatcher':dispatcher,'thread':threading.get_ident()})
        return Runtime(policy,policy,dispatcher,memory=db,config=config)
    return factory


def fresh_config(receipt,profile):
    result={**config_for(receipt,profile),'processing_policy':research_rounds.FRESH_PROCESSING,
        'atom_evidence_limits':receipt['fresh_search_allowance']}
    scope=(receipt.get('request') or {}).get('research_scope')
    if scope is not None:
        result.update(research_scope=scope,max_parallel_tasks=3,
            source_selection_policy={'protocol':'topic-core-sources/v1',
                                     'max_sources':scope['max_core_sources']},
            account_limits={profile.account_id:{'concurrent':3}})
    return result


def verify_fresh(workspace,receipt,baseline,instances,trace):
    proof=verify_topic(workspace,instances);db=Database(workspace/'research.db')
    try:
        core=topic_core.projection(db.conn);members={m['atom_id'] for m in core['members']}
        assert core['usable_for_idea'] and core['counts']['required']==core['counts']['reviewed']==3
        assert core['counts']['evidence_units']==16
        assert all(m['assessment']['explanatory_annotations'][0]['value'] ==
            'This supports only the measured mechanism; broader transfer remains unestablished.' for m in core['members'])
        projections=[json.loads(row['payload']) for row in db.fetchall("SELECT payload FROM events WHERE kind='source_endpoints_projected'")]
        assert len(projections)==3 and all(len(p['excluded'])==1 for p in projections)
        rejected={p['excluded'][0]['evidence_id'] for p in projections}
        assert all(not rejected.intersection(p['evidence_ids']) for p in projections)
        assert not members&{e['evidence_id'] for e in baseline['protected']['evidence']}
        for name,original in baseline['protected'].items():
            current=[dict(x) for x in db.conn.execute('SELECT * FROM '+name+' ORDER BY rowid')]
            assert current[:len(original)]==original,name
        assert {n:(workspace/n).read_bytes() for n in baseline['files']}==baseline['files']
        parsed=[x for x in trace if x['event']=='parse' and str(workspace) in x['path']]
        assert len(parsed)==2
        assert {x['raw_sha256'] for x in parsed}=={hashlib.sha256(SEED_RAW).hexdigest(),hashlib.sha256(EXTRA_RAW).hexdigest()}
        assert all('/research-rounds/'+receipt['round_id']+'/' in x['path'] for x in parsed)
        for atom in members:
            row=db.fetchone('SELECT paper_id,job_id FROM evidence WHERE evidence_id=?',(atom,))
            assert research_rounds.paper_processing_scope(db.conn,row['paper_id'])==receipt['round_id']
            assert research_rounds.job_in_round(db.conn,row['job_id'])
        dispatches=[d for item in instances if item['workspace']==workspace for d in item['dispatcher'].dispatched]
        first_author=next(i for i,d in enumerate(dispatches) if d['action']=='author_artifact')
        assessments=[i for i,d in enumerate(dispatches) if d['parameters'].get('core_operation')=='core_exploration']
        assert len(assessments)==3+sum(x['event']=='core_local_pause' for x in trace) and max(assessments)<first_author
        targets=[d['parameters']['evidence_target'] for d in dispatches[:first_author] if d['parameters'].get('evidence_target')]
        assert len({t['need_id'] for t in targets})==3
        assert len(targets)==3+sum(x['event'] in {'correction_pause','source_empty_pause'} for x in trace)
        assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atom_evidence_relations'")['n']==3
        assert RuntimeService(db.conn).budget()['limit_microusd']==CAP
        return {**proof,'fresh_core_atom_ids':sorted(members),'parse_invocations':2,'old_history_unchanged':True,'all_core_before_author':True}
    finally:db.close()


def test_single_fresh_topic_rebuilds_all_derived_stages_to_first_plan(tmp_path,monkeypatch):
    trace=[];instances=[];profile,parser_config=fixed_boundaries(monkeypatch,tmp_path,trace,relation_recovery=True)
    workspace,receipt,baseline=prepare_fresh_case(tmp_path/'single',profile)
    config=fresh_config(receipt,profile);runtime=factory_for(profile,parser_config,trace,instances)(workspace,config)
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,audit_model=runtime.audit,config=config)
        result=loop.run();assert result['status']=='paused',result
        frozen={table:[dict(r) for r in runtime.memory.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                for table in ('execution_raw_responses','execution_attempts','execution_processing','reviews')}
        service=RuntimeService(runtime.memory.conn);state=service.get_execution(loop.execution_id)
        service.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],
                        idempotency_key='fixture-resume-correction')
        # Reproduce the old global-snapshot rule through the normal loop. It
        # writes its own stale result; no fixture SQL repairs the task status.
        update=PolicyLoop._update_step
        def stop_after_old_stale(self,step_id,**changes):
            result=update(self,step_id,**changes)
            if changes.get('status')=='stale':
                state=service.get_execution(self.execution_id)
                service.control(self.execution_id,'pause',expected_control_revision=state['control_revision'],
                                idempotency_key='fixture-pause-old-global-stale')
            return result
        with monkeypatch.context() as old:
            old.setattr(PolicyLoop,'_continuing_source',lambda *args:False)
            old.setattr(PolicyLoop,'_update_step',stop_after_old_stale)
            paused=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
                audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
            assert paused['status']=='paused',paused
        assert runtime.memory.fetchone("SELECT COUNT(*) n FROM policy_steps WHERE status='stale' AND action='seek_evidence'")['n']==1
        state=service.get_execution(loop.execution_id)
        service.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],
                        idempotency_key='fixture-resume-task-bound-source')
        result=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
            audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
        for event in ('source_empty_pause','core_local_pause'):
            assert result['status']=='paused' and any(x['event']==event for x in trace),result
            original_core=next(x['operation_id'] for x in trace if x['event']==event)
            original_call=dict(runtime.memory.fetchone('SELECT * FROM calls WHERE call_id=?',(original_core,)))
            state=service.get_execution(loop.execution_id)
            service.control(loop.execution_id,'resume',expected_control_revision=state['control_revision'],
                            idempotency_key='fixture-resume-'+event)
            result=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
                audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
            assert dict(runtime.memory.fetchone('SELECT * FROM calls WHERE call_id=?',(original_core,)))==original_call
        assert runtime.memory.fetchone('SELECT COUNT(*) n FROM policy_topic_core_records WHERE call_id=?',(original_core,))['n']==1
        assert runtime.memory.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='topic_core_exploration'")['n']==3
        assert result['status']=='plan_reviewed',result
        for table,old in frozen.items():
            current=[dict(r) for r in runtime.memory.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
            assert all(row in current for row in old),table
        assert runtime.memory.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n']==2
        reconsidered=runtime.memory.fetchone("SELECT payload FROM events WHERE kind='source_task_reconsidered'")
        assert json.loads(reconsidered['payload'])['original_error']=='Scientific inputs changed before action audit'
        assert runtime.memory.fetchone("SELECT COUNT(*) n FROM execution_processing WHERE processor_version='model-json-identical-members/v1'")['n']==1
        proof=verify_fresh(workspace,receipt,baseline,instances,trace)
        count=runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']
        replay=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
            audit_model=runtime.audit,config=config,run_id=loop.run_id,resume=True).run()
        assert replay['status']=='completed' and runtime.memory.fetchone('SELECT COUNT(*) n FROM calls')['n']==count
        write_proof(tmp_path,'fresh-topic-single-proof.json',{**proof,'replay_new_calls':0,'real_model_calls':0,
            'captured_v1_draft_corrected_by_original_consumer':True,'pause_resume_preserved_paid_work':True,
            'correction_calls':2,'source_screen_contract_corrected':True,
            'original_stale_task_reconsidered':True,'identical_members_recovered_locally':True})
    finally:runtime.close()


def test_parallel_fresh_topics_keep_reprocessing_and_plan_terminals_isolated(tmp_path,monkeypatch):
    trace=[];instances=[];profile,parser_config=fixed_boundaries(monkeypatch,tmp_path,trace)
    cases=[prepare_fresh_case(tmp_path/name,profile) for name in ('parallel-a','parallel-b')]
    manager=PolicyWorkerManager(runtime_factory=factory_for(profile,parser_config,trace,instances,parallel=True))
    batch=BatchService(tmp_path/'batch-registry.db',worker_manager=manager)
    try:
        batch.create({'batch_id':'fresh-core-offline','authorized_total_microusd':2*CAP,'max_active_topics':2,
            'accounts':[{'account_id':profile.account_id,'base_url':profile.base_url,'credential_env':profile.credential_env,'capacity':2}],
            'entries':[{'entry_id':'case-'+str(i),'workspace':str(w),'allocation_microusd':CAP,'config':fresh_config(r,profile)}
                for i,(w,r,b) in enumerate(cases)]},idempotency_key='fresh-core-offline')
        batch.start();deadline=time.monotonic()+600
        while time.monotonic()<deadline:
            result=batch.snapshot('fresh-core-offline')
            if all(e['status']=='plan_reviewed' for e in result['entries']):break
            if any(e['status'] in {'failed','stopped'} for e in result['entries']):raise AssertionError(result)
            for item in instances:
                observed=Database(item['workspace']/'research.db')
                try:
                    run=observed.fetchone('SELECT status,error FROM policy_runs ORDER BY rowid DESC LIMIT 1')
                    if run and run['status'] in {'output_blocked','dispatch_failed','invalid_decision','audit_failed','technical_blocked'}:raise AssertionError(dict(run))
                finally:observed.close()
            threading.Event().wait(.1)
        else:raise AssertionError(result)
        proofs=[verify_fresh(w,r,b,instances,trace) for w,r,b in cases]
        assert len({x['thread'] for x in instances})==2
        assert all(e['goal_verified'] and e['completion_origin']=='this_execution' for e in result['entries'])
        write_proof(tmp_path,'fresh-topic-parallel-proof.json',{'topics':proofs,'batch':result,'real_model_calls':0})
    finally:batch.close()


def test_bounded_core_sources_keep_all_core_gate_and_reach_first_plan(tmp_path,monkeypatch):
    original_config=fresh_config
    monkeypatch.setitem(globals(),'fresh_config',lambda receipt,profile:{**original_config(receipt,profile),
        'source_selection_policy':{'protocol':'topic-core-sources/v1','max_sources':12}})
    test_single_fresh_topic_rebuilds_all_derived_stages_to_first_plan(tmp_path,monkeypatch)
    databases=list((tmp_path/'single').rglob('research.db'));assert len(databases)==1
    db=Database(databases[0])
    try:
        projection=topic_core.projection(db.conn)
        selection=projection['source_selection']
        records=topic_core.records(db.conn,kind='core_sources_draft')
        reviews=topic_core.records(db.conn,kind='core_sources_review')
        assert len(records)==len(reviews)==1 and reviews[0]['status']=='accepted'
        core_items=[item for item in records[0]['result']['items'] if item['role']=='core']
        assert len(core_items)==1
        assert projection['counts']['required']==projection['counts']['reviewed']==3
        selected_ids={item['candidate_id'] for item in core_items}
        candidates=records[0]['packet']['review_packet']['artifact']['candidates']
        assert len(candidates)>len(selected_ids)
        initial_aux={item['candidate_id'] for item in candidates if item['candidate_id'] not in selected_ids}
        actual_hits={json.loads(row['decision_json']).get('parameters',{}).get('hit_id')
            for row in db.fetchall("SELECT decision_json FROM policy_steps WHERE action='admit_evidence'")}
        assert not initial_aux & actual_hits
        write_proof(tmp_path,'bounded-core-sources-plan-proof.json',{'core_source_count':1,'source_review':'accepted',
            'candidate_count':len(candidates),'unselected_initial_sources_not_read':True,'core_atoms':3,
            'all_core_reviewed_before_idea':True,'status':'plan_reviewed','implementation_or_experiment_dispatches':0,'real_model_calls':0})
    finally:db.close()


@pytest.mark.parametrize('recover_sources',[False,True,'atom','atom_legacy','arxiv_redirect','empty_collection','multiple_gaps','delivery_boundaries','core_progress','source_rejection','review_syntax','batch_claim'],
                         ids=['ordinary','source-recovery','atom-source-recovery','failed-batch-recovery','arxiv-redirect','empty-collection','multiple-gaps','delivery-boundaries','core-progress','source-rejection','review-syntax','batch-claim'])
def test_focused_parallel_fresh_round_reaches_first_plan(tmp_path,monkeypatch,recover_sources):
    from edara.framework.scout.admission import download_pdf
    trace=[];instances=[]
    redirect_recovery = recover_sources == 'arxiv_redirect'
    empty_recovery = recover_sources == 'empty_collection'
    multiple_gaps = recover_sources == 'multiple_gaps'
    delivery_boundaries = recover_sources == 'delivery_boundaries'
    batch_claim = recover_sources == 'batch_claim'
    core_progress = recover_sources == 'core_progress'
    source_rejection = recover_sources == 'source_rejection'
    review_syntax = recover_sources == 'review_syntax'
    historical_failure=recover_sources=='atom_legacy'
    atom_source_recovery=recover_sources in {'atom','atom_legacy'}
    recover_sources=recover_sources is True
    profile,parser_config=fixed_boundaries(monkeypatch,tmp_path,trace,recover_sources=recover_sources,
                                         atom_source_recovery=atom_source_recovery or empty_recovery)
    gap_outputs = {}
    fenced_outputs = []
    removed_cores = []
    rejected_source_reports = []
    syntax_reports, syntax_repairs = [], []
    if review_syntax:
        import base64
        from edara.framework.providers import live as provider
        original_send = provider.send_raw
        async def damaged_review(prepared, configured):
            packet = json.loads(prepared.body['messages'][-1]['content'])
            if packet.get('mode') == 'schema_repair' and json.loads(packet['original_request']['user']).get('kind') == 'core_review':
                syntax_repairs.append(packet)
                assert len(packet['repair_specification']) == 1
                assert not {'previous_output','original_output'} & set(packet)
                patches=[]
                for spec in packet['repair_specification']:
                    value=syntax_reports[0]
                    for part in spec['path']: value=value[part]
                    patches.append({'field':spec['field'],'operation':'set','value':value})
                return _raw(prepared,model=configured.model,content=json.dumps({'repairs':patches}))
            response = await original_send(prepared, configured)
            if packet.get('kind') == 'core_review':
                value = json.loads(json.loads(base64.b64decode(response.body_base64))['choices'][0]['message']['content'])
                syntax_reports.append(deepcopy(value))
                value['findings'][0]['atom_ids'][0]='mistyped-reference'
                content=json.dumps(value).replace('"reason":', '"reason "bridge":"":', 1)
                return _raw(prepared,model=configured.model,content=content)
            return response
        monkeypatch.setattr(provider, 'send_raw', damaged_review)
    if source_rejection:
        import base64
        from edara.framework.providers import live as provider
        original_send = provider.send_raw
        async def reject_incomplete_coverage(prepared, configured):
            packet = json.loads(prepared.body['messages'][-1]['content'])
            response = await original_send(prepared, configured)
            material = packet.get('review_packet', {}).get('artifact', {})
            value = json.loads(json.loads(base64.b64decode(response.body_base64))['choices'][0]['message']['content'])
            if packet.get('kind') == 'core_sources_review' and not rejected_source_reports:
                value = {'verdict':'needs_revision','findings':[{'criterion':'technical_coverage',
                    'candidate_ids':[material['core_sources']['items'][0]['candidate_id']],
                    'verdict':'needs_revision','reason':'Disclose the unmeasured transfer boundary as a coverage gap.'}]}
                rejected_source_reports.append(value)
            elif packet.get('kind') == 'core_sources_draft' and material.get('source_revision_context'):
                value['coverage_gaps'] = [{'rq_id':packet['review_packet']['allowed_rq_ids'][0],
                    'reason':'The source does not measure transfer beyond its original conditions.'}]
            else:
                return response
            return _raw(prepared, model=configured.model, content=json.dumps(value))
        monkeypatch.setattr(provider, 'send_raw', reject_incomplete_coverage)
    if core_progress:
        import base64
        from edara.framework.providers import live as provider
        original_send = provider.send_raw
        async def revise_blocked_core(prepared, configured):
            packet = json.loads(prepared.body['messages'][-1]['content'])
            response = await original_send(prepared, configured)
            material = packet.get('review_packet', {}).get('artifact', {})
            if packet.get('kind') == 'core_draft' and material.get('core_recovery'):
                value = json.loads(json.loads(base64.b64decode(response.body_base64))['choices'][0]['message']['content'])
                required = material['core_recovery']['required_noncore_ids']
                assert required and material['core_recovery']['remaining_proposals'] == 2
                removed_cores.extend(required)
                for member in value['items']:
                    if member['atom_id'] in required:
                        member.update(role='supporting', reason='Preserve the claim but remove an isolated required dependency; no scientific refutation is inferred')
                return _raw(prepared, model=configured.model, content=json.dumps(value))
            return response
        monkeypatch.setattr(provider, 'send_raw', revise_blocked_core)
    if delivery_boundaries:
        import base64
        from edara.framework.providers import live as provider
        original_send = provider.send_raw
        async def fenced_extraction(prepared, configured):
            response = await original_send(prepared, configured)
            content = json.loads(base64.b64decode(response.body_base64))['choices'][0]['message']['content']
            value = json.loads(content)
            if not fenced_outputs and 'atoms' in value and 'statements' in value:
                fenced_outputs.append(value)
                return _raw(prepared, model=configured.model, content='```json\n'+content+
                    '\n```\nThis is source-specific evidence only; independent applicability still requires review.')
            return response
        monkeypatch.setattr(provider, 'send_raw', fenced_extraction)
    if multiple_gaps:
        import base64
        from edara.framework.providers import live as provider
        original_send = provider.send_raw
        async def preserve_gaps(prepared, configured):
            packet = json.loads(prepared.body['messages'][-1]['content'])
            response = await original_send(prepared, configured)
            if packet.get('kind') in {'core_sources_draft', 'core_draft'}:
                value = json.loads(json.loads(base64.b64decode(response.body_base64))['choices'][0]['message']['content'])
                value['coverage_gaps'] = [{'rq_id': packet['review_packet']['allowed_rq_ids'][0], 'reason': reason}
                    for reason in ('A separate mechanism remains unrepresented.', 'Cost measurements remain incomplete.')]
                gap_outputs[packet['kind']] = value['coverage_gaps']
                return _raw(prepared, model=configured.model, content=json.dumps(value))
            return response
        monkeypatch.setattr(provider, 'send_raw', preserve_gaps)
    empty_outputs = []
    if empty_recovery:
        import base64
        from edara.framework.providers import live as provider
        original_send = provider.send_raw
        async def missing_reads(prepared, configured):
            packet = json.loads(prepared.body['messages'][-1]['content'])
            response = await original_send(prepared, configured)
            if packet.get('kind') == 'core_exploration' and not packet['review_packet']['artifact']['exploration']['reads']:
                value = json.loads(json.loads(base64.b64decode(response.body_base64))['choices'][0]['message']['content'])
                value['read_refs'] = ['failed-read-is-not-evidence']
                value['reason'] = 'Search completed with an unavailable source; no independent read or support is established.'
                empty_outputs.append(value)
                return _raw(prepared, model=configured.model, content=json.dumps(value))
            return response
        monkeypatch.setattr(provider, 'send_raw', missing_reads)
    if redirect_recovery:
        import httpx
        from tests.framework.test_public_pdf_admission import fixed_http
        def public_pdf(request):
            if request.url.host == 'example.org':
                return httpx.Response(302, headers={'location': 'https://arxiv.org/abs/2601.01234v2.pdf'})
            if request.url.path.endswith('.pdf'):
                return httpx.Response(301, headers={'location': request.url.path[:-4]})
            assert str(request.url) == 'https://arxiv.org/pdf/2601.01234v2'
            return httpx.Response(200, content=EXTRA_RAW)
        _, public_requests, _ = fixed_http(monkeypatch, public_pdf)
        monkeypatch.setattr('edara.framework.scout.admission.download_pdf', download_pdf)
    def worker_clients(db, config, budget):
        live=LiveModelClient(db,profile,budget_microusd=budget,phase='p2')
        return {'cross':MixedEvidence(db,live),'critic':live,
                'atomize':live,'canonical':live,'gap':live,'idea':live,'method':live}
    monkeypatch.setattr('edara.framework.policy.runtime._p2_clients', worker_clients)
    def focused_search(self, query, **kwargs):
        self.requests.append(query)
        if query.startswith('unavailable collection'):
            return [WorkItem(source='fixture',external_id='unavailable-source',title='Unavailable measurement',
                authors='Fixture',year='2026',url='https://example.org/unavailable.pdf',
                abstract='A separate source reporting the conditional mechanism.')]
        if query.startswith('mechanism query'):
            if atom_source_recovery and query.endswith('unavailable' if historical_failure else '0'):
                return [WorkItem(source='fixture',external_id='unavailable-source',title='Unavailable measurement',
                    authors='Fixture',year='2026',url='https://example.org/unavailable.pdf',
                    abstract='A separate source reporting the conditional mechanism.')]
            return [WorkItem(source='crossref',external_id='10.1000/direct',
                title='Threshold evidence',authors='Fixture',year='2026',
                url='https://example.org/direct.pdf',
                abstract='A condition-dependent reversal directly measures the target.')]
        return ([WorkItem(source='fixture',external_id='unavailable-source',title='Independent source candidate',
            authors='Fixture',year='2026',url='https://example.org/unavailable.pdf',
            abstract='A separate candidate for the conditional mechanism.') ] if recover_sources else [])
    monkeypatch.setattr(Search, 'search', focused_search)
    workspace,receipt,baseline=prepare_fresh_case(tmp_path/'focused',profile,focused=True)
    config=fresh_config(receipt,profile)
    runtime=factory_for(profile,parser_config,trace,instances)(workspace,config)
    if empty_recovery:
        fixed_policy = runtime.policy
        class EmptyCollectionPolicy:
            def select(self, offers, observation, **kwargs):
                result = fixed_policy.select(offers, observation, **kwargs)
                offer = next(o for o in offers if o['offer_id'] == result.offer_id)
                if offer['operation'] == 'atom_evidence_batch':
                    task = deepcopy(result.research_task)
                    task['members'][0]['queries'] = ['unavailable collection '+str(i) for i in range(4)]
                    result = result.model_copy(update={'research_task': task})
                return result
            def audit(self, *a, **kw): return fixed_policy.audit(*a, **kw)
        runtime.policy = EmptyCollectionPolicy()
    if historical_failure:
        from edara.framework.providers import live as provider
        from edara.framework.policy.model import PolicyModel
        fixed_policy=runtime.policy;original_send=provider.send_raw;pending_selection=None
        config['policy_model_config']=profile.model_dump(mode='json')
        paid=PolicyModel(LiveModelClient(runtime.memory,profile,budget_microusd=CAP,phase='policy'))
        async def send(prepared,configured):
            packet=json.loads(prepared.body['messages'][-1]['content'])
            if 'offers' in packet:
                return _raw(prepared,model=configured.model,content=pending_selection.model_dump_json())
            return await original_send(prepared,configured)
        monkeypatch.setattr(provider,'send_raw',send)
        class PaidBatchPolicy:
            def select(self,offers,observation,**kwargs):
                nonlocal pending_selection
                pending_selection=fixed_policy.select(offers,observation,**kwargs)
                selected=next(o for o in offers if o['offer_id']==pending_selection.offer_id)
                if selected['operation']=='atom_evidence_batch':
                    task=deepcopy(pending_selection.research_task)
                    task['members'][0]['queries'][0]='mechanism query unavailable'
                    pending_selection=pending_selection.model_copy(update={'research_task':task})
                return paid.select(offers,observation,**kwargs) if selected['operation']=='atom_evidence_batch' else pending_selection
            def audit(self,*args,**kwargs):return fixed_policy.audit(*args,**kwargs)
        runtime.policy=PaidBatchPolicy()
    try:
        loop=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,
                        budget_microusd=CAP,audit_model=runtime.audit,config=config)
        if delivery_boundaries or batch_claim:
            from edara.framework.policy import technical_recovery
            from edara.framework.domain.contracts import FrameworkError
            injected = []
            from edara.framework.policy import atom_evidence
            original_member = atom_evidence.run
            original_complete = PolicyLoop._complete_research_step
            fault_lock = threading.Lock()
            def fail_original_member(actions, decision, job_id):
                result_ = original_member(actions, decision, job_id)
                with fault_lock:
                    if not injected:
                        injected.append(job_id)
                        raise FrameworkError('fixture_consumer_defect','The paid member stopped before its aggregate consumer')
                return result_
            def pause_partial(loop_, science, step, decision, outcome, observation, **kwargs):
                result_ = original_complete(loop_,science,step,decision,outcome,observation,**kwargs)
                if outcome.get('status') == 'partial' and injected:
                    state_ = loop_.runtime.get_execution(loop_.execution_id)
                    loop_.runtime.control(loop_.execution_id,'pause',expected_control_revision=state_['control_revision'],
                        idempotency_key='pause-published-partial-batch')
                return result_
            from edara.framework.policy import entrypoints, failure_recovery
            original_start, original_capture = entrypoints.start_job, failure_recovery.capture
            def fail_before_claim(db_, **kwargs):
                if kwargs['kind'] == 'atom_evidence_batch_item':
                    with fault_lock:
                        if not injected:
                            injected.append(kwargs['payload']['evidence_target']['atom_id'])
                            import sqlite3
                            error = sqlite3.OperationalError('database is locked')
                            error.sqlite_errorcode, error.sqlite_errorname = sqlite3.SQLITE_BUSY, 'SQLITE_BUSY'
                            raise error
                return original_start(db_, **kwargs)
            def pause_isolated(conn, *args, **kwargs):
                failure = original_capture(conn, *args, **kwargs)
                if kwargs.get('step_id') and injected:
                    state_ = loop.runtime.get_execution(loop.execution_id)
                    loop.runtime.control(loop.execution_id, 'pause', expected_control_revision=state_['control_revision'],
                                         idempotency_key='pause-isolated-batch-claim')
                return failure
            with monkeypatch.context() as fault:
                if batch_claim:
                    fault.setattr(entrypoints, 'start_job', fail_before_claim)
                    fault.setattr(failure_recovery, 'capture', pause_isolated)
                else:
                    fault.setattr(atom_evidence,'run',fail_original_member)
                    fault.setattr(PolicyLoop,'_complete_research_step',pause_partial)
                stopped=loop.run()
            assert stopped['status']=='paused' and len(injected)==1,stopped
            db=runtime.memory;service=RuntimeService(db.conn);state=service.get_execution(loop.execution_id)
            partial_step=dict(db.fetchone("SELECT * FROM policy_steps WHERE status='isolated'" if batch_claim else
                "SELECT * FROM policy_steps WHERE json_extract(result_json,'$.status')='partial'"))
            siblings=[dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE kind='atom_evidence_batch_item' AND status='done'")]
            assert siblings
            history={table:[dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                     for table in ('execution_raw_responses','execution_attempts','execution_settlements','policy_science_outcomes')}
            money=service.budget();inspected=technical_recovery.preview(db.conn,loop.execution_id)
            assert inspected['applicable'] and inspected['recovery_kind']==('task_failure' if batch_claim else 'batch_member'),inspected
            if batch_claim:
                assert inspected['diagnostics']['diagnostics']['worker']['sqlite_errorname'] == 'SQLITE_BUSY'
                assert len(siblings) == 2
            args=dict(expected_preview_id=inspected['preview_id'],expected_control_revision=state['control_revision'],
                idempotency_key='repair-isolated-batch-member',reason='Fix the consumer and retain the original paid member')
            receipt_=technical_recovery.apply(db.conn,loop.execution_id,**args)
            assert technical_recovery.apply(db.conn,loop.execution_id,**args)==receipt_ and service.budget()==money
            service.control(loop.execution_id,'resume',expected_control_revision=receipt_['control_revision'],idempotency_key='resume-batch-repair')
            result=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
                audit_model=runtime.audit,config=state['config'],run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
            if batch_claim:
                completed = dict(db.fetchone('SELECT * FROM policy_steps WHERE step_id=?',(partial_step['step_id'],)))
                assert completed['status'] == 'done'
                assert completed['decision_job_id'] == partial_step['decision_job_id']
                assert completed['action_job_id'] == partial_step['action_job_id']
            else:
                assert dict(db.fetchone('SELECT * FROM policy_steps WHERE step_id=?',(partial_step['step_id'],)))==partial_step
            for sibling in siblings:
                assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(sibling['job_id'],)))==sibling
            for table,prior in history.items():
                assert [dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')][:len(prior)]==prior,table
            if batch_claim:
                assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='atom_evidence_batch_item' AND status='done'")['n'] == 3
            else:
                assert db.fetchone('SELECT status FROM jobs WHERE job_id=?',(injected[0],))['status']=='done'
                assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='task_recovery_completion'")['n']==1
        elif historical_failure:
            from edara.framework.policy import technical_recovery
            from edara.framework.domain.contracts import FrameworkError
            # Reproduce the old batch with a source error while preserving every actual ledger write.
            with monkeypatch.context() as original_code:
                original_code.setattr('edara.framework.policy.source_reading.acquisition_failure',lambda *a,**k:None)
                # Historical propagation predates the generic task isolation
                # boundary as well as source-specific acquisition handling.
                def propagate(conn, decision, view, error, **kwargs):
                    from types import SimpleNamespace
                    from edara.framework.policy.entrypoints import finish_job
                    finish_job(SimpleNamespace(conn=conn,execute=conn.execute), kwargs['job_id'], status='blocked', error=error)
                    if kwargs.get('step_id'):
                        conn.execute("UPDATE policy_steps SET status='failed',error=? WHERE step_id=?",
                                     (str(error),kwargs['step_id']))
                        conn.commit()
                    raise error
                original_code.setattr('edara.framework.policy.failure_recovery.capture',propagate)
                result=loop.run()
            assert result['status']=='dispatch_failed',result
            db=runtime.memory;service=RuntimeService(db.conn);state=service.get_execution(loop.execution_id)
            before={table:[dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                    for table in ('calls','execution_raw_responses','execution_attempts','execution_settlements')}
            siblings=[dict(r) for r in db.fetchall("SELECT * FROM jobs WHERE kind='atom_evidence_batch_item' AND status='done'")]
            assert len(siblings)==2
            money=service.budget();view=technical_recovery.preview(db.conn,loop.execution_id)
            assert view['applicable'],view
            assert view['recovery_kind']=='atom_source_acquisition'
            args=dict(expected_preview_id=view['preview_id'],expected_control_revision=state['control_revision'],
                idempotency_key='recover-original-source-batch',reason='Reuse the original paid search batch')
            with pytest.raises(FrameworkError,match='preview changed'):
                technical_recovery.apply(db.conn,loop.execution_id,**{**args,'expected_control_revision':99})
            recovered=technical_recovery.apply(db.conn,loop.execution_id,**args)
            assert technical_recovery.apply(db.conn,loop.execution_id,**args)==recovered
            assert recovered['prior_failure']['root_job']['status']=='failed'
            assert service.budget()==money and service.get_execution(loop.execution_id)['config_sha256']==state['config_sha256']
            service.control(loop.execution_id,'resume',expected_control_revision=recovered['control_revision'],
                idempotency_key='resume-original-source-batch')
            result=PolicyLoop(workspace,runtime.policy,runtime.dispatcher,mode='fake',execute=True,budget_microusd=CAP,
                audit_model=runtime.audit,config=state['config'],run_id=loop.run_id,resume=True,execution_id=loop.execution_id).run()
            for table,original in before.items():
                current=[dict(r) for r in db.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                assert current[:len(original)]==original,table
            for original in siblings:
                assert dict(db.fetchone('SELECT * FROM jobs WHERE job_id=?',(original['job_id'],)))==original
        elif core_progress:
            from edara.framework.policy import atom_evidence
            from edara.framework.domain.contracts import FrameworkError
            original_member = atom_evidence.run
            isolated = []
            fault_lock = threading.Lock()
            def isolate_paid_member(actions, decision, job_id):
                result_ = original_member(actions, decision, job_id)
                with fault_lock:
                    if not isolated:
                        isolated.append(job_id)
                        raise FrameworkError('fixture_isolated_dependency', 'The original paid work is retained for engineering repair')
                return result_
            with monkeypatch.context() as fault:
                fault.setattr(atom_evidence, 'run', isolate_paid_member)
                result = loop.run()
            assert len(isolated) == len(removed_cores) == 1
            db = runtime.memory
            assert db.fetchone('SELECT status FROM jobs WHERE job_id=?', (isolated[0],))['status'] == 'blocked'
            assert db.fetchone("SELECT COUNT(*) n FROM execution_commands WHERE kind='core_set_activation'")['n'] == 1
            assert len(topic_core.records(db.conn, kind='core_review')) == 2
            assert any(json.loads(r['data_json'])['execution_result'] == 'partial'
                       for r in db.fetchall('SELECT data_json FROM policy_science_outcomes'))
            assert not set(removed_cores) & {m['atom_id'] for m in topic_core.projection(db.conn)['members']}
        else:
            result=loop.run()
        assert result['status']=='plan_reviewed',result
        if review_syntax:
            from edara.framework.execution.operations import OperationService
            from edara.framework.execution.correction import consumed_output_receipt
            db=runtime.memory
            assert len(syntax_reports)==len(syntax_repairs)==1
            reviews=topic_core.records(db.conn,kind='core_review');assert len(reviews)==1
            assert reviews[0]['result']==syntax_reports[0]
            proof=OperationService(db.conn).saved_result(reviews[0]['call_id'])
            assert proof['json_recovery']['syntax']['field_value_bytes_unchanged']
            assert proof['result']['findings'][0]['atom_ids'][0]=='mistyped-reference'
            assert consumed_output_receipt(db.conn,reviews[0]['call_id'])['result']==syntax_reports[0]
            assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n']==1
        if source_rejection:
            db = runtime.memory
            drafts = topic_core.records(db.conn, kind='core_sources_draft')
            reviews = topic_core.records(db.conn, kind='core_sources_review')
            assert len(drafts) == len(reviews) == 2
            assert reviews[0]['result'] == rejected_source_reports[0]
            assert [r['status'] for r in reviews] == ['needs_revision','accepted']
            assert reviews[0]['call_id'] != reviews[1]['call_id']
            assert drafts[1]['packet']['review_packet']['artifact']['source_revision_context']['review'] == reviews[0]['result']
            assert drafts[1]['result']['coverage_gaps']
            assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n'] == 0
            assert db.fetchone("SELECT COUNT(*) n FROM policy_steps WHERE status='isolated'")['n'] == 0
        if delivery_boundaries:
            from edara.framework.execution.output import processed_receipt
            from edara.framework.policy.search_dispositions import members
            db = runtime.memory
            assert len(fenced_outputs) == 1
            op = db.fetchone("SELECT operation_id FROM execution_processing WHERE processor_version='model-json-fenced-object-notes/v1'")
            proof = processed_receipt(db.conn, op['operation_id'])
            assert proof['result'] == fenced_outputs[0]
            assert 'independent applicability' in proof['metadata']['unconsumed_text'][0]['text']
        if multiple_gaps:
            assert set(gap_outputs) == {'core_sources_draft', 'core_draft'}
            db = runtime.memory
            assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n'] == 0
            for kind, container in (('core_sources', 'core_sources'), ('core', 'core_set')):
                draft = topic_core.records(db.conn, kind=kind+'_draft')[-1]
                review = topic_core.records(db.conn, kind=kind+'_review')[-1]
                expected = gap_outputs[kind+'_draft']
                assert draft['result']['coverage_gaps'] == expected
                assert review['packet']['review_packet']['artifact'][container]['coverage_gaps'] == expected
                assert review['status'] == 'accepted'
        if empty_recovery:
            assert len(empty_outputs) == 1
            db = runtime.memory
            assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='output_correction'")['n'] == 0
            records = topic_core.records(db.conn, kind='core_exploration')
            record = next(r for r in records if r['target_id'] == empty_outputs[0]['atom_id'])
            assert record['status'] == 'gap' and record['result']['read_refs'] == [] and not record['result']['fact_refs']
            assert record['result']['reason'] == empty_outputs[0]['reason']
            from edara.framework.execution.correction import consumed_output_receipt
            output = consumed_output_receipt(db.conn, record['call_id'])
            assert output['metadata']['unconsumed_collection_members'][0]['value'] == ['failed-read-is-not-evidence']
        if redirect_recovery:
            urls = [str(r.url) for r in public_requests]
            assert 'https://arxiv.org/pdf/2601.01234v2.pdf' in urls
            assert 'https://arxiv.org/pdf/2601.01234v2' in urls
            assert not any(d['action']=='request_user_input' for d in instances[0]['dispatcher'].dispatched)
        if atom_source_recovery:
            from edara.framework.policy.source_reading import resolved_acquisition_failure
            db=runtime.memory
            rounds=[json.loads(r['result_json']) for r in db.fetchall('SELECT result_json FROM policy_evidence_rounds')]
            assert len(rounds)==3 and all(r['new_fact_count']>0 for r in rounds)
            failures=[f['outcome'] for r in rounds for f in r['acquisition_failures']]
            assert len(failures)==(1 if historical_failure else 3)
            assert sum(x['event']=='source_unavailable' for x in trace)==1
            for failure in failures:
                assert failure['user_material_required'] is False
                assert resolved_acquisition_failure(db.conn,failure['download_job_id'])
            assert db.fetchone("SELECT COUNT(*) n FROM jobs WHERE kind='atom_evidence_batch_item' AND status='done'")['n']==3
            assert db.fetchone("SELECT COUNT(*) n FROM calls WHERE kind='atom_evidence_screen'")['n']==3
            assert not any(d['action']=='request_user_input' for d in instances[0]['dispatcher'].dispatched)
        if recover_sources:
            records=topic_core.records(runtime.memory.conn,kind='core_sources_draft')
            reviews=topic_core.records(runtime.memory.conn,kind='core_sources_review')
            assert len(records)==len(reviews)==2 and all(r['status']=='accepted' for r in reviews)
            assert len(records[0]['result']['items'])==2 and len(records[1]['result']['items'])==1
            assert records[1]['packet']['review_packet']['artifact']['source_recovery']['previous_draft_id']==records[0]['record_id']
            assert sum(x['event']=='source_unavailable' for x in trace)==1
            from edara.framework.policy.source_reading import public_source_waits
            assert any(x['status']=='access_blocked' for x in public_source_waits(runtime.memory.conn))
            for table,original in baseline['protected'].items():
                current=[dict(r) for r in runtime.memory.fetchall('SELECT * FROM '+table+' ORDER BY rowid')]
                assert current[:len(original)]==original
            assert RuntimeService(runtime.memory.conn).budget()['limit_microusd']==CAP
        projection=topic_core.projection(runtime.memory.conn)
        assert 0 < projection['counts']['required'] <= 20
        assert projection['counts']['required'] < 10
        draft=topic_core.records(runtime.memory.conn,kind='core_draft')[-1]['result']
        assert draft['portfolio_gaps'][0]['dimension']=='core_count'
        for member in projection['members']:
            usage=research_scope.core_usage(runtime.memory.conn,member['atom_id'])
            assert 4 <= usage['queries'] <= 8
            assert usage['reads'] <= 4
            assert usage['evaluations'] <= 2
            assert member['state'] in {'sufficient','gap'}
        decisions=[json.loads(row['decision_json']) for row in runtime.memory.fetchall(
            "SELECT decision_json FROM policy_steps WHERE action='seek_evidence'")]
        assert any(decision.get('parameters',{}).get('members') for decision in decisions)
        assert all(len(decision.get('parameters',{}).get('members',[])) <= 3 for decision in decisions)
        assert any(item['event']=='fixed_http' and item.get('thread') for item in trace)
        write_proof(tmp_path,'focused-parallel-fresh-proof.json',{
            'core_count':projection['counts']['required'],'portfolio_gap':True,
            'per_core_queries_min':4,'per_core_queries_max':8,'per_core_reads_max':4,
            'parallel_task_cap':3,'status':'plan_reviewed','real_model_calls':0,
            'source_recovery':recover_sources,'atom_source_recovery':atom_source_recovery,'failed_batch_recovery':historical_failure,
            'server_pdf_redirect_preserved':redirect_recovery,
        })
    finally:
        runtime.close()
