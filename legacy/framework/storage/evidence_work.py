"""Policy-bound evidence work; execution records never become scientific evidence."""
import json

from ..domain.contracts import FrameworkError
from ..domain.science import DocumentRevision
from ..domain.workspace import AcquisitionRequest
from .science_sources import digest
from .run_repository import dump

VERSION = "edara.evidence-work/v1"


def span_binding(document, span):
    return digest({"raw": document.raw.sha256, "text": span.text_sha256, "page": span.page,
        "end_page": span.end_page, "bbox": span.bbox, "kind": span.kind,
        "origin": span.origin, "uncertain": span.uncertain})


def enabled(repo, db, target):
    return json.loads(repo._question(db, target)["data"]).get("evidence_work_contract") == VERSION


def outcomes(repo, db, target):
    from .scientific_validation import configuration, run_scope
    validation = configuration(repo, db, target)
    return [json.loads(row[0]) for row in db.execute(
        "SELECT m.value,t.run_id FROM tasks t JOIN metadata m ON m.key='evidence-outcome:'||t.task_id "
        "JOIN runs r ON r.run_id=t.run_id WHERE r.campaign_id=? AND json_extract(t.data,'$.target_id')=? "
        "ORDER BY t.rowid", (repo._info(db)["campaign_id"], target))
        if validation is None or run_scope(db, row[1], target) == validation["validation_scope"]]


def scope(view):
    validation = view.get("scientific_validation")
    if validation and not validation["search_completed"]:
        return {"gap_ids": [validation["exploration_gap_id"]], "methods": ["external_search"],
            "meaning": "This authorized validation must first execute scoped literature search; old history and local PDFs do not satisfy this execution obligation."}
    return {"gap_ids": [g["gap_id"] for g in view["gaps"] if g["status"] == "open"],
        "methods": ["reread", "external_search", "reliable_view"] if view.get("supplemental_search", True)
            else ["reread", "reliable_view"],
        "meaning": "Policy must specify exact gaps, method, target sources/objects and expected evidence change. Local fulltext availability is not gap sufficiency."}


def bind(repo, db, task, package, draft, decision_id):
    if task.work_kind != "acquire" or not enabled(repo, db, task.target_id):
        return package
    request = draft.acquisition
    from .scientific_validation import state as validation_state
    validation = validation_state(repo, db, task.target_id)
    if validation and not validation["search_completed"] and (request is None or
            request.method != "external_search" or set(request.gap_ids) != {validation["exploration_gap_id"]}):
        raise FrameworkError("illegal_action", "The first validation acquisition must bind its actual search obligation")
    gaps = {g.gap_id: g for g in repo._gaps(db, task.target_id) if g.status == "open"}
    if request is None or len(set(request.gap_ids)) != len(request.gap_ids) or not set(request.gap_ids) <= gaps.keys():
        raise FrameworkError("illegal_action", "Acquisition requires an explicit current gap-bound Policy request")
    settings = json.loads(repo._question(db, task.target_id)["data"])
    if request.method == "external_search" and (not package.allowed_providers or not settings.get("material_protocol", {}).get("supplemental_search", True)):
        raise FrameworkError("illegal_action", "External search is not authorized")
    allowed = {*package.source_ids, *package.document_ids, *package.artifact_ids, *package.context_artifact_ids,
        *(s.span_id for d in repo._target_documents(db, task.target_id) for s in d.spans)}
    if not set(request.target_ids) <= allowed:
        raise FrameworkError("illegal_action", "Acquisition targets exceed the frozen material scope")
    intent = {"schema_version": VERSION, "decision_id": decision_id, "reason": draft.reason,
        "request": request.model_dump(mode="json"), "gaps": [gaps[key].model_dump(mode="json") for key in request.gap_ids],
        "previous_attempts": [{"task_id":item["task_id"], "request":item["intent"]["request"],
            "method_fulfilled":item["method_fulfilled"], "complete_record":"package.acquisition_outcomes by task_id"}
            for item in outcomes(repo, db, task.target_id)]}
    review_ids = {identity for key in request.gap_ids for identity in gaps[key].original_review_ids}
    originals = []
    for identity in sorted(review_ids):
        row = db.execute("SELECT data FROM science_reviews WHERE run_id=? AND review_id=?", (repo.run_id, identity)).fetchone()
        if row:
            originals.append(json.loads(row[0]))
        else:
            from .scientific_continuation import inherited_source_review
            inherited = inherited_source_review(repo, db, identity)
            if inherited is not None:
                originals.append(inherited)
            elif getattr(repo, "proposal", False):
                originals.append(repo._any_artifact(db, identity))
    intent["original_reviews"] = originals
    from .source_review_feedback import states
    intent["submission_failures"] = [{"task_id": item["original_task_id"], "status": item["status"],
        "diagnostics": item["feedback"]["diagnostics"]} for item in states(repo, db, task.target_id) if item["status"] != "handled"]
    return package.model_copy(update={"gaps": tuple(gaps[key] for key in request.gap_ids),
        "acquisition_intent": intent})


def record_outcome(repo, db, task, package, draft, reads):
    intent = package.acquisition_intent
    if intent is None:
        return
    request = AcquisitionRequest.model_validate(intent["request"])
    results = {item.gap_id: item for item in draft.gap_results}
    if len(results) != len(draft.gap_results) or set(results) != set(request.gap_ids):
        raise FrameworkError("acquisition_coverage", "Report exactly one gap_result for every assigned gap")
    documents = repo._target_documents(db, task.target_id)
    by_id = {s.span_id: s for d in documents for s in d.spans}
    bindings = {s.span_id: span_binding(d,s) for d in documents for s in d.spans}
    explicit = {json.loads(row[0]).get("span_id") for row in db.execute(
        "SELECT args FROM tools WHERE run_id=? AND task_id=? AND name='read_span'", (repo.run_id, task.task_id))}
    delivered = {r.span_id for r in reads} & explicit & by_id.keys()
    searches = [json.loads(row[0]) for row in db.execute("SELECT data FROM searches WHERE run_id=? AND task_id=? ORDER BY rowid", (repo.run_id, task.task_id))]
    operations = [dict(row) for row in db.execute(
        "SELECT operation_id,kind,phase,send_count FROM operations WHERE run_id=? AND task_id=? AND kind IN ('search','fetch') ORDER BY rowid", (repo.run_id, task.task_id))]
    new_docs = [d.document_id for d in documents if d.document_id not in package.document_ids]
    acquired = {row[0] for row in db.execute("SELECT source_id FROM task_sources WHERE run_id=? AND task_id=?", (repo.run_id,task.task_id))}
    acquired_spans = {s.span_id for d in documents if d.source_id in acquired for s in d.spans}
    previous = outcomes(repo, db, task.target_id)
    reliable_views = sorted(key for key in delivered if by_id[key].source_view and not by_id[key].uncertain)
    fulfilled = bool(searches) if request.method == "external_search" else bool(reliable_views) if request.method == "reliable_view" else bool(delivered)
    mapped = []
    snapshot = {}
    for key in request.gap_ids:
        result = results[key]
        if not set(result.span_ids) <= delivered:
            raise FrameworkError("unread_source", "Gap results must cite explicitly read, actually delivered current spans")
        gap = next(g for g in package.gaps if g.gap_id == key)
        affected = {s for identity in gap.affected_ids if db.execute(
            "SELECT 1 FROM science_artifacts WHERE run_id=? AND artifact_id=?", (repo.run_id, identity)).fetchone()
            for s in repo._artifact_spans(db, identity)}
        unreliable = any(by_id[s].uncertain for s in affected if s in by_id)
        from .review_workflow import source_work
        _, state = source_work(repo,db,task.target_id,"acquire", {"gap_ids":[key],"method":request.method}, _snapshot=snapshot)
        gap_binding = digest(state["gaps"])
        consumed = {value for work in previous for item in work["gap_results"]
            if item.get("gap_binding") == gap_binding or item["gap_id"] == key
            for value in item.get("evidence_bindings", ())}
        eligible = sorted(s for s in result.span_ids if fulfilled and result.status == "evidence_found"
            and not by_id[s].uncertain and bindings[s] not in consumed
            and (request.method != "external_search" or s in acquired_spans))
        mapped.append({**result.model_dump(mode="json"), "eligible_extract_span_ids": eligible,
            "gap_binding": gap_binding,
            "evidence_bindings": sorted({bindings[s] for s in eligible}),
            "evidence_change": bool(eligible), "source_quality_improved": bool(unreliable and eligible)})
    outcome = {"schema_version": VERSION, "run_id":repo.run_id, "target_id":task.target_id,
        "task_id": task.task_id, "decision_id": intent["decision_id"],
        "intent": {key: value for key, value in intent.items() if key != "previous_attempts"},
        "report": draft.text, "searches": searches, "operations": operations,
        "explicit_read_span_ids": sorted(delivered), "reliable_view_span_ids": reliable_views,
        "new_document_ids": new_docs, "method_fulfilled": fulfilled, "gap_results": mapped,
        "meaning": "Verified work record plus author explanation; not scientific evidence, approval or gap closure."}
    from .scientific_coverage import enabled as scientific_enabled
    if scientific_enabled(json.loads(repo._question(db, task.target_id)["data"])):
        outcome["method_fulfilled_meaning"] = "The method was attempted; this is not independent exploration adequacy. Failed and unknown results cannot establish coverage."
    db.execute("INSERT INTO metadata VALUES (?,?)", ("evidence-outcome:" + task.task_id, dump(outcome)))


def _unconfirmed_review(repo, db, run_id, task_id):
    """A different artifact/run cannot purchase a replacement for an unknown send."""
    from .run_repository import RunBlobs
    from ..domain.workspace import ScopedBlob
    from ..domain.live import RawModelResponse, PreparedModelCall, LiveRunConfig
    from ..domain.workspace import Task
    import base64
    from ..providers.live import _canonical

    blobs = RunBlobs(repo.workspace.root / "runs" / run_id / "blobs", run_id)
    for row in db.execute("SELECT * FROM operations WHERE run_id=? AND task_id=?", (run_id, task_id)):
        if row["slot_active"] or row["phase"] in {"dispatching", "outcome_unknown"}:
            return True
        if not row["send_count"] or row["phase"] == "not_sent":
            continue
        # A parsed, settled response is an existing kernel fact. Unparsed or
        # unsettled outcomes require the actual immutable capture, not a label.
        if row["phase"] == "received" and row["response_ref"] and row["cost"] is not None and not row["hold"]:
            continue
        raw_row = db.execute("SELECT reference FROM operation_raw_responses WHERE operation_id=?",
                             (row["operation_id"],)).fetchone()
        if not row["response_ref"] and raw_row is None:
            return True
        request = blobs.get(ScopedBlob.model_validate_json(row["request_ref"]))
        saved = json.loads(db.execute("SELECT data FROM tasks WHERE run_id=? AND task_id=?", (run_id, task_id)).fetchone()[0])
        if request.get("task") is not None and request["task"] != saved:
            raise FrameworkError("identity_conflict", "Historical review response has a different task binding")
        if row["response_ref"]:
            blobs.get(ScopedBlob.model_validate_json(row["response_ref"]))
        if raw_row is not None:
            raw = RawModelResponse.model_validate(blobs.get(ScopedBlob.model_validate_json(raw_row[0])))
            prepared = PreparedModelCall.model_validate(request["prepared_call"])
            if repo.workspace.identity["mode"] == "live":
                from langchain_core.messages import messages_from_dict
                from ..providers.live import verify_prepared_call
                from .live_binding import select_profile
                frozen = db.execute("SELECT data FROM live_configs WHERE run_id=?", (run_id,)).fetchone()
                if frozen is None:
                    raise FrameworkError("identity_conflict", "Historical live review lost its frozen configuration")
                _, profile = select_profile(LiveRunConfig.model_validate_json(frozen[0]),
                    Task.model_validate(saved), request.get("model_identity"))
                verify_prepared_call(profile, prepared, messages=messages_from_dict(request["messages"]),
                    tools=request["tools"], parameters=request.get("capacity_parameters"))
            if (raw.request_fingerprint != prepared.request_fingerprint
                    or prepared.quote.model_dump(mode="json") != json.loads(row["quote"])
                    or (prepared.account_id, prepared.rate_group) != (row["account_id"], row["rate_group"])
                    or base64.b64decode(prepared.wire_base64, validate=True) != _canonical(prepared.body)):
                raise FrameworkError("identity_conflict", "Historical review raw response lost its original request binding")
    return False


def reviewable(repo, db, target, artifacts):
    """Current failed submissions keep feedback scope; history is not a verdict."""
    if not artifacts or not enabled(repo, db, target):
        return artifacts
    from .research_progress import lineage_for
    lineage = lineage_for(repo,db,target)
    runs = ({row[0] for row in db.execute("SELECT run_id FROM research_run_bindings WHERE lineage_id=?",(lineage,))}
        if lineage else {row[0] for row in db.execute("SELECT run_id FROM runs WHERE campaign_id=?",(repo._info(db)["campaign_id"],))})
    bundles = {}
    def source_scope(run, identity):
        if run not in bundles:
            records = {row["artifact_id"]:json.loads(row["data"]) for row in db.execute(
                "SELECT artifact_id,data FROM science_artifacts WHERE run_id=?",(run,))}
            documents = [DocumentRevision.model_validate_json(row[0]) for row in db.execute("SELECT data FROM documents WHERE run_id=?",(run,))]
            bundles[run] = records, {s.span_id:span_binding(d,s) for d in documents for s in d.spans}
        records, spans = bundles[run]
        artifact = records[identity]
        if artifact["kind"] == "relation":
            return source_scope(run,artifact["data"]["atom_id"]) | source_scope(run,artifact["data"]["statement_id"])
        return {spans[key] for key in artifact["data"].get("span_ids", ())}
    failed = []
    for run in sorted(runs):
        for row in db.execute("SELECT p.data,p.task_id,f.code FROM packages p LEFT JOIN failures f USING(run_id,task_id) "
                "JOIN tasks t USING(run_id,task_id) WHERE p.run_id=? AND json_extract(t.data,'$.target_id')=? "
                "AND json_extract(t.data,'$.work_kind')='review'", (run,target)):
            # Preserve the same-run correction lane. Historical failures with
            # no committed verdict do not scientifically reject new objects,
            # regardless of their error code or overlapping source citations.
            if not (run == repo.run_id and row["code"] is not None) and not _unconfirmed_review(repo, db, run, row["task_id"]):
                continue
            for key in json.loads(row[0]).get("review_artifact_ids", ()):
                if db.execute("SELECT 1 FROM science_reviews WHERE run_id=? AND artifact_id=?",(run,key)).fetchone():
                    continue  # A valid successor resolved this submission failure.
                cited = source_scope(run,key)
                failed.append((bundles[run][0][key]["kind"],cited))
    mapped = {}
    def adopted_change(artifact, old, current):
        # Only evidence earned by explicit gap-bound acquisition and delivered
        # in this author's frozen package can distinguish a genuine new source
        # scope. A new ID, rewrite or arbitrary extra citation cannot do so.
        identity = artifact["artifact_id"]
        if identity not in mapped:
            # Identical objects keep their first task_id; artifact_tasks records
            # every author who actually resubmitted that same immutable object.
            packages = [json.loads(row[0]) for row in db.execute(
                "SELECT p.data FROM artifact_tasks a JOIN packages p USING(run_id,task_id) "
                "WHERE a.run_id=? AND a.artifact_id=?", (repo.run_id,identity))]
            mapped[identity] = {binding for package in packages for work in package.get("acquisition_outcomes", ())
                if work.get("schema_version") == VERSION
                for item in work["gap_results"] for binding in item.get("evidence_bindings", ())}
        return bool((current - old) & mapped[identity])
    result = []
    for artifact in artifacts:
        current = source_scope(repo.run_id, artifact["artifact_id"])
        if not any(artifact["kind"] == kind and (current <= old
                or old <= current and not adopted_change(artifact, old, current)) for kind,old in failed):
            result.append(artifact)
    return result
