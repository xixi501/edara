"""R5 validation and system-built material projections consumed by R1 ReviewPacket."""
from ..domain.contracts import FrameworkError
from .store import digest, get, public, values


def inventory(service, proposal_id):
    def root(identity):
        version = service.get_version(identity)
        if not version:
            return None
        if version["kind"] == "idea":
            return version["lineage_id"]
        return root(version["dependencies"][0]["version_id"]) if version["dependencies"] else None
    family_root = root(proposal_id)
    plans = {r[0] for r in service.conn.execute("SELECT version_id FROM research_versions WHERE kind='experiment_plan'")
             if root(service.get_version(r[0])["payload"]["proposal_version_id"]) == family_root}
    records = []
    allowed = set((service.current_contract() or {}).get("payload", {}).get("scope_rq_ids", []))
    for entry in values(service.conn, "commitments"):
        if entry["plan_version_id"] not in plans:
            continue
        results = [public(v) for v in values(service.conn, "result_manifests") if v["commitment_id"] == entry["id"]]
        ids = {r["id"] for r in results}
        analyses = [public(v) for v in values(service.conn, "analysis_results") if v["result_id"] in ids]
        plan_scope = set(service.get_version(entry["plan_version_id"])["payload"]["rq_ids"])
        item = {**public(entry), "results": results, "analyses": analyses,
                "result_ids": sorted(ids), "execution_statuses": sorted({r["execution_status"] for r in results} or {"not_collected"})}
        if not plan_scope <= allowed:
            item = {"id": entry["id"], "plan_version_id": entry["plan_version_id"], "result_ids": sorted(ids),
                    "execution_statuses": item["execution_statuses"], "scientific_material_omitted": "outside_current_scope",
                    "record_hash": digest(item)}
        records.append(item)
    return records


def material(service, kind, identity):
    if kind == "experiment_inventory":
        payload = inventory(service, identity)
    else:
        payload = public(get(service.conn, identity))
        if payload is None:
            raise FrameworkError("experiment_fact_missing", identity)
    return {"kind": kind, "id": identity, "payload": payload, "content_hash": digest(payload)}


def validate_version(service, kind, payload, dependencies):
    from ..policy.science import PolicyScienceService
    from .service import ExperimentService
    materials = []
    parents = {d["version_id"]: d for d in dependencies}
    if kind == "experiment_plan":
        if payload["proposal_version_id"] not in parents:
            raise FrameworkError("dependency_mismatch", "Plan must bind its declared exact Proposal")
        mandate = PolicyScienceService(service.conn)._mandate(payload["mandate_version"])
        if "experiment_plan" not in mandate["allowed_artifact_kinds"]:
            raise FrameworkError("experiment_not_authorized", "The mandate does not authorize experiments")
        if not payload["rq_ids"]:
            raise FrameworkError("invalid_scope", "A plan must identify its experimental question subset")
        if mandate.get("plan_proposal_version_id"):
            proposal = service.get_version(payload["proposal_version_id"])
            from ..policy.plan_completion import draft_authority
            closing_authority = draft_authority(service.conn, kind, [d['version_id'] for d in dependencies])
            if (payload["proposal_version_id"] != mandate["plan_proposal_version_id"] or not proposal
                    or service._version_issues(proposal) or not closing_authority and service.eligibility(proposal["version_id"])["qualification"] != "eligible"):
                raise FrameworkError("plan_proposal_mismatch", "Plan-only authority binds the exact current eligible Proposal")
            if not set(payload["rq_ids"]) <= set(proposal["payload"].get("rq_coverage", {})):
                raise FrameworkError("invalid_scope", "Plan questions must be covered by the authorized Proposal")
        prior_commitments = {c["id"] for c in inventory(service, payload["proposal_version_id"])}
        prior_results = {v["id"] for v in values(service.conn, "result_manifests") if v["commitment_id"] in prior_commitments}
        if not prior_results <= set(payload["exposed_result_ids"]):
            raise FrameworkError("result_exposure_missing", "Declare existing family results when designing a new experiment")
        for identity in payload["exposed_result_ids"]:
            exposed = get(service.conn, identity)
            if not exposed or exposed["fact_kind"] != "result_manifests":
                raise FrameworkError("result_unbound", identity)
            materials.append(material(service, "experiment_fact", identity))
        if payload["purpose"] == "confirmatory":
            # Exact reuse is detectable; broader independence remains a scientific review question.
            data_hashes = {v["content_hash"] for v in payload["data"]}
            for identity in payload["exposed_result_ids"]:
                result = get(service.conn, identity)
                earlier = service.get_version(result["plan_version_id"])["payload"]
                if (set(payload["units"]) & set(earlier["units"]) and
                    data_hashes == {v["content_hash"] for v in earlier["data"]}):
                    raise FrameworkError("evaluation_reused", "Already observed evaluation units cannot be presented as fresh confirmation")
    elif kind == "result_assessment":
        if payload["plan_version_id"] not in parents:
            raise FrameworkError("dependency_mismatch", "Assessment must bind its exact Plan")
        plan = service.get_version(payload["plan_version_id"])
        if not set(payload["rq_ids"]) <= set(plan["payload"]["rq_ids"]):
            raise FrameworkError("invalid_scope", "Assessment cannot expand its experiment question scope")
        for identity in payload["analysis_ids"]:
            analysis = get(service.conn, identity)
            if not analysis or analysis["fact_kind"] != "analysis_results" or analysis["plan_version_id"] != payload["plan_version_id"]:
                raise FrameworkError("analysis_unbound", identity)
            if analysis["result_id"] not in payload["result_ids"]:
                raise FrameworkError("analysis_unbound", "Analysis and claimed result differ")
            materials.append(material(service, "experiment_fact", identity))
        for identity in payload["result_ids"]:
            result = get(service.conn, identity)
            if not result or result["fact_kind"] != "result_manifests" or result["plan_version_id"] != payload["plan_version_id"]:
                raise FrameworkError("result_unbound", identity)
            materials.append(material(service, "experiment_fact", identity))
        for identity in payload["analysis_ids"]:
            implementation = get(service.conn, get(service.conn, identity)["implementation_id"])
            materials.append(material(service, "experiment_fact", implementation["id"]))
        for claim in payload["claims"]:
            if not set(claim["rq_ids"]) <= set(payload["rq_ids"]) or not set(claim["result_ids"]) <= set(payload["result_ids"]):
                raise FrameworkError("claim_unbound", claim["claim_id"])
            if claim["relation"] not in {"not_assessable", "inconclusive"} and any(not any(
                    get(service.conn, analysis)["result_id"] == identity and get(service.conn, analysis)["verification"]["status"] == "verified"
                    for analysis in payload["analysis_ids"]) for identity in claim["result_ids"]):
                raise FrameworkError("analysis_unverified", "Every empirical claim needs a verified analysis of its result")
            if claim["relation"] in {"supports", "contradicts"} and any(
                    get(service.conn, identity)["execution_status"] != "succeeded" for identity in claim["result_ids"]):
                raise FrameworkError("result_not_assessable", "An incomplete execution cannot support an empirical direction")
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
        for identity in payload["assessment_version_ids"]:
            assessment = service.get_version(identity)
            for claim in assessment["payload"]["claims"]:
                accepted_claims[claim["claim_id"]] = claim
        for claim in payload["claims"]:
            if accepted_claims.get(claim["claim_id"]) != claim:
                raise FrameworkError("claim_unbound", "Synthesis claims must reproduce exact independently assessed claims")
        materials.append(material(service, "experiment_inventory", payload["proposal_version_id"]))
    return materials
