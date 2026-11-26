"""P1a agents: Atomizer, Linker, source-fidelity Reviewer, Evidence Map.

The reviewer here is a deterministic source-fidelity/coverage gate, not an
independent scientific reviewer. That boundary is stated in the map and in
the phase handoff; P1b/P2 add the independent Critic.
"""
from __future__ import annotations

from ..execution.output_catalog import semantic_failure, require_live_contract

import hashlib
import json
import re
from pathlib import Path

from ..domain.contracts import FrameworkError
from .client import ModelOutputError, _operation_kind
from .db import Database, has_table, now
from ..provider_compat import normalise_atomizer
from .models import (AtomizerOutput, Contract, Finding, LinkerOutput, ReviewDraft, ReviewerOutput)


class TargetSectionSelection(Contract):
    section_ids: tuple[str, ...] = ()
    reason: str


def _sha(value: str | bytes) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def _short(value: str, limit: int = 120) -> str:
    value = " ".join(str(value).split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


ATOMIZER_SYSTEM = """You are a source-fidelity atomizer for one section of one scientific paper.
Return exactly one JSON object with keys atoms and statements.
Each atom: claim, mechanism, conditions (array of strings), effect, limitations (array), quote.
Each statement: claim, dataset, metric, baseline, result, conditions, limitations, quote.
The quote must be copied verbatim from the supplied section_text; do not paraphrase it.
Do not use outside knowledge. Do not create IDs. If the section has no source-bound claim, return empty arrays.
For this P1a slice, return at most 1 atom and at most 1 statement: choose the single most central mechanism claim and one prose result.
Prefer a complete sentence with a named dataset/metric/result for a statement.
Do NOT quote table rows, number-only rows, figure/table captions, reference strings, or fragments starting with "/" or "|".
If no prose statement exists, return an empty statements array. Keep claims short and specific.
"""

LINKER_SYSTEM = """You are a source-fidelity linker. Given atoms and statements from one paper,
return exactly one JSON object {"relations": [...]} using only the supplied evidence_id values.
Each relation: atom_id (an atom), statement_id (a statement), relation in
supports/contradicts/bounds/extends, reason, conditions (array).
Do not invent endpoints or evidence. At most 5 relations; no duplicate endpoint/relation pair.
Prefer the most informative relations and keep each reason specific. If no defensible relation exists, return {"relations": []}.
"""


def _quote_span(text: str, quote: str) -> tuple[int, int] | None:
    """Exact and unambiguous: a quote appearing twice cannot be a stable citation."""
    if not quote or text.count(quote) != 1:
        return None
    pos = text.find(quote)
    return pos, pos + len(quote)


def _quote_problem(quote: str) -> str | None:
    """Mechanical non-prose checks; semantic support is still deferred."""
    stripped = quote.strip()
    if re.match(r"^[/|]", stripped) or quote.count("/") >= 3:
        return "table_fragment"
    if re.match(r"^(figure|table)\b", stripped, re.I):
        return "caption_fragment"
    if sum(character.isalpha() for character in quote) < 15:
        return "too_little_prose"
    return None


def _target_hash(db: Database, target_kind: str, target_id: str) -> str:
    if target_kind == "evidence":
        row = db.fetchone("SELECT evidence_id,section_id,kind,claim,payload,quote FROM evidence WHERE evidence_id=?",
                          (target_id,))
        value = dict(row) if row else {"missing": target_id}
    elif target_kind == "relation":
        row = db.fetchone("SELECT relation_id,atom_id,statement_id,relation,reason,conditions FROM relations "
                          "WHERE relation_id=?", (target_id,))
        value = dict(row) if row else {"missing": target_id}
    else:
        row = db.fetchone("SELECT paper_id,raw_sha256 FROM papers WHERE paper_id=?", (target_id,))
        value = dict(row) if row else {"missing": target_id}
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _insert_review(db: Database, paper_id: str, draft: ReviewDraft, reviewer: str,
                   target_sha256: str | None = None):
    target_sha256 = target_sha256 or _target_hash(db, draft.target_kind, draft.target_id)
    findings_list = [f.model_dump(mode="json") for f in draft.findings]
    review_id = "rev-" + _sha(json.dumps({
        "paper": paper_id, "kind": draft.target_kind, "target": draft.target_id, "sha": target_sha256,
        "verdict": draft.verdict, "findings": findings_list,
    }, sort_keys=True))[:24]
    if has_table(db.conn, "reviews"):
        db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,verdict,findings,reviewer,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?)",
                   (review_id, paper_id, draft.target_kind, draft.target_id, target_sha256, draft.verdict,
                    json.dumps(findings_list, ensure_ascii=False),
                    reviewer, now()))
    if draft.target_kind == "evidence":
        db.execute("UPDATE evidence SET review_status=? WHERE evidence_id=?", (draft.verdict, draft.target_id))
    elif draft.target_kind == "relation":
        db.execute("UPDATE relations SET review_status=? WHERE relation_id=?", (draft.verdict, draft.target_id))
    db.event(paper_id, "review_recorded", draft.target_id,
             {"review_id": review_id, "target_kind": draft.target_kind, "target_id": draft.target_id,
              "target_sha256": target_sha256, "verdict": draft.verdict,
              "reviewer": reviewer, "findings": findings_list})


class Atomizer:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, paper_id: str, section, job_id: str, *, evidence_target: dict | None = None) -> dict:
        text = section["text"]
        packet = {"section_title": section["title"], "section_text": text}
        system = ATOMIZER_SYSTEM
        atom_limit = statement_limit = 1
        if evidence_target is not None:
            from ..scout.query import validate_target
            evidence_target = validate_target(self.db.conn, evidence_target)
            packet["evidence_target"] = evidence_target
            atom_limit = int(evidence_target["limits"].get("max_atoms_per_section", 4))
            statement_limit = int(evidence_target["limits"].get("max_statements_per_section", 4))
            if min(atom_limit, statement_limit) < 1:
                raise FrameworkError("evidence_target_invalid", "Extraction capacity must be positive")
            system = ATOMIZER_SYSTEM.replace(
                "For this P1a slice, return at most 1 atom and at most 1 statement: choose the single most central mechanism claim and one prose result.",
                f"Return at most {atom_limit} atoms and {statement_limit} statements relevant to evidence_target's proposition, mechanism, conditions and measurement. "
                "Topic overlap alone is not direct evidence. Keep support, counterevidence and boundaries equally. "
                "requested_need is a search motivation, not the required result; an empty result is valid.")
        prompt = json.dumps(packet, ensure_ascii=False, sort_keys=True)
        raw = self.client.complete_json(system, prompt, job_id=job_id, kind="atomize")
        try:
            output = AtomizerOutput.model_validate(normalise_atomizer(raw))
        except Exception as error:
            raise semantic_failure(self.db, self.client, ModelOutputError("Atomizer JSON violates its contract: " + str(error)), "p1a-consumer/v1") from error
        if evidence_target is not None:
            valid = len(output.atoms) <= atom_limit and len(output.statements) <= statement_limit
            require_live_contract(self.db, self.client, valid, "Target extraction exceeds its frozen capacity", "atom-evidence-extraction/v1")
            if not valid:
                raise FrameworkError("evidence_target_invalid", "Target extraction exceeds its frozen capacity")
        admitted, rejected = 0, 0
        admitted_ids = []
        # Historical unscoped extraction retains its one-item bound; target
        # extraction uses its explicitly frozen capacities.
        for kind, items in (("atom", output.atoms[:atom_limit]), ("statement", output.statements[:statement_limit])):
            for item in items:
                quote = item.quote
                span = _quote_span(text, quote)
                evidence_id = "ev-" + _sha(json.dumps({
                    "paper": paper_id, "section": section["section_id"], "kind": kind,
                    "claim": item.claim, "quote": quote,
                    **({"content": item.model_dump(mode="json")} if evidence_target is not None else {})}, sort_keys=True))[:24]
                if kind == "atom":
                    payload = {"mechanism": item.mechanism, "conditions": list(item.conditions),
                               "effect": item.effect, "limitations": list(item.limitations)}
                else:
                    payload = {"dataset": item.dataset, "metric": item.metric, "baseline": item.baseline,
                               "result": item.result, "conditions": list(item.conditions),
                               "limitations": list(item.limitations)}
                status = "admitted" if span else "rejected"
                call_id = getattr(self.client, "last_call_id", None)
                with self.db.transaction() as conn:
                    conn.execute("INSERT OR IGNORE INTO evidence(evidence_id,paper_id,section_id,kind,claim,payload,quote,"
                                 "quote_start,quote_end,status,review_status,job_id,call_id,created_at) "
                                 "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (evidence_id, paper_id, section["section_id"], kind, item.claim,
                                  json.dumps(payload, ensure_ascii=False, sort_keys=True), quote,
                                  span[0] if span else None, span[1] if span else None, status,
                                  "not_reviewed" if span else "rejected", job_id, call_id, now()))
                if span:
                    admitted += 1
                    admitted_ids.append(evidence_id)
                else:
                    rejected += 1
                    _insert_review(self.db, paper_id, ReviewDraft(
                        target_kind="evidence", target_id=evidence_id, verdict="rejected",
                        findings=(Finding(code="quote_missing",
                            message="The supplied quote is absent or ambiguous in the assigned section."),)),
                        "rule-source-fidelity/v1")
        self.db.execute("UPDATE sections SET atomized=1 WHERE section_id=?", (section["section_id"],))
        self.db.conn.commit()
        self.db.event(paper_id, "atomize_completed", section["section_id"],
                      {"admitted": admitted, "rejected": rejected})
        return {"admitted": admitted, "rejected": rejected, "evidence_ids": admitted_ids,
                **({"evidence_target": evidence_target} if evidence_target is not None else {})}


def _legacy_relation_draft(db, paper_id, packet):
    """Carry one rejected v1 draft only through its explicit engineering successor."""
    from ..execution.context import current_context
    from ..execution.operations import OperationService
    from ..execution.service import RuntimeService
    from ..execution.store import canonical, digest, has_table, row, rows
    from ..execution.output_contract import _errors
    from ..execution.output_catalog import contract_for_call
    if not has_table(db.conn, "execution_operations"):
        return None
    context = current_context(db.conn) or {}
    runtime = RuntimeService(db.conn)
    current = runtime.get_execution(context.get("execution_id"))
    predecessor = (current or {}).get("config", {}).get("engineering_predecessor_execution_id")
    candidates = []
    operations = OperationService(db.conn)
    for saved in rows(db.conn, "SELECT o.operation_id FROM execution_operations o "
            "JOIN jobs j ON j.job_id=o.job_id WHERE j.paper_id=? ORDER BY o.created_at", (paper_id,)):
        if _operation_kind(db.conn, saved["operation_id"]) != "link":
            continue
        original = operations.get(saved["operation_id"])
        contract = original["request"].get("output_contract") or {}
        if contract.get("role") != "link" or contract.get("version") != "structured-output/v1":
            continue
        if original["transport_status"] in {"dispatching", "outcome_unknown", "not_sent"} or original["billing_status"] != "settled":
            raise FrameworkError("source_relation_original_pending", "Recover the original source operation before a new relation draft")
        failure = None
        if has_table(db.conn, "execution_processing"):
            failure = row(db.conn, "SELECT 1 FROM execution_processing WHERE operation_id=? AND status='invalid' "
                          "AND processor_version='output-semantic/link/v1'", (original["operation_id"],))
        if not failure and has_table(db.conn, "execution_commands"):
            failure = row(db.conn, "SELECT 1 FROM execution_commands WHERE kind='operation_processing' "
                          "AND json_extract(result_json,'$.operation_id')=? AND json_extract(result_json,'$.status')='invalid' "
                          "AND json_extract(result_json,'$.processor_version')='output-semantic/link/v1'", (original["operation_id"],))
        if failure:
            candidates.append(original)
    if not candidates:
        return None
    eligible = [op for op in candidates if op["execution_id"] == predecessor]
    if len(eligible) != 1:
        raise FrameworkError("source_relation_repair_authority_required", "A source draft needs its exact failed engineering predecessor")
    original = eligible[0]
    previous = runtime.get_execution(predecessor)
    if not previous or previous["status"] != "failed" or previous["desired_control"] != "run":
        raise FrameworkError("source_relation_repair_authority_required", "The original engineering execution must be inactive and failed")
    expected_input = {key: packet[key] for key in ("atoms", "statements")}
    original_input = json.loads(original["request"]["user"])
    if (original["request"]["system"] != LINKER_SYSTEM or original_input != expected_input or
            row(db.conn, "SELECT 1 FROM relations WHERE call_id=? LIMIT 1", (original["operation_id"],))):
        raise FrameworkError("source_relation_repair_binding_changed", "Original paper inputs must match completely and have no published relations")
    captured = operations.captured_response(original["operation_id"])
    if captured["finish_reason"] != "stop":
        raise FrameworkError("source_relation_original_pending", "A complete captured original response is required")
    proof = operations.saved_result(original["operation_id"])
    errors = _errors(proof["result"], contract_for_call("link", canonical(packet)))
    if not errors or any(error.validator != "enum" or list(error.path)[-1:] not in (["atom_id"], ["statement_id"]) for error in errors):
        raise FrameworkError("source_relation_repair_ineligible", "Only typed endpoint mistakes in the unpublished old source draft can be corrected")
    return {"protocol": "source-relation-repair/v1", "origin_operation_id": original["operation_id"],
            "origin_execution_id": predecessor, "origin_request_hash": original["request_hash"],
            "origin_raw_id": proof["raw_id"], "origin_raw_hash": proof["raw_hash"],
            "original_input_sha256": digest(expected_input), "paper_id": paper_id,
            "untrusted_previous_draft": proof["result"], "scientific_acceptance": False}


def source_relation_repair_status(conn, operation_id):
    """Read-only new-task authority/completion; the old failed receipt stays failed."""
    from types import SimpleNamespace
    from ..execution.context import current_context
    from ..execution.operations import OperationService
    from ..execution.service import RuntimeService
    from ..execution.store import canonical, digest, row, rows
    from ..execution.correction import consumed_output_receipt
    from ..execution.output_catalog import SOURCE_RELATION_PROTOCOL, contract_for_call
    operations = OperationService(conn)
    original = operations.get(operation_id)
    if not original:
        return None
    frozen = original["request"].get("output_contract") or {}
    job = row(conn, "SELECT * FROM jobs WHERE job_id=?", (original["job_id"],))
    if not job or job["kind"] != "link" or frozen.get("role") != "link" or frozen.get("version") != "structured-output/v1":
        return None
    if original["billing_status"] != "settled" or not original.get("raw"):
        return None
    try:
        if operations.captured_response(operation_id)["finish_reason"] != "stop":
            return None
        old_input = json.loads(original["request"]["user"])
        proof = operations.saved_result(operation_id)
        expected = {"protocol": "source-relation-repair/v1", "origin_operation_id": operation_id,
                    "origin_execution_id": original["execution_id"], "origin_request_hash": original["request_hash"],
                    "origin_raw_id": proof["raw_id"], "origin_raw_hash": proof["raw_hash"],
                    "original_input_sha256": digest(old_input), "paper_id": job["paper_id"],
                    "untrusted_previous_draft": proof["result"], "scientific_acceptance": False}
        # A newer source consumer can resolve this technical wait without
        # rewriting the original v1 output or calling it a valid interpretation.
        candidates = [
            c for c in rows(conn, "SELECT o.operation_id,j.job_id,j.status,j.result FROM execution_operations o "
                "JOIN jobs j ON j.job_id=o.job_id "
                "WHERE j.paper_id=? AND instr(o.request_json,?)>0 ORDER BY o.created_at",
                (job["paper_id"], operation_id))
            if _operation_kind(conn, c["operation_id"]) == "link"
        ]
        for candidate in candidates:
            if candidate["status"] not in {"done", "partial"}:
                continue
            newer = operations.get(candidate["operation_id"])
            task = json.loads(newer["request"]["user"])
            execution = RuntimeService(conn).get_execution(newer["execution_id"])
            if (task.get("protocol") != SOURCE_RELATION_PROTOCOL or task.get("source_repair") != expected
                    or {key: task.get(key) for key in ("atoms", "statements")} != old_input
                    or newer["request"]["system"] != LINKER_SYSTEM
                    or newer["billing_status"] != "settled" or not execution
                    or execution["config"].get("engineering_predecessor_execution_id") != original["execution_id"]
                    or newer["request"].get("output_contract") != contract_for_call("link", newer["request"]["user"]).model_dump(mode="json", by_alias=True)):
                continue
            receipt = consumed_output_receipt(conn, newer["operation_id"], job_id=candidate["job_id"])
            draft = LinkerOutput.model_validate(receipt["result"])
            unique = {}
            for item in draft.relations:
                unique.setdefault((item.atom_id, item.statement_id, item.relation), item.model_dump(mode="json"))
            published = rows(conn, "SELECT atom_id,statement_id,relation,reason,conditions FROM relations WHERE call_id=?",
                             (newer["operation_id"],))
            for item in published:
                item["conditions"] = json.loads(item["conditions"])
            result = json.loads(candidate["result"] or "{}")
            if (result.get("links") != len(unique) or len(published) != len(unique)
                    or {canonical(x) for x in published} != {canonical(x) for x in unique.values()}):
                continue
            return {"status": "resolved_by_new_task", "protocol": expected["protocol"],
                    "origin_operation_id": operation_id, "new_operation_id": newer["operation_id"],
                    "new_job_id": candidate["job_id"], "consumer_result_sha256": digest(result),
                    "original_failure_preserved": True, "scientific_acceptance": False}
        context = current_context(conn) or {}
        current = RuntimeService(conn).get_execution(context.get("execution_id"))
        if not current or current["command"].get("kind") != "policy":
            return None
        evidence = rows(conn, "SELECT evidence_id,kind,claim,quote FROM evidence WHERE paper_id=? AND status='admitted' ORDER BY rowid",
                        (job["paper_id"],))
        packet = {"protocol": SOURCE_RELATION_PROTOCOL, "paper_id": job["paper_id"],
                  "atoms": [{key: x[key] for key in ("evidence_id", "claim", "quote")} for x in evidence if x["kind"] == "atom"],
                  "statements": [{key: x[key] for key in ("evidence_id", "claim", "quote")} for x in evidence if x["kind"] == "statement"]}
        allowed = _legacy_relation_draft(SimpleNamespace(conn=conn), job["paper_id"], packet)
        if allowed is None or allowed["origin_operation_id"] != operation_id:
            return None
        return {"status": "source_repair_available", "protocol": allowed["protocol"],
                "origin_operation_id": operation_id, "engineering_execution_id": current["execution_id"],
                "original_input_sha256": allowed["original_input_sha256"],
                "original_failure_preserved": True, "scientific_acceptance": False}
    except (FrameworkError, ValueError, TypeError, KeyError):
        return None


class Linker:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def run(self, paper_id: str, job_id: str) -> dict:
        rows = self.db.fetchall("SELECT evidence_id,kind,claim,quote FROM evidence "
                                "WHERE paper_id=? AND status='admitted' ORDER BY rowid", (paper_id,))
        atoms = [dict(r) for r in rows if r["kind"] == "atom"]
        statements = [dict(r) for r in rows if r["kind"] == "statement"]
        if not atoms or not statements:
            self.db.event(paper_id, "link_skipped", None, {"atoms": len(atoms), "statements": len(statements)})
            return {"links": 0, "reason": "needs at least one admitted atom and statement"}
        from ..execution.output_catalog import SOURCE_RELATION_PROTOCOL
        from ..execution.correction import complete_validated
        packet = {"protocol": SOURCE_RELATION_PROTOCOL, "paper_id": paper_id,
                  "atoms": [{"evidence_id": a["evidence_id"], "claim": a["claim"], "quote": a["quote"]} for a in atoms],
                  "statements": [{"evidence_id": s["evidence_id"], "claim": s["claim"], "quote": s["quote"]} for s in statements]}
        if getattr(self.client, "profile", None) is not None:
            original = _legacy_relation_draft(self.db, paper_id, packet)
            if original is not None:
                packet["source_repair"] = original
        prompt = json.dumps(packet, ensure_ascii=False, sort_keys=True)
        output = complete_validated(self.client, LINKER_SYSTEM, prompt, job_id=job_id, kind="link",
                                    validator=LinkerOutput.model_validate)
        atom_ids = {a["evidence_id"] for a in atoms}
        statement_ids = {s["evidence_id"] for s in statements}
        require_live_contract(self.db, self.client,
            all(item.atom_id in atom_ids and item.statement_id in statement_ids for item in output.relations),
            "Linker references evidence outside its frozen input", "link/v1")
        count = 0
        seen = set()
        for item in output.relations[:5]:
            if item.atom_id not in atom_ids or item.statement_id not in statement_ids:
                self.db.event(paper_id, "link_rejected", None, {"reason": "endpoint outside admitted evidence"})
                continue
            key = (item.atom_id, item.statement_id, item.relation)
            if key in seen:
                continue
            seen.add(key)
            relation_id = "rel-" + _sha(json.dumps({
                "paper": paper_id, "atom": item.atom_id, "statement": item.statement_id,
                "relation": item.relation, "reason": item.reason}, sort_keys=True))[:24]
            call_id = getattr(self.client, "last_call_id", None)
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO relations(relation_id,paper_id,atom_id,statement_id,relation,reason,"
                             "conditions,status,review_status,job_id,call_id,created_at) "
                             "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (relation_id, paper_id, item.atom_id, item.statement_id, item.relation, item.reason,
                              json.dumps(list(item.conditions), ensure_ascii=False), "admitted", "not_reviewed",
                              job_id, call_id, now()))
            count += 1
            self.db.event(paper_id, "relation_recorded", relation_id, {"relation": item.relation})
        return {"links": count}


class RuleReviewer:
    """Source-fidelity gate: exact quotes and endpoint integrity, plus coverage gaps."""

    reviewer = "rule-source-fidelity/v1"

    def __init__(self, db: Database):
        self.db = db

    def run(self, paper_id: str) -> dict:
        reviews: list[ReviewDraft] = []
        evidence = self.db.fetchall("SELECT * FROM evidence WHERE paper_id=? ORDER BY rowid", (paper_id,))
        section_text = {r["section_id"]: r["text"] for r in
                        self.db.fetchall("SELECT section_id,text FROM sections WHERE paper_id=?", (paper_id,))}
        for row in evidence:
            span = _quote_span(section_text.get(row["section_id"], ""), row["quote"])
            problem = _quote_problem(row["quote"])
            if row["status"] == "rejected" or span is None or problem:
                self.db.execute("UPDATE evidence SET status='rejected', review_status='rejected' WHERE evidence_id=?",
                                (row["evidence_id"],))
                if problem:
                    code, message = "quote_not_support", f"Quote is not usable prose ({problem}); claim is not admitted as evidence."
                else:
                    code, message = "quote_missing", "Exact quote is absent from the assigned section; claim is not admitted as evidence."
                reviews.append(ReviewDraft(target_kind="evidence", target_id=row["evidence_id"], verdict="rejected",
                    findings=(Finding(code=code, message=message),)))
            else:
                self.db.execute("UPDATE evidence SET status='admitted', review_status='accepted_with_limits' "
                                "WHERE evidence_id=?", (row["evidence_id"],))
                reviews.append(ReviewDraft(target_kind="evidence", target_id=row["evidence_id"],
                    verdict="accepted_with_limits",
                    findings=(Finding(code="semantic_support_not_reviewed",
                        message="Quote is exact; whether it semantically supports the claim is deferred to an independent Critic."),)))
        atom_ids = {r["evidence_id"] for r in self.db.fetchall(
            "SELECT evidence_id FROM evidence WHERE paper_id=? AND kind='atom' AND status='admitted'", (paper_id,))}
        statement_ids = {r["evidence_id"] for r in self.db.fetchall(
            "SELECT evidence_id FROM evidence WHERE paper_id=? AND kind='statement' AND status='admitted'", (paper_id,))}
        for row in self.db.fetchall("SELECT * FROM relations WHERE paper_id=? ORDER BY rowid", (paper_id,)):
            valid = row["atom_id"] in atom_ids and row["statement_id"] in statement_ids
            verdict = "accepted_with_limits" if valid else "rejected"
            self.db.execute("UPDATE relations SET status=?, review_status=? WHERE relation_id=?",
                            ("admitted" if valid else "rejected", verdict, row["relation_id"]))
            reviews.append(ReviewDraft(target_kind="relation", target_id=row["relation_id"], verdict=verdict,
                findings=(Finding(code="relation_semantics_not_reviewed",
                    message="Endpoints exist; the scientific relation is deferred to an independent Critic."),)
                if valid else (Finding(code="endpoint_missing",
                    message="Relation endpoint is not an admitted atom/statement."),)))
        # Coverage is a soft gate: missing selected sections are findings, not rejection of sound evidence.
        selected = self.db.fetchall("SELECT section_id,title FROM sections WHERE paper_id=? AND selected=1 ORDER BY ordinal",
                                    (paper_id,))
        covered = {r["section_id"] for r in self.db.fetchall(
            "SELECT DISTINCT section_id FROM evidence WHERE paper_id=? AND status='admitted'", (paper_id,))}
        missing = [{"section_id": r["section_id"], "title": r["title"]} for r in selected if r["section_id"] not in covered]
        if missing:
            reviews.append(ReviewDraft(target_kind="paper", target_id=paper_id, verdict="accepted_with_limits",
                findings=tuple(Finding(code="coverage_gap",
                    message="No admitted evidence from selected section: " + item["title"]) for item in missing)))
        for draft in reviews:
            _insert_review(self.db, paper_id, draft, self.reviewer)
        self.db.conn.commit()
        self.db.event(paper_id, "review_completed", paper_id,
                      {"evidence": len(evidence), "coverage_gaps": len(missing)})
        return {"reviews": len(reviews), "coverage_gaps": len(missing)}


def write_evidence_map(db: Database, workspace: Path, paper_id: str) -> dict:
    paper = db.fetchone("SELECT * FROM papers WHERE paper_id=?", (paper_id,))
    if paper is None:
        raise FrameworkError("paper_missing", "No ingested paper")
    evidence = db.fetchall("SELECT e.*, s.title AS section_title FROM evidence e JOIN sections s USING(section_id) "
                           "WHERE e.paper_id=? ORDER BY e.rowid", (paper_id,))
    relations = db.fetchall("SELECT r.*, a.claim AS atom_claim, s.claim AS statement_claim "
                            "FROM relations r JOIN evidence a ON a.evidence_id=r.atom_id "
                            "JOIN evidence s ON s.evidence_id=r.statement_id WHERE r.paper_id=? ORDER BY r.rowid",
                            (paper_id,))
    if has_table(db.conn, "reviews"):
        reviews = db.fetchall("SELECT * FROM reviews WHERE paper_id=? ORDER BY rowid", (paper_id,))
    else:
        reviews = []
        for ev in db.fetchall("SELECT reference,payload,created_at FROM events WHERE paper_id=? AND kind='review_recorded' ORDER BY rowid", (paper_id,)):
            payload = json.loads(ev["payload"] or "{}")
            raw_findings = payload.get("findings") or []
            norm_findings = [
                f if isinstance(f, dict) else {"code": str(f), "message": str(f)}
                for f in raw_findings
            ]
            reviews.append({
                "review_id": payload.get("review_id") or ev["reference"],
                "paper_id": paper_id,
                "target_kind": payload.get("target_kind"),
                "target_id": payload.get("target_id") or ev["reference"],
                "target_sha256": payload.get("target_sha256"),
                "verdict": payload.get("verdict"),
                "findings": json.dumps(norm_findings, ensure_ascii=False),
                "reviewer": payload.get("reviewer") or "rule-source-fidelity/v1",
                "created_at": ev["created_at"],
            })
    sections = db.fetchall("SELECT * FROM sections WHERE paper_id=? ORDER BY ordinal", (paper_id,))
    lines = [
        f"# Evidence Map: {paper['title']}",
        "",
        f"- paper_id: `{paper['paper_id']}`",
        f"- raw_sha256: `{paper['raw_sha256']}`",
        f"- sections: {len(sections)} (selected: {sum(1 for s in sections if s['selected'])})",
        f"- evidence: {len(evidence)} (admitted: {sum(1 for e in evidence if e['status'] == 'admitted')})",
        f"- relations: {len(relations)}",
        f"- reviews: {len(reviews)}",
        "",
        "> Review boundary: `rule-source-fidelity/v1` checks exact quotes, endpoint integrity and coverage gaps.",
        "> It is not an independent scientific review; scientific acceptance is P1b/P2 work.",
        "",
        "## Evidence",
        "",
        "| id | kind | section | claim | conditions | limitations | quote | status | review |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in evidence:
        quote = " ".join(row["quote"].split())
        payload = json.loads(row["payload"])
        conditions = "; ".join(payload.get("conditions", ()))
        limitations = "; ".join(payload.get("limitations", ()))
        lines.append(f"| `{row['evidence_id']}` | {row['kind']} | {row['section_title']} | "
                     f"{row['claim'].replace('|', '/')} | {conditions.replace('|', '/')} | "
                     f"{limitations.replace('|', '/')} | {quote.replace('|', '/')[:300]} | "
                     f"{row['status']} | {row['review_status']} |")
    lines += ["", "## Relations", "", "| id | atom | statement | relation | reason | status | review |",
              "|---|---|---|---|---|---|---|"]
    for row in relations:
        lines.append(f"| `{row['relation_id']}` | {row['atom_claim'][:80]} | {row['statement_claim'][:80]} | "
                     f"{row['relation']} | {row['reason'][:200]} | {row['status']} | {row['review_status']} |")
    lines += ["", "## Sections and coverage", "", "| section | selected | admitted evidence | review status |",
              "|---|---|---|---|"]
    by_section = {}
    for row in evidence:
        by_section.setdefault(row["section_id"], []).append(row)
    for row in sections:
        own = by_section.get(row["section_id"], [])
        admitted = sum(1 for item in own if item["status"] == "admitted")
        statuses = sorted({item["review_status"] for item in own}) or ["no evidence"]
        lines.append(f"| {row['title'][:100]} | {bool(row['selected'])} | {admitted} | {', '.join(statuses)} |")
    coverage = [r for r in reviews if r["target_kind"] == "paper"]
    if coverage:
        lines += ["", "## Coverage findings", ""]
        for row in coverage:
            for finding in json.loads(row["findings"]):
                lines.append(f"- `{finding['code']}`: {finding['message']}")
    defects = [e for e in evidence if e["status"] == "rejected"]
    if defects:
        lines += ["", "## Rejected evidence", ""]
        for row in defects:
            lines.append(f"- `{row['evidence_id']}`: {row['claim'][:160]}")
    findings = []
    for row in reviews:
        for finding in json.loads(row["findings"]):
            findings.append(f"- `{finding['code']}` on `{row['target_kind']}:{row['target_id']}`: {finding['message']}")
    if findings:
        lines += ["", "## Review findings", ""] + findings
    map_path = Path(workspace) / "evidence_map.md"
    map_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = {
        "paper_id": paper_id, "title": paper["title"], "raw_sha256": paper["raw_sha256"],
        "sections": len(sections), "selected_sections": sum(1 for s in sections if s["selected"]),
        "evidence": len(evidence), "admitted": sum(1 for e in evidence if e["status"] == "admitted"),
        "rejected": sum(1 for e in evidence if e["status"] == "rejected"),
        "relations": len(relations),
        "reviews": len(reviews),
        "reviewer": "rule-source-fidelity/v1",
        "scientific_review": False,
        "map_path": str(map_path.name),
    }
    (Path(workspace) / "evidence_map.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    db.meta_set("map_written:" + paper_id, "1")
    db.event(paper_id, "evidence_map_written", paper_id, summary)
    return summary


def verify_evidence_entailment(
    db: Database,
    paper_id: str,
    *,
    verifier_client,
    extractor_family: str = "",
    job_id: str | None = None,
) -> dict:
    """Stage 2b hook: run cross-family EntailmentVerifier over admitted paper evidence."""
    from .entailment import EntailmentVerifier

    rows = db.fetchall(
        "SELECT e.evidence_id, e.paper_id, e.section_id, e.kind, e.claim, e.payload, e.quote, "
        "p.title AS paper_title, s.title AS section_title, s.text AS section_text "
        "FROM evidence e "
        "LEFT JOIN papers p ON p.paper_id = e.paper_id "
        "LEFT JOIN sections s ON s.section_id = e.section_id "
        "WHERE e.paper_id=? AND e.status='admitted' ORDER BY e.rowid",
        (paper_id,),
    )
    items = [dict(r) for r in rows]
    return EntailmentVerifier().verify_batch(
        db.conn,
        items,
        verifier_client=verifier_client,
        extractor_family=extractor_family,
        job_id=job_id,
    )
