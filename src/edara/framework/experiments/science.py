"""R5 validation and system-built material projections consumed by R1 ReviewPacket."""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..execution.store import has_table, row, rows
from .store import FACT_KINDS, TABLES, digest, get, public, put, values


def _facts(conn, name: str) -> list[dict]:
    if name in FACT_KINDS:
        return values(conn, name)
    results: list[dict] = []
    if has_table(conn, "experiment_facts"):
        for r in rows(conn, "SELECT * FROM experiment_facts WHERE fact_kind=? ORDER BY rowid", (name,)):
            payload = json.loads(r["payload_json"]) if r.get("payload_json") else {}
            results.append({**dict(r), **payload, "fact_kind": name})
    table = "experiment_" + name
    if has_table(conn, table):
        for r in rows(conn, f"SELECT * FROM {table} ORDER BY rowid"):
            payload = json.loads(r["payload_json"]) if r.get("payload_json") else {}
            results.append({**dict(r), **payload, "fact_kind": name})
    return results


def record_external_exposure(
    conn,
    *,
    plan_version_id: str,
    branch_id: str | None = None,
    lineage_id: str | None = None,
    target_version_id: str | None = None,
    dataset_split_id: str = "default",
    units: tuple[str, ...] | list[str] = (),
    exposed_result_ids: tuple[str, ...] | list[str] = (),
    empirically_validated: bool = False,
    feedback_sha256: str = "",
    execution_status: str = "external_observed",
    job_id: str | None = None,
) -> dict:
    """Append an external exposure receipt to experiment_facts for family-wide anti-leakage."""
    payload = {
        "plan_version_id": plan_version_id,
        "target_version_id": target_version_id or plan_version_id,
        "branch_id": branch_id,
        "lineage_id": lineage_id,
        "dataset_split_id": dataset_split_id or "default",
        "units": list(units or ()),
        "exposed_result_ids": list(exposed_result_ids or ()),
        "empirically_validated": bool(empirically_validated),
        "feedback_sha256": feedback_sha256,
        "execution_status": execution_status,
        "execution_statuses": [execution_status],
    }
    return put(conn, "external_exposure_receipts", plan_version_id, job_id, payload)


def _get_fact(conn, identity: str) -> dict | None:
    found = get(conn, identity)
    if found is not None:
        return found
    if has_table(conn, "experiment_facts"):
        r = row(conn, "SELECT * FROM experiment_facts WHERE id=?", (identity,))
        if r is not None:
            payload = json.loads(r["payload_json"]) if r.get("payload_json") else {}
            return {**dict(r), **payload, "fact_kind": r["fact_kind"]}
    if has_table(conn, "experiment_external_exposure_receipts"):
        r = row(conn, "SELECT * FROM experiment_external_exposure_receipts WHERE id=?", (identity,))
        if r is not None:
            payload = json.loads(r["payload_json"]) if r.get("payload_json") else {}
            return {**dict(r), **payload, "fact_kind": "external_exposure_receipts"}
    return None


def _branch_lineage_id(service, version_id: str, visited: set[str] | None = None) -> str | None:
    """Resolve root family lineage via research_tree_branches.lineage_id, falling back to research_versions."""
    seen = set() if visited is None else set(visited)
    if not version_id or version_id in seen:
        return None
    seen.add(version_id)
    conn = service.conn
    version = service.get_version(version_id)
    if not version:
        return None
    if has_table(conn, "research_tree_branches"):
        if has_table(conn, "research_tree_checkpoints"):
            ckpt = row(
                conn,
                "SELECT b.lineage_id FROM research_tree_checkpoints c "
                "JOIN research_tree_branches b ON b.branch_id = c.branch_id "
                "WHERE c.version_id=? ORDER BY c.rowid DESC LIMIT 1",
                (version_id,),
            )
            if ckpt and ckpt.get("lineage_id"):
                return ckpt["lineage_id"]
        branch = row(
            conn,
            "SELECT lineage_id FROM research_tree_branches "
            "WHERE artifact_id=? OR origin_version_id=? ORDER BY rowid DESC LIMIT 1",
            (version["artifact_id"], version_id),
        )
        if branch and branch.get("lineage_id"):
            return branch["lineage_id"]
        for dep in version.get("dependencies") or ():
            parent_lineage = _branch_lineage_id(service, dep.get("version_id", ""), seen)
            if parent_lineage:
                return parent_lineage
    if version["kind"] == "idea":
        return version["lineage_id"]
    for dep in version.get("dependencies") or ():
        parent_lineage = _branch_lineage_id(service, dep.get("version_id", ""), seen)
        if parent_lineage:
            return parent_lineage
    return None


def inventory(service, proposal_id):
    family_root = _branch_lineage_id(service, proposal_id)
    plans = set()
    if has_table(service.conn, "research_versions"):
        for r in service.conn.execute("SELECT version_id FROM research_versions WHERE kind='experiment_plan'"):
            ver = service.get_version(r[0])
            if not ver:
                continue
            prop_id = (ver.get("payload") or {}).get("proposal_version_id")
            if _branch_lineage_id(service, r[0]) == family_root or (prop_id and _branch_lineage_id(service, prop_id) == family_root):
                plans.add(r[0])
    records = []
    allowed = set((service.current_contract() or {}).get("payload", {}).get("scope_rq_ids", []))
    seen_result_ids: set[str] = set()
    for entry in values(service.conn, "commitments"):
        if entry["plan_version_id"] not in plans:
            continue
        results = [public(v) for v in values(service.conn, "result_manifests") if v["commitment_id"] == entry["id"]]
        ids = {r["id"] for r in results}
        seen_result_ids.update(ids)
        analyses = [public(v) for v in values(service.conn, "analysis_results") if v["result_id"] in ids]
        plan_scope = set(service.get_version(entry["plan_version_id"])["payload"]["rq_ids"])
        item = {**public(entry), "results": results, "analyses": analyses,
                "result_ids": sorted(ids), "execution_statuses": sorted({r["execution_status"] for r in results} or {"not_collected"})}
        if not plan_scope <= allowed:
            item = {"id": entry["id"], "plan_version_id": entry["plan_version_id"], "result_ids": sorted(ids),
                    "execution_statuses": item["execution_statuses"], "scientific_material_omitted": "outside_current_scope",
                    "record_hash": digest(item)}
        records.append(item)
    for ext in _facts(service.conn, "external_exposure_receipts"):
        ext_plan = ext.get("plan_version_id")
        ext_lineage = ext.get("lineage_id") or (_branch_lineage_id(service, ext_plan) if ext_plan else None)
        if ext_plan not in plans and (not family_root or ext_lineage != family_root):
            continue
        ext_id = ext["id"]
        if ext_id in seen_result_ids:
            continue
        seen_result_ids.add(ext_id)
        item = {
            **public(ext),
            "fact_kind": "external_exposure_receipts",
            "result_ids": list(ext.get("result_ids") or [ext_id]),
            "execution_statuses": list(ext.get("execution_statuses") or [ext.get("execution_status", "external_observed")]),
        }
        records.append(item)
    return records


def material(service, kind, identity):
    if kind == "experiment_inventory":
        payload = inventory(service, identity)
    else:
        payload = public(_get_fact(service.conn, identity))
        if payload is None:
            raise FrameworkError("experiment_fact_missing", identity)
    return {"kind": kind, "id": identity, "payload": payload, "content_hash": digest(payload)}


def _validate_outcome_disposition(
    kind: str,
    disposition: str,
    claims: list[dict],
    *,
    exec_statuses: set[str],
    verified_result_ids: set[str],
    succeeded_result_ids: set[str],
) -> None:
    failed_statuses = {"failed", "resource_blocked", "infra_error"}
    has_failed = bool(exec_statuses & failed_statuses)
    has_succeeded = "succeeded" in exec_statuses
    relations = [c.get("relation") for c in claims]
    if disposition == "execution_failed":
        if not has_failed:
            raise FrameworkError(
                "outcome_disposition_invalid",
                f"{kind} outcome_disposition='execution_failed' requires a failed/resource_blocked/infra_error execution_status",
            )
        return
    if has_failed and not has_succeeded:
        raise FrameworkError(
            "outcome_disposition_invalid",
            f"Failed execution ({sorted(exec_statuses)}) cannot be reported as {disposition}",
        )
    if disposition == "positive_supported":
        has_verified_support = any(
            c.get("relation") == "supports"
            and c.get("result_ids")
            and set(c["result_ids"]) <= succeeded_result_ids
            and set(c["result_ids"]) <= verified_result_ids
            for c in claims
        )
        if not has_verified_support:
            raise FrameworkError(
                "outcome_disposition_invalid",
                "positive_supported requires at least one verified supports claim from a succeeded execution",
            )
    elif disposition in {"negative_refuted", "null_no_effect"}:
        if not has_succeeded or not any(r in {"contradicts", "bounds", "inconclusive"} for r in relations):
            raise FrameworkError(
                "outcome_disposition_invalid",
                f"{disposition} requires succeeded execution and contradicts/bounds/inconclusive claims",
            )
    elif disposition == "inconclusive_underpowered":
        if not any(r in {"inconclusive", "bounds", "not_assessable"} for r in relations):
            raise FrameworkError(
                "outcome_disposition_invalid",
                "inconclusive_underpowered requires inconclusive, bounds, or not_assessable claims",
            )


def _has_closing_draft_authority(conn, kind: str, dependency_ids: list[str], *, proposal_version_id: str) -> bool:
    """Check whether an active frozen closing receipt authorizes draft advancement without legacy imports."""
    if kind != "experiment_plan" or list(dependency_ids) != [proposal_version_id]:
        return False
    from ..execution.context import current_context
    context = current_context(conn)
    if not context or not context.get("execution_id"):
        return False
    exec_id = context["execution_id"]
    receipt = None
    if has_table(conn, "execution_commands"):
        cmd = row(
            conn,
            "SELECT result_json FROM execution_commands WHERE kind='research_tree_closing' AND execution_id=? ORDER BY rowid DESC LIMIT 1",
            (exec_id,),
        )
        if cmd and cmd.get("result_json"):
            receipt = json.loads(cmd["result_json"])
    if receipt is None and has_table(conn, "policy_research_tree_closing"):
        legacy = row(conn, "SELECT data_json FROM policy_research_tree_closing ORDER BY rowid DESC LIMIT 1")
        if legacy and legacy.get("data_json"):
            receipt = json.loads(legacy["data_json"])
    if not receipt or receipt.get("execution_id") != exec_id:
        return False
    if has_table(conn, "execution_state"):
        st = row(conn, "SELECT tree_status FROM execution_state WHERE execution_id=?", (exec_id,))
        if st and st.get("tree_status") in {"completed", "abandoned", "exhausted", "inconclusive"}:
            return False
    return True


def validate_version(service, kind, payload, dependencies):
    from .responsibility import require_mandate
    materials = []
    parents = {d["version_id"]: d for d in dependencies}
    if kind == "experiment_plan":
        if payload["proposal_version_id"] not in parents:
            raise FrameworkError("dependency_mismatch", "Plan must bind its declared exact Proposal")
        mandate = require_mandate(service.conn, payload["mandate_version"], research=service)
        if "experiment_plan" not in mandate["allowed_artifact_kinds"]:
            raise FrameworkError("experiment_not_authorized", "The mandate does not authorize experiments")
        if not payload["rq_ids"]:
            raise FrameworkError("invalid_scope", "A plan must identify its experimental question subset")
        if mandate.get("plan_proposal_version_id"):
            proposal = service.get_version(payload["proposal_version_id"])
            closing_authority = _has_closing_draft_authority(
                service.conn,
                kind,
                [d["version_id"] for d in dependencies],
                proposal_version_id=payload["proposal_version_id"],
            )
            if (payload["proposal_version_id"] != mandate["plan_proposal_version_id"] or not proposal
                    or service._version_issues(proposal) or not closing_authority and service.eligibility(proposal["version_id"])["qualification"] != "eligible"):
                raise FrameworkError("plan_proposal_mismatch", "Plan-only authority binds the exact current eligible Proposal")
            if not set(payload["rq_ids"]) <= set(proposal["payload"].get("rq_coverage", {})):
                raise FrameworkError("invalid_scope", "Plan questions must be covered by the authorized Proposal")
        fam_inventory = inventory(service, payload["proposal_version_id"])
        prior_commitments = {c["id"] for c in fam_inventory if c.get("fact_kind") != "external_exposure_receipts"}
        prior_results = {v["id"] for v in values(service.conn, "result_manifests") if v["commitment_id"] in prior_commitments}
        prior_results.update(c["id"] for c in fam_inventory if c.get("fact_kind") == "external_exposure_receipts")
        if not prior_results <= set(payload["exposed_result_ids"]):
            raise FrameworkError("result_exposure_missing", "Declare existing family results when designing a new experiment")
        for identity in payload["exposed_result_ids"]:
            exposed = _get_fact(service.conn, identity)
            if not exposed or exposed["fact_kind"] not in {"result_manifests", "external_exposure_receipts"}:
                raise FrameworkError("result_unbound", identity)
            materials.append(material(service, "experiment_fact", identity))
        if payload["purpose"] == "confirmatory":
            payload_split = payload.get("dataset_split_id")
            payload_units = set(payload.get("units") or ())
            for identity in payload["exposed_result_ids"]:
                result = _get_fact(service.conn, identity)
                earlier_split = result.get("dataset_split_id") if result else None
                earlier_units = set((result or {}).get("units") or ())
                earlier_plan_id = (result or {}).get("plan_version_id")
                if earlier_plan_id:
                    earlier_plan = service.get_version(earlier_plan_id)
                    if earlier_plan:
                        earlier_payload = earlier_plan["payload"]
                        if not earlier_split:
                            earlier_split = earlier_payload.get("dataset_split_id")
                        if not earlier_units:
                            earlier_units = set(earlier_payload.get("units") or ())
                if (payload_split and earlier_split and payload_split == earlier_split) or (payload_units & earlier_units):
                    raise FrameworkError(
                        "evaluation_reused",
                        "Already observed dataset_split_id or evaluation units cannot be presented as fresh confirmation",
                    )
    elif kind == "result_assessment":
        if payload["plan_version_id"] not in parents:
            raise FrameworkError("dependency_mismatch", "Assessment must bind its exact Plan")
        plan = service.get_version(payload["plan_version_id"])
        if not set(payload["rq_ids"]) <= set(plan["payload"]["rq_ids"]):
            raise FrameworkError("invalid_scope", "Assessment cannot expand its experiment question scope")
        analyses_by_id = {}
        results_by_id = {}
        for identity in payload["analysis_ids"]:
            analysis = get(service.conn, identity)
            if not analysis or analysis["fact_kind"] != "analysis_results" or analysis["plan_version_id"] != payload["plan_version_id"]:
                raise FrameworkError("analysis_unbound", identity)
            if analysis["result_id"] not in payload["result_ids"]:
                raise FrameworkError("analysis_unbound", "Analysis and claimed result differ")
            analyses_by_id[identity] = analysis
            materials.append(material(service, "experiment_fact", identity))
        for identity in payload["result_ids"]:
            result = get(service.conn, identity)
            if not result or result["fact_kind"] != "result_manifests" or result["plan_version_id"] != payload["plan_version_id"]:
                raise FrameworkError("result_unbound", identity)
            results_by_id[identity] = result
            materials.append(material(service, "experiment_fact", identity))
        for identity in payload["analysis_ids"]:
            implementation = get(service.conn, analyses_by_id[identity]["implementation_id"])
            materials.append(material(service, "experiment_fact", implementation["id"]))
        for claim in payload["claims"]:
            if not set(claim["rq_ids"]) <= set(payload["rq_ids"]) or not set(claim["result_ids"]) <= set(payload["result_ids"]):
                raise FrameworkError("claim_unbound", claim["claim_id"])
            if claim["relation"] not in {"not_assessable", "inconclusive"} and any(not any(
                    analyses_by_id[analysis]["result_id"] == identity and analyses_by_id[analysis]["verification"]["status"] == "verified"
                    for analysis in payload["analysis_ids"]) for identity in claim["result_ids"]):
                raise FrameworkError("analysis_unverified", "Every empirical claim needs a verified analysis of its result")
            if claim["relation"] in {"supports", "contradicts"} and any(
                    results_by_id[identity]["execution_status"] != "succeeded" for identity in claim["result_ids"]):
                raise FrameworkError("result_not_assessable", "An incomplete execution cannot support an empirical direction")
        _validate_outcome_disposition(
            "result_assessment",
            payload.get("outcome_disposition", "positive_supported"),
            payload["claims"],
            exec_statuses={r.get("execution_status") for r in results_by_id.values()},
            verified_result_ids={a["result_id"] for a in analyses_by_id.values() if a["verification"]["status"] == "verified"},
            succeeded_result_ids={rid for rid, r in results_by_id.items() if r.get("execution_status") == "succeeded"},
        )
    else:
        if payload["proposal_version_id"] not in parents or not set(payload["assessment_version_ids"]) <= set(parents):
            raise FrameworkError("dependency_mismatch", "Synthesis needs its exact Proposal and assessments")
        actual = inventory(service, payload["proposal_version_id"])
        if set(payload["experiment_ids"]) != {v["id"] for v in actual}:
            raise FrameworkError("experiment_disclosure_missing", "Synthesis must include every relevant execution commitment")
        disclosed = {d.get("experiment_id") for d in payload["disclosures"]}
        if not {v["id"] for v in actual} <= disclosed:
            raise FrameworkError("experiment_disclosure_missing", "Every experiment needs an explicit disposition")
        if len(disclosed) != len(payload["disclosures"]):
            raise FrameworkError("experiment_disclosure_invalid", "Each experiment has one complete disclosure")
        for entry in actual:
            disclosure = next(d for d in payload["disclosures"] if d["experiment_id"] == entry["id"])
            if set(disclosure.get("result_ids", [])) != set(entry["result_ids"]) or set(disclosure.get("execution_statuses", [])) != set(entry["execution_statuses"]):
                raise FrameworkError("experiment_disclosure_invalid", "Disclosure must reproduce all saved result identities and execution statuses")
        accepted_claims = {}
        exec_statuses: set[str] = set()
        verified_result_ids: set[str] = set()
        succeeded_result_ids: set[str] = set()
        for entry in actual:
            exec_statuses.update(entry.get("execution_statuses") or ())
            for res in entry.get("results") or ():
                if res.get("execution_status") == "succeeded":
                    succeeded_result_ids.add(res["id"])
            for an in entry.get("analyses") or ():
                if (an.get("verification") or {}).get("status") == "verified":
                    verified_result_ids.add(an["result_id"])
        for identity in payload["assessment_version_ids"]:
            assessment = service.get_version(identity)
            for claim in assessment["payload"]["claims"]:
                accepted_claims[claim["claim_id"]] = claim
            for rid in assessment["payload"].get("result_ids") or ():
                res = _get_fact(service.conn, rid)
                if res:
                    exec_statuses.add(res.get("execution_status"))
                    if res.get("execution_status") == "succeeded":
                        succeeded_result_ids.add(rid)
            for aid in assessment["payload"].get("analysis_ids") or ():
                an = _get_fact(service.conn, aid)
                if an and (an.get("verification") or {}).get("status") == "verified":
                    verified_result_ids.add(an["result_id"])
        for claim in payload["claims"]:
            if accepted_claims.get(claim["claim_id"]) != claim:
                raise FrameworkError("claim_unbound", "Synthesis claims must reproduce exact independently assessed claims")
        _validate_outcome_disposition(
            "study_synthesis",
            payload.get("outcome_disposition", "positive_supported"),
            payload["claims"],
            exec_statuses=exec_statuses,
            verified_result_ids=verified_result_ids,
            succeeded_result_ids=succeeded_result_ids,
        )
        materials.append(material(service, "experiment_inventory", payload["proposal_version_id"]))
    return materials
