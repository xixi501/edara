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
    atom_sources={atom["atom_id"]:{ref for source in material["sources"] if source.get("paper_id")==atom.get("paper_id")
        for ref in (source.get("paper_id"),source.get("source_ref"),atom.get("section_id")) if ref}
        for atom in material["atoms"]}
    seen=set();criteria=set();accepted={criterion:set() for criterion in ("source_semantics","unit_conditions")}
    for finding in reviewed.findings:
        contracts._subset(finding.atom_ids,known,"Original Review atom references")
        contracts._subset(finding.source_refs,refs|candidates if finding.criterion in {"relevance","coverage"} else refs,
                          "Original Review source references")
        seen.update(finding.atom_ids);criteria.add(finding.criterion)
        if finding.criterion in accepted and finding.verdict=="accepted":
            if not finding.source_refs or any(not set(finding.source_refs)&atom_sources.get(atom,set()) for atom in finding.atom_ids):
                _fail("An incorrect original source-backed finding cannot be changed by completion")
            accepted[finding.criterion].update(finding.atom_ids)
    if criteria!=set(contracts.CRITERIA):
        _fail("This bounded completion requires the original five-criterion report")
    if (reviewed.verdict=="accepted")==any(f.verdict=="needs_revision" for f in reviewed.findings):
        _fail("The original overall verdict contradicts its immutable findings")
    missing=[]
    def add(criterion,atom):
        missing.append({"check_id":"core-check-"+digest([packet["packet_sha256"],criterion,atom])[:20],
            "criterion":criterion,"atom_id":atom,"proposed_role":known[atom].role,
            "source_material_refs":sorted(atom_sources.get(atom,set()))})
    if reviewed.verdict=="accepted":
        for criterion in ("source_semantics","unit_conditions"):
            for item in draft.items:
                if item.atom_id in core-accepted[criterion]:add(criterion,item.atom_id)
    covered=seen|{item["atom_id"] for item in missing}
    for item in draft.items:
        if item.atom_id not in covered:add("relevance",item.atom_id)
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
    report=decode_output(proof["result"],contract)["payload"]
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
        ref="relevance_reference" if check["criterion"]=="relevance" else "source_reference"
        prefix.append({"type":"object","additionalProperties":False,
            "properties":{"check_id":{"const":check["check_id"],"type":"string"},
                "verdict":{"type":"string","enum":["accepted","needs_revision"]},
                "reason":{"type":"string","minLength":1},
                "source_refs":{"type":"array","items":{"$ref":"#/$defs/"+ref}}},
            "required":["check_id","verdict","reason","source_refs"]})
    return {"type":"object","additionalProperties":False,
        "$defs":{"source_reference":{"type":"string","enum":source_refs},
                 "relevance_reference":{"type":"string","enum":relevance_refs}},
        "properties":{"findings":{"type":"array","prefixItems":prefix,"items":False,
                                  "minItems":len(checks),"maxItems":len(checks)}},"required":["findings"]}


def completion_result(original, supplement, basis):
    packet,report,checks=_bound(basis)
    if original!=report or digest(original)!=basis["original_report_sha256"]:
        _fail("Original findings and verdict must remain unchanged on the server")
    result=Supplement.model_validate(supplement)
    if [finding.check_id for finding in result.findings]!=[check["check_id"] for check in checks]:
        _fail("Return every missing check exactly once in its frozen order")
    appended=[{"criterion":check["criterion"],"atom_ids":[check["atom_id"]],"verdict":finding.verdict,
        "reason":finding.reason,"source_refs":list(finding.source_refs)}
        for check,finding in zip(checks,result.findings)]
    findings=[*deepcopy(report["findings"]),*appended]
    combined={"verdict":"needs_revision" if any(item["verdict"]=="needs_revision" for item in findings) else "accepted",
              "findings":findings}
    contracts.validate_core_review(combined,packet)
    return combined
