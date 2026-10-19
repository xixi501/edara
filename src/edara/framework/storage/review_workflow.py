"""Read-only work explanations and append-only source-work admission."""
import json
from ..domain.contracts import FrameworkError
from .science_sources import digest
from .run_repository import dump
from .review_corrections import VERSION, enabled


def source_work(repo, db, target_id, kind, request=None, *, _snapshot=None):
    from .research_progress import _materials, lineage_for
    snapshot = {} if _snapshot is None else _snapshot
    if not snapshot:
        snapshot.update(materials=_materials(db,repo.run_id), documents=repo._target_documents(db,target_id),
            artifacts=repo._target_artifacts(db,target_id), gaps=repo._gaps(db,target_id),
            source_reviews={row["review_id"]:json.loads(row["data"]) for row in db.execute(
                "SELECT review_id,data FROM science_reviews WHERE run_id=?",(repo.run_id,))})
    records, bindings, obligations = snapshot["materials"]
    docs = snapshot["documents"]
    sources = {doc.source_id: doc.raw.sha256 for doc in docs}
    def normalize(value):
        if isinstance(value, str): return bindings.get(value, sources.get(value, value))
        if isinstance(value, list): return [normalize(item) for item in value]
        if isinstance(value, dict): return {key:normalize(item) for key,item in value.items()
            if key not in {"gap_id", "resolution_id", "original_review_ids"}}
        return value
    from .evidence_work import enabled as evidence_enabled
    strict = evidence_enabled(repo, db, target_id)
    evidence = [{"content":bindings[a["artifact_id"]], "review_status":a["review_status"]}
                for a in snapshot["artifacts"] if a["artifact_id"] in bindings
                and a["kind"] in {"atom","statement","relation"} and repo._artifact_current(db,a)
                and (not strict or a["review_status"] != "not_reviewed")]
    gaps = []
    for gap in snapshot["gaps"]:
        if gap.status != "open": continue
        if request is not None and gap.gap_id not in request["gap_ids"]: continue
        bound = [item for identity in gap.original_review_ids for item in obligations.get(identity, ())
                 if item["affected"] in {bindings.get(key, key) for key in gap.affected_ids}]
        dimensions = [dimension["dimension"] for identity in gap.original_review_ids
            for dimension in (records.get(identity, {}).get("data", {}).get("material_coverage") or {}).get("dimensions", ())
            if dimension["judgment"] == "gap"]
        # Reviewer wording and duplicate labels do not refresh the same missing
        # evidence work. Unbound public research needs retain their actual text.
        source_verdicts = sorted({snapshot["source_reviews"][key]["verdict"] for key in gap.original_review_ids
            if key in snapshot["source_reviews"]}) if strict else []
        gaps.append({"affected":sorted(bindings.get(key,key) for key in gap.affected_ids),
            **({"source_verdicts":source_verdicts} if strict else {}),
            "obligations":sorted({digest(item):item for item in bound}.values(),key=digest), "dimensions":sorted(set(dimensions))}
            if bound or dimensions or source_verdicts else normalize(gap.model_dump(mode="json")))
    state = {"kind":kind, "question":json.loads(repo._question(db,target_id)["data"])["question"],
        "documents":sorted((doc.raw.sha256,doc.text.sha256) for doc in docs),
        "evidence":sorted({digest(item):item for item in evidence}.values(),key=digest),
        "gaps":sorted({digest(item):item for item in gaps}.values(),key=digest)}
    if request is not None:
        from .evidence_work import outcomes
        gap_binding = digest(state["gaps"])
        mapped = sorted({binding for work in outcomes(repo,db,target_id) for item in work["gap_results"]
            if item.get("gap_binding") == gap_binding or item["gap_id"] in request["gap_ids"]
            for binding in item.get("evidence_bindings", ())})
        # Unrelated papers, unreviewed rewrites and another gap's dispositions
        # cannot refresh this opportunity. Only its explicit evidence map can.
        state = {"kind": kind, "question": state["question"], "gaps": state["gaps"],
            "method": request["method"], "mapped_evidence": mapped}
    from .scientific_validation import configuration
    validation = configuration(repo, db, target_id)
    if validation is not None:
        state["validation_scope"] = validation["validation_scope"]
    lineage = lineage_for(repo,db,target_id) or repo._info(db)["campaign_id"] + ":" + target_id
    key = "proposal-source-work:" + lineage + ":" + digest(state)
    return key,state


def source_available(repo, db, target_id, kind):
    from .evidence_work import enabled as evidence_enabled
    if kind == "acquire" and evidence_enabled(repo, db, target_id):
        view = {"gaps": [g.model_dump(mode="json") for g in repo._gaps(db, target_id)], "target_id": target_id,
            "supplemental_search": json.loads(repo._question(db,target_id)["data"]).get("material_protocol",{}).get("supplemental_search",True)}
        return bool(acquisition_scopes(repo, db, view))
    key,_ = source_work(repo,db,target_id,kind)
    return db.execute("SELECT 1 FROM metadata WHERE key=?",(key,)).fetchone() is None


def acquisition_scopes(repo, db, view):
    from .evidence_work import scope
    grant = scope(view)
    result = []
    snapshot = {}
    for method in grant["methods"]:
        ids = []
        for gap in grant["gap_ids"]:
            key, _ = source_work(repo, db, view["target_id"], "acquire", {"gap_ids": [gap], "method": method}, _snapshot=snapshot)
            if not db.execute("SELECT 1 FROM metadata WHERE key=?", (key,)).fetchone():
                ids.append(gap)
        if ids:
            result.append({**grant, "gap_ids": ids, "methods": [method]})
    return result


def reserve_source(repo, db, task, package=None):
    from .evidence_work import enabled as evidence_enabled
    if task.work_kind not in {"acquire","resolve_gap"} or not (enabled(repo,db,task.target_id) or evidence_enabled(repo,db,task.target_id)): return
    intent = package.acquisition_intent if package is not None else None
    request = intent["request"] if intent else None
    requests = [{**request, "gap_ids": [gap]} for gap in request["gap_ids"]] if request else [None]
    reserved = set()
    for selected in requests:
        key,state = source_work(repo,db,task.target_id,task.work_kind,selected)
        if key in reserved:
            continue  # Multiple aliases in one task do not buy another opportunity.
        if db.execute("SELECT 1 FROM metadata WHERE key=?",(key,)).fetchone():
            raise FrameworkError("revision_no_progress","The same source work, evidence and unresolved issues were already admitted")
        db.execute("INSERT INTO metadata VALUES (?,?)",(key,dump({"run_id":repo.run_id,"task_id":task.task_id,"state":state})))
        reserved.add(key)


def resources(repo, db):
    campaign = repo._info(db)["campaign_id"]
    row = db.execute("SELECT limit_microusd,blocked FROM campaigns WHERE campaign_id=?",(campaign,)).fetchone()
    used = db.execute("SELECT COALESCE(SUM(cost),0)+COALESCE(SUM(hold),0) FROM operations WHERE campaign_id=?",(campaign,)).fetchone()[0]
    available = row[0]-used
    scope = db.execute("SELECT limit_microusd FROM scopes WHERE scope_id=?",("campaign:"+campaign+":generation",)).fetchone()
    if scope:
        spent = db.execute("SELECT COALESCE(SUM(o.cost),0)+COALESCE(SUM(o.hold),0) FROM operations o JOIN operation_scopes s USING(operation_id) WHERE s.scope_id=?",("campaign:"+campaign+":generation",)).fetchone()[0]
        available=min(available,scope[0]-spent)
    return {"available_microusd":max(0,available),"blocked":bool(row[1]),
        "boundary":"All holds count; actual complete-request quote and task/ancestor allowances are checked atomically before sending."}


def complete(view):
    p=view["proposal"]; manifest=p.get("manifest")
    return bool(manifest and manifest["status"]=="accepted" and manifest.get("method_id")
        and p.get("scientific_coverage_ready", True)
        and manifest.get("plan_id") and manifest.get("challenge_id")
        and p["review_pairs"].get(manifest.get("review_id"),{}).get("passed"))


def filter_actions(observation, actions):
    views=[v for v in observation.research if v["proposal"].get("review_loop_contract")==VERSION]
    if not views: return actions
    if all(complete(v) for v in views):
        return ([a for a in actions if a["action"] in {"wait","cancel"}] if observation.pending_task_ids else [{"action":"stop"}])
    resource_blocked=any(v["proposal"]["resources"]["blocked"] or v["proposal"]["resources"]["available_microusd"]<=0 for v in views)
    if resource_blocked:
        actions=[a for a in actions if a["action"] in {"wait","cancel","stop"}]
    useful=[a for a in actions if a["action"]!="stop"]
    return useful if useful else [{"action":"stop"}]
