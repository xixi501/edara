"""Bounded missing-check Review over an immutable CoreSet packet.

Only new independent findings are requested. Original findings stay on the
server, unchanged, and any original or supplemental rejection prevents acceptance.
"""
from __future__ import annotations

from copy import deepcopy
import json
from typing import Literal

from pydantic import Field

from ..domain.contracts import Contract,FrameworkError
from ..execution.operations import OperationService
from ..execution.output_contract import OutputContract,decode_output
from ..execution.store import digest,row,rows
from . import topic_core_contracts as contracts

AUTHORITY = "core-review-completion/v1"
AUTOMATIC_AUTHORITY = "core-review-completion/v2"
INPUT_PROTOCOL = "core-review-completion-input/v1"
SYSTEM = """Independently assess exactly the missing_checks against the original system-built ReviewPacket.
Return one finding for each check_id in the declared order: verdict, reason, and source_refs.
For source_semantics, assess whether the exact quoted source supports the atom.
For unit_conditions, assess the atom's conditions, units and measurement boundaries against its source.
For relevance, assess whether the proposed core/supporting/context/excluded role is justified by the scoped Topic.
Use needs_revision whenever support, conditions or the proposed role are not justified or cannot be established.
Accepted source_semantics and unit_conditions findings must cite the corresponding supplied source material.
Use only the original packet's sources and allowed scope. Do not change atoms, roles, merges, conditions or RQs.
Do not infer experiments, evidence or scientific sufficiency from extraction/fidelity status.
Return only the requested findings; other checks and an overall verdict are outside this task."""
COVERAGE_ERRORS = {
    "Independent Review must cover the complete candidate set and rubric",
    "Core semantics and units need independent source-backed findings",
    "Source-semantic acceptance must cite each atom's corresponding source material",
}


class CheckFinding(Contract):
    check_id: str = Field(min_length=1)
    verdict: Literal["accepted","needs_revision"]
    reason: str = Field(min_length=1)
    source_refs: tuple[str,...]


class Supplement(Contract):
    findings: tuple[CheckFinding,...]


def _fail(message):
    raise FrameworkError("core_review_completion_invalid",message)


def _missing_checks(packet, report):
    material=contracts._material(packet,"core_review")
    reviewed=contracts.CoreSetReview.model_validate(report)
    draft=contracts.CoreSetDraft.model_validate(material["core_set"])
    known={item.atom_id:item for item in draft.items}
    core={item.atom_id for item in draft.items if item.role=="core"}
    refs=contracts._source_refs(material)
    candidates={item["candidate_id"] for item in material["candidates"]}
    seen=set();criteria=set()
    for finding in reviewed.findings:
        contracts._subset(finding.atom_ids,known,"Original Review atom references")
        contracts._subset(finding.source_refs,refs|candidates if finding.criterion in {"relevance","coverage"} else refs,
                          "Original Review source references")
        seen.update(finding.atom_ids);criteria.add(finding.criterion)
    accepted,ungrounded,atom_sources=contracts._core_review_source_coverage(material,reviewed.findings)
    if (reviewed.verdict=="accepted")==any(f.verdict=="needs_revision" for f in reviewed.findings):
        _fail("The original overall verdict contradicts its immutable findings")
    missing=[]
    def add(criterion,atom):
        missing.append({"check_id":"core-check-"+digest([packet["packet_sha256"],criterion,atom])[:20],
            "criterion":criterion,"atom_id":atom,"proposed_role":known[atom].role,
            "source_material_refs":sorted(atom_sources.get(atom,set()))})
    for criterion in ("source_semantics","unit_conditions"):
        required=ungrounded[criterion] | (core-accepted[criterion] if reviewed.verdict=="accepted" else set())
        for item in draft.items:
            if item.atom_id in required:add(criterion,item.atom_id)
    covered=seen|{item["atom_id"] for item in missing}
    for item in draft.items:
        if item.atom_id not in covered or 'relevance' not in criteria:add("relevance",item.atom_id)
    for criterion in ('deduplication','coverage'):
        if criterion not in criteria:
            missing.append({'check_id':'core-check-'+digest([packet['packet_sha256'],criterion,'portfolio'])[:20],
                'criterion':criterion,'atom_id':None,'atom_ids':[i.atom_id for i in draft.items],
                'proposed_role':'portfolio','source_material_refs':sorted(refs)})
    if not missing:_fail("A complete Review must not receive another scientific opinion")
    return missing


def completion_basis(conn, operation_id):
    operations=OperationService(conn);operation=operations.get(operation_id)
    if not operation or not operation["request"].get("output_contract"):
        _fail("An original captured CoreSet Review is required")
    contract=OutputContract.model_validate(operation["request"]["output_contract"])
    if contract.role!="topic_core_review" or contract.correction_policy is not None:
        _fail("Only the original CoreSet Review may acquire its own completion authority")
    captured=operations.captured_response(operation_id)
    if captured["finish_reason"]!="stop" or captured["billing_status"]!="settled":
        _fail("The original response must be complete and settled")
    proof=operations.saved_result(operation_id)
    packet=json.loads(operation["request"]["user"]);contracts.binding(packet)
    from ..execution.shape_recovery import receipt as shape_receipt
    from ..execution.output import _preview_recovery
    shaped = shape_receipt(conn, operation_id, include_superseded=True)
    interpreted = shaped or _preview_recovery(conn, operation_id)
    if 'result' not in interpreted:
        _fail('Original Review needs its bounded field correction before coverage completion')
    report = interpreted['result']
    missing=_missing_checks(packet,report)
    try:contracts.validate_core_review(report,packet)
    except FrameworkError as error:
        if error.code!="topic_core_contract_invalid" or str(error) not in COVERAGE_ERRORS:
            _fail("Only missing coverage obligations may be completed")
    else:_fail("A valid complete Review must not be resampled")
    errors=rows(conn,"SELECT * FROM execution_processing WHERE operation_id=? AND raw_id=? AND status='invalid' "
        "AND processor_version LIKE 'output-semantic/%' ORDER BY rowid",(operation_id,proof["raw_id"]))
    if not errors or any((json.loads(item["error"] or "{}").get("original_error") or {}).get("message") not in COVERAGE_ERRORS
                         or (json.loads(item["error"] or "{}").get("original_error") or {}).get("code")!="topic_core_contract_invalid" for item in errors):
        _fail("The original missing-check consumer failure must remain recorded")
    source=row(conn,"SELECT config_json FROM execution_state WHERE execution_id=?",(operation["execution_id"],))
    config=json.loads(source["config_json"]) if source else {}
    if packet["round_id"]!=config.get("round_id"):_fail("The original operation belongs to another round")
    draft=row(conn,"SELECT result_json FROM policy_topic_core_records WHERE record_id=? AND round_id=? AND kind='core_draft'",
              (packet["core_set_id"],packet["round_id"]))
    if not draft or json.loads(draft["result_json"])!=packet["review_packet"]["artifact"]["core_set"]:
        _fail("The frozen CoreSet proposal differs from its original record")
    authority={"protocol":AUTHORITY,"origin_operation_id":operation_id,"request_hash":operation["request_hash"],
        "raw_id":captured["raw_id"],"raw_hash":captured["raw_hash"],
        "original_contract_sha256":digest(operation["request"]["output_contract"]),
        "original_profile_sha256":digest(operation["profile"]),"round_id":packet["round_id"],
        "core_set_id":packet["core_set_id"],"core_set_sha256":packet["core_set_sha256"],
        "original_packet_sha256":packet["packet_sha256"],"original_report_sha256":digest(report),
        "preserved_findings_sha256":digest(report["findings"]),
        "missing_checks":missing,"missing_checks_sha256":digest(missing),"max_attempts":1}
    return {"operation":operation,"original_contract":contract,"origin_receipt":proof,"original_packet":packet,
        "original_report":report,"original_report_sha256":digest(report),"missing_checks":missing,
        "authority":authority,"origin_config":config,"original_errors":errors}


def build_authorization(conn, operation_id):
    return completion_basis(conn,operation_id)["authority"]


def _bound(basis):
    packet=basis["original_packet"];report=basis["original_report"]
    checks=_missing_checks(packet,report)
    if (digest(report)!=basis["original_report_sha256"] or checks!=basis["missing_checks"]
            or basis["authority"]["original_report_sha256"]!=digest(report)
            or basis["authority"]["original_packet_sha256"]!=packet["packet_sha256"]
            or basis["authority"]["missing_checks"]!=checks or basis["authority"]["missing_checks_sha256"]!=digest(checks)):
        _fail("The completion scope differs from its frozen original report")
    if basis.get('round_number'):
        completed = set(basis.get('completed_check_ids', []))
        if not completed <= {c['check_id'] for c in checks}:
            _fail('Prior supplemental checks must belong to the original missing set')
        checks = [c for c in checks if c['check_id'] not in completed]
    return packet,report,checks


def model_packet(basis):
    packet,_,checks=_bound(basis)
    return {"protocol":INPUT_PROTOCOL,"original_packet":deepcopy(packet),"missing_checks":deepcopy(checks),
            "original_report_sha256":basis["original_report_sha256"]}


def completion_schema(basis):
    packet,_,checks=_bound(basis)
    material=packet["review_packet"]["artifact"]
    source_refs=sorted(contracts._source_refs(material))
    relevance_refs=sorted(set(source_refs)|{item["candidate_id"] for item in material["candidates"]})
    prefix=[]
    for check in checks:
        ref="relevance_reference" if check["criterion"] in {'relevance','coverage'} else "source_reference"
        prefix.append({"type":"object","additionalProperties":False,
            "properties":{"check_id":{"const":check["check_id"],"type":"string"},
                "verdict":{"type":"string","enum":["accepted","needs_revision"]},
                "reason":{"type":"string","minLength":1},
                "source_refs":{"type":"array","items":{"$ref":"#/$defs/"+ref}}},
            "required":["check_id","verdict","reason","source_refs"]})
    result = {"type":"object","additionalProperties":False,
        "$defs":{"source_reference":{"type":"string","enum":source_refs},
                 "relevance_reference":{"type":"string","enum":relevance_refs}},
        "properties":{"findings":{"type":"array","prefixItems":prefix,"items":False,
                                  "minItems":len(checks),"maxItems":len(checks)}},"required":["findings"]}
    if basis.get('round_number'):
        # Missing entries are a completion failure, not a JSON/schema failure.
        # This lets the server retain independently valid entries for round 2.
        result['properties']['findings'] = {'type':'array', 'items': {'oneOf': prefix},
                                           'maxItems':len(checks)}
    return result


def supplemental_progress(value, basis):
    """Keep exact, valid individual findings; never synthesize a judgment."""
    packet,_,checks = _bound(basis)
    known={c['check_id']:c for c in checks}
    if not isinstance(value,dict) or set(value) != {'findings'} or not isinstance(value['findings'],list):
        return [], []
    accepted=[]; completed=[]
    material=packet['review_packet']['artifact']
    refs=contracts._source_refs(material); candidates={c['candidate_id'] for c in material['candidates']}
    ids=[v.get('check_id') for v in value['findings'] if isinstance(v,dict)]
    for raw in value['findings']:
        try:
            finding=CheckFinding.model_validate(raw)
        except ValueError:
            continue
        check=known.get(finding.check_id)
        if not check or finding.check_id in completed:
            continue
        allowed=refs|candidates if check['criterion'] in {'relevance','coverage'} else refs
        if not set(finding.source_refs) <= allowed:
            continue
        if finding.verdict=='accepted' and (ids.count(finding.check_id)!=1 or
                check['criterion'] in {'source_semantics','unit_conditions'} and
                not set(finding.source_refs)&set(check['source_material_refs'])):
            continue
        accepted.append({'criterion':check['criterion'],'atom_ids':check.get('atom_ids',[check['atom_id']]),
                         'verdict':finding.verdict,'reason':finding.reason,'source_refs':list(finding.source_refs)})
        completed.append(finding.check_id)
    return accepted,completed


def round_basis(conn, basis, number):
    """Rebuild round 2 only from immutable slot 1 and its captured response."""
    from ..execution import correction
    current={**basis,'round_number':number,'prior_findings':[],'completed_check_ids':[], 'prior_receipts':[]}
    if number==1:
        return current
    if number!=2:
        _fail('Automatic completion is bounded to two rounds')
    operation=basis['operation']['operation_id']
    slot=row(conn,'SELECT result_json FROM execution_commands WHERE idempotency_key=?',(f'output-correction:{operation}:1',))
    if not slot:
        _fail('Second completion needs its first immutable slot')
    calls=correction._slot_operations(conn,json.loads(slot['result_json'])['job_id'])
    if len(calls)!=1:
        _fail('First completion must have one original operation')
    child=OperationService(conn).get(calls[0]['operation_id'])
    correction.validate_correction_request(conn,child['job_id'],child['request'])
    raw=OperationService(conn).captured_response(child['operation_id'])
    if raw['finish_reason']!='stop':
        _fail('An incomplete transport cannot acquire a second completion slot')
    try:
        value=correction._payload_projection(conn,child['operation_id'])
        findings,completed=supplemental_progress(value,{**basis,'round_number':1})
    except FrameworkError as error:
        if error.code!='operation_not_processed':
            raise
        findings,completed=[],[]  # Complete malformed JSON is retained, with no inferred findings.
    current.update(prior_findings=findings,completed_check_ids=completed,
                   prior_receipts=[{'operation_id':child['operation_id'],'raw_id':raw['raw_id'],'raw_hash':raw['raw_hash']}])
    return current


def completion_result(original, supplement, basis):
    packet,report,checks=_bound(basis)
    if original!=report or digest(original)!=basis["original_report_sha256"]:
        _fail("Original findings and verdict must remain unchanged on the server")
    if basis.get('round_number'):
        appended, completed = supplemental_progress(supplement,basis)
        findings=[*deepcopy(report['findings']),*deepcopy(basis.get('prior_findings',[])),*appended]
        negative=any(f['verdict']=='needs_revision' for f in findings)
        remaining=[c for c in checks if c['check_id'] not in completed]
        combined={'verdict':'needs_revision' if negative else 'accepted','findings':findings}
        if remaining and not negative:
            raise FrameworkError('core_review_completion_incomplete',json.dumps({'remaining_checks':remaining,'round':basis['round_number']}))
        contracts.validate_core_review(combined,packet)
        return combined
    result=Supplement.model_validate(supplement)
    if [finding.check_id for finding in result.findings]!=[check["check_id"] for check in checks]:
        _fail("Return every missing check exactly once in its frozen order")
    appended=[{"criterion":check["criterion"],"atom_ids":check.get('atom_ids',[check["atom_id"]]),"verdict":finding.verdict,
        "reason":finding.reason,"source_refs":list(finding.source_refs)}
        for check,finding in zip(checks,result.findings)]
    findings=[*deepcopy(report["findings"]),*appended]
    combined={"verdict":"needs_revision" if any(item["verdict"]=="needs_revision" for item in findings) else "accepted",
              "findings":findings}
    contracts.validate_core_review(combined,packet)
    return combined


def progress(conn, operation_id):
    """Read-only remaining checklist, reconstructed from the saved round responses."""
    from ..execution import correction
    basis=completion_basis(conn,operation_id)
    history=correction._history(conn,operation_id)
    remaining=basis['missing_checks'];pending=False;negative=False
    maximum=2
    if history:
        authority=correction._completion_authority(conn,operation_id)
        maximum=authority['authorization']['max_attempts']
    for number,slot in history:
        calls=correction._slot_operations(conn,json.loads(slot['result_json'])['job_id'])
        current=OperationService(conn).get(calls[0]['operation_id']) if len(calls)==1 else None
        if not current or not current.get('selected_raw_id'):
            pending=True
            break
        round_scope=round_basis(conn,basis,number) if maximum==2 else basis
        remaining=_bound(round_scope)[2]
        correction.validate_correction_request(conn,current['job_id'],current['request'])
        try:
            result=correction._payload_projection(conn,current['operation_id'])
        except FrameworkError as error:
            if error.code!='operation_not_processed':
                raise
            continue
        findings,completed=supplemental_progress(result,round_scope)
        negative=negative or any(f['verdict']=='needs_revision' for f in findings)
        remaining=[c for c in remaining if c['check_id'] not in completed]
    published=row(conn,"SELECT status FROM policy_topic_core_records WHERE kind='core_review' AND call_id=?",(operation_id,))
    status=('scientific_revision' if published and published['status']=='needs_revision' else
            'review_complete' if published else 'review_completing' if pending else
            'review_ready_for_gate' if negative or not remaining else
            'review_incomplete' if len(history)>=maximum else 'review_completing' if history else 'review_pending')
    return {'status':status,'origin_operation_id':operation_id,'rounds_used':len(history),
            'max_rounds':maximum,'remaining_rounds':max(0,maximum-len(history)),
            'remaining_checks':remaining,'existing_round_pending':pending}


def recover_review(db, operation_id, job_id, *, client=None):
    """Run the existing correction slots and then the original scientific Gate."""
    from ..domain.live import ModelProfile
    from ..execution.correction import correct_output
    from ..execution.service import RuntimeService
    from ..execution.store import transaction
    from ..p1a.client import LiveModelClient
    from . import topic_core
    operation=OperationService(db.conn).get(operation_id)
    packet=json.loads(operation['request']['user'])
    if client is None:
        client=LiveModelClient(db,ModelProfile.model_validate(operation['profile']),
            budget_microusd=RuntimeService(db.conn).budget()['available_microusd'],phase='topic_core')
    with transaction(db.conn):
        OperationService(db.conn)._binding(operation,job_id,publish=True)
    result=correct_output(client,operation_id,job_id=job_id,
        validator=lambda raw:contracts.validate_core_review(raw,packet).model_dump(mode='json'),
        error=FrameworkError('topic_core_contract_invalid','Missing original independent Review checks'))
    return topic_core.record_output(db.conn,operation='core_review',packet=packet,result=result,
                                   job_id=job_id,call_id=operation_id)


def drain_pending(db, execution_id):
    """Complete saved missing checks before buying an unrelated Policy decision."""
    from ..execution.context import job_scope
    from ..execution.correction import core_completion_authority
    from ..execution.model_recovery import execution_policy
    from ..execution.service import RuntimeControlError
    from ..execution.output_contract import OutputIssue
    from . import topic_core, research_rounds
    from .entrypoints import start_job, finish_job
    if execution_policy(db.conn,execution_id).get('core_review_completion') != {'enabled':True,'max_rounds':2}:
        return []
    if not topic_core.has_table(db.conn,'execution_operations'):
        return []
    published=[]
    for item in rows(db.conn,"SELECT operation_id,request_json FROM execution_operations WHERE json_extract(request_json,'$.output_contract.role')='topic_core_review' ORDER BY rowid"):
        packet=json.loads(json.loads(item['request_json'])['user'])
        if packet.get('round_id') != research_rounds.active_id(db.conn):
            continue
        if row(db.conn,"SELECT 1 FROM policy_topic_core_records WHERE kind='core_review' AND call_id=?",(item['operation_id'],)):
            continue
        latest=topic_core._latest(db.conn,'core_draft',round_id=packet['round_id'])
        if not latest or packet.get('core_set_id')!=latest['record_id']:
            continue
        try:
            authority=core_completion_authority(db.conn,execution_id,item['operation_id'])
        except (FrameworkError,ValueError):
            continue  # This lane cannot invent recovery for other output/science failures.
        if not authority.get('automatic'):
            continue
        job=start_job(db,kind='core_review_completion_consumer',phase='technical_repair',
                      payload={'origin_operation_id':item['operation_id']})
        with job_scope(db,job):
            try:
                result=recover_review(db,item['operation_id'],job)
            except OutputIssue as error:
                finish_job(db,job,status='blocked',error=error)
                raise RuntimeControlError('core_review_completion_incomplete',str(error)) from error
            except BaseException as error:
                finish_job(db,job,status='blocked',error=error)
                raise
            finish_job(db,job,result=result)
            published.append(result)
    return published


def resolved_job(conn, job_id):
    """A published, verified Core output resolves only its original technical wait."""
    from ..execution.store import has_table
    from ..execution.correction import consumed_output_receipt
    from ..execution.model_recovery import retained_transport
    from ..execution.retained_liabilities import retained_schema_rejection
    from ..execution.capacity_recovery import FIELD, validate_request
    if not has_table(conn,'policy_topic_core_records'):
        return False
    calls=rows(conn,'WITH RECURSIVE owned(job_id) AS (SELECT ? UNION ALL SELECT j.job_id FROM jobs j JOIN owned p ON j.parent_job_id=p.job_id) '
                   'SELECT o.* FROM execution_operations o JOIN owned j ON j.job_id=o.job_id',(job_id,))
    consumer=row(conn,'SELECT kind,payload FROM jobs WHERE job_id=?',(job_id,))
    if consumer and consumer['kind']=='core_review_completion_consumer':
        origin=json.loads(consumer['payload']).get('origin_operation_id')
        if origin and all(c['operation_id']!=origin for c in calls):
            calls.append({'operation_id':origin})
    reviewed=False
    for call in calls:
        operation=OperationService(conn).get(call['operation_id'])
        role=(operation['request'].get('output_contract') or {}).get('role')
        validators = {'topic_paper_selection': ('paper_selection', contracts.validate_selection),
            'topic_core_sources_draft': ('core_sources_draft', contracts.validate_core_sources),
            'topic_core_sources_review': ('core_sources_review', contracts.validate_core_sources_review),
            'topic_core_draft': ('core_draft', contracts.validate_core_set),
            'topic_core_review': ('core_review', contracts.validate_core_review),
            'topic_core_exploration': ('core_exploration', contracts.validate_exploration)}
        if operation['request'].get(FIELD):
            validate_request(conn, operation['job_id'], operation['request'])
        elif role in validators:
            kind, validate = validators[role]
            saved=row(conn,"SELECT result_json,packet_json FROM policy_topic_core_records WHERE kind=? AND call_id=?",(kind,call['operation_id']))
            if not saved:
                return False
            try:
                result=consumed_output_receipt(conn,call['operation_id'])['result']
                # Publication stores the original Gate's normalized model (for
                # example, omitted optional source_refs becomes []). Compare the
                # same validated form without rewriting either captured report.
                packet=json.loads(saved['packet_json'])
                if packet != json.loads(operation['request']['user']):
                    return False
                from .topic_core import _scientific_body
                validated=validate(_scientific_body(result,packet,operation['request']['output_contract']),packet).model_dump(mode='json')
                if validated!=json.loads(saved['result_json']):
                    return False
            except (FrameworkError,ValueError):
                return False
            reviewed=True
        elif role!='output_correction':
            return False
        if (any(a['billing_status']=='billing_unknown' or a['transport_status'] in {'dispatching','outcome_unknown'} for a in operation['attempts'])
                and not retained_transport(conn,operation) and not retained_schema_rejection(conn,operation)):
            return False
    return reviewed
