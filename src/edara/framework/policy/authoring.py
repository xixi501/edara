"""Delegated authors use the common output contract; legacy repair receipts remain readable."""
from __future__ import annotations

import inspect
import json
from contextlib import nullcontext

from ..domain.contracts import FrameworkError
from ..execution.context import current_context, job_scope, require_job
from ..execution.store import digest
from ..p1a.client import ModelOutputError
from ..research.service import scientific_payload
from .entrypoints import finish_job, raise_if_control


AUTHOR_SYSTEM = """Complete exactly the delegated scientific authoring task from the supplied material packet.
Return one JSON object matching output_schema. Use only the supplied question, material and evidence IDs.
Describe prospective designs as prospective. Preserve unresolved limitations and required changes.
Distinguish established literature claims (which must be grounded strictly in supplied evidence_ids) from
prospective experimental design choices: specify concrete, falsifiable protocols, matched comparator arms,
and concrete public baselines/datasets/models—preferring resources whose identity and public existence are
already anchored in supplied evidence_ids, avoiding undetermined fallbacks like "or verified equivalents",
and assigning runtime acquisition/environment/license verification checks to pre-execution Preparation
rather than leaving generic "not supplied" placeholders.
Do not claim that drafting, reviewing or selecting a design proves an experimental result.
Do not review, select a candidate, search, or execute experiments. Those require separate Policy actions."""

GROUNDED_AUTHOR_SYSTEM = AUTHOR_SYSTEM + """
Rule 0 (Mechanism Preservation, Anti-Conservative-Collapse & Inline Third-Person Grounding): Preserve concrete
mathematical, algorithmic, or architectural operators and non-obvious scenario contrasts across revisions; never
erode a distinctive mechanism into a generic safe diagnostic baseline (conservative collapse). When referencing
prior works in prose, explicitly name them in third person using the supplied citation_label from
paper_directory/admitted_evidence immediately paired with their admitted (ev-...) ID (e.g., "Prior work in
<citation_label> (ev-xxxx) shows..."), contrasting your contribution against at least two distinct admitted
paper_id sources whenever >=2 papers are supplied.
Hard Experimental Specifications:
1. Total Compute & Memory Accounting: Explicitly account for all auxiliary, probe, routing, calibration, or verifier
   forward passes and memory buffers alongside primary training/inference; match baselines under equal total FLOPs/VRAM
   or wall-clock budget (not generation tokens alone), reconcile every per-condition subtotal (GPU hours, API calls,
   forward passes, annotator effort) explicitly against stated ceilings without claiming equal per-condition calls when
   a baseline omits a component, and stay strictly within any user resource ceiling.
2. Tiered Confirmatory Scope & Optional VoI Pilot Probe: Keep confirmatory plans crisp by structuring primary validation
   into a lean Core Decisive Test (targeting <=50-60% of compute budget) directly testing the main hypothesis and
   primary confound control, separating secondary sweeps into conditional Optional Extended Ablations. Attach an optional
   bounded pilot_probe (<=15-20% GPU budget, strictly disjoint pilot_split_id, quantitative Go/Pivot/Kill thresholds) ONLY
   when a concrete, literature-unresolvable empirical uncertainty has high Value of Information; otherwise leave
   pilot_probe as null (never attach a pilot as a lazy shortcut).
3. Dataset & Modality Compatibility: Ensure benchmark interaction structure (e.g., single-turn static vs. multi-turn
   state-carrying or streaming) matches what the proposed operator actually manipulates.
4. Metric Non-Circularity & Single Decisive Confound Arm: Never evaluate a method using a metric or judge derived from
   the method's own internal scoring/routing signal; include a matched control arm that isolates the primary competing
   explanation (alternative_explanations), paired with explicit quantitative falsification and decision thresholds.
5. Split Isolation & Comparator Identifiability: Enforce strict train/calibration/test/pilot split isolation (never
   compute training hyperparameters, normalization statistics, or intervention magnitudes from calibration or test
   splits), and operationally define every comparator arm's exact supervision targets, features, and losses.
6. Targeted Non-Regressive Revisions: When revising from review_feedback, resolve every blocking finding and
   required_changes item directly while preserving already-verified novelty deltas, accounting, split-isolation, and
   scope invariants.
Clean Epistemics (No Boilerplate Caveats): Separate cited literature facts, prospective hypotheses, and pre-execution
calibration parameters. Name standard public benchmarks and open-weights models directly, write "pre-specified" (never
"pre-registered" without an external registry receipt), and avoid meta-disclaimer boilerplate like "absent from supplied packet"."""


def author_system_for_packet(packet: dict | None) -> str:
    if isinstance(packet, dict) and packet.get("design_oversight_protocol") == "research-design/v4":
        return GROUNDED_AUTHOR_SYSTEM
    return AUTHOR_SYSTEM


def _original_call(db, client, job_id, kind):
    from ..execution.store import has_table
    call_id = getattr(client, "last_call_id", None)
    call = None
    if call_id:
        if has_table(db.conn, "execution_operations"):
            op_cols = {c[1] for c in db.conn.execute("PRAGMA table_info(execution_operations)")}
            if "kind" in op_cols:
                op_row = db.fetchone("SELECT job_id,kind FROM execution_operations WHERE operation_id=?", (call_id,))
                if op_row:
                    raw = db.fetchone("SELECT raw_json FROM execution_raw_responses WHERE operation_id=? ORDER BY attempt_number DESC LIMIT 1", (call_id,)) if has_table(db.conn, "execution_raw_responses") else None
                    call = {**dict(op_row), "response_json": raw["raw_json"] if raw else None}
    if call and (call["job_id"] != job_id or call["kind"] != "policy_author_" + kind):
        raise FrameworkError("author_response_unbound", "The original author response belongs to another job or task")
    return call_id, bool(call and call["response_json"])


def _invalid(error):
    return isinstance(error, ModelOutputError) or (
        isinstance(error, FrameworkError) and error.code == "invalid_scientific_payload")


def _legacy_original(db, client, existing, *, job_id, kind, system, user):
    """Read an already captured old chain without entering a sending API."""
    from ..execution.operations import OperationService
    from ..execution.store import has_table

    identity = json.loads(existing["payload"]).get("original_call_id")
    operations = OperationService(db.conn)
    op = operations.get(identity) if identity else None
    call = None
    if has_table(db.conn, "execution_operations"):
        op_cols = {c[1] for c in db.conn.execute("PRAGMA table_info(execution_operations)")}
        if "kind" in op_cols and identity:
            op_row = db.fetchone("SELECT * FROM execution_operations WHERE operation_id=?", (identity,))
            if op_row:
                raw = db.fetchone("SELECT raw_json FROM execution_raw_responses WHERE operation_id=? ORDER BY attempt_number DESC LIMIT 1", (identity,)) if has_table(db.conn, "execution_raw_responses") else None
                call = {**dict(op_row), "response_json": raw["raw_json"] if raw else None}
    if (not call or call["job_id"] != job_id or call["kind"] != "policy_author_" + kind
            or not call["response_json"] or op is None):
        raise FrameworkError("author_repair_receipt_missing", "The old repair has no complete original author receipt")
    value = operations.verify_receipt(identity, job_id, request={"system": system, "user": user})["result"]
    client.last_call_id = identity
    client.last_raw_result = value
    return value


def _reference_error(code, message, *, path, allowed, actual):
    error = FrameworkError(code, message)
    error.diagnostics = {"classification": "task_contract", "correctable": True,
        "failures": [{"field_path": path, "expected": list(allowed), "actual": actual,
                      "correctable": True, "allowed_changes": ["references_within_original_packet"]}],
        "next_action": "correct_draft_within_original_packet"}
    return error


def _normalize_experiment_plan_protocol(value):
    """Deterministically clean accidental data-resource dependencies and topologically sort acyclic protocols."""
    if not isinstance(value, dict):
        return value
    raw_protocol = value.get("protocol")
    if not isinstance(raw_protocol, list) or not raw_protocol:
        return value
    if any(not isinstance(node, dict) for node in raw_protocol):
        return value
    node_ids = [node.get("node_id") for node in raw_protocol]
    if any(not isinstance(nid, str) or not nid for nid in node_ids) or len(set(node_ids)) != len(node_ids):
        return value
    node_id_set = set(node_ids)
    data_ids = {
        item.get("resource_id") for item in (value.get("data") or ())
        if isinstance(item, dict) and isinstance(item.get("resource_id"), str) and item.get("resource_id")
    }
    cleaned_nodes = []
    changed = False
    for node in raw_protocol:
        deps = node.get("dependencies")
        if isinstance(deps, (list, tuple)) and data_ids:
            filtered = [dep for dep in deps if not (isinstance(dep, str) and dep in data_ids and dep not in node_id_set)]
            if len(filtered) != len(deps):
                node = {**node, "dependencies": filtered}
                changed = True
        cleaned_nodes.append(node)

    # Check if already in valid topological order; if so, preserve exact original order.
    seen = set()
    already_ordered = True
    for node in cleaned_nodes:
        deps = node.get("dependencies") or ()
        if not isinstance(deps, (list, tuple)) or any(not isinstance(d, str) or d not in seen for d in deps):
            already_ordered = False
            break
        seen.add(node["node_id"])

    if not already_ordered:
        # Only attempt topological sort when every declared dependency is an actual protocol node_id.
        all_known = all(
            isinstance(node.get("dependencies") or (), (list, tuple))
            and all(isinstance(d, str) and d in node_id_set for d in (node.get("dependencies") or ()))
            for node in cleaned_nodes
        )
        if all_known:
            import heapq
            index_by_id = {node["node_id"]: idx for idx, node in enumerate(cleaned_nodes)}
            indegree = {}
            dependents = {nid: [] for nid in node_ids}
            for node in cleaned_nodes:
                nid = node["node_id"]
                unique_deps = list(dict.fromkeys(node.get("dependencies") or ()))
                indegree[nid] = len(unique_deps)
                for dep in unique_deps:
                    dependents[dep].append(nid)
            heap = [index_by_id[nid] for nid, deg in indegree.items() if deg == 0]
            heapq.heapify(heap)
            ordered = []
            while heap:
                idx = heapq.heappop(heap)
                nid = cleaned_nodes[idx]["node_id"]
                ordered.append(cleaned_nodes[idx])
                for nxt in dependents[nid]:
                    indegree[nxt] -= 1
                    if indegree[nxt] == 0:
                        heapq.heappush(heap, index_by_id[nxt])
            if len(ordered) == len(cleaned_nodes):
                cleaned_nodes = ordered
                changed = True

    if not changed:
        return value
    return {**value, "protocol": cleaned_nodes}


def validate_author_payload(kind, value, packet):
    """Validate the draft and references against the actual delegated material."""
    from .author_contract import validate_idea_evidence, IDEA_AUTHOR_CONTRACT
    from ..research.design_oversight import is_oversight
    if is_oversight(packet.get('design_oversight_protocol')) and value.get('needs_policy'):
        from ..research.design_oversight import handoff
        return handoff(value, packet)
    if kind=='experiment_plan' and value.get('keep_plan') is True:
        from .author_contract import keep_plan_payload
        return keep_plan_payload(value,packet)

    if kind == 'experiment_plan':
        from .plan_revision import assemble_plan, PLAN_EDIT_CONTRACTS
        value = assemble_plan(value, packet)
        if packet.get('author_contract_version') in PLAN_EDIT_CONTRACTS:
            if value.get('needs_policy'):
                return value
            from ..execution.output_contract import strict_equal
            if packet.get('target') is not None and strict_equal(value, packet['target']):
                return value
        value = _normalize_experiment_plan_protocol(value)

    payload = scientific_payload(kind, value)
    if kind == "idea":
        gaps = {item["id"] for item in packet.get("materials", []) if item["kind"] == "gap"}
        mechanisms = {item["id"] for item in packet.get("materials", []) if item["kind"] == "mechanism"}
        if payload["gap_id"] not in gaps:
            raise _reference_error("material_not_allowed", "The author must use the delegated motivation",
                                   path="gap_id", allowed=sorted(gaps), actual=payload["gap_id"])
        if not set(payload["mechanism_ids"]) <= mechanisms:
            raise _reference_error("material_not_allowed", "The author must cite only delegated mechanisms",
                                   path="mechanism_ids", allowed=sorted(mechanisms), actual=payload["mechanism_ids"])
        if packet.get("author_contract_version") == IDEA_AUTHOR_CONTRACT:
            try:
                validate_idea_evidence(payload, packet)
            except FrameworkError as error:
                raise _reference_error(error.code, str(error), path="evidence_ids",
                    allowed=sorted(item["evidence_id"] for item in packet.get("evidence", [])),
                    actual=payload.get("evidence_ids")) from error
    permitted = {item["evidence_id"] for item in packet.get("evidence", [])}
    citations = [(key, payload.get(key, [])) for key in ("evidence_ids", "required_evidence")]
    citations.extend((f"claims.{index}.evidence_ids", claim.get("evidence_ids", []))
                     for index, claim in enumerate(payload.get("claims", [])))
    for path, used in citations:
        if not set(used) <= permitted:
            raise _reference_error("evidence_not_allowed", "The author cited evidence outside the delegated packet",
                                   path=path, allowed=sorted(permitted), actual=used)
    topic = packet.get("topic", {})
    if "scope_rq_ids" in topic:
        questions = [("rq_ids", payload.get("rq_ids", [])), ("rq_coverage", list(payload.get("rq_coverage", {})))]
        primary = (payload.get("experiment") or {}).get("primary_rq_id")
        if primary:
            questions.append(("experiment.primary_rq_id", [primary]))
        for path, used in questions:
            if not set(used) <= set(topic["scope_rq_ids"]):
                raise _reference_error("invalid_scope", "The author cited a research question outside the delegated scope",
                                       path=path, allowed=topic["scope_rq_ids"], actual=used)
    if kind == "experiment_plan":
        parents = [item["version_id"] for item in packet.get("upstream", []) if item["kind"] == "proposal"]
        for path, allowed in (("proposal_version_id", parents), ("mandate_version", [packet.get("mandate_version")])):
            if not allowed or payload[path] not in allowed:
                raise _reference_error("experiment_plan_binding_invalid", "Plan must retain its original task binding",
                    path=path, allowed=allowed, actual=payload[path])
        selected = packet.get("experimental_materials", {}).get("target_rq_ids", [])
        if set(payload["rq_ids"]) != set(selected):
            raise _reference_error("invalid_scope", "Plan must cover exactly its delegated question subset",
                path="rq_ids", allowed=selected, actual=payload["rq_ids"])
    from ..research.preflight import validate_preflight_v2
    if not (packet.get("plan_completion") or packet.get("source_recovery") or packet.get("external_limit_confirmation")):
        validate_preflight_v2(
            kind,
            payload,
            packet,
            raise_on_block=True,
            strict_legacy_feasibility=bool(
                packet.get("design_oversight_protocol") == "research-design/v4"
                or packet.get("preflight_protocol") in {"preflight-audit/v2", "preflight-audit/v3"}
                or (packet.get("authoring_rubrics") or {}).get("protocol") in {"stage-rubrics/v10", "stage-rubrics/v11"}
                or payload.get("purpose") in {"exploratory", "confirmatory"}
            ),
            require_dataset_split_id=(
                "dataset_split_id" in payload
                or packet.get("preflight_protocol") in {"preflight-audit/v2", "preflight-audit/v3"}
                or (packet.get("authoring_rubrics") or {}).get("protocol") in {"stage-rubrics/v10", "stage-rubrics/v11"}
            ),
        )
    return payload


def _prepare_author_context(db, packet, *, job_id, kind, system=None):
    from .author_contract import original_author_request

    default_system = system if system is not None else author_system_for_packet(packet)
    saved = original_author_request(db.conn, job_id=job_id, kind=kind, system=default_system, packet=packet)
    if saved and kind == "experiment_plan":
        from ..execution.operations import OperationService
        from ..execution.output_contract import OutputIssue
        from ..execution.store import has_table, row, rows
        if has_table(db.conn, "execution_operations") and (has_table(db.conn, "execution_processing") or has_table(db.conn, "execution_commands")):
            for item in rows(db.conn, "SELECT operation_id FROM execution_operations WHERE job_id=?", (job_id,)):
                op = OperationService(db.conn).get(item["operation_id"])
                contract = (op or {}).get("request", {}).get("output_contract", {})
                has_invalid_semantic = False
                has_plan_interp = False
                if has_table(db.conn, "execution_commands"):
                    proc_rows = rows(
                        db.conn,
                        "SELECT result_json FROM execution_commands WHERE kind='operation_processing' AND json_extract(result_json,'$.operation_id')=?",
                        (item["operation_id"],),
                    )
                    for pr in proc_rows:
                        pdata = json.loads(pr["result_json"])
                        if pdata.get("status") == "invalid" and str(pdata.get("processor_version") or "").startswith("output-semantic/"):
                            has_invalid_semantic = True
                        if pdata.get("processor_version") == "plan-design-interpretation/v2":
                            has_plan_interp = True
                if not has_invalid_semantic and has_table(db.conn, "execution_processing"):
                    has_invalid_semantic = bool(row(
                        db.conn,
                        "SELECT 1 FROM execution_processing WHERE operation_id=? "
                        "AND status='invalid' AND processor_version LIKE 'output-semantic/%'",
                        (item["operation_id"],),
                    ))
                if not has_plan_interp and has_table(db.conn, "execution_processing"):
                    has_plan_interp = bool(row(
                        db.conn,
                        "SELECT 1 FROM execution_processing WHERE operation_id=? AND processor_version=?",
                        (item["operation_id"], "plan-design-interpretation/v2"),
                    ))
                if (
                    contract.get("role") == "policy_author_experiment_plan"
                    and contract.get("version") == "structured-output/v1"
                    and has_invalid_semantic
                    and not has_plan_interp
                ):
                    raise OutputIssue(
                        "The original Plan needs explicit local design interpretation before its consumer resumes",
                        classification="consumer_contract",
                        final_reason="apply_original_plan_design_recovery",
                    )
    eff_system = saved["system"] if saved else default_system
    user = saved["user"] if saved else json.dumps(packet, ensure_ascii=False, sort_keys=True)
    binding_packet = json.loads(user)
    existing = db.fetchone("SELECT * FROM jobs WHERE parent_job_id=? AND kind='author_format_repair' "
                           "AND phase='technical_repair' ORDER BY rowid LIMIT 1", (job_id,))
    return eff_system, user, binding_packet, existing


def _legacy_repair_prepare(db, client, *, job_id, kind, binding_packet, existing):
    call_id, _ = _original_call(db, client, job_id, kind)
    binding = digest({"packet": binding_packet, "kind": kind, "author_job_id": job_id})
    payload = json.loads(existing["payload"])
    if payload.get("binding") != binding or payload.get("original_call_id") != call_id:
        raise FrameworkError("author_repair_binding_conflict", "The original format-repair slot cannot acquire different inputs")
    child = existing["job_id"]
    require_job(db.conn, child)
    if existing["status"] == "failed":
        raise FrameworkError("author_format_invalid", "The single author format-repair slot already failed")
    return child


def _legacy_repair_operation(db, *, child):
    from ..execution.operations import OperationService
    from ..execution.store import has_table

    original = None
    if has_table(db.conn, "execution_operations"):
        op_cols = {c[1] for c in db.conn.execute("PRAGMA table_info(execution_operations)")}
        if "kind" in op_cols:
            op_row = db.fetchone("SELECT operation_id AS call_id FROM execution_operations WHERE job_id=? AND kind='policy_author_format_repair'", (child,))
            if op_row:
                original = op_row
    if not original:
        raise FrameworkError("author_repair_receipt_missing", "An old repair without an original call cannot start a new scientific rewrite")
    operation = OperationService(db.conn).get(original["call_id"])
    if operation is None:
        raise FrameworkError("author_repair_receipt_missing", "Historical live repair requires its original R2 receipt")
    return original, operation


def author_payload(db, client, packet, *, job_id, kind, system=None, output_contract=None):
    """Validate one delegated draft, retaining any separately recorded correction."""
    from ..execution.correction import complete_validated

    eff_system, user, binding_packet, existing = _prepare_author_context(
        db, packet, job_id=job_id, kind=kind, system=system
    )
    try:
        if existing:
            value = _legacy_original(db, client, existing, job_id=job_id, kind=kind, system=eff_system, user=user)
            return validate_author_payload(kind, value, binding_packet)
        return complete_validated(
            client,
            eff_system,
            user,
            job_id=job_id,
            kind="policy_author_" + kind,
            validator=lambda payload: validate_author_payload(kind, payload, binding_packet),
            output_contract=output_contract,
        )
    except Exception as error:
        raise_if_control(error)
        from ..execution.output_contract import OutputIssue
        if not _invalid(error) and not (existing and isinstance(error, OutputIssue)):
            raise
        _, captured = _original_call(db, client, job_id, kind)
        if isinstance(error, ModelOutputError) and not captured:
            raise
        if not existing:
            from ..execution.output_catalog import semantic_failure
            raise semantic_failure(db, client, error, "scientific-payload/v1") from error

    scope = nullcontext() if (current_context(db.conn) or {}).get("parent_job_id") == job_id else job_scope(db, job_id)
    with scope:
        child = _legacy_repair_prepare(db, client, job_id=job_id, kind=kind, binding_packet=binding_packet, existing=existing)
        with job_scope(db, child):
            try:
                from ..execution.output import process_captured, processed_receipt

                original, operation = _legacy_repair_operation(db, child=child)
                if existing["status"] == "done" and existing["result"]:
                    repaired = processed_receipt(db.conn, original["call_id"], job_id=child)["result"]
                elif operation.get("raw"):
                    repaired = process_captured(db.conn, original["call_id"], job_id=child)["result"]
                else:
                    repaired = client.resume_operation(original["call_id"], job_id=child)
                result = validate_author_payload(kind, repaired, binding_packet)
                if existing["result"] and result != json.loads(existing["result"]):
                    raise FrameworkError("author_repair_binding_conflict", "Historical repair result differs from its original response")
            except Exception as error:
                raise_if_control(error)
                if _invalid(error):
                    finish_job(db, child, status="failed", error=error)
                    raise FrameworkError("author_format_invalid", "The single format repair still violates the author schema: " + str(error)) from error
                finish_job(db, child, status="blocked", error=error)
                raise
            if existing["status"] == "done":
                return result
            finish_job(db, child, result=result)
            return result


async def aauthor_payload(db, client, packet, *, job_id, kind, system=None, output_contract=None):
    """Async counterpart to author_payload using acomplete_validated and pure validate_author_payload."""
    from ..execution.correction import acomplete_validated

    eff_system, user, binding_packet, existing = _prepare_author_context(
        db, packet, job_id=job_id, kind=kind, system=system
    )
    try:
        if existing:
            value = _legacy_original(db, client, existing, job_id=job_id, kind=kind, system=eff_system, user=user)
            return validate_author_payload(kind, value, binding_packet)
        return await acomplete_validated(
            client,
            eff_system,
            user,
            job_id=job_id,
            kind="policy_author_" + kind,
            validator=lambda payload: validate_author_payload(kind, payload, binding_packet),
            output_contract=output_contract,
        )
    except Exception as error:
        raise_if_control(error)
        from ..execution.output_contract import OutputIssue
        if not _invalid(error) and not (existing and isinstance(error, OutputIssue)):
            raise
        _, captured = _original_call(db, client, job_id, kind)
        if isinstance(error, ModelOutputError) and not captured:
            raise
        if not existing:
            from ..execution.output_catalog import semantic_failure
            raise semantic_failure(db, client, error, "scientific-payload/v1") from error

    scope = nullcontext() if (current_context(db.conn) or {}).get("parent_job_id") == job_id else job_scope(db, job_id)
    with scope:
        child = _legacy_repair_prepare(db, client, job_id=job_id, kind=kind, binding_packet=binding_packet, existing=existing)
        with job_scope(db, child):
            try:
                from ..execution.output import process_captured, processed_receipt

                original, operation = _legacy_repair_operation(db, child=child)
                if existing["status"] == "done" and existing["result"]:
                    repaired = processed_receipt(db.conn, original["call_id"], job_id=child)["result"]
                elif operation.get("raw"):
                    repaired = process_captured(db.conn, original["call_id"], job_id=child)["result"]
                elif hasattr(client, "aresume_operation"):
                    repaired = await client.aresume_operation(original["call_id"], job_id=child)
                else:
                    res = client.resume_operation(original["call_id"], job_id=child)
                    repaired = await res if inspect.isawaitable(res) else res
                result = validate_author_payload(kind, repaired, binding_packet)
                if existing["result"] and result != json.loads(existing["result"]):
                    raise FrameworkError("author_repair_binding_conflict", "Historical repair result differs from its original response")
            except Exception as error:
                raise_if_control(error)
                if _invalid(error):
                    finish_job(db, child, status="failed", error=error)
                    raise FrameworkError("author_format_invalid", "The single format repair still violates the author schema: " + str(error)) from error
                finish_job(db, child, status="blocked", error=error)
                raise
            if existing["status"] == "done":
                return result
            finish_job(db, child, result=result)
            return result
