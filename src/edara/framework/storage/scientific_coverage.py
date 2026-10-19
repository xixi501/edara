"""Read-only, source-bound exploration facts for independent design coverage.

These facts authorize neither a new request nor scientific acceptance. Historical
requests remain owned by their original run, task, consumption and budget.
"""
from __future__ import annotations

import json

from ..domain.contracts import FrameworkError
from ..domain.science import TaskPackage
from ..domain.workspace import ScopedBlob, Task
from .run_repository import RunBlobs
from .science_sources import digest

VERSION = "edara.scientific-coverage/v1"


def enabled(settings):
    return settings.get("scientific_coverage_contract") == VERSION


def _error(message):
    raise FrameworkError("material_coverage", message)


def _identity(message):
    raise FrameworkError("identity_conflict", message)


def _search_fact(repo, db, row, question, forbidden):
    """Recompute a recorded search from its exact original response and grant."""
    run_id, task_id = row["run_id"], row["task_id"]
    task_row = db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?", (run_id, task_id)).fetchone()
    package_row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (run_id, task_id)).fetchone()
    if task_row is None or package_row is None:
        _identity("A recorded search lost its original task or package")
    task = Task.model_validate_json(task_row[0])
    package = TaskPackage.model_validate_json(package_row[0])
    if package.question != question:
        return None  # A matching target label cannot authorize another question.
    if (task.run_id, task.task_id, task.target_id, task.package_id) != (
            package.run_id, package.task_id, package.target_id, package.package_id):
        _identity("A recorded search has inconsistent original task authorization")
    if task.work_kind != "acquire" or "search" not in task.allowed_capabilities:
        _identity("A recorded search lacks an authorized acquisition task")
    operation = db.execute("SELECT * FROM operations WHERE operation_id=?", (row["operation_id"],)).fetchone()
    if operation is None or (operation["run_id"], operation["task_id"], operation["kind"], operation["campaign_id"]) != (
            run_id, task_id, "search", repo._info(db)["campaign_id"]):
        _identity("A recorded search lost its original search operation")
    if (operation["phase"] != "received" or not operation["response_ref"] or operation["cost"] is None
            or operation["hold"] or operation["slot_active"]):
        return None  # Failed/unknown/unsettled sends are never exploration proof.
    blobs = RunBlobs(repo.workspace.root / "runs" / run_id / "blobs", run_id)
    request_ref = ScopedBlob.model_validate_json(operation["request_ref"])
    response_ref = ScopedBlob.model_validate_json(operation["response_ref"])
    request, response = blobs.get(request_ref), blobs.get(response_ref)
    if request.get("task") is not None and request["task"] != task.model_dump(mode="json"):
        _identity("Search request task differs from its original authorization")
    query_request = request.get("request", request)
    provider, query = query_request.get("provider"), query_request.get("query")
    from ..literature.authorization import authorize_query
    authorize_query(package, provider, query)
    payload = response.get("payload")
    if not isinstance(payload, dict) or (payload.get("provider"), payload.get("query")) != (provider, query) or "raw" not in payload:
        _identity("Search response differs from the recorded provider/query request")
    data = json.loads(row["data"])
    if data.get("status") == "failed" or payload.get("diagnostic"):
        return None
    from ..providers.literature import normalize_search
    from ..providers.live_literature import authorized_candidates, identity_hashes
    frozen = db.execute("SELECT data FROM live_configs WHERE run_id=?", (run_id,)).fetchone()
    if frozen:
        from ..domain.live import LiveRunConfig
        policy = LiveRunConfig.model_validate_json(frozen[0]).retrieval
        normalized = authorized_candidates(policy, provider, payload["raw"])
    else:
        normalized = normalize_search(provider, payload["raw"])
    expected = {"search_id": "search-" + digest([run_id, operation["operation_id"]])[:24],
        "operation_id": operation["operation_id"], "provider": provider, "query": query,
        "status": "ok" if normalized else "empty", "candidates": [c.model_dump(mode="json") for c in normalized], "error": None}
    if data != expected or row["search_id"] != expected["search_id"]:
        _identity("Recorded search differs from its normalized original provider response")
    consumed = db.execute("SELECT run_id,owner_id FROM consumption WHERE operation_id=?", (operation["operation_id"],)).fetchone()
    if consumed is None or tuple(consumed) != (run_id, row["search_id"]):
        _identity("Recorded search lost its exact original consumption binding")
    if any(forbidden.intersection(identity_hashes(candidate)) for candidate in normalized):
        return None  # Do not disclose a newly forbidden target through history.
    sent = db.execute("SELECT at FROM rate_events WHERE operation_id=? AND number=?",
                      (operation["operation_id"], operation["send_count"])).fetchone()
    fact = {"run_id": run_id, "task_id": task_id, **data,
        "target_id": package.target_id, "question_sha256": digest(package.question),
        "search_sha256": digest(data), "request_sha256": request_ref.sha256,
        "response_sha256": response_ref.sha256, "raw_sha256": digest(payload["raw"]),
        "package_sha256": digest(json.loads(package_row[0])),
        "executed_at": sent[0] if sent else None,
        "authorization": {"allowed_providers": list(package.allowed_providers), "query_scope": package.query_scope,
            "query_terms": list(package.query_terms), "gap_ids": [gap.gap_id for gap in package.gaps]}}
    return {**fact, "proof_sha256": digest(fact)}


def search_catalog(repo, db, target_id):
    """Exact same-campaign/question history; safe in a read-only transaction."""
    settings = json.loads(repo._question(db, target_id)["data"])
    from .live_binding import config_for
    config = config_for(repo, db)
    forbidden = set(config.retrieval.forbidden_identity_hashes) if config else set()
    facts = []
    for row in db.execute("SELECT s.* FROM searches s JOIN runs r USING(run_id) JOIN tasks t USING(run_id,task_id) "
            "WHERE r.campaign_id=? AND json_extract(t.data,'$.target_id')=? ORDER BY s.run_id,s.search_id",
            (repo._info(db)["campaign_id"], target_id)):
        fact = _search_fact(repo, db, row, settings["question"], forbidden)
        if fact is not None:
            facts.append(fact)
    value = {"contract": VERSION, "target_id": target_id, "question_sha256": digest(settings["question"]),
        "searches": facts,
        "meaning": "Verified historical query facts, not novelty or sufficiency. Timestamps are send times, not publication-date coverage. Empty results do not establish absence of prior work."}
    value["scope_fingerprint"] = search_scope(value)
    return {**value, "fingerprint": digest(value)}


def search_scope(catalog):
    """Equivalent requests/results do not buy new scientific progress."""
    facts = {digest([item["provider"], item["query"], item["status"], item["candidates"]])
             for item in catalog["searches"]}
    return digest([catalog["target_id"], catalog["question_sha256"], sorted(facts)])


def catalog_current(frozen, current):
    if not isinstance(frozen, dict) or frozen.get("contract") != VERSION:
        return False
    if frozen.get("fingerprint") != digest({key: value for key, value in frozen.items() if key != "fingerprint"}):
        return False
    if frozen.get("scope_fingerprint") != search_scope(frozen) or search_scope(frozen) != search_scope(current):
        return False
    actual = {(item["run_id"], item["search_id"]): item for item in current["searches"]}
    # Original request facts remain exact even when a later identical search
    # adds another audit receipt without changing the scientific scope.
    return all(actual.get((item["run_id"], item["search_id"])) == item for item in frozen["searches"])


def modules_scope(modules):
    """Source content, disposition and mapped objects; never execution IDs."""
    fields = ("source_id", "document_id", "module_id", "module_kind", "status", "span_ids",
        "artifact_ids", "artifact_bindings", "source_revision", "raw_sha256", "text_sha256", "parser_sha256",
        "document_fingerprint", "source_references")
    return digest(sorted({digest({key: item[key] for key in fields}) for item in modules}))


def candidate_scope(candidate, catalog):
    """Bind a reviewer judgment to one candidate version and research question."""
    return digest({"candidate_id": candidate["artifact_id"], "candidate_version": candidate["version"],
        "candidate_content_sha256": digest(candidate["data"]), "target_id": catalog["target_id"],
        "question_sha256": catalog["question_sha256"]})


def validate_exploration(repo, db, task, package, assessment, coverage, records):
    frozen = (package.material_coverage or {}).get("scientific_exploration")
    if not catalog_current(frozen, search_catalog(repo, db, task.target_id)):
        raise FrameworkError("stale_dependency", "Exploration facts changed from the Reviewer frozen package")
    exploration = coverage.exploration
    if exploration is None:
        _error("An independent exploration judgment is required; missing exploration must remain an explicit gap")
    candidate = repo._proposal_record(db, assessment.candidate_id)
    if (exploration.candidate_id, exploration.candidate_version, exploration.candidate_content_sha256,
            exploration.scope_sha256) != (candidate["artifact_id"], candidate["version"], digest(candidate["data"]), candidate_scope(candidate, frozen)):
        raise FrameworkError("version_mismatch", "Exploration judgment must copy the assigned candidate version and scope")
    if not exploration.reason.strip() or not exploration.time_range.strip():
        _error("Exploration must explain current applicability and the actual time-range limitations")
    available = {(item["run_id"], item["search_id"]): item for item in frozen["searches"]}
    references = {(item.run_id, item.search_id): item for item in exploration.search_refs}
    if len(references) != len(exploration.search_refs):
        _error("Exploration search references must be unique")
    for key, reference in references.items():
        if key not in available or reference.proof_sha256 != available[key]["proof_sha256"]:
            _error("Exploration cites an unavailable, failed, unknown or changed search proof")
    expected = {(run, search, candidate["record_id"]) for run, search in references
                for candidate in available[(run, search)]["candidates"]}
    screened = {(item.run_id, item.search_id, item.record_id): item for item in exploration.screenings}
    if len(screened) != len(exploration.screenings) or set(screened) != expected:
        _error("Independently screen every result of each cited search exactly once")
    if any(not item.reason.strip() for item in screened.values()):
        _error("Search-result relevance and exclusion require concrete reasons")
    dimensions = {item.dimension: item for item in coverage.dimensions}
    if exploration.judgment == "adequate":
        if not references or exploration.needed_fact:
            _error("Adequate exploration requires actual search proof and cannot hide an unresolved gap")
        contribution = assessment.contribution
        if (contribution is None or not contribution.nearest_work or contribution.needed_fact
                or not contribution.knowledge_gain.strip() or not contribution.reason.strip()):
            _error("Search results alone cannot establish adequacy without an inspected nearest-work comparison")
        from .contribution_review import validate_evidence
        validate_evidence(repo, db, assessment, records)
    else:
        if not exploration.needed_fact or not exploration.needed_fact.strip():
            _error("Unverified or limited exploration must state the missing research fact")
        if dimensions["related_work"].judgment != "gap":
            _error("Unverified or limited exploration must keep related_work as a blocking material gap")


def validate_modules(repo, db, task, package, assessment, coverage, records, reads):
    """Cover the actual author directory without treating it as exhaustive."""
    from .science_submission import extraction_modules, verify_extraction_module
    state = package.material_coverage
    modules = state.get("extraction_modules")
    if modules is None or modules_scope(modules) != modules_scope(extraction_modules(repo, db, task.target_id)):
        raise FrameworkError("stale_dependency", "Source-module directory changed from the Reviewer package")
    for module in modules:
        verify_extraction_module(repo, db, module)
    if coverage.module_coverage is None:
        _error("Independent module coverage is required, including omissions in the author directory")
    relevant = {item.source_id for item in coverage.sources if item.judgment == "relevant"}
    sources = {item["source_id"]: item for item in state["sources"]}
    declared = {(item["source_id"], item["document_id"], item["module_id"]): item
                for item in modules if item["source_id"] in relevant}
    judgments = {(item.source_id, item.document_id, item.module_id): item for item in coverage.module_coverage}
    if len(judgments) != len(coverage.module_coverage) or not declared.keys() <= judgments.keys():
        _error("Review every declared module of each relevant source exactly once")
    by_span = {item.span_id: item.document_id for item in reads}
    obligations = {item.key: item for item in assessment.obligations}
    for key, item in judgments.items():
        if item.source_id not in sources or sources[item.source_id]["document_id"] != item.document_id:
            _error("Module coverage must bind a frozen source and its exact document revision")
        if not item.reason.strip() or not item.span_ids or any(by_span.get(span) != item.document_id for span in item.span_ids):
            raise FrameworkError("unread_source", "Module judgments require a reason and actual reads from the exact original document")
        if key in declared and item.module_kind != declared[key]["module_kind"]:
            _error("A declared module cannot silently change its classification")
        if key not in declared and item.judgment not in {"gap", "excluded"}:
            _error("A newly identified omitted module must remain an explicit gap or justified exclusion")
        if (key in declared and item.judgment in {"supporting", "contradictory", "deferred"}
                and not set(item.evidence_ids).intersection(declared[key]["artifact_ids"])):
            _error("A substantive module judgment must inspect its mapped scientific objects, not borrow another module from the same paper")
        if key in declared and declared[key]["status"] != "extracted" and item.judgment not in {"gap", "excluded"}:
            _error("Unextracted source modules must remain gaps or justified exclusions; future experiments cannot replace existing literature facts")
        if not set(item.evidence_ids) <= records.keys():
            raise FrameworkError("unread_source", "Module evidence must be actually delivered to this Reviewer")
        for identity in item.evidence_ids:
            record = records[identity]
            if record["kind"] not in {"atom", "statement", "relation"} or not repo._artifact_usable(db, record):
                raise FrameworkError("unreviewed_evidence", "Module evidence must be current independently source-reviewed science")
            documents = {read["document_id"] for read in record.get("dependencies", ())}
            if item.document_id not in documents or not documents <= set(by_span.values()):
                raise FrameworkError("unread_source", "Module evidence must bind the original reread source documents")
        if item.judgment in {"supporting", "contradictory"}:
            if not item.evidence_ids or item.needed_fact or item.obligation_keys:
                _error("A substantive module judgment needs reviewed evidence and cannot hide an unresolved gap")
        elif item.judgment == "gap":
            if not item.needed_fact or not item.needed_fact.strip():
                _error("An unprocessed or missing module must identify the concrete missing research fact")
        elif item.judgment == "deferred":
            if item.module_kind in {"method", "related_work"} or not item.obligation_keys or item.needed_fact or not item.evidence_ids:
                raise FrameworkError("validation_obligation", "Unread core modules cannot be deferred as future validation")
            if not set(item.obligation_keys) <= obligations.keys():
                raise FrameworkError("validation_obligation", "Deferred modules require complete existing validation obligations")
            affected = {assessment.candidate_id, item.source_id, item.module_id, *item.evidence_ids}
            if any(not affected.intersection(obligations[key].affected_ids) for key in item.obligation_keys):
                raise FrameworkError("validation_obligation", "Deferred modules must bind the actual candidate or source module")
        elif item.needed_fact or item.obligation_keys:
            _error("Excluded modules cannot hide required facts or validation obligations")
    for source_id in relevant:
        if sources[source_id]["document_id"] is None:
            continue  # The six-dimension unavailable-source gap remains binding.
        source_modules = [item for item in coverage.module_coverage if item.source_id == source_id]
        if not source_modules:
            _error("A relevant source without an author module directory needs an explicit read-bound omission gap")
        if not any(key[0] == source_id for key in declared) and not any(item.judgment == "gap" for item in source_modules):
            _error("An absent author directory cannot be accepted through an empty or excluded-only review")
