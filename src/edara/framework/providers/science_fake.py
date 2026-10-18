"""Deterministic science model using only actual messages and returned source text.

This exercises orchestration and review boundaries, not scientific judgement.
"""
from __future__ import annotations

import hashlib
import json

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from ..domain.contracts import FrameworkError
from .fake import FakeResearchModel, message_content


def _json(value):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        # LangChain wraps working memory with explanatory prose. This is still
        # the actual visible summary, not an out-of-band state lookup.
        marker = value.find('{"kind":"working_memory"')
        if marker >= 0:
            try:
                return json.JSONDecoder().raw_decode(value[marker:])[0]
            except ValueError:
                pass
        return None


def visible(messages):
    """Working summaries preserve tool receipts, without adding unseen facts."""
    payloads = [_json(message.content) for message in messages]
    package = next((p for p in payloads if isinstance(p, dict)
                    and p.get("kind") == "task_package"), {})
    from ..context.builder import restore_dependencies
    package = restore_dependencies(package)
    prompt = next((p for p in payloads if isinstance(p, dict)
                   and p.get("kind") == "science_worker"), {})
    tools = []
    for message, payload in zip(messages, payloads):
        if isinstance(payload, dict) and payload.get("kind") == "working_memory":
            tools.extend(payload.get("tool_results", []))
        if isinstance(message, ToolMessage):
            tools.append({"name": message.name, "tool_call_id": message.tool_call_id,
                          "content": payload if payload is not None else message.content})
    unique = {entry["tool_call_id"]: entry for entry in tools}
    return prompt, package, list(unique.values())


def _outputs(tools, name):
    # An offloaded receipt is an address, not unseen evidence. Only actual
    # delivered bodies can drive this fixture's scientific decisions.
    return [_json(item["content"]) for item in tools if item["name"] == name and "content" in item]


def _readings(context, tools):
    readings = list(context.get("mandatory_spans", [])) + _outputs(tools, "read_span")
    by_id = {}
    for reading in readings:
        if not isinstance(reading, dict):
            continue
        reference = reading.get("ref", {})
        identity = reference.get("span_id", reading.get("span_id"))
        if identity and isinstance(reading.get("text"), str):
            by_id[identity] = reading
        for related in reading.get("context", []):
            if isinstance(related, dict):
                ref = related.get("ref", {})
                related_id = ref.get("span_id", related.get("span_id"))
                if related_id and isinstance(related.get("text"), str):
                    by_id[related_id] = related
    return by_id


def condition(text):
    lowered = text.lower()
    if "violates condition c" in lowered or "does not improve" in lowered:
        return "contradicted"
    if "omit condition c" in lowered or "insufficient" in lowered:
        return "unknown"
    if "satisfies condition c" in lowered and "improves" in lowered:
        return "supported"
    if "samples are independent" in lowered and "method n improves" in lowered:
        return "supported"
    return "unknown"


def _document_extraction(readings, artifacts):
    """Keep independent papers' statements and source conditions separate."""
    documents = {}
    for identity, reading in readings.items():
        documents.setdefault(reading["ref"].get("document_id", "source"), []).append((identity, reading))
    prior_statements = {a["data"].get("statement") for a in artifacts if a["kind"] == "statement"}
    atoms, statements, relations, conclusions = {}, [], [], []
    for entries in documents.values():
        entries.sort(key=lambda entry: entry[1]["ref"].get("start", 0))
        text = "\n\n".join(reading["text"] for _, reading in entries)
        if text in prior_statements:
            continue
        mechanisms = (("m", "Method M uses adaptive selection.", "Applicability requires condition C."),
                      ("n", "Method N uses independent-sample analysis.", "Analysis requires independent samples."))
        for short, mechanism, source_condition in mechanisms:
            if mechanism not in text or source_condition not in text:
                continue
            atom_key = "mechanism_" + short
            prior = next((a for a in artifacts if a["kind"] == "atom" and a.get("review_status") == "accepted"
                          and a["data"].get("mechanism") == mechanism
                          and a["data"].get("conditions") == [source_condition]), None)
            if prior:
                # Re-submit the exact source object. Program-generated identity
                # and source reads make this a reuse, never an invented alias.
                atom = {**prior["data"], "key": atom_key}
            else:
                atom_spans = [identity for identity, reading in entries
                              if mechanism in reading["text"] or source_condition in reading["text"]]
                atom = {"key": atom_key, "mechanism": mechanism, "conditions": [source_condition],
                        "effect": "The reported effect is conditional on the stated source premise.",
                        "limitations": ["The claim is limited to the source's recorded conditions."], "span_ids": atom_spans}
            atoms[atom_key] = atom
            statement_key = "report_" + entries[0][0][-16:]
            span_ids = [identity for identity, _ in entries]
            statements.append({"key": statement_key, "statement": text, "conditions": [source_condition],
                               "limitations": ["Only this report's explicit setting is described."], "span_ids": span_ids})
            judgment = condition(text)
            conclusions.append(judgment)
            relations.append({"key": "relation_" + statement_key, "atom_key": atom_key, "statement_key": statement_key,
                              "relation": {"supported": "supports", "contradicted": "contradicts", "unknown": "bounds"}[judgment],
                              "reason": "Compare this paper's reported finding with the exact mechanism and its source condition.",
                              "conditions": [source_condition]})
    return {"kind": "extract", "text": "Extracted separate source-bound mechanisms and reports, preserving each paper's conditions.",
            "atoms": list(atoms.values()), "statements": statements, "relations": relations,
            "span_ids": list(readings), "conclusion": "contradicted" if "contradicted" in conclusions else
            "supported" if conclusions and all(c == "supported" for c in conclusions) else "unknown"}


class ScienceFakeModel(FakeResearchModel):
    @property
    def _llm_type(self):
        return "edara-framework-science-fake-v3"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        digest = hashlib.sha256(json.dumps(message_content(messages), sort_keys=True,
            ensure_ascii=False).encode()).hexdigest()[:24]
        payload = next((p for message in messages if isinstance(p := _json(message.content), dict)
                        and p.get("role") == "policy"), None)
        if payload is not None:
            response = AIMessage(content=json.dumps(self._decision(payload), sort_keys=True),
                                 id=f"science-{digest}")
        else:
            name, args = self._science_worker(messages)
            if name not in {tool["function"]["name"] for tool in self.bound_tools}:
                raise FrameworkError("unavailable_capability", f"Tool is not bound: {name}")
            response = AIMessage(content="", id=f"science-{digest}", tool_calls=[{
                "name": name, "args": args, "id": f"tool-{digest}", "type": "tool_call"}])
        response.usage_metadata = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        response.response_metadata["simulation_cost_microusd"] = 20
        return ChatResult(generations=[ChatGeneration(message=response)])

    @staticmethod
    def _decision(payload):
        observation, legal = payload["observation"], payload["legal_actions"]
        research = {item["target_id"]: item for item in observation["research"]}
        busy_targets = {task["target_id"] for task in observation.get("tasks", [])
                        if task["task_id"] in observation["pending_task_ids"]}
        blocked_work = {(task["target_id"], task.get("work_kind")) for task in observation.get("tasks", [])
                        if task["task_id"] in observation.get("blocked_task_ids", [])}
        priorities = ("review", "extract", "synthesize", "resolve_gap", "acquire")
        for kind in priorities:
            for action in legal:
                if action.get("action") != "dispatch" or action.get("work_kind") != kind:
                    continue
                targets = []
                for target_id in action["targets"]:
                    target = research[target_id]
                    if (target["no_progress"] >= 2 or (target_id, kind) in blocked_work
                            or kind == "acquire" and target_id in busy_targets):
                        continue
                    warranted = {
                        "review": bool(target["review_pending"]),
                        "extract": bool(target["unextracted_document_ids"]),
                        "synthesize": bool(target["accepted_relations"]) and not target["synthesis_current"],
                        "resolve_gap": target["synthesis_current"] and target["conclusion"] == "supported"
                                       and any(gap["status"] == "open" for gap in target["gaps"]),
                        "acquire": not target["synthesis_current"]
                                   and any(gap["status"] == "open" for gap in target["gaps"]),
                    }[kind]
                    if warranted:
                        targets.append(target_id)
                if targets:
                    return {"action": "dispatch", "role": action["role"], "work_kind": kind,
                            "targets": targets[:2],
                            "reason": f"Recorded evidence and open obligations warrant {kind}."}
        if observation["pending_task_ids"] and any(a["action"] == "wait" for a in legal):
            return {"action": "wait", "reason": "Wait for the authorized tasks still in flight."}
        closure = next((action for action in legal if action["action"] == "close_gaps"), None)
        if closure:
            return {**closure, "reason": "Close the independently reviewed obligations and continue the recorded research."}
        resolution_ids = sorted({gap_id for target in research.values()
            for resolution in target.get("accepted_resolutions", [])
            if resolution.get("conclusion") == "supported" for gap_id in resolution["gap_ids"]})
        decision = {"action": "stop", "reason": "No authorized action can advance the recorded evidence; preserve unresolved gaps."}
        if resolution_ids:
            decision.update(resolve_gap_ids=resolution_ids,
                reason="Independent review accepted the explicit gap assessments; close only their covered gaps.")
        return decision

    @staticmethod
    def _science_worker(messages):
        prompt, context, tools = visible(messages)
        package = context.get("package", {})
        kind = prompt.get("work_kind")
        if kind is None:
            raise FrameworkError("invalid_prompt", "Science worker requires an explicit work kind")
        if kind == "acquire":
            searches = _outputs(tools, "search")
            if not searches:
                providers, queries = package.get("allowed_providers", []), package.get("query_terms", [])
                if not providers or not queries:
                    return "ScienceDraft", {"kind": kind, "text": "No authorized query can address this gap."}
                return "search", {"provider": providers[0], "query": queries[0]}
            search = searches[-1]
            if not search.get("candidates"):
                return "ScienceDraft", {"kind": kind,
                    "text": f"Search returned {search.get('status', 'empty')}; the scientific question remains open."}
            acquired = _outputs(tools, "acquire")
            if not acquired:
                return "acquire", {"search_id": search.get("search_id", search.get("operation_id")),
                                   "candidate_index": 0}
            if len(search["candidates"]) > 1:
                if not tools or tools[-1]["name"] == "acquire":
                    return "catalog", {}
                catalogs = _outputs(tools, "catalog")
                if not catalogs:
                    return "catalog", {}
                known_urls = {candidate.get("pdf_url") for source in catalogs[-1].get("sources", [])
                              for candidate in source.get("candidates", [])}
                for index, candidate in enumerate(search["candidates"]):
                    if candidate.get("pdf_url") not in known_urls:
                        return "acquire", {"search_id": search.get("search_id", search.get("operation_id")),
                                           "candidate_index": index}
            result = acquired[-1]
            return "ScienceDraft", {"kind": kind,
                "text": f"Source acquisition recorded as {result.get('status', 'recorded')}; evidence awaits extraction and independent review."}

        if kind in {"extract", "review"}:
            directories = _outputs(tools, "locate")
            if not directories:
                return "locate", {"query": ""}
            page = directories[-1]
            directory = page.get("spans", []) if isinstance(page, dict) else page
            readings = _readings(context, tools)
            # At least one explicit return is exercised even for mandatory source
            # material; its actual read set remains idempotent.
            explicit_ids = {entry.get("ref", {}).get("span_id", entry.get("span_id"))
                            for entry in _outputs(tools, "read_span") if isinstance(entry, dict)}
            for entry in directory:
                identity = entry["span_id"]
                if identity not in readings or (not explicit_ids and identity not in explicit_ids):
                    return "read_span", {"span_id": identity}
            if isinstance(page, dict) and page.get("has_more"):
                return "locate", {"query": page["query"], "document_id": page["document_id"],
                                  "offset": page["next_offset"], "limit": page["limit"]}
            text = "\n\n".join(reading["text"] for reading in readings.values())
            spans = list(readings)
            if not spans:
                return "ScienceDraft", {"kind": kind, "text": "No readable source spans were available."}
            conclusion = condition(text)
            if kind == "extract":
                document_ids = {reading.get("ref", {}).get("document_id") for reading in readings.values()}
                if len(document_ids) > 1 and "Method N uses independent-sample analysis." in text:
                    return "ScienceDraft", _document_extraction(readings, context.get("artifacts", []))
                draft = {"kind": kind,
                    "text": "Extracted source assertions with applicability and limitations; no author approval.",
                    "atoms": [{"key": "mechanism", "mechanism": "Method M uses adaptive selection.",
                        "conditions": ["Applicability requires condition C."],
                        "effect": "Measured effect depends on the reported condition.",
                        "limitations": ["Only the reported setting was measured."], "span_ids": spans}],
                    "statements": [{"key": "observation", "statement": text,
                        "conditions": ["Condition C must be established."],
                        "limitations": ["Generalization is untested."], "span_ids": spans}],
                    "relations": [{"key": "applicability", "atom_key": "mechanism", "statement_key": "observation",
                        "relation": {"supported": "supports", "contradicted": "contradicts", "unknown": "bounds"}[conclusion],
                        "reason": "The reported source findings determine applicability within its stated conditions.",
                        "conditions": ["Condition C"]}], "span_ids": spans, "conclusion": conclusion}
                if ("Method N uses independent-sample analysis." in text
                        and "Analysis requires independent samples." in text):
                    draft["atoms"].append({"key": "independent_analysis",
                        "mechanism": "Method N uses independent-sample analysis.",
                        "conditions": ["Analysis requires independent samples."],
                        "effect": "An independent-sample analysis is applicable only before dependencies are introduced.",
                        "limitations": ["Cross-sample pooling changes its independence premise."], "span_ids": spans})
                    draft["relations"].append({"key": "independence", "atom_key": "independent_analysis",
                        "statement_key": "observation", "relation": "supports",
                        "reason": "The source explicitly reports independent samples before sharing and the requirement of method N.",
                        "conditions": ["Analysis requires independent samples."]})
                return "ScienceDraft", draft
            if not _outputs(tools, "rank_evidence"):
                return "rank_evidence", {}
            artifacts = context.get("artifacts", [])
            assigned = set(package.get("review_artifact_ids", [a["artifact_id"] for a in artifacts]))
            uncertain = any(reading.get("ref", {}).get("uncertain", False) for reading in readings.values())
            reviews = []
            for artifact in artifacts:
                if artifact["artifact_id"] not in assigned:
                    continue
                data = artifact.get("data", {})
                # A relationship is checked against its actual statement, not
                # the concatenation of unrelated papers in the task context.
                statement = next((a for a in artifacts if a["artifact_id"] == data.get("statement_id")), None)
                relevant_text = statement["data"]["statement"] if statement else data.get("statement", text)
                relevant_conclusion = condition(relevant_text)
                expected = {"supported": "supports", "contradicted": "contradicts", "unknown": "bounds"}[relevant_conclusion]
                verdict = "insufficient" if uncertain or relevant_conclusion == "unknown" else "accepted"
                if data.get("mechanism") and data["mechanism"] not in text:
                    verdict = "rejected"
                if data.get("relation") and data["relation"] != expected:
                    verdict = "rejected"
                if data.get("statement") and data["statement"] != text:
                    # Ordering may differ when required spans are re-injected.
                    segments = data["statement"].split("\n\n")
                    if any(segment not in text for segment in segments):
                        verdict = "rejected"
                if artifact.get("kind") == "gap_resolution":
                    accepted_ids = {item["artifact_id"] for item in artifacts
                                    if item.get("review_status") == "accepted"}
                    gap_ids = {gap["gap_id"] for gap in package.get("gaps", [])}
                    if (not data.get("resolved") or data.get("conclusion") != "supported"
                            or conclusion != "supported"
                            or not data.get("evidence_artifact_ids")
                            or not set(data["evidence_artifact_ids"]) <= accepted_ids
                            or not set(data.get("gap_ids", [])) <= gap_ids):
                        verdict = "rejected"
                reviews.append({"artifact_id": artifact["artifact_id"], "verdict": verdict,
                    "reason": "Compared the object against the reread source conditions, findings and limitations.",
                    "span_ids": spans})
            return "ScienceDraft", {"kind": kind, "text": "Independent item-level source review recorded.",
                                     "reviews": reviews, "span_ids": spans, "conclusion": conclusion}

        artifacts = context.get("artifacts", [])
        accepted = [item for item in artifacts if item.get("review_status") == "accepted"]
        relations = [item["data"].get("relation") for item in accepted]
        conclusion = ("contradicted" if "contradicts" in relations else
                      "supported" if "supports" in relations else "unknown")
        return "ScienceDraft", {"kind": kind,
            "text": f"Reviewed evidence leaves the applicability question {conclusion}; preserve its conditions and counterevidence.",
            "artifact_ids": [item["artifact_id"] for item in accepted],
            "span_ids": list(_readings(context, tools)), "conclusion": conclusion,
            "gap_resolved": kind == "resolve_gap" and conclusion == "supported"}
