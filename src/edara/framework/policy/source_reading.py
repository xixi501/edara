"""Read-only source facts, distinct from Policy disposition and scientific value."""
from __future__ import annotations

import json
import re
import time

from ..execution.store import has_table, rows
from ..execution.read_scope import memoized_read
from ..scout.admission import source_state

PROJECTION = "source-reading/v1"


def _author_input(conn, version):
    """Only the exact creating job's recorded author packet establishes availability."""
    if not has_table(conn, "calls"):
        return None, []
    calls = conn.execute("SELECT call_id,request_json FROM calls WHERE job_id=? AND kind=? ORDER BY rowid",
                         (version["job_id"], "policy_author_" + version["kind"])).fetchall()
    packets, operations = [], []
    for call in calls:
        try:
            packet = json.loads(json.loads(call["request_json"])["user"])
            evidence = packet["evidence"]
            if not isinstance(evidence, list):
                return None, []
            packets.append({item["evidence_id"] for item in evidence})
            operations.append(call["call_id"])
        except (KeyError, TypeError, ValueError):
            return None, []
    # Multiple different packets cannot be attributed to one version by guessing.
    if not packets or any(packet != packets[0] for packet in packets[1:]):
        return None, []
    return packets[0], operations


def _targets(conn):
    if not all(has_table(conn, table) for table in ("research_heads", "research_versions")):
        return []
    from .research_rounds import version_predicate
    predicate, args = version_predicate(conn)
    targets = []
    for version in conn.execute("SELECT v.* FROM research_heads h JOIN research_versions v ON v.version_id=h.version_id WHERE " + predicate + " ORDER BY v.version_id", args):
        payload = json.loads(version["payload_json"])
        # evidence_json also contains inherited evidence: it is not a citation list.
        explicit = set(payload.get("evidence_ids", [])) | set(payload.get("required_evidence", []))
        for claim in payload.get("claims", []):
            explicit.update(claim.get("evidence_ids", []))
        allowed, operations = _author_input(conn, version)
        targets.append((version["version_id"], explicit, allowed, operations))
    return targets


def sources(conn, *, paper_id=None):
    """Current recorded extraction and exact-version relations; never a reading verdict."""
    if not has_table(conn, "papers"):
        return []
    targets = _targets(conn)
    query = "SELECT paper_id,title FROM papers"
    args = ()
    if paper_id is not None:
        query += " WHERE paper_id=?"
        args = (paper_id,)
    result = []
    from .research_rounds import processing_scope, paper_processing_scope
    scope = processing_scope(conn)
    for paper in conn.execute(query + " ORDER BY rowid DESC,paper_id", args):
        if scope and paper_processing_scope(conn, paper["paper_id"]) != scope:
            continue
        state = source_state(conn, paper_id=paper["paper_id"])
        evidence = {e[0] for e in conn.execute("SELECT evidence_id FROM evidence WHERE paper_id=?", (paper["paper_id"],))} if has_table(conn, "evidence") else set()
        relations = [{"version_id": version, "explicit_citation_count": len(explicit & evidence),
                      "author_input_evidence_count": None if allowed is None else len(allowed & evidence),
                      "author_input_status": "unknown" if allowed is None else "recorded",
                      "author_operation_ids": operations}
                     for version, explicit, allowed, operations in targets]
        result.append({"title": paper["title"], **state, "reading_projection": PROJECTION,
                       "extracted_section_count": len(state["processed_section_ids"]),
                       "target_relations": relations})
    return result


def group_facts(hit_ids, sources):
    """Summarize all linked results before sampling or paging. No title-based joins."""
    hits = set(hit_ids)
    linked = {s["paper_id"]: s for s in sources if hits & set(s.get("source_refs", []))}
    recorded = {ref for s in linked.values() if s["extracted_section_count"] for ref in s.get("source_refs", [])}
    targets = {}
    for source in linked.values():
        for relation in source["target_relations"]:
            target = targets.setdefault(relation["version_id"], {"version_id": relation["version_id"],
                "explicit_citation_count": 0, "author_input_evidence_count": 0,
                "author_input_status": "recorded", "author_operation_ids": []})
            target["explicit_citation_count"] += relation["explicit_citation_count"]
            count = relation["author_input_evidence_count"]
            if count is None:
                target["author_input_evidence_count"] = None
                target["author_input_status"] = "unknown"
            elif target["author_input_evidence_count"] is not None:
                target["author_input_evidence_count"] += count
            target["author_operation_ids"] = sorted(set(target["author_operation_ids"]) | set(relation["author_operation_ids"]))
    processed = sorted((s for s in linked.values() if s["extracted_section_count"] or s["evidence_count"]), key=lambda s: s["paper_id"])
    return {"reading_summary": {"linked_paper_count": len(linked),
        "extracted_section_count": sum(s["extracted_section_count"] for s in linked.values()),
        "admitted_evidence_count": sum(s["evidence_count"] for s in linked.values()),
        "no_extraction_record_source_count": len(hits - recorded),
        "target_relations": list(targets.values())},
        "processed_sources": [{k: s[k] for k in ("paper_id", "title", "extracted_section_count", "evidence_count", "target_relations")} |
            {"detail_ref": {"action": "inspect", "target": s["paper_id"]}} for s in processed[:6]],
        "omitted_processed_sources": max(0, len(processed) - 6)}


PUBLIC_SOURCE_WAIT = 'public-source-wait/v1'
PUBLIC_SOURCE_MAX_ATTEMPTS = 3


def _source_action(jobs, identity):
    """Resolve only saved ancestry, never a source name inferred from error prose."""
    found, seen = None, set()
    while identity and identity not in seen:
        seen.add(identity)
        job = jobs.get(identity)
        if not job: break
        decision = json.loads(job.get('payload') or '{}').get('decision') or {}
        params = decision.get('parameters') or {}
        target = params.get('hit_id') or decision.get('target')
        if job['kind']=='policy_admit_evidence' and decision.get('action')=='admit_evidence' and target and params.get('source') not in {'uploads','sections'}:
            found = {'source_ref':target,'action_job_id':identity,'execution_id':job.get('execution_id')}
        identity = job.get('parent_job_id')
    return found


@memoized_read
def public_source_waits(conn, *, at=None):
    """Source-local GET waits from original receipts; no retries or state writes."""
    from . import research_rounds
    from ..scout.admission import _pdf_url
    from ..scout.landing import PROTOCOL as discovery_protocol, legacy_doi_html_retry
    if not has_table(conn,'jobs') or not has_table(conn,'execution_state'): return []
    stamp = time.time() if at is None else at
    scope = research_rounds.scope_id(conn)
    jobs = {j['job_id']:j for j in rows(conn,"SELECT job_id,parent_job_id,execution_id,kind,status,error,"
        "CASE WHEN kind IN ('policy_admit_evidence','admission_download') THEN payload ELSE '{}' END AS payload FROM jobs ORDER BY rowid")}
    hits = {h['hit_id']:h for h in rows(conn,'SELECT hit_id,url FROM scout_hits')} if has_table(conn,'scout_hits') else {}
    def current(binding):
        return binding and binding['source_ref'] in hits and research_rounds.execution_round(conn,binding['execution_id'])==scope
    attempts, latest, requests, receipt_counts = {}, {}, {}, {}
    # Each final receipt is one download call; redirects stay inside it. A
    # legacy job without a receipt still counts once, including across resumes.
    for job in jobs.values():
        if job['kind']!='admission_download': continue
        binding = _source_action(jobs,job['job_id'])
        if current(binding):
            url = _pdf_url(hits[binding['source_ref']]['url'])
            attempts.setdefault(url,set()).add(job['job_id'])
    if has_table(conn,'events'):
        for event in rows(conn,"SELECT reference,payload FROM events WHERE kind='public_source_http_receipt' ORDER BY rowid"):
            value = json.loads(event['payload'])
            job = jobs.get(event['reference'])
            binding = _source_action(jobs,event['reference'])
            identity=value.get('hit_id')
            if (not job or job['kind']!='admission_download' or identity not in hits
                    or value.get('protocol')!='public-source-http/v1' or value.get('job_id')!=job['job_id']
                    or value.get('execution_id')!=job['execution_id']
                    or research_rounds.execution_round(conn,job['execution_id'])!=scope):
                continue
            request=json.loads(job.get('payload') or '{}')
            if (_pdf_url(request.get('url',''))!=_pdf_url(value.get('requested_url',''))
                    or _pdf_url(request.get('url',''))!=_pdf_url(hits[identity]['url'])
                    or binding and binding['source_ref']!=identity):
                continue
            binding=binding or {'source_ref':identity,'action_job_id':job.get('parent_job_id'),'execution_id':job['execution_id']}
            attempts.setdefault(_pdf_url(hits[identity]['url']),set()).add(job['job_id'])
            receipt_counts[job['job_id']] = receipt_counts.get(job['job_id'],0)+1
            latest[binding['source_ref']] = {**binding,'download_job_id':job['job_id'],'receipt':value,'evidence_kind':'http_receipt'}
    if has_table(conn,'policy_science_requests'):
        for stored in rows(conn,'SELECT request_id,data_json FROM policy_science_requests ORDER BY rowid'):
            request = json.loads(stored['data_json'])
            binding = _source_action(jobs,request.get('job_id'))
            if (request.get('status')!='needs_resources' or not current(binding)
                    or not re.fullmatch(r'Public PDF source returned HTTP [0-9]{3}',request.get('question',''))):
                continue
            identity = binding['source_ref']
            requests.setdefault(identity,[]).append(stored['request_id'])
            latest.setdefault(identity,{**binding,'download_job_id':None,'receipt':None,
                'evidence_kind':'legacy_resource_request','legacy_question':request['question']})
    result=[]
    for identity,value in latest.items():
        receipt=value['receipt'] or {}
        url=_pdf_url(hits[identity]['url']);used=sum(max(1,receipt_counts.get(job,0)) for job in attempts.get(url,()))
        material=source_state(conn,source_ref=identity)
        available=material['processed'] or receipt.get('classification')=='downloaded'
        retry_at=receipt.get('retry_at')
        discovery=legacy_doi_html_retry(receipt)
        retry=discovery or bool(receipt.get('retry_eligible') and not receipt.get('challenge') and type(retry_at) in {int,float})
        ready=retry and (discovery or stamp>=retry_at) and used<PUBLIC_SOURCE_MAX_ATTEMPTS
        status=('material_available' if available else 'retry_exhausted' if retry and used>=PUBLIC_SOURCE_MAX_ATTEMPTS
                else 'retry_ready' if ready else 'waiting' if retry else 'access_blocked')
        result.append({**value,'protocol':PUBLIC_SOURCE_WAIT,'round_id':scope,'requested_url':url,
            'final_url':receipt.get('final_url'),'status':status,'blocking':not available and not ready,
            'retry_at':retry_at if retry else None,'retry_eligible':retry and used<PUBLIC_SOURCE_MAX_ATTEMPTS,
            'attempt_count':used,'max_attempts':PUBLIC_SOURCE_MAX_ATTEMPTS,'request_ids':requests.get(identity,[]),
            **({'recovery_protocol':discovery_protocol} if discovery else {}),
            'scientific_acceptance':False})
    return result


def source_retry_basis(conn, source_ref):
    """A real due HTTP receipt is new technical input, never new science."""
    from ..execution.store import digest
    retry=next((value for value in public_source_waits(conn) if value['source_ref']==source_ref
                and value['status']=='retry_ready' and value['retry_eligible']
                and value['attempt_count']<value['max_attempts']),None)
    return ({'protocol':PUBLIC_SOURCE_WAIT,'receipt_sha256':digest(retry['receipt']),
             'attempt_count':retry['attempt_count'],'max_attempts':retry['max_attempts'],
             **({'recovery_protocol':retry['recovery_protocol']} if retry.get('recovery_protocol') else {})}
            if retry else None)


def source_wait_for(waits, source_ref, *, url=None):
    from ..scout.admission import _pdf_url
    normalized = _pdf_url(url) if url else None
    return next((item for item in waits if item.get('blocking') and (item['source_ref']==source_ref
        or normalized and normalized in {item.get('requested_url'),item.get('final_url')})),None)


def require_source_access(conn, source_ref):
    """Actual download preflight, sharing the menu's source-local wait authority."""
    from ..domain.contracts import FrameworkError
    hit=next((x for x in rows(conn,'SELECT hit_id,url FROM scout_hits WHERE hit_id=?',(source_ref,))),None)
    wait=source_wait_for(public_source_waits(conn),source_ref,url=(hit or {}).get('url'))
    if wait:
        error=FrameworkError('public_source_blocked','The recorded public source is waiting for access or an eligible retry')
        error.source_wait=wait
        raise error


def scope_source_requests(requests, waits):
    by_request={identity:item for item in waits for identity in item.get('request_ids',[])}
    return [{**request,'resource_scope':{'kind':'source','source_ref':by_request[request['request_id']]['source_ref']},
        'source_access_state':by_request[request['request_id']]['status'],'blocks_unrelated_sources':False}
        if request.get('request_id') in by_request else request for request in requests]



def _required_source_refs(view):
    pending=(view.get('topic_core') or {}).get('pending_sources',[])
    return {item[key] for item in pending for key in ('candidate_id','paper_id') if item.get(key)}


def required_source_waits(view):
    """Only current necessary sources may cause a source-access stop."""
    refs=_required_source_refs(view)
    urls={item['hit_id']:item.get('url') for item in view.get('literature_hits',[])}
    waits=view.get('source_access_waits',[])
    matched=[source_wait_for(waits,identity,url=urls.get(identity)) for identity in refs]
    return [wait for wait in waits if wait.get('blocking') and wait in matched]

def required_source_work_available(view):
    """Concrete selected reads only; inspection or another query cannot clear access."""
    from .offers import offers_from_view
    identities=_required_source_refs(view)
    for offer in offers_from_view(view):
        if not offer.enabled or offer.action!='admit_evidence': continue
        params=offer.parameters
        refs={params.get('hit_id'),params.get('paper_id')}
        if params.get('document_sha256'):
            refs.update(prefix+params['document_sha256'] for prefix in ('input-document:','carried-document:'))
        if (refs-{None}) & identities: return True
    return False
