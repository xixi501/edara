"""Fresh rounds retain raw PDFs, never prior parser/extraction/source decisions."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.execution.context import execution_scope, job_scope
from edara.framework.execution.service import RuntimeService
from edara.framework.policy import research_rounds
from edara.framework.policy.entrypoints import start_job, finish_job
from edara.framework.policy.materials import admit_upload, staged_documents, upload_reference
from edara.framework.p1a.ingest import paper_identity
from edara.framework.scout.admission import source_state
from edara.framework.scout.runner import ScoutRunner
from edara.framework.p1b.models import WorkItem
from tests.framework.test_research_rounds import research, make_round_request, start_round, CAP


TEXT = "# Abstract\n\nWe observed an effect under a bounded condition. The source reports an explicit comparison.\n\n# Method\n\nThe method changes one input while holding another fixed. The observation is conditional.\n\n# Results\n\nThe outcome differs under the declared condition. This is a fixture rather than a scientific finding."


def raw_input(db):
    raw=b'%PDF-1.4\nimmutable fixture PDF bytes\n%%EOF'
    path=db.path.parent/'seed.pdf';path.write_bytes(raw)
    sha=hashlib.sha256(raw).hexdigest()
    manifest=db.path.parent/'topic.json';value=json.loads(manifest.read_text())
    value['documents']=[{'path':str(path),'sha256':sha,'title':'Original source'}]
    manifest.write_text(json.dumps(value))
    return path,sha


def start_fresh(db,service,contract,sha):
    request=make_round_request(db,service,contract,paper_ids=())
    request.update(processing_policy=research_rounds.FRESH_PROCESSING,input_document_sha256s=[sha])
    proposed=research_rounds.preview(db.conn,request)
    assert proposed['applicable'],proposed
    return start_round(db,proposed)


def admit(db,sha,*,round_id=None,key='source'):
    config={'mode':'fake',**({'round_id':round_id,'processing_policy':research_rounds.FRESH_PROCESSING} if round_id else {})}
    runtime=RuntimeService(db.conn)
    with execution_scope(db,kind='source_fixture',source='test',actor='fixture',config=config,budget_microusd=CAP,idempotency_key=key) as execution:
        decision={'action':'admit_evidence','target':sha,'budget_microusd':CAP,
                  'parameters':{'source':'uploads','document_sha256':sha}}
        job=start_job(db,kind='policy_admit_evidence',phase='policy_actions',payload={'decision':decision})
        with job_scope(db,job):
            result=admit_upload(SimpleNamespace(mode='fake',admission_model_config=None,parser_config={}),decision,db,job)
            finish_job(db,job,result=result)
        runtime.finish(execution['execution_id'],result=result)
    return result


def test_pdf_is_reparsed_and_extracted_in_new_round_without_rewriting_old_sources(research,monkeypatch):
    db,service,contract=research
    path,sha=raw_input(db);parses=[]
    def parse(raw,config,workspace,**kwargs):
        parses.append((bytes(raw),workspace,kwargs));return TEXT
    monkeypatch.setattr('edara.framework.p1a.ingest._pdf_text',parse)
    old=admit(db,sha,key='old-source')
    assert old['status']=='admitted'
    protected={table:[dict(r) for r in db.conn.execute('SELECT * FROM '+table+' ORDER BY rowid')]
        for table in ('papers','sections','evidence','relations','reviews','scout_hits','p2_corpus')}
    old_map=(db.path.parent/'evidence_map.md').read_bytes()
    old_calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    receipt=start_fresh(db,service,contract,sha);rid=receipt['round_id']
    before=RuntimeService(db.conn).budget()
    assert not research_rounds.allows_paper(db.conn,old['paper_id'])
    staged=staged_documents(db.conn)[0]
    assert not staged['parsed'] and not staged['processed'] and staged['paper_id'] is None
    current=admit(db,sha,round_id=rid,key='fresh-source')
    assert current['status']=='admitted' and current['paper_id']!=old['paper_id']
    assert current['paper_id']==paper_identity(sha,'fake',rid)
    assert len(parses)==2 and parses[0][0]==parses[1][0]==path.read_bytes()
    assert parses[1][1]==db.path.parent/'research-rounds'/rid/'sources'
    assert parses[1][2]['workspace_lock']==db.path.parent
    assert db.fetchone('SELECT COUNT(*) n FROM calls')['n']>old_calls
    assert research_rounds.paper_processing_scope(db.conn,current['paper_id'])==rid
    assert research_rounds.allows_paper(db.conn,current['paper_id'])
    assert not research_rounds.allows_paper(db.conn,old['paper_id'])
    for table,previous in protected.items():
        actual=[dict(r) for r in db.conn.execute('SELECT * FROM '+table+' ORDER BY rowid')]
        assert actual[:len(previous)]==previous,table
    assert (db.path.parent/'evidence_map.md').read_bytes()==old_map
    assert (db.path.parent/'research-rounds'/rid/'sources'/current['paper_id']/'evidence_map.md').is_file()
    old_ids={e['evidence_id'] for e in protected['evidence']}
    new_ids={e[0] for e in db.conn.execute('SELECT evidence_id FROM evidence WHERE paper_id=?',(current['paper_id'],))}
    assert new_ids and not old_ids&new_ids
    assert all(item['paper_id']==current['paper_id'] for item in research_rounds.filter_collection(
        db.conn, 'sources', [dict(r) for r in db.fetchall("SELECT * FROM papers")]))
    calls=db.fetchone('SELECT COUNT(*) n FROM calls')['n']
    repeated=admit(db,sha,round_id=rid,key='same-round-source')
    assert repeated['reused'] and repeated['paper_id']==current['paper_id']
    assert len(parses)==2 and db.fetchone('SELECT COUNT(*) n FROM calls')['n']==calls
    assert RuntimeService(db.conn).budget()['limit_microusd']==before['limit_microusd']
    with research_rounds.historical_scope(db.conn,None):
        assert source_state(db.conn,paper_id=old['paper_id'])['processed']
    assert upload_reference(db.conn,sha)!='upload-'+sha


def test_fresh_search_hits_queries_and_admission_mapping_do_not_overwrite_legacy(research,monkeypatch):
    db,service,contract=research
    path,sha=raw_input(db)
    class Search:
        def __init__(self):self.count=0
        def search(self,query,max_results=20):
            self.count+=1
            return [WorkItem(source='fixture',external_id='source-1',title='Original source',url='https://example.org/source.pdf',abstract='A bounded condition comparison')]
    client=Search()
    def search(round_id=None):
        with execution_scope(db,kind='search_fixture',source='test',actor='fixture',budget_microusd=CAP,
                config={'mode':'fake',**({'round_id':round_id,'processing_policy':research_rounds.FRESH_PROCESSING} if round_id else {})}) as execution:
            runner=ScoutRunner(db.path.parent,client,mode='fake')
            try:result=runner.run('A bounded research-round fixture',queries=['A bounded comparison'])
            finally:runner.close()
            RuntimeService(db.conn).finish(execution['execution_id'],result=result)
        return result
    old=search();old_hits=[dict(x) for x in db.conn.execute('SELECT * FROM scout_hits')]
    old_queries=[dict(x) for x in db.conn.execute('SELECT * FROM scout_queries')]
    rid=start_fresh(db,service,contract,sha)['round_id']
    fresh=search(rid)
    assert client.count==2
    all_hits=[dict(x) for x in db.conn.execute('SELECT * FROM scout_hits ORDER BY rowid')]
    assert all_hits[:len(old_hits)]==old_hits and len(all_hits)==2
    assert all_hits[0]['hit_id']!=all_hits[1]['hit_id']
    assert json.loads(all_hits[1]['dedupe_key'])['processing_scope']==rid
    queries=[dict(x) for x in db.conn.execute('SELECT * FROM scout_queries ORDER BY rowid')]
    assert queries[:len(old_queries)]==old_queries and len(queries)==2


def test_parser_cache_is_fresh_per_round_but_recoverable_within_the_round(tmp_path,monkeypatch):
    import sys
    from edara.framework.p1a.parser import DoclingParser, FixtureParser
    from edara.framework.p1a.ingest import _pdf_text, processing_workspace
    raw=b'%PDF-1.4 fixture complete bytes %%EOF'
    resources=tmp_path/'resources';resources.mkdir()
    manifest=resources/'resource-manifest.json';manifest.write_text('{}')
    profile={'python':sys.executable,'resources':str(resources),'resources_sha256':hashlib.sha256(manifest.read_bytes()).hexdigest()}
    converted=[]
    monkeypatch.setattr(DoclingParser,'_verify_resources',lambda *a:None)
    monkeypatch.setattr(DoclingParser,'_verify_environment',lambda *a:None)
    def convert(parser,raw,identity,cached):
        converted.append((cached,parser.slot))
        value=FixtureParser({raw:TEXT}).parse(raw).model_copy(update={'parser':parser.identity})
        cached.write_bytes(value.model_dump_json().encode())
        return value
    monkeypatch.setattr(DoclingParser,'_convert',convert)
    workspace=tmp_path/'workspace';workspace.mkdir()
    _pdf_text(raw,profile,workspace)
    old={f.name:f.read_bytes() for f in (workspace/'parser-cache').glob('*.json')}
    fresh=processing_workspace(workspace,'round-fixture')
    _pdf_text(raw,profile,fresh,workspace_lock=workspace)
    _pdf_text(raw,profile,fresh,workspace_lock=workspace)
    assert len(converted)==2
    assert converted[0][0].parent!=converted[1][0].parent
    assert converted[0][1]==converted[1][1]==workspace/'parser-resource'
    assert {f.name:f.read_bytes() for f in (workspace/'parser-cache').glob('*.json')}==old
    assert set(old)=={f.name for f in (fresh/'parser-cache').glob('*.json')}


def test_fresh_upload_cannot_adopt_a_later_unfrozen_local_pdf(research):
    from edara.framework.policy.materials import select_upload
    db,service,contract=research
    path,sha=raw_input(db);start_fresh(db,service,contract,sha)
    extra=db.path.parent/'later.pdf';extra.write_bytes(b'%PDF-1.4 later content %%EOF')
    other=hashlib.sha256(extra.read_bytes()).hexdigest()
    manifest=db.path.parent/'topic.json';value=json.loads(manifest.read_text())
    value['documents'].append({'path':str(extra),'sha256':other,'title':'Not frozen'})
    manifest.write_text(json.dumps(value))
    with pytest.raises(FrameworkError) as error:
        select_upload(db.conn,{'target':other,'parameters':{'source':'uploads','document_sha256':other}})
    assert error.value.code=='upload_not_authorized'


def test_ingestion_and_round_ownership_rollback_together_on_publication_failure(research,monkeypatch):
    import sqlite3
    from edara.framework.p1a.ingest import ingest_paper
    db,service,contract=research
    path,sha=raw_input(db);rid=start_fresh(db,service,contract,sha)['round_id']
    monkeypatch.setattr('edara.framework.p1a.ingest._pdf_text',lambda *args,**kwargs:TEXT)
    identity=paper_identity(sha,'fake',rid)
    db.conn.execute("CREATE TRIGGER fixture_ingest_failure BEFORE INSERT ON events WHEN NEW.kind='paper_ingested' BEGIN SELECT RAISE(ABORT,'fixed storage fault'); END")
    db.conn.commit()
    with execution_scope(db,kind='source_fixture',source='test',actor='fixture',budget_microusd=CAP,
            config={'mode':'fake','round_id':rid,'processing_policy':research_rounds.FRESH_PROCESSING}) as execution:
        job=start_job(db,kind='policy_admit_evidence',phase='policy_actions',payload={'source':'fixture'})
        with job_scope(db,job):
            with pytest.raises(sqlite3.IntegrityError,match='fixed storage fault'):
                ingest_paper(db,db.path.parent,path,mode='fake',parser_config={})
            assert not db.fetchone('SELECT 1 FROM papers WHERE paper_id=?',(identity,))
            assert not db.fetchone('SELECT 1 FROM sections WHERE paper_id=?',(identity,))
            db.conn.execute('DROP TRIGGER fixture_ingest_failure');db.conn.commit()
            ingested=ingest_paper(db,db.path.parent,path,mode='fake',parser_config={})
            assert ingested.info.paper_id==identity
            assert research_rounds.paper_processing_scope(db.conn,identity)==rid
            finish_job(db,job,result={'status':'parsed'})
        RuntimeService(db.conn).finish(execution['execution_id'],result={'status':'parsed'})
