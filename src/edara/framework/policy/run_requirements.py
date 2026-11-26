"""Read-only completion proofs over existing Policy/R2/search records.

Adapt the archived research_progress proof-of-original-work boundary. This module
has no schema, ledger, acceptance vote or state mutation of its own. Metadata
search completion is a user workflow requirement, not scientific qualification.
"""
from __future__ import annotations

from ..execution.read_scope import memoized_read

import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from ..domain.contracts import Contract, FrameworkError
from ..execution.store import canonical, digest, has_table, row, rows
from ..p1b.models import WorkItem
from ..research.service import ResearchService


class SearchDisposition(Contract):
    search_job_id: str = Field(min_length=1)
    outcome: Literal["sources_selected", "no_useful_sources", "no_hits"]
    reason: str = Field(min_length=3)
    source_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def sources(self):
        if len(set(self.source_ids)) != len(self.source_ids):
            raise ValueError("Disposition source references must be distinct")
        if self.outcome == "sources_selected" and not self.source_ids:
            raise ValueError("Selecting sources requires exact returned source references")
        if self.outcome == "no_hits" and self.source_ids:
            raise ValueError("A zero-hit response cannot name selected sources")
        return self


def _json(value, default=None):
    return json.loads(value) if value else default


def _all(conn, table):
    return rows(conn, f"SELECT * FROM {table} ORDER BY rowid") if has_table(conn, table) else []


def _completion_records(conn, contract, mandate, *, disposition_mandates=(), topic_only=False, mandate_contracts=None):
    """Keep ancestry metadata, loading large bodies only for this proof's roles.

    Old schemas remain readable. Actual acceptance still uses _decision/_query/
    _disposition_proof below, including their original request and receipt checks.
    """
    bindings = mandate_contracts or {}

    def matches(decision):
        identity = decision.get('mandate_version')
        return identity in {mandate, *disposition_mandates} and decision.get('contract_version') == bindings.get(identity, contract)

    def project(table, fields):
        if not has_table(conn, table):
            return []
        available = {item[1] for item in conn.execute(f"PRAGMA table_info({table})")}
        columns = [field for field in fields if field in available]
        return rows(conn, f"SELECT {','.join(columns)} FROM {table} ORDER BY rowid")

    jobs = {j["job_id"]: j for j in project("jobs", (
        "job_id", "parent_job_id", "execution_id", "kind", "phase", "status", "error"))}
    headers = project("policy_steps", (
        "step_id", "policy_run_id", "action", "status", "decision_job_id", "action_job_id",
        "decision_json"))
    steps = {}
    for step in headers:
        if step.get("action") not in {"seek_evidence", "conclude"}:
            continue
        try:
            decision = _json(step.get("decision_json"), {})
        except (TypeError, ValueError):
            continue
        if not matches(decision):
            continue
        # Targeted exploration cannot discharge the Topic search obligation.
        # Exclude it before loading and proving its large paid selection.
        parameters = decision.get("parameters")
        if (topic_only and step["action"] == "seek_evidence" and isinstance(parameters, dict)
                and parameters.get("evidence_target")):
            continue
        steps[step["step_id"]] = step
    if steps:
        available = {item[1] for item in conn.execute("PRAGMA table_info(policy_steps)")}
        columns = [field for field in ("step_id", "offer_json", "selection_json") if field in available]
        identities = list(steps)
        for offset in range(0, len(identities), 400):
            batch = identities[offset:offset + 400]
            for body in rows(conn, "SELECT " + ','.join(columns) + " FROM policy_steps WHERE step_id IN (" +
                             ','.join('?' for _ in batch) + ")", tuple(batch)):
                steps[body['step_id']].update(body)
    runs = {r["policy_run_id"]: r for r in project("policy_runs", ("policy_run_id", "mode", "execution_id"))}
    # Keep the ancestry directory, but fetch bodies only under matching actions.
    # A targeted/foreign search cannot discharge this requirement. Reused query
    # originals are loaded below by their recorded identity, then still verified.
    roots = {s['action_job_id']: jobs[s['action_job_id']] for s in steps.values() if s.get('action_job_id') in jobs}
    def _under_any_root(job):
        seen, chain, cur = set(), [], job
        while cur and cur["job_id"] not in seen:
            chain.append(cur)
            seen.add(cur["job_id"])
            if cur["job_id"] in roots:
                root_exec = cur.get("execution_id")
                if all(item.get("execution_id") == root_exec for item in chain[1:]):
                    return True
            cur = jobs.get(cur.get("parent_job_id"))
        return False
    needed = {identity for identity, job in jobs.items()
              if (job.get('kind') == 'scout_query' or
                  job.get('kind') == 'policy_conclude' and job.get('phase') == 'policy_actions')
              and _under_any_root(job)}
    for step in steps.values():
        if step.get("action") not in {"seek_evidence", "conclude"}:
            continue
        try:
            decision = _json(step.get("decision_json"), {})
        except (TypeError, ValueError):
            continue
        if matches(decision):
            needed.update(identity for identity in (step.get("decision_job_id"), step.get("action_job_id")) if identity in jobs)
    loaded = set()
    while needed - loaded:
        identities = sorted(needed - loaded)
        loaded.update(identities)
        for offset in range(0, len(identities), 400):
            batch = identities[offset:offset + 400]
            for body in rows(conn, "SELECT job_id,payload,result FROM jobs WHERE job_id IN (" + ",".join("?" for _ in batch) + ")", tuple(batch)):
                job = jobs[body['job_id']]
                job.update(body)
                if job.get('kind') == 'scout_query':
                    try:
                        original = _json(body.get('result'), {}).get('reused_from')
                    except (ValueError, TypeError, AttributeError):
                        continue  # The existing query verifier rejects malformed results.
                    if isinstance(original, str) and original in jobs:
                        needed.add(original)
    return jobs, steps, runs


def _live_source(source):
    if not isinstance(source, dict):
        return False
    provider = source.get("provider")
    if provider == "edara.framework.scout.sources.MultiSearchClient":
        return bool(source.get("sources")) and all(_live_source(item) for item in source["sources"])
    return provider in {"edara.framework.p1b.search.ArxivSearchClient",
                        "edara.framework.scout.sources.OpenAlexClient", "edara.framework.scout.sources.CrossrefClient",
                        "edara.framework.scout.sources.SemanticScholarClient"}


def _receipt_verified(receipts, source=None):
    return any(r.get("status_code") == 200 and r.get("parse_status") in {"valid_atom", "valid_metadata"} and
               isinstance(r.get("response_sha256"), str) and len(r["response_sha256"]) == 64 and
               all(ch in "0123456789abcdef" for ch in r["response_sha256"]) and
               type(r.get("response_bytes")) is int and r["response_bytes"] > 0 and
               r.get("source") not in {None, "fake", "fixture"} and (source is None or r["source"] == source)
               for r in receipts)


def _source_name(descriptor):
    return "arxiv" if descriptor.get("provider") == "edara.framework.p1b.search.ArxivSearchClient" else descriptor.get("source")


def _source_results(result, inputs, works, mode, status):
    """A partial result is useful only to the extent of its verified successful sources."""
    configured = (inputs.get("source") or {}).get("sources")
    parts = result.get("source_results")
    if not configured or not isinstance(parts, list) or len(parts) != len(configured):
        raise ValueError("search_source_results_missing")
    collected, succeeded, failed, receipts = [], 0, 0, []
    for descriptor, part in zip(configured, parts):
        if not isinstance(part, dict) or part.get("provider") != descriptor.get("provider") or part.get("source") != _source_name(descriptor):
            raise ValueError("search_source_identity_invalid")
        returned = [WorkItem.model_validate(item).model_dump(mode="json") for item in part.get("works", [])]
        receipts.extend(part.get("transport_receipts", []))
        if part.get("status") == "done":
            if ("works" not in part or part.get("error_code") or
                    (mode == "live" and (not _live_source(descriptor) or
                        not _receipt_verified(part.get("transport_receipts", []), part["source"]) or
                        any(w["source"] != part["source"] for w in returned)))):
                raise ValueError("search_source_response_unverified")
            collected.extend(returned)
            succeeded += 1
        elif part.get("status") in {"failed", "unavailable"} and not returned and part.get("error_code"):
            failed += 1
        else:
            raise ValueError("search_source_status_invalid")
    if (not succeeded or works != collected or canonical(receipts) != canonical(result.get("transport_receipts", [])) or
            bool(failed) != bool(result.get("errors")) or (status == "partial") != bool(failed)):
        raise ValueError("search_successful_sources_not_bound")


def _under(job, ancestor, jobs):
    seen = set()
    while job and job["job_id"] not in seen:
        if job["job_id"] == ancestor["job_id"]:
            return True
        seen.add(job["job_id"])
        job = jobs.get(job.get("parent_job_id"))
        if job and job.get("execution_id") != ancestor.get("execution_id"):
            return False
    return False


def _decision(conn, step, jobs, runs, contract, mandate, mode, *, full_verify=False):
    value = _json(step.get("decision_json"), {})
    run = runs.get(step.get("policy_run_id"))
    decision_job = jobs.get(step.get("decision_job_id"))
    action_job = jobs.get(step.get("action_job_id"))
    if (not run or run.get("mode") != mode or not run.get("execution_id") or not decision_job or
            decision_job.get("status") != "done" or not action_job or
            action_job.get("phase") != "policy_dispatch" or value.get("action") != step.get("action") or
            any(j.get("execution_id") != run["execution_id"] for j in (decision_job, action_job)) or
            value.get("contract_version") != contract or value.get("mandate_version") != mandate or
            _json(decision_job.get("result")) != value or
            _json(action_job.get("payload"), {}).get("decision") != value):
        return None
    origin = _json(decision_job.get("payload"), {})
    if origin.get("step_id") != step["step_id"] or origin.get("policy_run_id") != run["policy_run_id"]:
        return None
    if mode == "live":
        from ..execution.correction import consumed_output_receipt
        from .offers import PolicyOffer, offer_to_decision
        from .selection_packet import verify_selected_packet
        offer, selection = _json(step.get("offer_json")), _json(step.get("selection_json"))
        if not offer or not selection or offer_to_decision(offer, selection).model_dump(mode="json") != value:
            return None
        saved_offer = PolicyOffer.model_validate(offer)
        verified = False
        if has_table(conn, "calls") and has_table(conn, "execution_operations"):
            consumer, consumers = "c.job_id=?", (decision_job["job_id"],)
            if has_table(conn, "execution_continuations"):
                consumer += " OR EXISTS (SELECT 1 FROM execution_continuations x WHERE x.operation_id=c.call_id AND x.job_id=?)"
                consumers += (decision_job["job_id"],)
            selection_sha256 = digest(selection)
            offer_sha256 = digest(offer)
            has_cmd_table = has_table(conn, "execution_commands")
            for call in rows(conn, "SELECT c.call_id FROM calls c WHERE c.provider='live' AND c.kind='policy_selection' "
                    "AND (" + consumer + ")", consumers):
                try:
                    operation = row(conn, "SELECT * FROM execution_operations WHERE operation_id=?", (call["call_id"],))
                    if not operation:
                        continue
                    if not full_verify:
                        expected_receipt = digest([call["call_id"], operation["request_hash"], selection_sha256])
                        fast_sha = operation.get("verified_receipt_sha256")
                        fast_offer_sha = None
                        if fast_sha is None and has_cmd_table:
                            cmd = row(conn, "SELECT request_hash,result_json FROM execution_commands WHERE idempotency_key=? AND kind='operation_verified_receipt'",
                                      (f"verified-receipt:{call['call_id']}",))
                            if cmd and cmd["request_hash"] == operation["request_hash"]:
                                cmd_data = _json(cmd["result_json"], {})
                                if cmd_data.get("operation_id") == call["call_id"]:
                                    fast_sha = cmd_data.get("verified_receipt_sha256")
                                    fast_offer_sha = cmd_data.get("offer_sha256")
                        if fast_sha == expected_receipt and fast_offer_sha is not None and fast_offer_sha == offer_sha256:
                            verified = True
                            break
                    request = _json(operation["request_json"], {})
                    # The model receives a versioned projection, while the job
                    # retains its complete original observation. Validate the
                    # whole packet through that same projection contract.
                    verify_selected_packet(request, saved_offer, origin["observation"], origin.get("repair_error"))
                    saved = consumed_output_receipt(conn, call["call_id"], job_id=decision_job["job_id"])
                    verified |= saved["result"] == selection
                except (FrameworkError, ValueError, TypeError, KeyError):
                    continue
        if not verified:
            return None
    return value


def _query(query, jobs, mode):
    """Follow same-workspace cached responses without treating a failed attempt as done."""
    from ..scout.runner import _dedupe_key
    current, seen = query, set()
    requested = _json(query.get("payload"), {})
    while current and current["job_id"] not in seen:
        seen.add(current["job_id"])
        payload, result = _json(current.get("payload"), {}), _json(current.get("result"), {})
        inputs = payload.get("search_input") or {}
        if (current.get("kind") != "scout_query" or current.get("phase") != "scout" or current.get("status") not in {"done", "partial"} or
                current.get("error") or inputs.get("mode") != mode or not isinstance(result.get("works"), list) or
                payload.get("query_key") != hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode()).hexdigest() or
                inputs != requested.get("search_input") or payload.get("query_key") != requested.get("query_key")):
            raise ValueError("query_response_unverified")
        works = [WorkItem.model_validate(item).model_dump(mode="json") for item in result["works"]]
        from ..p1a.ingest import scoped_source_key
        def hit_identity(value):
            return 'sh-' + hashlib.sha256(scoped_source_key(value,inputs.get('processing_scope')).encode()).hexdigest()[:20]
        if inputs.get('evidence_target'):
            from collections import Counter
            from ..scout.runner import source_identity
            target = inputs['evidence_target']
            if result.get('evidence_target') != target:
                raise ValueError('query_atom_target_invalid')
            remaining = Counter(canonical(w) for w in works)
            for work in [*result.get('deferred_works', []), *result.get('duplicate_works', [])]:
                key = canonical(WorkItem.model_validate(work).model_dump(mode='json'))
                if not remaining[key]:
                    raise ValueError('query_atom_partition_invalid')
                remaining[key] -= 1
            selected = [json.loads(k) for k, count in remaining.items() for _ in range(count)]
            identities = [source_identity(WorkItem.model_validate(w)) for w in selected]
            ids = [hit_identity(identity) for identity in identities]
            if (len(set(ids)) != len(ids) or result.get('selected_count') != len(ids)
                    or len(ids) > min(inputs['max_results'], target['limits']['max_candidates'], target['limits']['max_results_per_query'])):
                raise ValueError('query_atom_partition_invalid')
            # Selection is ranked by the same source identity and target relevance as Scout.
            from ..scout.runner import relevance
            relevance_object = ' '.join(str(target[k]) for k in ('proposition','mechanism','conditions','measurement','requested_need'))
            selected.sort(key=lambda w: (-relevance(relevance_object, w['title'], w['abstract']), source_identity(WorkItem.model_validate(w))))
            ids = [hit_identity(source_identity(WorkItem.model_validate(w))) for w in selected]
        else:
            ids = [hit_identity(_dedupe_key(w["source"], w["external_id"], w["title"])) for w in works]
        if result.get("hit_ids") != ids:
            raise ValueError("query_hit_binding_invalid")
        multiple = (inputs.get("source") or {}).get("provider") == "edara.framework.scout.sources.MultiSearchClient"
        if multiple:
            _source_results(result, inputs, works, mode, current["status"])
        elif current["status"] != "done" or result.get("errors"):
            raise ValueError("query_response_unverified")
        if mode == "live":
            receipts = result.get("transport_receipts", [])
            if (inputs.get("transport_protocol") != "search-http-receipt/v1" or
                    not _live_source(inputs.get("source")) or
                    not _receipt_verified(receipts, None if multiple else _source_name(inputs["source"])) or
                    any(w["source"] in {"fake", "fixture"} for w in works)):
                raise ValueError("live_search_receipt_missing")
        reused = result.get("reused_from")
        if reused:
            original = jobs.get(reused)
            if not original or _json(original.get("result"), {}).get("works") != result["works"]:
                raise ValueError("search_reuse_unbound")
            current = original
            continue
        return {"job_id": query["job_id"], "original_search_job_id": current["job_id"],
                "query_key": requested["query_key"], "query": inputs["query"], "source": inputs["source"], "mode": mode,
                "hit_ids": ids, "works": works, "response_hash": digest(result),
                "transport_receipts": result.get("transport_receipts", []), "fixture": mode == "fake",
                "partial": current["status"] == "partial", "source_results": result.get("source_results", []),
                "errors": result.get("errors", [])}
    raise ValueError("search_reuse_cycle")


def _disposition_proof(conn, child_id, dispositions, jobs, steps, runs, contract, mandate, mode, *, historical=False, full_verify=False):
    child = jobs.get(child_id)
    payload = _json((child or {}).get("payload"), {})
    step = steps.get(payload.get("step_id"))
    if not child or child.get("kind") != "policy_conclude" or child.get("phase") != "policy_actions" or not step:
        return False
    if historical and (step.get("status") not in {"done", "done_recovered"} or child.get("status") != "done"):
        return False
    decision = _decision(conn, step, jobs, runs, contract, mandate, mode, full_verify=full_verify)
    if not decision or decision.get("action") != "conclude" or payload.get("decision") != decision:
        return False
    if canonical(decision.get("parameters", {}).get("search_dispositions", [])) != canonical(dispositions):
        return False
    if child.get("parent_job_id") != step.get("action_job_id"):
        return False
    from ..research.policy import is_light
    if is_light(decision.get("review_policy_version")):
        return True  # Exact original decision and source bindings were checked above.
    from .requirements import verified_source
    try:
        # Publication is fenced by the caller. Both historical GET and current
        # verification must stay pure reads, even while control is changing.
        verified_source(conn, job_id=child_id, step_id=step["step_id"], readonly=True)
    except (FrameworkError, ValueError, TypeError, KeyError):
        return False
    return True


def _amended_search_parent(conn, cursor, records, round_id):
    """Verify a recorded local amendment; retain metadata work, not coverage.

    Contract constraints and stage obligations remain subject to fresh Review.
    The searches retain their original contracts and frozen source boundaries.
    Changed questions require explicit human discovery-only carryover authority.
    """
    change = cursor.get('contract_change') or {}
    current = next((r for r in records if r['mandate_version'] == cursor['mandate_version']), None)
    parent = next((r for r in records if current and r['mandate_version'] == current['previous_version']), None)
    if not round_id or not parent or not has_table(conn, 'events'):
        return None
    previous = _json(parent['data_json'], {})
    old_id, new_id = previous.get('topic_contract_version'), cursor.get('topic_contract_version')
    if (change != {'previous_contract_version':old_id, 'authorized_current_contract_version':new_id}
            or old_id == new_id or any(previous.get(k) != cursor.get(k) for k in
                ('round_id', 'require_supplementary_search', 'evidence_search_policy'))):
        return None
    event = row(conn, "SELECT payload FROM events WHERE paper_id='research' "
        "AND kind='research_contract_selected' AND reference=? "
        "AND json_extract(payload,'$.amendment_protocol')='round-contract-amendment/v1' ORDER BY rowid DESC LIMIT 1", (new_id,))
    proof = _json((event or {}).get('payload'), {})
    from ..execution.service import RuntimeService
    origin = RuntimeService(conn).get_execution(proof['execution_id']) if proof.get('execution_id') else None
    if (proof.get('previous') != old_id or proof.get('round_id') != round_id
            or proof.get('requires_new_bound_science') is not True
            or proof.get('scientific_acceptance') is not False or proof.get('budget_granted') is not False
            or not origin or origin['command'].get('kind') != 'research_contract'
            or origin['config'].get('mode') != 'local' or origin['config'].get('round_id') != round_id
            or origin['status'] != 'completed'):
        return None
    service = ResearchService(conn)
    try:
        old, new = service._contract(old_id), service._contract(new_id)
    except FrameworkError:
        return None
    if (not old or not new or any(digest(c['payload']) != c['content_hash'] for c in (old, new))):
        return None
    before, after = old['payload'], new['payload']
    old_questions = {q['rq_id']:q for q in before['questions']}
    new_questions = {q['rq_id']:q for q in after['questions']}
    if before['topic'] != after['topic'] or not after['scope_rq_ids']:
        return None
    unchanged = (set(after['scope_rq_ids']) <= set(before['scope_rq_ids'])
        and all(old_questions.get(k) == new_questions.get(k) for k in after['scope_rq_ids']))
    extra = {}
    if not unchanged:
        authority = origin['config'].get('topic_discovery_carryover') or {}
        if (set(authority) != {'protocol','response_id'} or authority.get('protocol') != 'amended-topic-discovery/v1'
                or not has_table(conn, 'policy_science_responses')):
            return None
        saved = row(conn, 'SELECT data_json FROM policy_science_responses WHERE response_id=?', (authority['response_id'],))
        answer = _json((saved or {}).get('data_json'), {})
        if (answer.get('round_id') != round_id or answer.get('expected_mandate_version') != parent['mandate_version']
                or answer.get('budget_granted') is not False
                or answer.get('answer', {}).get('scope_change_authorization', {}).get('changed_questions') is not True):
            return None
        extra = {'protocol':'amended-topic-discovery/v1', 'response_id':authority['response_id'],
                 'requires_current_scope_dispositions':True}
    return parent, {'protocol':'amended-topic-search-reuse/v1', 'previous_contract_version':old_id,
        'current_contract_version':new_id, 'amendment_execution_id':origin['execution_id'],
        'metadata_work_only':True, 'scientific_acceptance':False, 'query_allowance_reset':False, **extra}


@memoized_read
def completion(conn, mandate, *, mode=None, dispositions=(), job_id=None, full_verify=False):
    """Check a frozen user requirement using existing immutable work and audit facts."""
    supplied = dict(mandate or {})
    from .research_rounds import scope_id, active_id, execution_round
    round_id = scope_id(conn)
    records = [r for r in _all(conn, "policy_science_mandates")
               if _json(r["data_json"], {}).get("round_id") == round_id]
    actual = ({**_json(records[-1]["data_json"], {}), "mandate_version": records[-1]["mandate_version"]} if records else supplied)
    required = actual.get("require_supplementary_search", False) is True
    from ..research.policy import active_policy, is_light
    light = is_light(active_policy(conn))
    result = {"required": required, "search_completed": False, "completed": not required,
              "status": "pending" if required else "not_required", "blocking_reasons": [], "searches": [], "accepted_dispositions": []}
    if light:
        result["disposition_authority"] = "policy_with_program_verification"
    if not required:
        return result
    identity = supplied.get("mandate_version") or supplied.get("version_id")
    contract = ResearchService(conn).current_contract()
    if (not records or identity != actual.get("mandate_version") or not contract or
            actual.get("topic_contract_version") != contract["version_id"]):
        result["blocking_reasons"] = ["run_requirement_mandate_stale"]
        return result
    cursor, reused = actual, set()
    disposition_mandates = {identity}
    mandate_contracts = {}
    # Follow each exact receipted edge in historical order. Human, program
    # and policy handoffs can alternate; category order is not a history order.
    while True:
        cursor_contract = cursor['topic_contract_version']
        mandate_contracts[cursor['mandate_version']] = cursor_contract
        if cursor.get('stage_handoff', {}).get('protocol') == 'reviewed-preparation-handoff/v1':
            from .preparation_handoff import latest, FIELD
            from ..execution.service import RuntimeService
            edge = cursor['stage_handoff']
            proof = latest(conn, round_id) or {}
            parent = next((r for r in records if r['mandate_version'] == edge.get('previous_mandate_version')), None)
            current_row = next((r for r in records if r['mandate_version'] == cursor['mandate_version']), {})
            origin = RuntimeService(conn).get_execution(edge.get('execution_id')) if edge.get('execution_id') else None
            previous = _json(parent['data_json'], {}) if parent else {}
            if (not parent or not origin or cursor['mandate_version'] in reused
                    or current_row.get('previous_version') != parent['mandate_version']
                    or proof.get('adopted_mandate_version') != cursor['mandate_version']
                    or proof.get('successor_execution_id') != edge.get('execution_id')
                    or proof.get('successor_config_sha256') != origin['config_sha256']
                    or proof.get('marker') != origin['config'].get(FIELD)
                    or proof.get('marker', {}).get('mandate_version') != parent['mandate_version']
                    or proof.get('round_id') != round_id or not proof.get('route_handoff')
                    or any(previous.get(k) != cursor.get(k) for k in
                           ('topic_contract_version', 'require_supplementary_search', 'evidence_search_policy'))):
                result['blocking_reasons'] = ['search_requirement_reuse_invalid']
                return result
            reused.add(cursor['mandate_version'])
            identity = parent['mandate_version']
            disposition_mandates.add(identity)
            result['requirement_origin'] = {'mandate_version': identity, 'protocol': edge['protocol']}
            cursor = {**previous, 'mandate_version': identity}
            continue
        if cursor.get('program_handoff', {}).get('protocol') in {'research-plan-handoff/v1', 'research-stage-handoff/v2'}:
            from . import research_tree
            from ..execution.service import RuntimeService
            handoff = cursor['program_handoff']
            expected_scope = research_tree.PLAN_SCOPE if handoff['protocol'] == 'research-plan-handoff/v1' else research_tree.SCOPE
            prefix = 'research-plan-handoff:' if expected_scope == research_tree.PLAN_SCOPE else 'research-stage-handoff:'
            parent = next((r for r in records if r['mandate_version'] == handoff.get('previous_mandate_version')), None)
            command = row(conn, 'SELECT request_hash,result_json FROM policy_science_commands WHERE idempotency_key=?',
                          (handoff.get('command_idempotency_key'),)) if has_table(conn, 'policy_science_commands') else None
            proof = _json((command or {}).get('result_json'), {})
            origin = RuntimeService(conn).get_execution(handoff.get('execution_id')) if handoff.get('execution_id') else None
            configured = bool(origin and research_tree.validate_config(origin['config'])
                              and origin['config'].get('authorization_scope') == expected_scope)
            request = {key: proof.get(key) for key in ('scope', 'execution_id', 'config_sha256', 'previous_mandate_version',
                'topic_contract_version', 'active_path_revision', 'desired')}
            current_row = next((r for r in records if r['mandate_version'] == cursor.get('mandate_version')), {})
            parent_value = _json(parent['data_json'], {}) if parent else {}
            if (not parent or not configured or cursor['mandate_version'] in reused
                    or current_row.get('previous_version') != parent['mandate_version']
                    or cursor.get('authorization_scope') != expected_scope
                    or parent_value.get('authorization_scope') != expected_scope
                    or parent_value.get('topic_contract_version') != cursor_contract
                    or parent_value.get('require_supplementary_search', False) != cursor.get('require_supplementary_search', False)
                    or parent_value.get('evidence_search_policy') != cursor.get('evidence_search_policy')
                    or (command or {}).get('request_hash') != digest(request)
                    or handoff.get('command_idempotency_key') != prefix + digest(request)
                    or proof.get('desired') != {key: cursor.get(key) for key in ('plan_proposal_version_id', 'preparation_plan_version_id')}
                    or proof.get('scope') != expected_scope or proof.get('mandate_version') != cursor['mandate_version']
                    or proof.get('previous_mandate_version') != parent['mandate_version']
                    or proof.get('execution_id') != handoff.get('execution_id')
                    or proof.get('config_sha256') != handoff.get('config_sha256')
                    or proof.get('config_sha256') != digest(origin['config'])
                    or proof.get('active_path_revision') != handoff.get('active_path_revision')
                    or proof.get('topic_contract_version') != cursor_contract
                    or proof.get('budget_granted') is not False or proof.get('execution_authorized') is not False):
                result['blocking_reasons'] = ['search_requirement_reuse_invalid']
                return result
            reused.add(cursor['mandate_version'])
            identity = parent['mandate_version']
            disposition_mandates.add(identity)
            result['requirement_origin'] = {'mandate_version': identity, 'protocol': handoff['protocol']}
            cursor = {**parent_value, 'mandate_version': identity}
            continue
        if cursor.get('mainline_transition'):
            handoff = cursor['mainline_transition']
            command = row(conn, "SELECT result_json FROM execution_commands WHERE idempotency_key=? AND kind='mainline_policy_transition'",
                          (handoff.get('command_idempotency_key'),))
            proof = _json((command or {}).get('result_json'), {})
            parent = next((r for r in records if r['mandate_version'] == handoff.get('previous_mandate_version')), None)
            current_row = next((r for r in records if r['mandate_version'] == cursor['mandate_version']), {})
            if (not parent or cursor['mandate_version'] in reused
                    or current_row.get('previous_version') != parent['mandate_version']
                    or proof.get('mandate_version') != cursor['mandate_version']
                    or proof.get('previous_mandate_version') != parent['mandate_version']
                    or proof.get('topic_contract_version') != cursor_contract
                    or proof.get('preview_id') != handoff.get('preview_id')
                    or proof.get('round_id') != round_id or proof.get('policy') != cursor.get('evidence_search_policy')
                    or proof.get('budget_granted') is not False):
                result['blocking_reasons'] = ['search_requirement_reuse_invalid']
                return result
            reused.add(cursor['mandate_version'])
            identity = parent['mandate_version']
            disposition_mandates.add(identity)
            result['requirement_origin'] = {'mandate_version': identity, 'protocol': handoff['protocol']}
            cursor = {**_json(parent['data_json']), 'mandate_version': identity}
            continue
        reuse = cursor.get("authorization", {}).get("search_requirement_reuse")
        if reuse:
            if cursor.get("mandate_version") in reused:
                result["blocking_reasons"] = ["search_requirement_reuse_invalid"]
                return result
            reused.add(cursor.get("mandate_version"))
            parent = next((r for r in records if r["mandate_version"] == reuse.get("mandate_version")), None)
            authorization = cursor.get("authorization", {})
            command = row(conn, "SELECT result_json FROM policy_science_commands WHERE idempotency_key=?",
                          (authorization.get("command_idempotency_key"),)) if has_table(conn, "policy_science_commands") else None
            proof = _json((command or {}).get("result_json"), {})
            from ..execution.service import RuntimeService
            origin = RuntimeService(conn).get_execution(authorization.get("execution_id")) if authorization.get("execution_id") else None
            if (not parent or next((r for r in records if r["mandate_version"] == cursor["mandate_version"]), {}).get("previous_version") != parent["mandate_version"]
                    or reuse.get("topic_contract_version") != cursor_contract
                    or reuse.get("proposal_version_id") != (
                        _json(parent["data_json"]).get("plan_proposal_version_id")
                        if authorization.get("scope") == "execution" else cursor.get("plan_proposal_version_id"))
                    or _json(parent["data_json"]).get("topic_contract_version") != cursor_contract
                    or any(_json(parent["data_json"]).get(k) != cursor.get(k) for k in
                           ("require_supplementary_search", "evidence_search_policy"))
                    or authorization.get("source") != "human" or authorization.get("scope") not in {"plan", "preparation", "execution"}
                    or proof.get("scope") != authorization.get("scope") or proof.get("mandate_version") != cursor["mandate_version"]
                    or proof.get("job_id") != authorization.get("job_id")
                    or not origin or origin.get("source") != "human" or origin.get("command", {}).get("kind") != "experiment_authorize"):
                result["blocking_reasons"] = ["search_requirement_reuse_invalid"]
                return result
            # Revalidate original query/Policy receipts. Do not manufacture new
            # dispositions or treat authorization as proof that search is complete.
            identity = parent["mandate_version"]
            disposition_mandates.add(identity)
            result["requirement_origin"] = reuse
            cursor = {**_json(parent["data_json"]), "mandate_version": parent["mandate_version"]}
            reuse = cursor.get("authorization", {}).get("search_requirement_reuse")
            continue
        if cursor.get('contract_change'):
            edge = _amended_search_parent(conn, cursor, records, round_id)
            if edge:
                parent, proof = edge
                if cursor['mandate_version'] in reused:
                    result['blocking_reasons'] = ['search_requirement_reuse_invalid']
                    return result
                reused.add(cursor['mandate_version'])
                identity = parent['mandate_version']
                disposition_mandates.add(identity)
                result.setdefault('contract_amendment_reuse', []).append(proof)
                cursor = {**_json(parent['data_json'], {}), 'mandate_version':identity}
                continue
            # New work under this contract may still satisfy its obligation.
            # A non-reusable amendment never imports older contracts implicitly.
            break
        break
    if not reused:
        disposition_mandates = {identity}
    jobs, steps, runs = _completion_records(conn, contract["version_id"], identity, disposition_mandates=disposition_mandates,
        topic_only=actual.get('evidence_search_policy') in {'topic-first-atom/v1', 'topic-core-first-atom/v2', 'idea-first-evidence/v3'},
        mandate_contracts=mandate_contracts)
    if mode is None:
        recorded = row(conn, "SELECT value FROM meta WHERE key='research_mode'") if has_table(conn, "meta") else None
        mode = (recorded or {}).get("value") or next((r["mode"] for r in reversed(list(runs.values()))), "live")
    if mode not in {"live", "fake"}:
        result["blocking_reasons"] = ["run_requirement_mode_invalid"]
        return result
    round_cache = {}
    def _exec_round(exec_id):
        if exec_id not in round_cache:
            round_cache[exec_id] = execution_round(conn, exec_id)
        return round_cache[exec_id]
    research_service = ResearchService(conn)
    contract_cache = {}
    def _get_contract(cid):
        if cid not in contract_cache:
            contract_cache[cid] = research_service._contract(cid)
        return contract_cache[cid]
    seek_parents = {step["action_job_id"] for step in steps.values()
                    if step.get("action") == "seek_evidence" and step.get("status") in {"done", "done_recovered"}
                    and step.get("action_job_id") in jobs}
    queries_by_parent = {}
    for query in jobs.values():
        if query.get("kind") != "scout_query":
            continue
        seen, chain, cur = set(), [], query
        while cur and cur["job_id"] not in seen:
            chain.append(cur)
            seen.add(cur["job_id"])
            if cur["job_id"] in seek_parents:
                root_exec = cur.get("execution_id")
                if all(item.get("execution_id") == root_exec for item in chain[1:]):
                    queries_by_parent.setdefault(cur["job_id"], []).append(query)
            cur = jobs.get(cur.get("parent_job_id"))
    active_round = active_id(conn)
    for step in steps.values():
        if step.get("action") != "seek_evidence" or step.get("status") not in {"done", "done_recovered"}:
            continue
        try:
            decision_mandate = _json(step.get("decision_json"), {}).get("mandate_version")
            decision_contract = mandate_contracts.get(decision_mandate, contract["version_id"])
            decision = (_decision(conn, step, jobs, runs, decision_contract, decision_mandate, mode, full_verify=full_verify)
                        if decision_mandate in disposition_mandates else None)
            if not decision:
                continue
            parent = jobs[step["action_job_id"]]
            if (parent.get("status") != "done" or (active_round is not None or round_id is not None)
                    and _exec_round(parent.get('execution_id')) != round_id):
                continue
            for query in queries_by_parent.get(parent["job_id"], ()):
                try:
                    receipt = _query(query, jobs, mode)
                except (FrameworkError, ValueError, TypeError, KeyError):
                    continue
                if (round_id is not None and _exec_round(
                        jobs.get(receipt['original_search_job_id'], {}).get('execution_id')) != round_id):
                    continue
                inputs = _json(query["payload"])["search_input"]
                params = decision.get("parameters", {})
                if actual.get('evidence_search_policy') in {'topic-first-atom/v1', 'topic-core-first-atom/v2', 'idea-first-evidence/v3'}:
                    if inputs.get('evidence_target') or params.get('evidence_target'):
                        continue
                    from .search_obligations import metadata_disposition
                    recorded = _json(parent.get('result'), {}).get('topic_search_disposition')
                    if recorded is None or recorded != metadata_disposition(conn, parent['job_id']):
                        continue
                original_contract = _get_contract(decision_contract)
                if (not original_contract or inputs.get("topic") != original_contract["payload"]["topic"] or receipt["query"] not in params.get("queries", []) or
                        inputs.get("max_results") != params.get("max_results", 4)):
                    continue
                result["searches"].append({**receipt, "policy_step_id": step["step_id"], "contract_version": decision_contract,
                                           "mandate_version": decision_mandate})
        except (FrameworkError, ValueError, TypeError, KeyError):
            continue
    result["search_completed"] = bool(result["searches"])
    candidates = []
    current_dispositions = (any(p.get('requires_current_scope_dispositions') for p in result.get('contract_amendment_reuse', [])))
    disposition_authorities = {k for k in disposition_mandates if not current_dispositions
        or mandate_contracts.get(k, contract['version_id']) == contract['version_id']}
    if dispositions:
        if job_id and any(_disposition_proof(conn, job_id, dispositions, jobs, steps, runs, mandate_contracts.get(key, contract["version_id"]), key, mode, full_verify=full_verify) for key in disposition_authorities):
            candidates.extend(dispositions)
        else:
            result["blocking_reasons"].append("search_disposition_unverified")
    else:
        for child in jobs.values():
            if child.get("kind") != "policy_conclude" or child.get("phase") != "policy_actions":
                continue
            value = _json(child.get("payload"), {}).get("decision", {}).get("parameters", {}).get("search_dispositions", [])
            if value and any(_disposition_proof(conn, child["job_id"], value, jobs, steps, runs, mandate_contracts.get(key, contract["version_id"]), key, mode, historical=True, full_verify=full_verify) for key in disposition_authorities):
                candidates.extend(value)
    searches = {r["job_id"]: r for r in result["searches"]}
    covered = set()
    for value in candidates:
        try:
            from .search_dispositions import check
            disposition, keys = check(value, searches)
            result["accepted_dispositions"].append(disposition)
            covered.update(keys)
        except (ValueError, TypeError, KeyError):
            result["blocking_reasons"].append("search_disposition_invalid")
    needed = {(r["query_key"], r["original_search_job_id"]) for r in result["searches"]}
    if not result["search_completed"]:
        result["blocking_reasons"].append("supplementary_search_required")
    elif needed - covered:
        result["blocking_reasons"].append("search_disposition_required")
    result["blocking_reasons"] = list(dict.fromkeys(result["blocking_reasons"]))
    result["completed"] = result["search_completed"] and bool(covered) and not result["blocking_reasons"]
    result["status"] = "complete" if result["completed"] else "pending"
    from .search_dispositions import directory
    from .source_reading import sources
    result.update(directory(result["searches"], result["accepted_dispositions"], sources=sources(conn)))
    # Reporting references follow the original returned identities, not the
    # current literature page. Never pair WorkItems and IDs by list position.
    returned = sorted({h for query in result["searches"] for h in query["hit_ids"]})
    hits_by_id = {}
    if returned and has_table(conn, "scout_hits"):
        for offset in range(0, len(returned), 400):
            batch = returned[offset:offset + 400]
            for hit in conn.execute("SELECT hit_id,title FROM scout_hits WHERE hit_id IN (" + ",".join("?" for _ in batch) + ")", tuple(batch)):
                hits_by_id[hit["hit_id"]] = hit["title"]
    result["disposition_sources"] = [{"hit_id": identity, "title": hits_by_id.get(identity, identity)} for identity in returned]
    return result
