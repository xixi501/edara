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
from edara.framework.scout.models import WorkItem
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
    request.update(
        processing_policy=research_rounds.FRESH_PROCESSING,
        science_inheritance='raw_inputs_only',
        original_inputs=[{'document_sha256': sha, 'path': str(db.path.parent / 'seed.pdf'), 'title': 'Original source'}],
        input_document_sha256s=[sha],
        materials={'papers': [], 'documents': []},
        request={'input_document_sha256s': [sha]},
    )
    return start_round(db,request)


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
        for table in ('papers','sections','evidence','relations','scout_hits','events')}
    old_map=(db.path.parent/'evidence_map.md').read_bytes()
    old_calls=db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")['n']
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
    assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")['n']>old_calls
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
    calls=db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")['n']
    repeated=admit(db,sha,round_id=rid,key='same-round-source')
    assert repeated['reused'] and repeated['paper_id']==current['paper_id']
    assert len(parses)==2 and db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")['n']==calls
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


def _upload_workspace(tmp_path, *, count=1):
    import sqlite3
    from edara.framework.p1a.db import Database
    from edara.framework.research.service import ResearchService
    from edara.framework.scout.db import ensure_schema as ensure_scout
    from tests.framework.test_p1a_slice import FIXTURE
    workspace = tmp_path / "topic_upload"
    inputs = workspace / "inputs"
    inputs.mkdir(parents=True)
    documents = []
    for index in range(count):
        path = inputs / f"source-{index}.md"
        raw = FIXTURE.read_bytes() + (f"\nSource fixture variant {index}.\n".encode() if index else b"")
        path.write_bytes(raw)
        documents.append({
            "path": str(path.relative_to(workspace)),
            "title": f"Staged source {index}",
            "sha256": hashlib.sha256(raw).hexdigest(),
        })
    (workspace / "topic.json").write_text(
        json.dumps({"topic": "A controlled evidence task", "documents": documents}),
        encoding="utf-8",
    )
    from edara.framework.execution.operations import OperationService

    db = Database(workspace / "research.db")
    ensure_scout(db)
    ResearchService(db.conn).initialize()
    RuntimeService(db.conn).initialize()
    OperationService(db.conn).initialize()
    dispatcher = SimpleNamespace(workspace=workspace, mode="fake", admission_model_config=None, parser_config=None)
    return db, dispatcher, documents


@pytest.mark.parametrize("path_kind", ["relative", "native_absolute"])
def test_staged_manifest_view_is_read_only_and_memory_has_no_implicit_workspace(tmp_path, path_kind):
    import sqlite3
    from edara.framework.policy.materials import select_upload
    db, dispatcher, documents = _upload_workspace(tmp_path)
    if path_kind == "native_absolute":
        documents[0]["path"] = str(dispatcher.workspace / documents[0]["path"])
        (dispatcher.workspace / "topic.json").write_text(json.dumps({"documents": documents}), encoding="utf-8")
    try:
        before = db.conn.total_changes
        schema = db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
        records = staged_documents(db.conn)
        assert records[0]["source"] == "uploads"
        assert records[0]["document_sha256"] == documents[0]["sha256"]
        assert records[0]["exists"]
        assert select_upload(db.conn, {"parameters": {"source": "uploads"}}) == records[0]
        assert db.conn.total_changes == before
        assert db.conn.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall() == schema
        assert not (dispatcher.workspace / "inputs" / "admitted").exists()
        with sqlite3.connect(":memory:") as memory:
            assert staged_documents(memory) == []
    finally:
        db.close()


def test_upload_admission_runs_real_p1a_quote_gate_without_scientific_authoring(tmp_path, monkeypatch):
    from edara.framework.scout.admission import AdmissionRunner
    db, dispatcher, documents = _upload_workspace(tmp_path)
    actual_run = AdmissionRunner.run
    original_path = dispatcher.workspace / documents[0]["path"]
    snapshot = dispatcher.workspace / "inputs" / "admitted" / (documents[0]["sha256"] + ".md")

    def modify_source_after_snapshot(runner, hit_id, **kwargs):
        assert str(kwargs["document"]) == str(snapshot)
        original_path.write_text("The user changed the staging file after its bytes were frozen.", encoding="utf-8")
        return actual_run(runner, hit_id, **kwargs)

    monkeypatch.setattr(AdmissionRunner, "run", modify_source_after_snapshot)
    monkeypatch.setattr("edara.framework.scout.admission.download_pdf", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no remote download")))
    request = {"action": "admit_evidence", "parameters": {"source": "uploads", "document_sha256": documents[0]["sha256"]}, "budget_microusd": 100_000}
    try:
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"mode": "fake"}):
            job = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            with job_scope(db, job):
                result = admit_upload(dispatcher, request, db, job)
        assert result["status"] == "admitted"
        assert result["source"] == "uploads"
        assert result["document_sha256"] == result["paper_sha256"] == documents[0]["sha256"]
        assert str(result["snapshot_path"]) == str(snapshot)
        assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == documents[0]["sha256"]
        assert hashlib.sha256(original_path.read_bytes()).hexdigest() != documents[0]["sha256"]
        assert not result["scientific_acceptance"]
        assert db.fetchone("SELECT COUNT(*) n FROM events WHERE kind='fake_call'")["n"] > 0
        admitted = db.fetchall(
            "SELECT e.quote,s.text FROM evidence e JOIN sections s ON s.section_id=e.section_id "
            "WHERE e.paper_id=? AND e.status='admitted' AND e.quote<>''",
            (result["paper_id"],),
        )
        assert admitted and all(item["quote"] in item["text"] for item in admitted)
        hit = db.fetchone("SELECT * FROM scout_hits WHERE hit_id=?", (result["hit_id"],))
        assert hit["source"] == "uploads" and hit["external_id"] == documents[0]["sha256"]
        assert hit["query_id"] == "" and hit["url"] == "" and hit["abstract"] == ""
        assert db.fetchone("SELECT COUNT(*) n FROM scout_queries")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_promotions")["n"] == 0
    finally:
        db.close()


@pytest.mark.parametrize("fault,expected", [
    ("changed_bytes", "upload_hash_mismatch"),
    ("arbitrary_path", "upload_path_not_authorized"),
    ("multiple_unspecified", "upload_selection_required"),
    ("unknown_hash", "upload_not_staged"),
    ("missing_file", "upload_missing"),
    ("missing_profile", "model_config_required"),
    ("conflicting_selectors", "upload_selection_mismatch"),
])
def test_upload_preflight_failures_make_no_model_calls_or_scientific_versions(tmp_path, monkeypatch, fault, expected):
    db, dispatcher, documents = _upload_workspace(tmp_path, count=2 if fault == "multiple_unspecified" else 1)
    request = {"action": "admit_evidence", "parameters": {"source": "uploads"}, "budget_microusd": 100_000}
    path = dispatcher.workspace / documents[0]["path"]
    if fault == "changed_bytes":
        path.write_text("Different bytes after staging", encoding="utf-8")
    elif fault == "arbitrary_path":
        request["parameters"]["document"] = str(path)
    elif fault == "unknown_hash":
        request["parameters"]["document_sha256"] = "f" * 64
    elif fault == "missing_file":
        path.unlink()
    elif fault == "missing_profile":
        dispatcher.mode = "live"
    elif fault == "conflicting_selectors":
        request["parameters"]["document_sha256"] = documents[0]["sha256"]
        request["target"] = "f" * 64
    monkeypatch.setattr("edara.framework.scout.admission.AdmissionRunner.run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("preflight must run first")))
    try:
        before = db.conn.total_changes
        with pytest.raises(FrameworkError) as error:
            admit_upload(dispatcher, request, db, "not-started")
        assert error.value.code == expected
        assert db.conn.total_changes == before
        assert not (dispatcher.workspace / "inputs" / "admitted").exists()
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM research_versions")["n"] == 0
    finally:
        db.close()


def test_source_changed_after_select_is_rejected_before_any_write_or_call(tmp_path, monkeypatch):
    from pathlib import Path
    from edara.framework.policy import materials
    db, dispatcher, _ = _upload_workspace(tmp_path)
    original_select = materials.select_upload

    def changed_after_selection(conn, decision):
        selected = original_select(conn, decision)
        Path(selected["path"]).write_text("Changed after the initial hash check.", encoding="utf-8")
        return selected

    monkeypatch.setattr(materials, "select_upload", changed_after_selection)
    try:
        before = db.conn.total_changes
        with pytest.raises(FrameworkError) as error:
            admit_upload(dispatcher, {"parameters": {"source": "uploads"}, "budget_microusd": 100_000}, db, "not-started")
        assert error.value.code == "upload_hash_mismatch"
        assert db.conn.total_changes == before
        assert not (dispatcher.workspace / "inputs" / "admitted").exists()
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
        assert db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    finally:
        db.close()


def test_conflicting_snapshot_is_preserved_and_never_admitted(tmp_path):
    db, dispatcher, documents = _upload_workspace(tmp_path)
    snapshot = dispatcher.workspace / "inputs" / "admitted" / (documents[0]["sha256"] + ".md")
    snapshot.parent.mkdir()
    conflict = b"Existing conflicting bytes must remain untouched."
    snapshot.write_bytes(conflict)
    request = {"parameters": {"source": "uploads"}, "budget_microusd": 100_000}
    try:
        with execution_scope(db, kind="policy", budget_microusd=100_000, config={"mode": "fake"}):
            job = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            with job_scope(db, job):
                before = db.conn.total_changes
                with pytest.raises(FrameworkError) as error:
                    admit_upload(dispatcher, request, db, job)
                assert error.value.code == "upload_snapshot_conflict"
                assert db.conn.total_changes == before
                assert snapshot.read_bytes() == conflict
                assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
                assert db.fetchone("SELECT COUNT(*) n FROM evidence")["n"] == 0
    finally:
        db.close()


@pytest.mark.skipif(__import__("os").name == "nt", reason="Windows absolute paths are foreign on POSIX hosts")
@pytest.mark.parametrize("original_path,title", [
    (r"D:\historical uploads\paper.pdf", None),
    ("D:/historical uploads/paper.pdf", "Original recorded title"),
    (r"\\archive-host\papers\paper.pdf", None),
    ("D:\\" + "\\".join(["archived-material"] * 24) + "\\原始论文.pdf", None),
])
def test_foreign_windows_upload_path_remains_unavailable_without_rebinding(tmp_path, original_path, title):
    from pathlib import PureWindowsPath
    from edara.framework.policy.materials import select_upload
    db, dispatcher, documents = _upload_workspace(tmp_path)
    manifest = dispatcher.workspace / "topic.json"
    native = dispatcher.workspace / documents[0]["path"]
    (dispatcher.workspace / PureWindowsPath(original_path).name).write_bytes(native.read_bytes())
    documents[0] = {"path": original_path, "sha256": documents[0]["sha256"], **({"title": title} if title else {})}
    manifest.write_text(json.dumps({"documents": documents}, ensure_ascii=False), encoding="utf-8")
    before_manifest = manifest.read_bytes()
    try:
        before = db.conn.total_changes
        item = staged_documents(db.conn)[0]
        assert item["path"] == original_path
        assert item["title"] == (title or PureWindowsPath(original_path).stem)
        assert item["document_sha256"] == documents[0]["sha256"]
        assert item["exists"] is False
        with pytest.raises(FrameworkError) as error:
            select_upload(db.conn, {"parameters": {"source": "uploads", "document_sha256": item["document_sha256"]}})
        assert error.value.code == "upload_missing"
        assert manifest.read_bytes() == before_manifest
        assert db.conn.total_changes == before
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations")["n"] == 0
    finally:
        db.close()


@pytest.mark.parametrize("invalid_manifest", [
    '{"documents":',
    json.dumps({"documents": "not a list"}),
    json.dumps({"documents": [{"path": r"D:\archive\paper.pdf", "sha256": "incomplete"}]}),
    json.dumps({"documents": [{"sha256": "a" * 64}]}),
])
def test_foreign_path_handling_keeps_malformed_manifests_rejected(tmp_path, invalid_manifest):
    db, dispatcher, _ = _upload_workspace(tmp_path)
    manifest = dispatcher.workspace / "topic.json"
    manifest.write_text(invalid_manifest, encoding="utf-8")
    try:
        before = db.conn.total_changes
        with pytest.raises(FrameworkError) as error:
            staged_documents(db.conn)
        assert error.value.code == "upload_manifest_invalid"
        assert db.conn.total_changes == before
        assert manifest.read_text(encoding="utf-8") == invalid_manifest
    finally:
        db.close()


def test_dedicated_admission_profile_reaches_actual_atomizer(tmp_path, monkeypatch):
    from edara.framework.p1a.client import heuristic_fake_atomizer, heuristic_fake_linker
    from edara.framework.policy.runtime import freeze_runtime_config
    from tests.framework.test_p1a_live_ledger import _profile
    from tests.framework.test_execution_operations import _raw
    db, dispatcher, documents = _upload_workspace(tmp_path)
    base = _profile().model_dump(mode="json")
    bounded = {
        **base, "max_output_tokens": 32768, "timeout_seconds": 300,
        "parameters": {**base["parameters"], "max_tokens": 32768},
    }
    bounded.pop("capacity_policy", None)
    frozen = freeze_runtime_config({"supplement_admission_model_config": bounded})
    dispatcher.mode = "live"
    dispatcher.admission_model_config = frozen["supplement_admission_model_config"]
    sent = []

    async def send(prepared, profile):
        sent.append(prepared)
        assert profile.model == base["model"]
        assert profile.timeout_seconds == 300
        assert prepared.body["max_tokens"] == 32768
        assert profile.parameters == bounded["parameters"]
        prompt = prepared.body["messages"][-1]["content"]
        response = heuristic_fake_atomizer(prompt) if "section_text" in json.loads(prompt) else heuristic_fake_linker(prompt)
        return _raw(prepared, content=json.dumps(response), model=profile.model)

    monkeypatch.setenv(base["credential_env"], "offline-fixture")
    monkeypatch.setattr("edara.framework.providers.live.send_raw", send)
    request = {"action": "admit_evidence", "parameters": {"source": "uploads", "document_sha256": documents[0]["sha256"]}, "budget_microusd": 1_000_000}
    try:
        with execution_scope(db, kind="policy", budget_microusd=1_000_000, config={"mode": "live"}):
            job = start_job(db, kind="policy_admit_evidence", phase="policy_actions", payload={"decision": request})
            with job_scope(db, job):
                result = admit_upload(dispatcher, request, db, job)
        assert result["status"] == "admitted"
        assert sent
        assert db.fetchone("SELECT COUNT(*) n FROM execution_operations WHERE kind='atomize'")["n"] > 0
    finally:
        db.close()
