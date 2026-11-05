"""Read-only source and target evidence projections for an explicit research round.

Uses existing Scout receipts, source hashes, atom targets and independent Critic
bindings. It does not read design artifacts or alter original work/cost records.
"""
from __future__ import annotations

from ..execution.read_scope import memoized_read

import hashlib
import json

from ..domain.contracts import FrameworkError
from ..domain.review_packet import _filter_artifact
from ..execution.store import canonical, digest, has_table, row, rows
from ..research.service import ResearchService
from . import research_rounds
from .atom_evidence import atom_binding, validate_target, need_state, costs
from .run_requirements import _query, _under
from .topic_core_contracts import binding, validate_selection


def _fail(message):
    raise FrameworkError("topic_core_material_invalid", message)


def _json(value, default=None):
    return json.loads(value) if value else ({} if default is None else default)


def _round(conn, identity):
    value = research_rounds.get(conn, identity)
    if not value:
        _fail("An explicit stored research round is required")
    return value


def _query_jobs(conn, jobs):
    result = {job["job_id"]: job for job in jobs}
    pending = list(result.values())
    while pending:
        original = _json(pending.pop().get("result")).get("reused_from")
        if original and original not in result:
            saved = row(conn, "SELECT * FROM jobs WHERE job_id=?", (original,))
            if not saved:
                _fail("A cached query lost its original response")
            result[original] = saved
            pending.append(saved)
    return result


def _query_receipt(conn, job, jobs=None):
    inputs = _json(job.get("payload")).get("search_input", {})
    return _query(job, jobs or _query_jobs(conn, [job]), inputs.get("mode"))


def _carried(conn, current):
    result = []
    for saved in current.get("materials", {}).get("papers", []):
        paper = row(conn, "SELECT paper_id,title,raw_sha256 FROM papers WHERE paper_id=?", (saved["paper_id"],))
        if not paper or paper["raw_sha256"] != saved["raw_sha256"]:
            _fail("A carried paper changed its original content binding")
        expected = saved.get("sections", [])
        for section in expected:
            actual = row(conn, "SELECT text_sha256 FROM sections WHERE paper_id=? AND section_id=?",
                         (paper["paper_id"], section["section_id"]))
            if not actual or actual["text_sha256"] != section["text_sha256"]:
                _fail("A carried parsed section changed")
        result.append({"candidate_id": "carried-paper:" + paper["paper_id"], "source": "carried_paper",
                       "title": paper["title"], "abstract": "", "source_identity": paper["raw_sha256"],
                       "paper_id": paper["paper_id"], "metadata_receipt_refs": [],
                       "retrieval_scope": "explicit_round_source_carryover",
                       "limitations": ["Historical source material; not a fresh Topic search result."]})
    for saved in current.get("materials", {}).get("documents", []):
        result.append({"candidate_id": "carried-document:" + saved["document_sha256"],
                       "source": "carried_document", "title": saved["title"], "abstract": "",
                       "source_identity": saved["document_sha256"], "document_sha256": saved["document_sha256"],
                       "metadata_receipt_refs": [], "retrieval_scope": "explicit_round_document_carryover",
                       "limitations": ["Staged document; parsing and extraction are separate work."]})
    return result


def selection_candidates(conn, round_id):
    current = _round(conn, round_id)
    selected = {}
    query_jobs = rows(conn, "SELECT j.* FROM jobs j JOIN execution_state e ON e.execution_id=j.execution_id "
                      "WHERE j.kind='scout_query' AND j.phase='scout' AND json_extract(e.config_json,'$.round_id')=? "
                      "AND json_extract(j.payload,'$.search_input.evidence_target') IS NULL "
                      "AND j.status IN ('done','partial') ORDER BY j.rowid", (round_id,)) if has_table(conn, "execution_state") else []
    jobs = _query_jobs(conn, query_jobs)
    for job in query_jobs:
        try:
            proof = _query_receipt(conn, job, jobs)
        except (FrameworkError, ValueError, TypeError, KeyError) as error:
            _fail("Topic query has no verified receipt: " + job["job_id"] + " (" + str(error) + ")")
        for hit_id, work in zip(proof["hit_ids"], proof["works"]):
            hit = row(conn, "SELECT hit_id,dedupe_key FROM scout_hits WHERE hit_id=?", (hit_id,))
            if not hit or "sh-" + hashlib.sha256(hit["dedupe_key"].encode()).hexdigest()[:20] != hit_id:
                _fail("A Topic search hit no longer matches its stored source identity")
            candidate = selected.setdefault(hit_id, {
                "candidate_id": hit_id, **{key: work[key] for key in
                    ("source", "external_id", "title", "abstract", "url", "year") if key in work},
                "source_identity": hit["dedupe_key"], "metadata_receipt_refs": [],
                "retrieval_scope": "ordinary_topic_search", "limitations": [], "query_receipts": []})
            candidate["metadata_receipt_refs"].append(job["job_id"])
            candidate["query_receipts"].append({key: proof[key] for key in
                ("job_id", "original_search_job_id", "query_key", "response_hash", "partial", "errors", "source_results")})
            if proof["partial"]:
                candidate["limitations"].append("Partial query " + job["job_id"] + ": " + canonical(proof["errors"]))
    originals=[{'candidate_id':'input-document:'+x['document_sha256'],'source':'original_input',
        'title':x['title'],'abstract':'','source_identity':x['document_sha256'],'document_sha256':x['document_sha256'],
        'metadata_receipt_refs':[],'retrieval_scope':'explicit_original_input',
        'limitations':['Original PDF bytes only; parsing and scientific extraction must be done in this round.']}
        for x in current.get('original_inputs',[])]
    return [*selected.values(), *_carried(conn, current), *originals]


def _paper_for(conn, candidate, round_id):
    identity = candidate["candidate_id"]
    if candidate["source"] == "carried_paper":
        return candidate["paper_id"]
    if candidate['source'] in {'carried_document','original_input'}:
        papers=rows(conn,'SELECT paper_id FROM papers WHERE raw_sha256=? ORDER BY rowid DESC',(candidate['document_sha256'],))
        return next((x['paper_id'] for x in papers if research_rounds.allows_paper(conn,x['paper_id'],round_id=round_id)),None)

    hit = row(conn, "SELECT admitted_paper_id FROM scout_hits WHERE hit_id=?", (identity,))
    return (hit or {}).get("admitted_paper_id")



def source_equivalences(conn, round_id):
    """Only exact source aliases, never processing availability or priority."""
    groups = {}
    for candidate in selection_candidates(conn,round_id):
        paper_id = _paper_for(conn,candidate,round_id)
        paper = row(conn,"SELECT raw_sha256 FROM papers WHERE paper_id=?",(paper_id,)) if paper_id else None
        key = paper['raw_sha256'] if paper and research_rounds.allows_paper(conn,paper_id,round_id=round_id) else candidate['source_identity']
        groups.setdefault(key,[]).append(candidate['candidate_id'])
    return [{'candidate_ids':ids} for ids in groups.values() if len(ids)>1]

def _require_source_scope(conn, round_id, paper_id):
    if not research_rounds.allows_paper(conn, paper_id, round_id=round_id):
        _fail("A source is outside explicit round carryover and consumed admission receipts: " + paper_id)


def _source(conn, paper_id):
    from ..scout.admission import source_state
    paper = row(conn, "SELECT paper_id,title,raw_sha256 FROM papers WHERE paper_id=?", (paper_id,))
    if not paper:
        _fail("Selected source paper disappeared")
    sections = rows(conn, "SELECT section_id,title,text,text_sha256,selected,atomized FROM sections "
                     "WHERE paper_id=? ORDER BY ordinal", (paper_id,))
    for section in sections:
        if hashlib.sha256(section["text"].encode()).hexdigest() != section["text_sha256"]:
            _fail("A source section differs from its recorded text hash")
    fidelity = rows(conn, "SELECT review_id,reviewer,verdict,findings,target_kind,target_id FROM reviews "
                    "WHERE paper_id=? AND reviewer='rule-source-fidelity/v1' ORDER BY rowid", (paper_id,)) if has_table(conn, "reviews") else []
    for review in fidelity:
        review["findings"] = _json(review["findings"], [])
    return {**paper, "source_ref": paper_id, "sections": sections, "source_fidelity": fidelity,
            "read_scope": {"parsed_sections": len(sections),
                           "extracted_sections": [s["section_id"] for s in sections if s["atomized"]],
                           "full_document_extraction": False},
            "limitations": ["Parsing is not complete semantic reading; each extraction keeps its original target and section scope."]}, source_state(conn, paper_id=paper_id)



def _verified_partial_atom(conn, job, evidence):
    """Read the completed original batch; never retry or promote rejected items."""
    from types import SimpleNamespace
    from ..execution.operations import OperationService
    from ..p1a.agents import _quote_span, _sha, _target_hash
    from ..p1a.models import AtomizerOutput
    from ..provider_compat import normalise_atomizer
    try:
        if (job["status"]!="partial" or job.get("error") or not job.get("finished_at")
                or job["paper_id"]!=evidence["paper_id"]):
            return None
        result=_json(job.get("result"));payload=_json(job.get("payload"))
        if payload.get("section_id")!=evidence["section_id"] or not result.get("rejected"):
            return None
        saved=row(conn,"SELECT call_id FROM evidence WHERE evidence_id=?",(evidence["atom_id"],))
        if not saved or not saved["call_id"]:return None
        operations=OperationService(conn);operation=operations.get(saved["call_id"])
        if not operation or operation["job_id"]!=job["job_id"]:return None
        if (operation["request"].get("output_contract") or {}).get("role")!="atomize":return None
        captured=operations.captured_response(saved["call_id"])
        if captured["finish_reason"]!="stop" or captured["billing_status"]!="settled":return None
        proof=operations.saved_result(saved["call_id"])
        packet=json.loads(operation["request"]["user"])
        section=row(conn,"SELECT title,text,text_sha256 FROM sections WHERE section_id=? AND paper_id=?",
                    (evidence["section_id"],evidence["paper_id"]))
        if (not section or packet.get("section_text")!=section["text"] or packet.get("section_title")!=section["title"]
                or hashlib.sha256(section["text"].encode()).hexdigest()!=section["text_sha256"]):
            return None
        target=packet.get("evidence_target")
        if target!=payload.get("evidence_target") or target is not None and result.get("evidence_target")!=target:
            return None
        output=AtomizerOutput.model_validate(normalise_atomizer(proof["result"]))
        limits=(target or {}).get("limits",{})
        admitted=[];rejected=0;matched=False
        for kind,items,limit in (("atom",output.atoms,int(limits.get("max_atoms_per_section",4)) if target else 1),
                                 ("statement",output.statements,int(limits.get("max_statements_per_section",4)) if target else 1)):
            if limit<1 or target and len(items)>limit:return None
            for item in items[:limit]:
                identity="ev-"+_sha(json.dumps({"paper":evidence["paper_id"],"section":evidence["section_id"],
                    "kind":kind,"claim":item.claim,"quote":item.quote,
                    **({"content":item.model_dump(mode="json")} if target else {})},sort_keys=True))[:24]
                span=_quote_span(section["text"],item.quote)
                if span:admitted.append(identity)
                else:rejected+=1
                if identity==evidence["atom_id"] and kind=="atom":
                    actual={"mechanism":item.mechanism,"conditions":list(item.conditions),
                            "effect":item.effect,"limitations":list(item.limitations)}
                    matched=(item.claim==evidence["claim"] and item.quote==evidence["quote"]
                        and span==(evidence["quote_start"],evidence["quote_end"]) and actual==evidence["payload"])
        if not matched or result.get("evidence_ids")!=admitted or result.get("admitted")!=len(admitted) or result.get("rejected")!=rejected:
            return None
        adapter=SimpleNamespace(fetchone=lambda sql,args:row(conn,sql,args))
        fingerprint=_target_hash(adapter,"evidence",evidence["atom_id"])
        reviewed=row(conn,"SELECT review_id FROM reviews WHERE target_kind='evidence' AND target_id=? "
            "AND target_sha256=? AND reviewer='rule-source-fidelity/v1' AND verdict IN ('accepted','accepted_with_limits') LIMIT 1",
            (evidence["atom_id"],fingerprint))
        if not reviewed:return None
        return {"job_status":"partial","result_sha256":digest(result),"call_id":saved["call_id"],
                "raw_id":proof["raw_id"],"admitted":len(admitted),"rejected":rejected,"source_review_id":reviewed["review_id"]}
    except (FrameworkError,ValueError,TypeError,KeyError):
        return None

def selection_materials(conn, round_id, selection_packet, selection_result, *, core_sources=None):
    binding(selection_packet)
    if selection_packet["round_id"] != round_id:
        _fail("Paper selection belongs to a different research round")
    result = validate_selection(selection_result, selection_packet)
    candidates = {v["candidate_id"]: v for v in selection_candidates(conn, round_id)}
    frozen = {v["candidate_id"]: v for v in selection_packet["review_packet"]["artifact"]["candidates"]}
    accepted = [v.candidate_id for v in result.items if v.verdict == "accepted"]
    if core_sources is not None:
        from .topic_core_contracts import validate_core_sources, validate_core_sources_review
        selected = validate_core_sources(core_sources['result'],core_sources['packet'])
        review = core_sources.get('review')
        if (not review or review.get('target_id')!=core_sources['record_id']
                or validate_core_sources_review(review['result'],review['packet']).verdict!='accepted'
                or core_sources['packet']['round_id']!=round_id
                or core_sources['packet']['review_packet']['artifact']['paper_selection']['packet_sha256']!=selection_packet['packet_sha256']
                or review['packet']['review_packet']['artifact']['core_sources']['record_id']!=core_sources['record_id']
                or review['packet']['review_packet']['artifact']['core_sources']['items']!=core_sources['result']['items']):
            _fail('Only the exact independently reviewed source selection may restrict Core formation')
        accepted = [item.candidate_id for item in selected.items if item.role=='core']
    sources, atoms, pending, paper_ids = [], [], [], []
    for identity in accepted:
        candidate = candidates.get(identity)
        if not candidate:
            _fail("An accepted candidate has no current bound query or carryover source")
        projected = _filter_artifact(candidate, set(selection_packet["review_packet"]["allowed_rq_ids"]))
        for field in ("source", "title", "abstract", "url", "year", "external_id", "source_identity", "retrieval_scope"):
            if field in frozen[identity] and frozen[identity][field] != projected.get(field):
                _fail("Frozen candidate metadata no longer matches its original source")
        paper_id = _paper_for(conn, candidate, round_id)
        if not paper_id or not research_rounds.allows_paper(conn, paper_id, round_id=round_id):
            pending.append({"candidate_id": identity, "reason": "source_admission_required"})
            continue
        if paper_id in paper_ids:
            next(source for source in sources if source["paper_id"] == paper_id)["selection_candidate_ids"].append(identity)
            continue
        source, state = _source(conn, paper_id)
        source["selection_candidate_ids"] = [identity]
        sources.append(source)
        paper_ids.append(paper_id)
        records = rows(conn, "SELECT evidence_id,job_id FROM evidence WHERE paper_id=? AND kind='atom' "
                       "AND status='admitted' AND review_status IN ('accepted','accepted_with_limits') ORDER BY rowid", (paper_id,))
        for record in records:
            job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (record["job_id"],))
            evidence = ResearchService(conn)._evidence(record["evidence_id"])
            partial = (_verified_partial_atom(conn,job,{**evidence,"atom_id":evidence["evidence_id"]})
                       if job and job["kind"]=="atomize" and job["status"]=="partial" else None)
            if not job or job["kind"] != "atomize" or job["status"] != "done" and not partial:
                pending.append({"candidate_id":identity,"paper_id":paper_id,"evidence_id": record["evidence_id"], "reason": "source_extraction_receipt_unverified"})
                continue
            payload = _json(job["payload"])
            target = payload.get("evidence_target")
            atoms.append({**evidence, "atom_id": evidence["evidence_id"],
                          "extraction_scope": {"job_id": record["job_id"], "section_id": evidence["section_id"],
                                               "kind": "atom_targeted" if target else "ordinary_source_section",
                                               "evidence_target": target,
                                               **({"partial_source_receipt":partial} if partial else {})}})
        if not state["parsed"] or not state["processed"]:
            pending.append({"candidate_id":identity,"paper_id": paper_id, "reason": "source_extraction_required"})
    body = {"paper_ids": paper_ids, "sources": sources, "atoms": atoms, "pending_refs": pending,
            "supporting_refs": [v.candidate_id for v in result.items if v.verdict == "supporting"],
            "round_id": round_id, "selection_packet_sha256": selection_packet["packet_sha256"]}
    return {**body, "snapshot_sha256": digest(body)}


@memoized_read
def reading_priority(conn):
    """Order the existing bounded window by the selected sources still unread.

    This is a source projection, not a new scientific selection. Every candidate
    stays in the existing paged collection and keeps its original disposition.
    """
    identity = research_rounds.scope_id(conn)
    result = {'round_id':identity,'selection_id':None,'hit_ids':[], 'paper_ids':[],
              'section_ids':[],'document_sha256s':[]}
    table = 'policy_topic_core_records'
    if not identity or not has_table(conn,table):
        return result
    if row(conn,"SELECT 1 FROM "+table+" WHERE round_id=? AND kind='core_review' AND status='accepted' LIMIT 1",(identity,)):
        return result  # Frozen-core visibility has its separate all-members protection.
    selection = row(conn,"SELECT record_id,packet_json,result_json FROM "+table+" WHERE round_id=? AND kind='paper_selection' ORDER BY rowid DESC LIMIT 1",(identity,))
    if not selection:
        return result
    packet = _json(selection['packet_json'])
    binding(packet)
    if packet['round_id'] != identity:
        _fail('Selected source priority belongs to a different round')
    selected = validate_selection(_json(selection['result_json']),packet)
    from .topic_core import source_policy,approved_sources
    active_policy = source_policy(conn,identity)
    source_selection = approved_sources(conn,round_id=identity) if active_policy else None
    if active_policy and not source_selection:
        return result  # Scientific source selection precedes source processing.
    if source_selection:
        from .topic_core_contracts import validate_core_sources
        choices = validate_core_sources(source_selection['result'],source_selection['packet']).items
        selected_ids = [item.candidate_id for item in choices if item.role=='core']
    else:
        selected_ids = [item.candidate_id for item in selected.items if item.verdict=='accepted']
    candidates = {item['candidate_id']:item for item in selection_candidates(conn,identity)}
    result['selection_id'] = source_selection['record_id'] if source_selection else selection['record_id']
    optional_papers, optional_sections = [], []
    from ..scout.admission import source_state
    for candidate_id in selected_ids:
        candidate = candidates.get(candidate_id)
        if candidate is None:
            continue  # Scope validation keeps the missing-source blocker; do not invent a new binding.
        paper = _paper_for(conn,candidate,identity)
        if not paper or not research_rounds.allows_paper(conn,paper,round_id=identity):
            if candidate.get('document_sha256'):
                result['document_sha256s'].append(candidate['document_sha256'])
            elif candidate['source'] != 'carried_paper':
                result['hit_ids'].append(candidate_id)
            continue
        state = source_state(conn,paper_id=paper)
        unprocessed = state['unprocessed_section_ids']
        if not state['parsed'] or not state['processed']:
            result['paper_ids'].append(paper)
            result['section_ids'].extend(unprocessed)
        elif unprocessed:
            optional_papers.append(paper)
            optional_sections.extend(unprocessed)
    from .source_reading import public_source_waits, source_wait_for
    waits=public_source_waits(conn)
    result['hit_ids'].sort(key=lambda hit:bool(source_wait_for(waits,hit,url=candidates[hit].get('url'))))
    result['paper_ids'].extend(optional_papers)
    result['section_ids'].extend(optional_sections)
    for key in ('hit_ids','paper_ids','section_ids','document_sha256s'):
        result[key] = list(dict.fromkeys(result[key]))
    return result



SOURCE_RECOVERY_LIMIT = 3


def reviewed_source_exclusion(conn, job_id):
    """A preserved failed GET can cease blocking after an accepted replacement."""
    from .topic_core import approved_sources, records
    job = row(conn,'SELECT * FROM jobs WHERE job_id=?',(job_id,))
    if not job or job['kind'] != 'admission_download' or not research_rounds.job_in_round(conn,job_id):
        return False
    # This exception is for a pure GET, never a model task or its descendants.
    if (row(conn,'SELECT 1 FROM jobs WHERE parent_job_id=? LIMIT 1',(job_id,))
            or row(conn,'SELECT 1 FROM calls WHERE job_id=? LIMIT 1',(job_id,))):
        return False
    if has_table(conn,'execution_operations') and row(conn,'SELECT 1 FROM execution_operations WHERE job_id=? LIMIT 1',(job_id,)):
        return False
    accepted = approved_sources(conn)
    if not accepted:
        return False
    current = {x['candidate_id'] for x in accepted['result']['items'] if x['role']=='core'}
    values = records(conn)
    drafts = {r['record_id']:r for r in values if r['kind']=='core_sources_draft'}
    reviewed = {r['target_id'] for r in values if r['kind']=='core_sources_review' and r['status']=='accepted'}
    receipts = [json.loads(r['payload']) for r in rows(conn,
        "SELECT payload FROM events WHERE kind='public_source_http_receipt' AND reference=?",(job_id,))]
    seen = set()
    while accepted and accepted['record_id'] not in seen and accepted['record_id'] in reviewed:
        seen.add(accepted['record_id'])
        recovery = accepted['packet']['review_packet']['artifact'].get('source_recovery',{})
        for proof in recovery.get('blocked_sources',[]):
            if proof['download_job_id'] != job_id or proof['candidate_id'] in current:
                continue
            if any(r.get('job_id')==job_id and r.get('execution_id')==job['execution_id']
                   and digest(r)==proof['receipt_sha256'] for r in receipts):
                return True
        accepted = drafts.get(recovery.get('previous_draft_id'))
    return False


def source_recovery(conn, round_id, accepted):
    """Technical eligibility for a new source proposal; never a scientific vote."""
    if not accepted:
        return None
    from .source_reading import public_source_waits, source_wait_for
    from .topic_core import records
    selected = {x['candidate_id'] for x in accepted['result']['items'] if x['role'] == 'core'}
    waits = public_source_waits(conn)
    candidates = selection_candidates(conn, round_id)
    blocked = []
    for candidate in candidates:
        wait = source_wait_for(waits, candidate['candidate_id'], url=candidate.get('url'))
        if wait and not wait.get('retry_eligible'):
            blocked.append({'candidate_id':candidate['candidate_id'], 'status':wait['status'],
                'requested_url':wait['requested_url'], 'download_job_id':wait.get('download_job_id'),
                'receipt_sha256':digest(wait.get('receipt') or {'request_ids':wait.get('request_ids',[])})})
    unavailable = {x['candidate_id'] for x in blocked}
    if not selected & unavailable:
        return None
    attempts = sum(bool(r['packet']['review_packet']['artifact'].get('source_recovery'))
                   for r in records(conn, round_id=round_id, kind='core_sources_draft'))
    available = [c['candidate_id'] for c in candidates if c['candidate_id'] not in unavailable]
    context = {'protocol':'core-source-recovery/v1', 'previous_draft_id':accepted['record_id'],
        'previous_review_id':accepted['review']['record_id'],
        'previous_core_candidate_ids':sorted(selected), 'blocked_sources':blocked}
    return {'context':context, 'attempts':attempts, 'max_attempts':SOURCE_RECOVERY_LIMIT,
        'available_candidate_count':len(available),
        'status':'no_accessible_candidates' if not available else
                 'exhausted' if attempts >= SOURCE_RECOVERY_LIMIT else 'revision_available',
        'scientific_acceptance':False}


def source_selection_projection(conn, round_id, selection, policy, *, detail=False):
    from .topic_core import _latest, _source_review_for, approved_sources
    from .source_reading import public_source_waits, source_wait_for
    from ..scout.admission import source_state
    draft = _latest(conn,'core_sources_draft',round_id=round_id)
    if draft and (not selection or draft['packet']['review_packet']['artifact']['paper_selection']['packet_sha256']!=selection['packet_sha256']):
        draft = None
    review = _source_review_for(conn,draft) if draft else None
    accepted = approved_sources(conn,round_id=round_id)
    pending_recovery = bool(draft and accepted and draft['record_id'] != accepted['record_id']
                            and draft['packet']['review_packet']['artifact'].get('source_recovery',{}).get('previous_draft_id') == accepted['record_id'])
    if accepted and not pending_recovery:
        draft, review = accepted, accepted['review']
    candidates = {c['candidate_id']:c for c in selection_candidates(conn,round_id)}
    choices = draft['result']['items'] if draft else []
    counts = {role:sum(item['role']==role for item in choices) for role in ('core','auxiliary','reserve')}
    frozen_candidates = selection['packet']['review_packet']['artifact']['candidates'] if selection else list(candidates.values())
    counts['unselected'] = len(frozen_candidates)-len(choices) if draft else len(frozen_candidates)
    selected = [item['candidate_id'] for item in choices if item['role']=='core']
    value = {'policy':policy,'limit':policy['max_sources'],
        'status':'accepted' if accepted and not pending_recovery else 'needs_revision' if review else 'drafted' if draft else 'not_created',
        'draft_id':draft['record_id'] if draft else None,'review_id':review['record_id'] if review else None,
        'review_status':review['status'] if review else None,'counts':counts,
        'candidate_count':len(selection['result']['items']) if selection else len(candidates),
        'relevant_count':sum(item['verdict']=='accepted' for item in selection['result']['items']) if selection else 0,
        'selected_count':counts['core'],'auxiliary_count':counts['auxiliary'],'reserve_count':counts['reserve'],
        'unselected_count':counts['unselected'],'noncore_count':len(frozen_candidates)-counts['core'],
        'selected_candidate_ids':selected,'processing':None}
    facts = {}
    if accepted and not pending_recovery:
        material = selection_materials(conn,round_id,selection['packet'],selection['result'],core_sources=accepted)
        pending = {item.get('candidate_id') for item in material['pending_refs']}
        waits = public_source_waits(conn)
        for identity in selected:
            candidate = candidates[identity]
            paper_id = _paper_for(conn,candidate,round_id)
            allowed = paper_id and research_rounds.allows_paper(conn,paper_id,round_id=round_id)
            state = source_state(conn,paper_id=paper_id) if allowed else {}
            facts[identity] = {'paper_id':paper_id if allowed else None,
                'parsed':bool(state.get('parsed')),'processed':identity not in pending,
                'technical_wait':bool(identity in pending and source_wait_for(waits,identity,url=candidate.get('url')))}
        value['processing'] = {'required':len(selected),'processed':sum(f['processed'] for f in facts.values()),
            'pending':sum(not f['processed'] for f in facts.values()),
            'technical_wait':sum(f['technical_wait'] for f in facts.values())}
        value.update(processed_count=value['processing']['processed'],pending_count=value['processing']['pending'],
                     technical_wait_count=value['processing']['technical_wait'])
    if detail:
        decisions={item['candidate_id']:item for item in choices}
        original={item['candidate_id']:item for item in selection['result']['items']} if selection else {}
        items=[]
        for candidate in frozen_candidates:
            identity=candidate['candidate_id']
            explicit=decisions.get(identity)
            retained={'candidate_id':identity,'role':'unselected','reason':
                'Not listed in the current core-source proposal; the original relevance disposition is retained, not newly rated.',
                'rq_ids':[],'technical_approach':None,'limitations':[]}
            items.append({**(explicit or retained),
                'selection_origin':'model' if explicit else 'retained_original',
                'original_verdict':original.get(identity,{}).get('verdict'),
                'original_reason':original.get(identity,{}).get('reason'),
                **{key:candidate.get(key) for key in ('title','source','retrieval_scope')},**facts.get(identity,{})})
        value.update(draft=draft,review=review,coverage_gaps=draft['result']['coverage_gaps'] if draft else [],items=items)
    return value


def core_source_batch(conn, round_id, core_sources):
    """Unprocessed discovered core papers, in the exact independently reviewed order."""
    from ..scout.admission import source_state
    from .source_reading import public_source_waits, source_wait_for
    if not core_sources:
        return []
    candidates = {item["candidate_id"]: item for item in selection_candidates(conn, round_id)}
    waits = public_source_waits(conn)
    selected = [item["candidate_id"] for item in core_sources["result"]["items"] if item["role"] == "core"]
    result = []
    for identity in selected:
        candidate = candidates.get(identity)
        if candidate is None or candidate.get("source") in {"original_input", "carried_document", "carried_paper"}:
            continue
        if source_wait_for(waits, identity, url=candidate.get("url")):
            continue
        paper_id = _paper_for(conn, candidate, round_id)
        state = source_state(conn, source_ref=identity)
        if paper_id and not research_rounds.allows_paper(conn, paper_id, round_id=round_id):
            continue
        if state.get("processed"):
            continue
        result.append({"candidate_id": identity, "hit_id": identity,
                       "paper_id": paper_id, "title": candidate.get("title"),
                       "source": candidate.get("source")})
    return result

@memoized_read
def _descendants(conn, roots):
    if not roots:
        return {}
    placeholders = ",".join("?" for _ in roots)
    saved = rows(conn, "WITH RECURSIVE subtree(job_id) AS (SELECT job_id FROM jobs WHERE job_id IN (" + placeholders +
                 ") UNION SELECT j.job_id FROM jobs j JOIN subtree p ON j.parent_job_id=p.job_id) "
                 "SELECT j.* FROM jobs j JOIN subtree s ON s.job_id=j.job_id", tuple(roots))
    return _query_jobs(conn, saved)


def _reviewed_fact(conn, card, original_target, *, round_id, require_accepted=True):
    from ..p1b.agents import _sha, _canonical
    from .search_obligations import reviewed_cross_atoms
    edge = row(conn, "SELECT edge_id,src_evidence,dst_evidence,relation,reason,conditions,status "
               "FROM p2_cross_edges WHERE edge_id=?", (card.get("edge_id"),))
    saved = row(conn, "SELECT target_json,assessment_json FROM p2_target_edge_bindings WHERE edge_id=?",
                (card.get("edge_id"),))
    if (not edge or not saved or _json(saved["target_json"]) != original_target
            or edge["dst_evidence"] != original_target["atom_id"] or edge["src_evidence"] != card["evidence_id"]
            or edge["relation"] != card["actual_relation"]
            or require_accepted and (edge["status"] != "admitted"
                or original_target["atom_id"] not in reviewed_cross_atoms(conn, card["evidence_id"]))):
        _fail("A carried fact lost its exact independently reviewed relation")
    assessment = _json(saved["assessment_json"])
    if any(card.get(key) != assessment.get(key) for key in
           ("evidence_id", "actual_relation", "reason", "conditions", "limitations")):
        _fail("A carried assessment differs from the independently reviewed scientific fields")
    if card.get("independence") != "not_established":
        _fail("Source reuse cannot manufacture an independent replication")
    endpoints = []
    for identity in (edge["src_evidence"], edge["dst_evidence"]):
        endpoint = row(conn, "SELECT e.evidence_id,e.paper_id,e.section_id,e.kind,e.claim,e.payload,e.quote,"
                       "e.quote_start,e.quote_end,p.raw_sha256,s.text_sha256,s.title section_title "
                       "FROM evidence e JOIN papers p ON p.paper_id=e.paper_id JOIN sections s ON s.section_id=e.section_id "
                       "WHERE e.evidence_id=? AND e.status='admitted'", (identity,))
        if not endpoint:
            _fail("A carried relation endpoint disappeared")
        _require_source_scope(conn, round_id, endpoint["paper_id"])
        endpoint["payload"] = _json(endpoint["payload"])
        endpoints.append(endpoint)
    for key, source_key in (("source_identity", "raw_sha256"), ("quote", "quote"),
                            ("paper_id", "paper_id"), ("section_id", "section_id")):
        if card.get(key) != endpoints[0][source_key]:
            _fail("A carried fact differs from its original source")
    edge.pop("status")
    edge["conditions"] = _json(edge["conditions"], [])
    artifact = {"evidence_target": original_target, "relation": edge,
                "assessment": _json(saved["assessment_json"]), "endpoints": endpoints}
    review = row(conn, "SELECT review_id,target_kind,target_id,target_sha256,verdict,reviewer,findings "
                 "FROM reviews WHERE review_id=?", (card["review_id"],))
    if (not review or review["target_kind"] != "cross_relation" or review["target_id"] != edge["edge_id"]
            or review["target_sha256"] != _sha(_canonical(artifact)) or review["reviewer"] != "independent-critic/v1"
            or require_accepted and review["verdict"] not in {"accepted", "accepted_with_limits"}
            or card.get("review_verdict") != review["verdict"]):
        _fail("The exact independent relation Review is absent or stale")
    return {**review, "findings": _json(review["findings"], []), "artifact_sha256": review["target_sha256"]}


def _candidate_dispositions(conn, parent, original, queries, fingerprint, *, deferred=None):
    from .atom_evidence import _screen_checkpoint, source_keys
    saved = rows(conn, "SELECT job_id,payload,created_at FROM jobs WHERE parent_job_id=? AND kind='atom_evidence_screen' "
                 "AND phase='policy_actions' AND status='done'", (parent,))
    if not saved:
        return []
    if len(saved) != 1:
        _fail("An evidence round has ambiguous screening work")
    packet = _json(saved[0]["payload"]).get("user", {})
    candidates = packet.get("candidates", [])
    live = []
    for candidate in candidates:
        found = row(conn, "SELECT * FROM scout_hits WHERE hit_id=?", (candidate["hit_id"],))
        if not found:
            _fail("A screened hit disappeared")
        live.append(found)
    screen = _screen_checkpoint(conn, parent, original, packet.get("topic_background"), live)
    if not screen:
        _fail("The original candidate screen cannot be verified")
    hits = {}
    for query in queries:
        for identity in query["hit_ids"]:
            found = row(conn, "SELECT * FROM scout_hits WHERE hit_id=?", (identity,))
            if not found:
                _fail("A screened query hit disappeared")
            hits[identity] = found
    representatives = {source_keys(hit)[0]: hit["hit_id"] for hit in candidates}
    families = {source_keys(hit)[0] for hit in hits.values()}
    if set(representatives) - families:
        _fail("A frozen screening candidate has no verified query receipt")
    assessments = {item["hit_id"]: item for item in screen["result"]["assessments"]}
    result = []
    for identity, hit in hits.items():
        key = source_keys(hit)[0]
        if key not in representatives:
            # A retry may finish a previously unavailable query after the screen
            # was frozen. It cannot add obligations to that immutable request or
            # receive an invented relevance judgment. Earlier omissions still
            # fail closed; query provenance was independently verified above.
            origins = [query for query in queries if identity in query['hit_ids']]
            completed = [row(conn, 'SELECT finished_at FROM jobs WHERE job_id=?',
                           (q['query_ref'],)) for q in origins]
            if not completed or any(not j or not j['finished_at'] or j['finished_at'] <= saved[0]['created_at'] for j in completed):
                _fail("Screening does not cover all source families returned before its frozen input")
            if deferred is not None:
                deferred.append({'hit_id':identity, 'source_key':key,
                    'query_refs':[q['query_ref'] for q in origins], 'status':'not_screened',
                    'screen_job_id':screen['job_id'], 'target_sha256':fingerprint,
                    'reason':'Verified query returned after the original screen was frozen; relevance remains unassessed'})
            continue
        representative = representatives[key]
        item = assessments[representative]
        result.append({"disposition_ref": "disposition-" + digest([screen["job_id"], identity])[:24],
                       "hit_id": identity, "canonical_hit_id": representative, "source_key": key,
                       "query_refs": [query["query_ref"] for query in queries if identity in query["hit_ids"]],
                       "relevant": item["relevant"], "reason": item["reason"],
                       "limitations": item.get("limitations", []), "screen_job_id": screen["job_id"],
                       "screen_result_sha256": digest(screen["result"]), "target_sha256": fingerprint})
    return result


def exploration_materials(conn, round_id, target, *, include_partial=False):
    _round(conn, round_id)
    current = atom_binding(conn, target.get("atom_id"))
    _require_source_scope(conn, round_id, ResearchService(conn)._evidence(current["atom_id"])["paper_id"])
    if any(target.get(key) != value for key, value in current.items()):
        _fail("Exploration requires the current exact atom binding")
    if "need_id" in target:
        validate_target(conn, target)
    fingerprint = digest(target)
    result = {"queries": [], "reads": [], "facts": [], "reviews": [], "pending": False, "unknown": False,
              "technical_failures": [], "limitations": [], "needs": [], "rounds": [], "assessments": [],
              "accepted_fact_refs": [], "candidate_dispositions": [], "deferred_candidates": [],
              "reuse_manifest": {"target_sha256": fingerprint, "needs": []},
              "target_sha256": fingerprint, "round_id": round_id}
    if not has_table(conn, "policy_evidence_needs"):
        return {**result, "snapshot_sha256": digest(result)}
    seen_reviews = set()
    for saved in rows(conn, "SELECT need_id,target_json FROM policy_evidence_needs ORDER BY rowid"):
        original = _json(saved["target_json"])
        if any(original.get(key) != value for key, value in current.items()):
            continue
        if "need_id" in target and saved["need_id"] != target["need_id"]:
            continue
        validate_target(conn, original)
        state = need_state(conn, original)
        result["needs"].append(state)
        turns = rows(conn, "SELECT * FROM policy_evidence_rounds WHERE need_id=? ORDER BY ordinal", (saved["need_id"],))
        jobs = _descendants(conn, [turn["job_id"] for turn in turns])
        from ..execution.retained_liabilities import unresolved
        result["unknown"] |= bool(unresolved(conn, job_ids=jobs))
        reuse = {"need_id": saved["need_id"], "original_target_sha256": digest(original),
                 "cumulative_rounds": state["rounds"], "cumulative_queries": state["queries"],
                 "cumulative_reads": state["reads"], "costs": state["costs"],
                 "stop_reason": state.get("stop_reason"), "rounds": []}
        result["reuse_manifest"]["needs"].append(reuse)
        completed = {}
        review_cache = {}
        for turn in turns:
            request, output = _json(turn["request_json"]), _json(turn["result_json"])
            job = jobs.get(turn["job_id"])
            reuse["rounds"].append({"job_id": turn["job_id"], "need_id": saved["need_id"],
                "ordinal": turn["ordinal"], "status": turn["status"],
                "execution_id": (job or {}).get("execution_id"),
                "source_round_id": research_rounds.execution_round(conn, (job or {}).get("execution_id")),
                "request_sha256": digest(request), "result_sha256": digest(output),
                "original_target_sha256": digest(original), "query_count": turn["query_count"]})
            if request.get("target") != original:
                _fail("An original evidence round changed its target")
            result["rounds"].append({"job_id": turn["job_id"], "need_id": saved["need_id"],
                                     "ordinal": turn["ordinal"], "status": turn["status"], "query_count": turn["query_count"]})
            complete = turn["status"] == "done" and job and job["status"] == "done"
            if not complete:
                result["pending"] = True
                result["technical_failures"].append({"job_id": turn["job_id"], "reason": "recover_original_round"})
                if not include_partial or not job:
                    continue
            if complete and (output.get("evidence_target") != original or output.get("protocol") != "atom-evidence/v1"):
                _fail("Completed evidence round lacks its original target receipt")
            if complete:
                completed[turn["job_id"]] = output
            valid_queries, failed_queries, round_queries = 0, [], []
            for query in jobs.values():
                inputs = _json(query.get("payload")).get("search_input", {})
                if (query["kind"] != "scout_query" or not _under(query, job, jobs)
                        or inputs.get("evidence_target") != original or inputs.get("query") not in request.get("queries", [])):
                    continue
                try:
                    proof = _query_receipt(conn, query, jobs)
                except (ValueError, TypeError, KeyError, FrameworkError):
                    failed_queries.append({"job_id": query["job_id"], "reason": "query_receipt_unverified"})
                    if query["status"] in {"running", "blocked", "queued"}:
                        result["pending"] = True
                    continue
                valid_queries += 1
                if any(q["query_ref"] == query["job_id"] for q in result["queries"]):
                    continue
                projected = {**proof, "query_ref": query["job_id"], "need_id": saved["need_id"],
                    "target_sha256": fingerprint, "original_target_sha256": digest(original),
                    "status": "partial" if proof["partial"] else "done"}
                result["queries"].append(projected)
                round_queries.append(projected)
                if proof["errors"]:
                    result["limitations"].append({"job_id": query["job_id"], "partial_source_errors": proof["errors"]})
            if not valid_queries:
                result["technical_failures"].append({"job_id": turn["job_id"], "reason": "no_verified_query"})
            (result["limitations"] if valid_queries else result["technical_failures"]).extend(failed_queries)
            result["candidate_dispositions"].extend(
                _candidate_dispositions(conn, turn["job_id"], original, round_queries, fingerprint,
                                        deferred=result['deferred_candidates']))
            for card in output.get("cards", []):
                if card.get("actual_relation") == "insufficient":
                    evidence = ResearchService(conn)._evidence(card["evidence_id"])
                    _require_source_scope(conn, round_id, evidence["paper_id"])
                    if card.get("quote") != evidence["quote"] or card.get("source_identity") != evidence["raw_sha256"]:
                        _fail("An insufficient assessment changed its original source")
                else:
                    reviewed = _reviewed_fact(conn, card, original, round_id=round_id, require_accepted=False)
                    review_cache[reviewed["review_id"]] = reviewed
                result["assessments"].append({**card, "assessment_ref": "assessment-" + digest([turn["job_id"], card])[:24],
                    "target_sha256": fingerprint, "original_target_sha256": digest(original)})
            for failure in output.get("acquisition_failures", []):
                result["limitations"].append({"job_id": turn["job_id"], "acquisition_failure": failure})
        for read in rows(conn, "SELECT * FROM policy_evidence_reads WHERE need_id=?", (saved["need_id"],)):
            value = _json(read["result_json"])
            ref = "read-" + digest([read["need_id"], read["source_key"]])[:24]
            if not value:
                result["pending"] = True
                result["technical_failures"].append({"read_ref": ref, "reason": "source_read_unfinished"})
                continue
            if value.get("evidence_target") not in (None, original):
                _fail("Source reservation changed its original target")
            if value.get("status", "admitted" if value.get("paper_id") else None) != "admitted":
                if value.get('protocol') == 'atom-source-unavailable/v1':
                    from .source_reading import verify_acquisition_failure
                    verify_acquisition_failure(conn,value)
                result["limitations"].append({"read_ref": ref, "reason": "source_read_failed", "outcome": value})
                continue
            if read["job_id"] not in jobs:
                _fail("Source reservation lost its bound original round")
            hit = row(conn, "SELECT admitted_paper_id FROM scout_hits WHERE hit_id=?", (read["hit_id"],))
            if not hit or hit["admitted_paper_id"] != value.get("paper_id"):
                _fail("Read reservation no longer maps to its admitted source")
            _require_source_scope(conn, round_id, value["paper_id"])
            source, _ = _source(conn, value["paper_id"])
            result["reads"].append({"read_ref": ref, "job_id": read["job_id"], "need_id": saved["need_id"],
                "source_ref": read["hit_id"], "source_key": read["source_key"],
                "paper_id": source["paper_id"], "raw_sha256": source["raw_sha256"],
                "section_ids": value.get("selected_section_ids", value.get("extracted_section_ids", [])),
                "target_sha256": fingerprint, "original_target_sha256": digest(original), "status": "done"})
        for fact in rows(conn, "SELECT * FROM policy_evidence_facts WHERE need_id=? ORDER BY rowid", (saved["need_id"],)):
            card = _json(fact["card_json"])
            if fact["fact_key"] != digest([card["source_identity"], card["quote"], card["actual_relation"]]):
                _fail("A fact no longer matches its original deduplication key")
            if (fact["job_id"] not in completed or card not in completed[fact["job_id"]].get("cards", [])):
                _fail("A fact is not present in its completed original round")
            reviewed = _reviewed_fact(conn, card, original, round_id=round_id)
            review_cache[reviewed["review_id"]] = reviewed
            result["facts"].append({**card, "fact_ref": "fact-" + digest([saved["need_id"], fact["fact_key"]])[:24],
                "fact_key": fact["fact_key"], "target_sha256": fingerprint, "original_target_sha256": digest(original)})
            result["accepted_fact_refs"].append(result["facts"][-1]["fact_ref"])
        for reviewed in review_cache.values():
            if reviewed["review_id"] not in seen_reviews:
                result["reviews"].append({**reviewed, "review_ref": reviewed["review_id"],
                    "target_sha256": fingerprint, "original_target_sha256": digest(original)})
                seen_reviews.add(reviewed["review_id"])
    return {**result, "snapshot_sha256": digest(result)}
