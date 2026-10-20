"""Deterministic report fixtures driven by actual packages and tool returns.

These rules exercise attribution and uncertainty, not arbitrary prose semantics.
Unknown paraphrases receive insufficient rather than a pretend semantic approval.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from ..domain.contracts import FrameworkError
from ..domain.reporting import REPORT_KINDS
from ..domain.workspace import DecisionDraft
from .fake import FakeResearchModel, message_content
from .science_fake import _json


def visible(messages):
    package = {}
    returned = {}
    for message in messages:
        payload = _json(message.content)
        if isinstance(payload, dict) and payload.get("kind") == "report_package":
            package = payload
        receipts = []
        if isinstance(payload, dict) and payload.get("kind") == "working_memory":
            receipts = payload.get("tool_results", [])
        if isinstance(message, ToolMessage):
            receipts = [*receipts, {"name": message.name, "content": payload}]
        for receipt in receipts:
            value = _json(receipt.get("content"))
            if receipt.get("name") in {"read_claim_basis", "read_quantity"} and isinstance(value, dict):
                if value.get("key"):
                    returned[value["key"]] = value
    if not package:
        raise FrameworkError("invalid_prompt", "Report fake requires its visible package")
    return package, returned


def _conditions(basis):
    data = basis["data"]
    values = []
    content = data.get("content", {})
    fields = [data.get("conditions", [])]
    if isinstance(content, dict):
        fields.extend((content.get("conditions", []), content.get("scope", [])))
    for field in fields:
        values.extend(field if isinstance(field, (list, tuple)) else [field])
    return list(dict.fromkeys(str(value) for value in values if value))


def _claim(basis, key):
    data = basis["data"]
    result = {"key": key, "basis_keys": [basis["key"]], "conditions": _conditions(basis),
              "uncertainty": "", "quote": None}
    if basis["kind"] == "span":
        text = data.get("text", "")
        if not text:
            raise FrameworkError("insufficient_evidence", "A source basis requires actual source text")
        review = data.get("review", {})
        accepted = (review == "accepted" or isinstance(review, dict)
                    and review.get("verdict", review.get("status")) == "accepted")
        result.update(kind="literature", relation="supports" if accepted else "unverified",
            text="来源在其记载范围内报告：“" + text + "”", quote=text,
            uncertainty="该引文只表达来源的报告，不证明当前研究的假设。")
        if re.search(r"\d|∞", text):
            result["text"] = "来源报告的精确引文、条件与位置保留在绑定依据中；本句不重新抄写或计算其中的数值。"
        if data.get("ocr") or data.get("extraction_method") == "ocr":
            result["uncertainty"] += "该段来自 OCR，精确文本匹配不能排除识别错误。"
    elif basis["kind"] == "quantity":
        verified = data.get("verification_status") == "verified"
        name = data.get("quantity_key", data.get("key", basis["key"]))
        if re.search(r"\d|∞", str(name)):
            name = "绑定统计量"
        result.update(kind="observation", relation="supports" if verified else "unverified",
            text=f"本次分析中，{name} 为 " + "{{quantity:" + basis["key"] + "}}；该量仅描述其绑定的数据与分析。",
            uncertainty=("独立计算核验一致不等于研究假设成立。" if verified else
                         "该数值尚未得到完整独立核验，不能用于确认性结论。"))
        observation = data.get("scientific_observation")
        if observation:
            result["uncertainty"] += f"该分析的科学观察状态为 {observation}。"
    elif basis["kind"] == "artifact":
        kind, content = data.get("kind", "record"), data.get("content", {})
        if kind in {"candidate", "method", "plan", "hypothesis", "proposal", "proposal_manifest"}:
            details = [content.get(name) for name in ("title", "mechanism", "definition", "objective")
                       if isinstance(content, dict) and isinstance(content.get(name), str)]
            result.update(kind="hypothesis", relation="unverified",
                text="方案提出：" + ("；".join(details) if details else "按绑定的方案版本进行后续验证。"),
                uncertainty="方案与审查记录不代表实验已经运行，也不代表主张已经证实。")
            if re.search(r"\d|∞", result["text"]):
                result["text"] = "方案提出的具体机制、参数和验证要求保存在绑定版本中，仍需按计划验证。"
        elif kind == "result_review" and isinstance(content, dict):
            observation = content.get("scientific_observation", "not_assessable")
            accepted = content.get("verdict") == "accepted"
            relation = {"positive": "supports", "negative": "contradicts", "inconclusive": "bounds"}.get(observation, "unverified")
            result.update(kind="interpretation", relation=relation if accepted else "unverified",
                text=f"独立结果审查将该绑定结果的科学观察记为 {observation}；此判断限于其研究问题、数据和分析定义。",
                uncertainty="阴性观察不等于执行失败，未达到支持条件也不等于证明所有情境都无效。")
        else:
            result.update(kind="limitation", relation="bounds",
                text=f"报告采用绑定的 {kind} 记录，其历史结论和未解决事项仍按原版本保留。",
                uncertainty="该记录的存在本身不能替代来源或结果的科学审查。")
    else:
        result.update(kind="limitation", relation="bounds", text=data.get("text") or "保留该快照中的执行事实。",
                      uncertainty="执行事实、文档接受和科学结论分别判断。")
        if re.search(r"\d|∞", result["text"]):
            result["text"] = "执行状态、停止原因和相关限制记录在该绑定事实中。"
    return result


def _required_bases(package):
    content = package.get("content")
    referenced = ({key for claim in content["claims"] for key in claim["basis_keys"]}
                  | {key for table in content.get("tables", ()) for key in table["quantity_keys"]}) if content else None
    return [entry for entry in package["snapshot"]["basis"] if entry["kind"] != "quantity"
            or (entry["key"] in referenced if referenced is not None
                else entry.get("quantity", {}).get("unit_id") is None)]


def _content(package, readings):
    snapshot = package["snapshot"]
    # The visible directory selects aggregate values; only tool bodies support claims.
    selected = _required_bases(package)
    claims = [_claim(readings[entry["key"]], f"claim_{index}")
              for index, entry in enumerate(selected, 1)]
    if not claims:
        raise FrameworkError("insufficient_evidence", "Report requires at least one recorded basis, including a stop fact")
    quantity_keys = [entry["key"] for entry in selected if entry["kind"] == "quantity"]
    return {"title": "研究记录与证据报告", "language": "zh-CN", "claims": claims,
        "abstract_claim_keys": [claims[0]["key"]],
        "sections": [{"key": "evidence", "heading": "研究依据与适用边界", "claim_keys": [c["key"] for c in claims]}],
        "tables": [{"key": "quantities", "title": "绑定分析量", "quantity_keys": quantity_keys}] if quantity_keys else [],
        "disclosure_keys": [item["key"] for item in snapshot["disclosures"]]}


def _finding(key, location, reason, change):
    return {"key": key, "location": location, "reason": reason, "required_change": change}


def _review(package, readings):
    content = package["content"]
    items, findings = [], []
    for claim in content["claims"]:
        keys = claim["basis_keys"]
        bases = [readings[key] for key in keys if key in readings]
        verdict, reason = "accepted", "已独立回读绑定依据；来源、计划、观察和限制的表述保持区分。"
        if len(bases) != len(keys) or not bases:
            verdict, reason = "insufficient", "尚未实际回读全部主张依据。"
        else:
            expected = _claim(bases[0], claim["key"])
            conditions = set(value for basis in bases for value in _conditions(basis))
            if not conditions <= set(claim.get("conditions", [])):
                verdict, reason = "rejected", "主张遗漏原依据中的适用条件。"
            elif claim["kind"] != expected["kind"] or claim["relation"] != expected["relation"]:
                verdict, reason = "rejected", "主张把依据的类型或支持强度改写为另一种科学含义。"
            elif expected["quote"] is not None and claim.get("quote") != expected["quote"]:
                verdict, reason = "rejected", "引用与实际回读位置的文本不符。"
            elif claim["text"] != expected["text"]:
                # The engineering fake has no general language understanding.
                # It never accepts unknown wording merely because tokens overlap.
                verdict, reason = "insufficient", "该表述超出离线夹具可核验的限定陈述，不能假定它忠实于依据。"
            elif claim.get("uncertainty") != expected["uncertainty"]:
                verdict, reason = "rejected", "报告省略了依据的核验范围和不确定性。"
        items.append({"claim_key": claim["key"], "verdict": verdict, "basis_keys": keys, "reason": reason})
        if verdict != "accepted":
            findings.append(_finding("binding_" + claim["key"], "claim:" + claim["key"], reason,
                "回读精确依据，只修正该主张的类型、条件、引用和限定表述。"))
    required = {item["key"] for item in package["snapshot"]["disclosures"]}
    if set(content.get("disclosure_keys", [])) != required:
        findings.append(_finding("disclosure_coverage", "disclosures", "必须披露的负结果、未知或停止事实未完整保留。",
            "使用快照的完整披露目录，不删除历史事实。"))
    known = {claim["key"] for claim in content["claims"]}
    used = set(content.get("abstract_claim_keys", [])) | {key for section in content["sections"] for key in section["claim_keys"]}
    if used != known:
        findings.append(_finding("claim_coverage", "structure", "摘要或正文存在未绑定或未覆盖主张。", "修正段落到主张的精确引用。"))
    if content["title"] != "研究记录与证据报告":
        findings.append(_finding("title_claim", "title", "标题含离线夹具尚未核验的额外表述。", "使用不宣称科学成功的中性标题。"))
    for section in content["sections"]:
        if section["heading"] != "研究依据与适用边界":
            findings.append(_finding("heading_" + section["key"], "heading:" + section["key"],
                "章节标题含未经核验的额外表述。", "保留主张引用，修正标题的科学限定。"))
    for table in content.get("tables", []):
        if table["title"] != "绑定分析量" or any(readings.get(key, {}).get("kind") != "quantity" for key in table["quantity_keys"]):
            findings.append(_finding("table_" + table["key"], "table:" + table["key"],
                "表格包含未读数值或未经核验的标题。", "仅展示已回读的绑定量并使用中性表题。"))
    verdict = "rejected" if any(item["verdict"] == "rejected" for item in items) else (
        "insufficient" if findings or any(item["verdict"] == "insufficient" for item in items) else "accepted")
    prior = package.get("findings", [])
    unresolved = {finding["key"] for finding in findings}
    resolved = []
    original = package.get("original_content")
    if original is not None:
        for finding in prior:
            if finding["key"] not in unresolved and _changed_location(original, content, finding["location"]):
                resolved.append(finding["key"])
    return {"report_id": package["report_id"], "verdict": verdict, "items": items,
        "covered_blocks": ["title", "abstract", *[s["key"] for s in content["sections"]],
                           *[t["key"] for t in content.get("tables", [])]],
        "disclosure_keys": [key for key in content.get("disclosure_keys", []) if key in required],
        "findings": findings, "resolved_finding_keys": resolved,
        "reason": "独立审查报告的依据绑定和科学表述；不把报告接受当作科学假设成立。"}


def _changed_location(original, revised, location):
    if location.startswith("claim:"):
        key = location.removeprefix("claim:")
        return next((c for c in original["claims"] if c["key"] == key), None) != next(
            (c for c in revised["claims"] if c["key"] == key), None)
    if location == "disclosures":
        return original["disclosure_keys"] != revised["disclosure_keys"]
    if location == "structure":
        return original["sections"] != revised["sections"] or original["abstract_claim_keys"] != revised["abstract_claim_keys"]
    if location == "title":
        return original["title"] != revised["title"]
    for prefix, name in (("heading:", "sections"), ("table:", "tables")):
        if location.startswith(prefix):
            key = location.removeprefix(prefix)
            return next((entry for entry in original.get(name, []) if entry["key"] == key), None) != next(
                (entry for entry in revised.get(name, []) if entry["key"] == key), None)
    return False


def _revise(package, readings):
    content = deepcopy(package["content"])
    addressed = []
    for finding in package.get("findings", []):
        location = finding["location"]
        if location.startswith("claim:"):
            key = location.removeprefix("claim:")
            for index, old in enumerate(content["claims"]):
                if old["key"] == key:
                    basis = next((readings[k] for k in old["basis_keys"] if k in readings), None)
                    if basis is not None:
                        content["claims"][index] = _claim(basis, key)
        elif location == "disclosures":
            content["disclosure_keys"] = [item["key"] for item in package["snapshot"]["disclosures"]]
        elif location == "structure":
            content["sections"] = [{"key": "evidence", "heading": "研究依据与适用边界",
                                    "claim_keys": [c["key"] for c in content["claims"]]}]
            content["abstract_claim_keys"] = [content["claims"][0]["key"]]
        elif location == "title":
            content["title"] = "研究记录与证据报告"
        elif location.startswith("heading:"):
            for section in content["sections"]:
                if section["key"] == location.removeprefix("heading:"):
                    section["heading"] = "研究依据与适用边界"
        elif location.startswith("table:"):
            for table in content.get("tables", []):
                if table["key"] == location.removeprefix("table:"):
                    table["title"] = "绑定分析量"
                    table["quantity_keys"] = [key for key in table["quantity_keys"] if readings.get(key, {}).get("kind") == "quantity"]
        if _changed_location(package["content"], content, location):
            addressed.append(finding["key"])
    if not addressed:
        raise FrameworkError("no_progress", "No authorized report finding has a supported local revision")
    return {"kind": "revise_report", "content": content,
        "original_report_id": package["original_report_id"], "addressed_finding_keys": addressed}


class ReportFakeModel(FakeResearchModel):
    @property
    def _llm_type(self):
        return "edara-framework-report-fake-v6"

    @staticmethod
    def _decision(payload):
        legal = payload["legal_actions"]
        for action in legal:
            if action.get("action") != "dispatch":
                continue
            assignments = action.get("assignments", [])
            kinds = [entry["work_kind"] for entry in assignments] if assignments else [action.get("work_kind")]
            if kinds and all(kind in REPORT_KINDS for kind in kinds):
                return {**{key: value for key, value in action.items() if key in DecisionDraft.model_fields},
                    "reason": "Advance the authorized report task using its current snapshot and independent review findings."}
        stop = next((action for action in legal if action.get("action") == "stop"), None)
        if stop is not None:
            return {**{key: value for key, value in stop.items() if key in DecisionDraft.model_fields},
                "reason": "No further report work is authorized; retain the scientific outcome, review and delivery status."}
        raise FrameworkError("no_legal_action", "Reporting Policy has neither an authorized report action nor stop")

    @staticmethod
    def _report_worker(messages):
        package, readings = visible(messages)
        for basis in _required_bases(package):
            if basis["key"] not in readings:
                return ("read_quantity" if basis["kind"] == "quantity" else "read_claim_basis", {"key": basis["key"]})
        kind = package["work_kind"]
        if kind == "write_report":
            draft = {"kind": kind, "content": _content(package, readings)}
        elif kind == "review_report":
            draft = {"kind": kind, "review": _review(package, readings)}
        elif kind == "revise_report":
            draft = _revise(package, readings)
        else:
            raise FrameworkError("unavailable_capability", "Unknown report work kind")
        return "ReportDraft", draft

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        digest = hashlib.sha256(json.dumps(message_content(messages), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
        payload = next((value for message in messages if isinstance(value := _json(message.content), dict)
                        and value.get("role") == "policy"), None)
        if payload is not None:
            response = AIMessage(content=json.dumps(self._decision(payload), sort_keys=True), id=f"report-{digest}")
        else:
            name, arguments = self._report_worker(messages)
            if name not in {tool["function"]["name"] for tool in self.bound_tools}:
                raise FrameworkError("unavailable_capability", f"Tool is not bound: {name}")
            response = AIMessage(content="", id=f"report-{digest}", tool_calls=[{
                "name": name, "args": arguments, "id": f"tool-{digest}", "type": "tool_call"}])
        response.response_metadata["simulation_cost_microusd"] = 20
        response.usage_metadata = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        return ChatResult(generations=[ChatGeneration(message=response)])
