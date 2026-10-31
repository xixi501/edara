"""Explicit work-level reference interpretation of a captured source Review.

The frozen packet, decisions, reasons, source choices and read identities never
change. Existing raw/parser provenance proves only a bibliographic arXiv work,
not identical versions, PDF bytes, atom evidence or reusable source processing.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from ..domain.contracts import FrameworkError
from ..domain.science import ParsedDocument
from ..execution.operations import OperationService
from ..execution.output_contract import OutputContract, decode_output
from ..execution.service import RuntimeService
from ..execution.store import canonical, digest, has_table, now, row, rows, transaction
from ..research.references import project_references
from . import research_rounds, topic_core_contracts
from .atom_evidence import source_keys

PROCESSOR = "source-review-reference-interpretation/v1"
REFERENCE_FIELDS = ("/findings/*/candidate_ids/*",)
COVERAGE_ERROR = "Independent source Review must assess every selected core source against every criterion"
ARXIV_ID = r"(?:[0-9]{4}[.][0-9]{4,5}|[a-z.-]+/[0-9]{7})"
HEADER = re.compile(r"^arXiv:\s*("+ARXIV_ID+r")(v[0-9]+)?(?:\s|$)",re.IGNORECASE)


def applicable(operation):
    contract=(operation or {}).get("request",{}).get("output_contract",{})
    return contract.get("role")=="topic_core_sources_review" and contract.get("version")=="structured-output/v1"


def _invalid(message):
    return FrameworkError("source_review_reference_recovery_invalid",message)


def _candidate_work(candidate):
    """Only explicit arXiv links/identifiers, never a title or a fuzzy match."""
    found=set()
    for field in ("url","external_id"):
        value=candidate.get(field)
        if not isinstance(value,str):continue
        parsed=urlsplit(value)
        if parsed.scheme in {"http","https"} and parsed.hostname in {"arxiv.org","www.arxiv.org","export.arxiv.org"}:
            match=re.fullmatch(r"/(?:abs|pdf)/("+ARXIV_ID+r")(v[0-9]+)?(?:[.]pdf)?/?",parsed.path,re.IGNORECASE)
        else:
            match=re.fullmatch(r"arxiv:("+ARXIV_ID+r")(v[0-9]+)?",value,re.IGNORECASE)
        if match:
            work=source_keys({"url":"https://arxiv.org/abs/"+match.group(1)})[0]
            found.add((work,match.group(2).lower() if match.group(2) else None))
    if len(found)>1:raise _invalid("Candidate arXiv identifiers or versions conflict")
    return next(iter(found),None)


def _input_work(conn, packet, candidate):
    """Rebuild an existing same-round raw/ingest/parser chain; no new parsing."""
    identity=candidate["candidate_id"]
    if candidate.get("source")!="original_input" or not identity.startswith("input-document:"):
        raise _invalid("Only a frozen original-input candidate may be interpreted")
    sha=identity.split(":",1)[1]
    if not re.fullmatch("[0-9a-f]{64}",sha) or candidate.get("source_identity")!=sha:
        raise _invalid("The input reference lost its frozen raw SHA256")
    rid=packet["round_id"];stored=research_rounds.get(conn,rid)
    inputs=[item for item in (stored or {}).get("original_inputs",[]) if item.get("document_sha256")==sha]
    if len(inputs)!=1:raise _invalid("The original input is not uniquely owned by this round")
    papers=[paper for paper in rows(conn,"SELECT paper_id,raw_sha256,raw_path FROM papers WHERE raw_sha256=?",(sha,))
        if research_rounds.paper_processing_scope(conn,paper["paper_id"])==rid
        and research_rounds.allows_paper(conn,paper["paper_id"],round_id=rid)]
    if len(papers)!=1:raise _invalid("A unique same-round parsed paper is required")
    paper=papers[0]
    db_file=conn.execute("PRAGMA database_list").fetchone()[2]
    if not db_file:raise _invalid("Original source proof requires a file-backed workspace")
    workspace=Path(db_file).resolve().parent
    blob=(workspace/"blobs"/paper["raw_path"]).resolve()
    if blob.parent!=(workspace/"blobs").resolve() or not blob.is_file():
        raise _invalid("The bound source blob is unavailable")
    raw=blob.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=sha:raise _invalid("Original source bytes changed")
    ingests=[]
    for event in rows(conn,"SELECT event_id,payload FROM events WHERE paper_id=? AND reference=? AND kind='paper_ingested'",
                      (paper["paper_id"],paper["paper_id"])):
        receipt=json.loads(event["payload"])
        job=row(conn,"SELECT execution_id,status FROM jobs WHERE job_id=?",(receipt.get("job_id"),))
        if (receipt.get("raw_sha256")==sha and receipt.get("processing_scope")==rid and job
                and job["execution_id"]==receipt.get("execution_id") and job["status"]=="done"
                and research_rounds.execution_round(conn,job["execution_id"])==rid):
            ingests.append((event,receipt))
    if len(ingests)!=1:raise _invalid("The exact completed ingestion provenance is missing or ambiguous")
    event,ingest=ingests[0]
    from ..p1a.ingest import processing_workspace
    expected=processing_workspace(workspace,rid).resolve()
    if Path(ingest.get("parser_workspace","")).resolve()!=expected:
        raise _invalid("The parser artifact directory escaped its recorded round")
    artifacts=[]
    for path in (expected/"parser-cache").glob("*.json"):
        payload=path.read_bytes()
        try:value=json.loads(payload)
        except (ValueError,UnicodeError):continue
        identity=value.get("parser") if isinstance(value,dict) else None
        if not isinstance(identity,dict):continue
        key=hashlib.sha256(raw+json.dumps(identity,sort_keys=True).encode()).hexdigest()
        if path.stem!=key:continue
        try:ParsedDocument.model_validate(value)
        except ValueError as error:raise _invalid("The bound parser artifact violates its saved contract") from error
        headers=[]
        for index,item in enumerate(value.get("structure",{}).get("document",{}).get("texts",[])):
            if item.get("label")!="page_header" or not any(p.get("page_no")==1 for p in item.get("prov",[])):
                continue
            text=item.get("text")
            match=HEADER.match(text) if isinstance(text,str) else None
            if not match:continue
            if item.get("orig",text)!=text or text not in value["text"]:
                raise _invalid("The first-page arXiv header is inconsistent")
            work=source_keys({"url":"https://arxiv.org/abs/"+match.group(1)})[0]
            headers.append({"work_key":work,"version":match.group(2).lower() if match.group(2) else None,
                "text_sha256":hashlib.sha256(text.encode()).hexdigest(),"path":"/structure/document/texts/"+str(index),
                "page":1,"label":"page_header"})
        identities={(h["work_key"],h["version"]) for h in headers}
        if len(identities)!=1:raise _invalid("No unique explicit first-page arXiv header is bound to this source")
        work,version=next(iter(identities))
        artifacts.append({"work_key":work,"version":version,"parser_cache_key":key,
            "parser_artifact_sha256":hashlib.sha256(payload).hexdigest(),"parser_identity_sha256":digest(identity),
            "parser_artifact":str(path.relative_to(workspace)),"headers":headers})
    if len(artifacts)!=1:raise _invalid("The original raw/parser artifact binding is missing or ambiguous")
    return {"input_candidate_id":candidate["candidate_id"],"paper_id":paper["paper_id"],"raw_sha256":sha,
        "round_id":rid,"paper_ingested_event_id":event["event_id"],"paper_ingested_receipt_sha256":digest(ingest),
        "ingestion_job_id":ingest["job_id"],"ingestion_execution_id":ingest["execution_id"],**artifacts[0]}


def _origin(conn, operation_id):
    operations=OperationService(conn);operation=operations.get(operation_id)
    if not operation or not applicable(operation):
        raise _invalid("Only an original source-selection Review may use this interpretation")
    captured=operations.captured_response(operation_id)
    if captured["finish_reason"]!="stop" or captured["billing_status"]!="settled":
        raise _invalid("The original complete response and settlement are required")
    proof=operations.saved_result(operation_id)
    packet=json.loads(operation["request"]["user"]);topic_core_contracts.binding(packet)
    if packet["kind"]!="core_sources_review" or research_rounds.execution_round(conn,operation["execution_id"])!=packet["round_id"]:
        raise _invalid("The original operation does not own this frozen source Review")
    material=packet["review_packet"]["artifact"];saved=material.get("core_sources") or {}
    draft=row(conn,"SELECT packet_json,result_json FROM policy_topic_core_records WHERE record_id=? AND round_id=? AND kind='core_sources_draft'",
              (saved.get("record_id"),packet["round_id"]))
    if not draft:raise _invalid("The exact frozen source proposal is missing")
    draft_packet=json.loads(draft["packet_json"]);draft_body=json.loads(draft["result_json"])
    typed=topic_core_contracts.validate_core_sources(draft_body,draft_packet).model_dump(mode="json")
    if (saved!={"record_id":saved["record_id"],"packet_sha256":draft_packet["packet_sha256"],**typed}
            or packet.get("core_sources_id")!=saved["record_id"]):
        raise _invalid("The Review proposal differs from its original source draft")
    contract=OutputContract.model_validate(operation["request"]["output_contract"])
    decoded=decode_output(proof["result"],contract);body=decoded["payload"]
    topic_core_contracts.CoreSourcesReview.model_validate(body)
    try:topic_core_contracts.validate_core_sources_review(body,packet)
    except FrameworkError as error:
        if error.code!="topic_core_contract_invalid" or str(error)!=COVERAGE_ERROR:
            raise _invalid("The original failure is not solely incomplete source-reference coverage") from error
    else:
        # Keep already-issued interpretation receipts verifiable after a
        # consumer contract is relaxed; a newly valid report needs no recovery.
        if not row(conn,"SELECT 1 FROM execution_processing WHERE operation_id=? AND raw_id=? AND processor_version=?",
                   (operation_id,proof["raw_id"],PROCESSOR)):
            raise _invalid("A valid source Review must not be reinterpreted")
    errors=rows(conn,"SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? "
        "AND status='invalid' AND processor_version LIKE 'output-semantic/%' ORDER BY rowid",(operation_id,proof["raw_id"]))
    if not errors or any(json.loads(item["error"] or "{}").get("original_error")!={"code":"topic_core_contract_invalid","message":COVERAGE_ERROR} for item in errors):
        raise _invalid("Preserve the exact original reference-coverage consumer diagnostic")
    candidates={item["candidate_id"]:item for item in material["candidates"]}
    selected={item["candidate_id"] for item in saved["items"] if item["role"]=="core"}
    referenced={identity for finding in body["findings"] for identity in finding["candidate_ids"]}
    if not referenced<=set(candidates):raise _invalid("Foreign Review references cannot be interpreted")
    aliases={};facts=[]
    for alias in sorted(referenced-selected):
        fact=_input_work(conn,packet,candidates[alias])
        matching=[(identity,_candidate_work(candidate)) for identity,candidate in candidates.items()
                  if _candidate_work(candidate) and _candidate_work(candidate)[0]==fact["work_key"]]
        if len(matching)!=1 or matching[0][0] not in selected:
            raise _invalid("The original directory does not identify a unique selected work")
        target,(_,version)=matching[0]
        if version is not None and version!=fact["version"]:
            raise _invalid("A conflicting or unproved pinned version cannot replace a Review reference")
        aliases[alias]=target
        facts.append({**fact,"selected_candidate_id":target,"selected_reference_version":version,
                      "selected_reference":{k:candidates[target][k] for k in ("url","external_id") if k in candidates[target]}})
    if not aliases:raise _invalid("No strongly bound original-input reference needs interpretation")
    mapped,changes=project_references(body,aliases,REFERENCE_FIELDS)
    if not changes:raise _invalid("No declared Review reference position changed")
    topic_core_contracts.validate_core_sources_review(mapped,packet)
    identity="process-"+digest([operation_id,proof["raw_id"],PROCESSOR])[:32]
    interpretation={"scope":"source_selection_review_only","equivalence":"bibliographic_work_only",
        "version_not_established":True,"byte_equivalence":False,"atom_evidence_authority":False,
        "source_processing_reuse_authority":False,"selected_source_read_identity_unchanged":True,
        "strong_identity_facts":facts,"strong_identity_facts_sha256":digest(facts)}
    result={"result":mapped,"metadata":decoded["metadata"],"changes":[*decoded["changes"],*changes],
        "request_hash":proof["request_hash"],"raw_hash":proof["raw_hash"],"original_errors":errors,
        "output_contract":operation["request"]["output_contract"],"source_reference_interpretation":interpretation,
        "reference_fields":list(REFERENCE_FIELDS),"non_reference_scientific_fields_equal":True,
        "scientific_qualification":"not_granted","publication_allowed":False}
    return {"receipt":proof,"proof":{"processing_id":identity,"raw_id":proof["raw_id"],"request_hash":proof["request_hash"]},
            "result":result,"operation":operation}


def _request(origin):
    return {**origin["proof"],"operation_id":origin["receipt"]["operation_id"],"interpretation_hash":digest(origin["result"])}


def _preview(origin, saved):
    return {**_request(origin),"status":"ready","recovery_kind":"source_review_reference",
        "existing_processing":bool(saved),"consumer_valid":True,"publication_allowed":False,
        "scientific_qualification":"not_granted","model_calls_required_for_recovery":0,"cost_microusd":0,
        "source_reference_interpretation":origin["result"]["source_reference_interpretation"],
        "changes":origin["result"]["changes"],"original_errors":origin["result"]["original_errors"],
        "allowed_actions":[] if saved else ["apply_local_recovery"]}


def _saved(conn, origin):
    saved=row(conn,"SELECT * FROM execution_processing WHERE processing_id=?",(origin["proof"]["processing_id"],))
    if saved and (saved["operation_id"]!=origin["receipt"]["operation_id"] or saved["raw_id"]!=origin["proof"]["raw_id"]
            or saved["processor_version"]!=PROCESSOR or saved["status"]!="valid"
            or saved["result_json"]!=canonical(origin["result"])
            or saved["error_code"]!="source_review_work_reference_interpreted"
            or saved["error"]!=canonical(origin["result"]["original_errors"])
            or RuntimeService(conn)._command("source-review-reference-recovery:"+origin["receipt"]["operation_id"],_request(origin))!=_preview(origin,True)):
        raise _invalid("The saved interpretation differs from its original response, provenance or explicit command")
    return saved


def preview_recovery(conn, operation_id):
    origin=_origin(conn,operation_id)
    return _preview(origin,_saved(conn,origin))


def apply_recovery(conn, operation_id, *, job_id):
    from .conclusion_recovery import _reconciliation_consumer
    from ..execution.context import require_job
    with transaction(conn):
        origin=_origin(conn,operation_id)
        if not _reconciliation_consumer(conn,job_id,origin):
            raise _invalid("Use an explicit saved-raw reconciliation command")
        context=require_job(conn,job_id,publish=True)
        if research_rounds.execution_round(conn,context["execution_id"])!=origin["result"]["source_reference_interpretation"]["strong_identity_facts"][0]["round_id"]:
            raise _invalid("The reconciliation consumer belongs to another scientific round")
        saved=_saved(conn,origin)
        OperationService(conn).process_saved(operation_id,job_id=job_id)
        if not saved:
            conn.execute("INSERT INTO execution_processing VALUES(?,?,?,?,?,?,?,?,?)",
                (origin["proof"]["processing_id"],operation_id,origin["proof"]["raw_id"],PROCESSOR,"valid",
                 canonical(origin["result"]),"source_review_work_reference_interpreted",canonical(origin["result"]["original_errors"]),now()))
            RuntimeService(conn)._receipt("source-review-reference-recovery:"+operation_id,_request(origin),
                "source_review_reference_recovery",context["execution_id"],_preview(origin,True))
        return _preview(origin,True)


def verified_output(conn, operation_id, *, job_id=None, request=None):
    if not has_table(conn,"execution_processing") or not row(conn,
            "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?",(operation_id,PROCESSOR)):
        return None
    origin=_origin(conn,operation_id);_saved(conn,origin)
    if job_id:OperationService(conn).verify_receipt(operation_id,job_id,request)
    elif request is not None:OperationService(conn).saved_result(operation_id,request=request)
    return {**origin["receipt"],**origin["result"],"raw_result":origin["receipt"]["result"],
            "processing_id":origin["proof"]["processing_id"],"semantic_validation_required":True}
