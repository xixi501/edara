"""Read-only material projections and atomic independent-coverage admission.

The kernel checks bindings/coverage; all relevance and sufficiency judgments
come from the independent reviewer. No paper count implies scientific adequacy.
"""
from __future__ import annotations

import json
from ..domain.contracts import FrameworkError
from ..domain.coverage import COVERAGE_DIMENSIONS, MaterialCoverageReview
from ..domain.science import EvidenceGap
from .science_sources import digest
from .run_repository import dump


def enabled(settings):
    from .scientific_coverage import enabled as scientific_enabled
    return settings.get("material_coverage_required") is True or scientific_enabled(settings)


def material_state(repo, db, target_id):
    settings = json.loads(repo._question(db, target_id)["data"])
    if not enabled(settings):
        return None
    documents = {d.source_id: d for d in repo._target_documents(db, target_id)}
    artifacts = repo._target_artifacts(db, target_id)
    reads = [json.loads(r[0]) for r in db.execute(
        "SELECT r.data FROM science_reads r JOIN tasks t ON r.run_id=t.run_id AND r.task_id=t.task_id "
        "WHERE r.run_id=? AND json_extract(t.data,'$.target_id')=?", (repo.run_id, target_id))]
    from .scientific_continuation import inherited_reads
    inherited = inherited_reads(repo, db, target_id)
    screenings = {}
    for artifact in artifacts:
        if artifact["kind"] == "source_screening" and repo._artifact_current(db, artifact):
            data = artifact["data"]
            if data["source_id"] in documents and data["document_id"] == documents[data["source_id"]].document_id:
                screenings[data["source_id"]] = {"judgment": data["judgment"], "reason": data["reason"], "actor": "author"}
    # A later independent relevance judgment may reopen an author's excluded
    # original for reading/extraction. This never requires fetching it again.
    if getattr(repo, "proposal", False):
        reviews = [repo._any_artifact(db, r[0]) for r in db.execute(
            "SELECT artifact_id FROM proposal_artifacts WHERE run_id=? AND kind IN ('assessment','assessment_challenge') ORDER BY rowid", (repo.run_id,))]
        for review in reviews:
            if review["target_id"] != target_id or not review["current"]:
                continue
            for item in (review["data"].get("material_coverage") or {}).get("sources", ()):
                previous = screenings.get(item["source_id"])
                if item["judgment"] == "relevant" and previous and previous["judgment"] == "excluded":
                    screenings[item["source_id"]] = {"judgment": "relevant", "reason": item["reason"], "actor": "reviewer"}
    imports = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='user_material_imports'").fetchone():
        imports = {r["source_id"]: dict(r) for r in db.execute(
            "SELECT reference_id,source_id,document_id,error FROM user_material_imports WHERE run_id=?", (repo.run_id,))}
    sources = []
    for row in db.execute("SELECT s.data FROM sources s JOIN source_targets t ON s.run_id=t.run_id "
                          "AND s.source_id=t.source_id WHERE t.run_id=? AND t.target_id=? ORDER BY s.source_id",
                          (repo.run_id, target_id)):
        source = json.loads(row[0])
        identity = source["source_id"]
        document = documents.get(identity)
        doc_id = document.document_id if document else None
        original = imports.get(identity, {})
        own = [a for a in artifacts if any(r["document_id"] == doc_id for r in a.get("dependencies", ()))]
        current_reads = {r["span_id"] for r in reads if r["document_id"] == doc_id}
        prior_reads = {r["span_id"] for r in inherited if r["document_id"] == doc_id}
        sources.append({"source_id": identity, "reference_id": original.get("reference_id"),
            "title": source["candidates"][0]["title"], "origin": "user_import" if original else "retrieved",
            "document_id": doc_id, "parsed": document is not None, "error": original.get("error"),
            "screening": screenings.get(identity),
            "actual_read_span_ids": sorted(current_reads | prior_reads),
            **({"current_run_read_span_ids": sorted(current_reads), "inherited_read_span_ids": sorted(prior_reads),
                "reading_scope": "Run-wide coverage includes proven original readings. This is not a reading receipt "
                    "for a new task; each new author or Reviewer must read its own required sources."} if inherited else {}),
            "extracted_artifact_ids": sorted(a["artifact_id"] for a in own if a["kind"] in {"atom", "statement", "relation"}),
            "reviewed_artifact_ids": sorted(a["artifact_id"] for a in own if a["review_ids"]),
            "accepted_artifact_ids": sorted(a["artifact_id"] for a in own if repo._artifact_usable(db, a))})
    # Progress and read counts are observations, not snapshot identity.
    fingerprint = digest([[s["source_id"], s["document_id"]] for s in sources])
    progress = digest([[s["source_id"], s["document_id"]] for s in sources if s["document_id"]] + [
        [a["artifact_id"], a["review_status"]] for a in artifacts if a["kind"] in {"atom", "statement", "relation"}
        and repo._artifact_current(db, a)])
    state = {"required": True, "sources": sources, "fingerprint": fingerprint, "progress_fingerprint": progress,
        "required_reference_ids": settings.get("material_protocol", {}).get("required_reference_ids", []),
        "dimensions": list(COVERAGE_DIMENSIONS),
        "counts": {"sources": len(sources), "documents": len(documents),
            "source_review_tasks": len({r[0] for r in db.execute(
                "SELECT DISTINCT r.task_id FROM science_reviews r JOIN tasks t ON r.run_id=t.run_id AND r.task_id=t.task_id "
                "WHERE r.run_id=? AND json_extract(t.data,'$.target_id')=?", (repo.run_id, target_id))})},
        "rules": ("Independently screen every listed source as relevant or excluded with a reason. Relevant needs actual "
                  "source spans; excluded may cite catalogue screening. A catalogue-relevant source with unavailable fulltext must "
                  "remain an explicit gap and is not read evidence. Review all six dimensions with adequate/gap/deferred. "
                  "Adequate requires current reviewed evidence. A gap identifies a concrete needed_fact and prevents selection. "
                  "Deferred is only a testable scientific unknown with a complete candidate validation obligation; unread "
                  "mechanisms, baselines and related work cannot be deferred. Source faithfulness is not design sufficiency.")}
    from .scientific_coverage import enabled as scientific_enabled, search_catalog, modules_scope
    if scientific_enabled(settings):
        from .science_submission import extraction_modules
        state["scientific_exploration"] = search_catalog(repo, db, target_id)
        state["extraction_modules"] = extraction_modules(repo, db, target_id)
        state["progress_fingerprint"] = digest([progress, state["scientific_exploration"]["scope_fingerprint"], modules_scope(state["extraction_modules"])])
    return state


def review_checklist(inputs, evidence_ids, work_kind):
    from ..design.rules import CRITERION_IDS, stage_obligations
    from ..design.review_structure import data_paths
    candidates = []
    for item in inputs:
        if item["kind"] != "candidate":
            continue
        uses = item["bound_materials"]
        candidates.append({"candidate_id": item["artifact_id"], "material_count": len(uses),
            "interaction_count": len(uses) * (len(uses) - 1),
            "interaction_rule": ("Copy exactly ordered_pairs. When material_count is one, interactions must be []. "
                "Never add a self pair or split one material into invented uses. Assess internal components in that "
                "material's condition judgment, located findings and validation obligations. affected_conditions must be "
                "an exact subset of the receiver_original_conditions for that pair, not new or paraphrased conditions. "
                "no_interaction requires both affected_conditions=[] and obligation_keys=[]."),
            "finding_data_paths": data_paths(item["data"]),
            "finding_location_root": "artifact.data; bound_materials is external provenance, not a finding location",
            "material_keys": [u["key"] for u in uses],
            "conditions": [{"material_key": u["key"], "judgment_key":"condition:"+u["key"], "original_conditions": u["original_conditions"],
                            "original_limitations": u["original_limitations"]} for u in uses],
            "ordered_pairs": [{"from_key": left["key"], "to_key": right["key"], "judgment_key":"interaction:"+left["key"]+"->"+right["key"],
                               "receiver_original_conditions": right["original_conditions"]}
                              for left in uses for right in uses if left["key"] != right["key"]]})
    obligations = {o["key"] for a in inputs for o in a["data"].get("obligations", ())}
    return {"candidates": candidates, "allowed_evidence_ids": sorted(evidence_ids),
        "rubric_criterion_ids": list(CRITERION_IDS) if work_kind == "review_proposal" else [item.split(":", 1)[0] for item in stage_obligations(work_kind)],
        "existing_validation_obligation_keys": sorted(obligations),
        "identifier_rules": ("Rubric criterion IDs identify criteria only. obligation_keys reference ValidationObligation.key "
                             "in this assessment (new unknowns require full definitions). Source IDs, span IDs, material keys, "
                             "criterion IDs and evidence artifact IDs are distinct namespaces. Do not substitute between them.")}



def scoped_source_state(repo, db, assessment):
    """Apply an independent review only to the exact candidate source scope.

    New source relevance is never inferred from a title or global target count.
    A grant's explicit affected objects identify which candidate must screen it.
    """
    settings = json.loads(repo._question(db, assessment["target_id"])["data"])
    if not enabled(settings):
        return {"required": False, "current": True, "selectable": True, "source_ids": [],
                "unreviewed_source_ids": [], "changed_source_ids": [], "unavailable_source_ids": []}
    candidate = repo._proposal_record(db, assessment["data"]["candidate_id"])
    affected = {candidate["artifact_id"], *(u["atom_id"] for u in candidate["data"]["material_uses"]),
                *(key for u in candidate["data"]["material_uses"] for key in u["evidence_ids"])}
    sources = set()
    for row in db.execute(
        "SELECT ts.source_id,p.data FROM task_sources ts JOIN tasks t ON ts.run_id=t.run_id AND ts.task_id=t.task_id "
        "JOIN packages p ON p.run_id=t.run_id AND p.task_id=t.task_id WHERE ts.run_id=? "
        "AND json_extract(t.data,'$.target_id')=? AND json_extract(t.data,'$.work_kind')='acquire'",
        (repo.run_id, assessment["target_id"])):
        if any(affected.intersection(g.get("affected_ids", ())) for g in json.loads(row[1]).get("gaps", ())):
            sources.add(row[0])
    row = db.execute("SELECT data FROM packages WHERE run_id=? AND task_id=?", (repo.run_id, assessment["task_id"])).fetchone()
    frozen = {s["source_id"]: s["document_id"] for s in (json.loads(row[0]).get("material_coverage") or {}).get("sources", ())} if row else {}
    screenings = {s["source_id"]: s for s in (assessment["data"].get("material_coverage") or {}).get("sources", ())}
    screened = set(screenings)
    actual = {identity: None for identity in sources}
    for identity in sources:
        head = db.execute("SELECT document_id FROM document_heads WHERE run_id=? AND source_id=?", (repo.run_id, identity)).fetchone()
        if head:
            actual[identity] = head[0]
    missing = sorted(sources - (screened & frozen.keys()))
    changed = sorted(identity for identity in sources & frozen.keys() if actual[identity] != frozen[identity])
    unavailable = sorted(identity for identity in sources if actual[identity] is None)
    excluded_unavailable = sorted(identity for identity in unavailable if identity in screenings
        and screenings[identity]["judgment"] == "excluded" and screenings[identity]["basis"] == "catalog"
        and screenings[identity]["reason"].strip())
    pending_unavailable = sorted(set(unavailable) - set(excluded_unavailable))
    current = not missing and not changed
    from .scientific_coverage import enabled as scientific_enabled, search_catalog, catalog_current, modules_scope
    search_changed = False
    candidate_gaps = []
    if scientific_enabled(settings):
        from .science_submission import extraction_modules, verify_extraction_module
        frozen_coverage = (json.loads(row[0]).get("material_coverage") or {}) if row else {}
        for module in frozen_coverage.get("extraction_modules", ()):
            verify_extraction_module(repo, db, module)
        search_changed = not catalog_current(frozen_coverage.get("scientific_exploration"), search_catalog(repo, db, assessment["target_id"]))
        modules_changed = (frozen_coverage.get("extraction_modules") is None or modules_scope(frozen_coverage["extraction_modules"])
            != modules_scope(extraction_modules(repo, db, assessment["target_id"])))
        current = current and not search_changed and not modules_changed
        affected = {candidate["artifact_id"], *(use["atom_id"] for use in candidate["data"]["material_uses"]),
                    *(identity for use in candidate["data"]["material_uses"] for identity in use["evidence_ids"])}
        candidate_gaps = [gap.gap_id for gap in repo._gaps(db, assessment["target_id"])
                          if gap.status == "open" and (not gap.affected_ids or affected.intersection(gap.affected_ids))]
    return {"required": True, "current": current, "selectable": current and not pending_unavailable and not candidate_gaps,
        "source_ids": sorted(sources), "unreviewed_source_ids": missing,
        "changed_source_ids": changed, "unavailable_source_ids": unavailable,
        "independently_excluded_unavailable_ids": excluded_unavailable,
        "pending_unavailable_source_ids": pending_unavailable,
        **({"search_scope_changed": search_changed, "module_scope_changed": modules_changed,
            "unresolved_candidate_gap_ids": candidate_gaps} if scientific_enabled(settings) else {}),
        "unavailable_meaning": "Required scoped material is unavailable; this is not scientific counterevidence."}


def validate_coverage(repo, db, task, package, assessment, records, reads):
    state = package.material_coverage
    if not state:
        return
    if assessment.material_coverage is None:
        raise FrameworkError("material_coverage", "An independent material coverage review is required")
    coverage = MaterialCoverageReview.model_validate(assessment.material_coverage)
    scope = scoped_source_state(repo, db, {"target_id": task.target_id, "task_id": task.task_id,
                                          "data": assessment.model_dump(mode="json")})
    if not scope["current"]:
        raise FrameworkError("stale_dependency", "Candidate-scoped new material needs an independent review on its current input snapshot")
    expected = {s["source_id"]: s for s in state["sources"]}
    screens = {s.source_id: s for s in coverage.sources}
    if len(screens) != len(coverage.sources) or screens.keys() != expected.keys():
        raise FrameworkError("material_coverage", "Every frozen source needs exactly one relevance screening")
    current = material_state(repo, db, task.target_id)
    current_docs = {s["source_id"]: s["document_id"] for s in current["sources"]}
    read_docs = {r.span_id: r.document_id for r in reads}
    relevant = set()
    for identity, screening in screens.items():
        if not screening.reason.strip():
            raise FrameworkError("material_coverage", "Source screening requires a concrete reason")
        if screening.span_ids and any(read_docs.get(key) != expected[identity]["document_id"] for key in screening.span_ids):
            raise FrameworkError("unread_source", "Screening spans must actually be read from that exact source")
        if screening.judgment == "relevant":
            if expected[identity]["document_id"] is None and screening.basis == "catalog" and not screening.span_ids:
                if not any(d.judgment == "gap" and d.needed_fact and d.needed_fact.strip() for d in coverage.dimensions):
                    raise FrameworkError("missing_evidence_gap", "A relevant unavailable source must remain an explicit material gap, not adequate evidence")
                continue
            relevant.add(identity)
            if screening.basis != "read_spans" or not screening.span_ids:
                raise FrameworkError("unread_source", "Relevant sources require actual original spans")
            if current_docs.get(identity) != expected[identity]["document_id"]:
                raise FrameworkError("stale_dependency", "A screened source revision changed")
        elif screening.basis == "read_spans" and not screening.span_ids:
            raise FrameworkError("unread_source", "Read-based exclusion requires actual original spans")
    dimensions = {d.dimension: d for d in coverage.dimensions}
    if len(dimensions) != len(coverage.dimensions) or set(dimensions) != set(COVERAGE_DIMENSIONS):
        raise FrameworkError("material_coverage", "Independent material review must cover all six research needs")
    obligations = {o.key: o for o in assessment.obligations}
    for item in dimensions.values():
        if not item.reason.strip() or not set(item.evidence_ids) <= records.keys():
            raise FrameworkError("material_coverage", "Coverage must explain judgments using actually read evidence IDs")
        for identity in item.evidence_ids:
            evidence = records[identity]
            if evidence["kind"] not in {"atom", "statement", "relation"} or not repo._artifact_usable(db, evidence):
                raise FrameworkError("unreviewed_evidence", "Coverage evidence must be current source-reviewed science")
            if not {r["document_id"] for r in evidence.get("dependencies", ())} <= set(read_docs.values()):
                raise FrameworkError("unread_source", "Coverage evidence needs original source rereading")
        if item.judgment == "adequate" and (not relevant or not item.evidence_ids or item.needed_fact or item.obligation_keys):
            raise FrameworkError("material_coverage", "Adequate coverage requires relevant read evidence, without hiding a gap")
        if item.judgment == "gap" and (not item.needed_fact or not item.needed_fact.strip()):
            raise FrameworkError("missing_evidence_gap", "Insufficient coverage must identify the needed fact")
        if item.judgment == "deferred":
            if item.dimension in {"mechanism", "baseline", "related_work"} or not item.obligation_keys or item.needed_fact:
                raise FrameworkError("validation_obligation", "Unread core research cannot be deferred as future validation")
            if not set(item.obligation_keys) <= obligations.keys():
                raise FrameworkError("validation_obligation", "Deferred coverage requires complete defined validation obligations")
            affected = {assessment.candidate_id, *(c.material_key for c in assessment.conditions)}
            if any(not affected.intersection(obligations[key].affected_ids) for key in item.obligation_keys):
                raise FrameworkError("validation_obligation", "Deferred coverage must bind its actual candidate or material use")
    from .scientific_coverage import enabled as scientific_enabled, validate_exploration, validate_modules
    if scientific_enabled(json.loads(repo._question(db, task.target_id)["data"])):
        validate_exploration(repo, db, task, package, assessment, coverage, records)
        validate_modules(repo, db, task, package, assessment, coverage, records, reads)


def selectable(assessment):
    coverage = assessment.get("material_coverage")
    if not coverage or any(d["judgment"] == "gap" for d in coverage["dimensions"]):
        return False
    if coverage.get("exploration") is not None or coverage.get("module_coverage") is not None:
        return bool(coverage.get("exploration") and coverage["exploration"]["judgment"] == "adequate"
            and coverage.get("module_coverage") and all(item["judgment"] != "gap" for item in coverage["module_coverage"]))
    return True


def record_gaps(repo, db, task, assessment_id, assessment):
    coverage = assessment.material_coverage
    if coverage is None:
        return
    entries = [(item.dimension, item, (assessment.candidate_id,)) for item in coverage.dimensions if item.judgment == "gap"]
    from .scientific_coverage import enabled as scientific_enabled
    if scientific_enabled(json.loads(repo._question(db, task.target_id)["data"])):
        entries.extend(("module:" + item.source_id + ":" + item.module_id, item,
            (assessment.candidate_id, item.source_id)) for item in coverage.module_coverage or () if item.judgment == "gap")
    for key, item, affected in entries:
        identity = "gap-coverage-" + digest([repo.run_id, assessment.candidate_id, key])[:24]
        # One scientific dimension keeps its identity even if a rereview phrases
        # the same missing fact differently. Original review records stay intact.
        old = db.execute("SELECT data FROM science_gaps WHERE run_id=? AND gap_id=?", (repo.run_id, identity)).fetchone()
        original_reviews = EvidenceGap.model_validate_json(old[0]).original_review_ids if old else ()
        gap = EvidenceGap(gap_id=identity, target_id=task.target_id, description=item.reason,
            needed_fact=item.needed_fact, affected_ids=affected, original_review_ids=tuple(dict.fromkeys((*original_reviews, assessment_id))))
        db.execute("INSERT INTO science_gaps VALUES (?,?,?,?) ON CONFLICT(run_id,gap_id) DO UPDATE SET data=excluded.data",
                   (repo.run_id, identity, task.target_id, dump(gap)))


def supplement_gaps(repo, db, target_id):
    settings = json.loads(repo._question(db, target_id)["data"])
    if not enabled(settings) or not settings.get("material_protocol", {}).get("supplemental_search", True):
        return []
    gaps = [g for g in repo._gaps(db, target_id) if g.status == "open" and (g.affected_ids or g.original_review_ids)]
    addressed = set()
    current_progress = material_state(repo, db, target_id)["progress_fingerprint"]
    for row in db.execute("SELECT p.data FROM packages p JOIN tasks t ON p.run_id=t.run_id AND p.task_id=t.task_id "
                          "JOIN commits c ON c.run_id=t.run_id AND c.task_id=t.task_id WHERE p.run_id=? "
                          "AND json_extract(t.data,'$.target_id')=? AND json_extract(t.data,'$.work_kind')='acquire' "
                          "AND json_extract(c.data,'$.status')='recorded'", (repo.run_id, target_id)):
        previous = json.loads(row[0])
        if (previous.get("material_coverage") or {}).get("progress_fingerprint") == current_progress:
            addressed.update(g["gap_id"] for g in previous.get("gaps", ()))
    return [g for g in gaps if g.gap_id not in addressed]


def reassessment_due(repo, db, assessment):
    if not scoped_source_state(repo, db, assessment)["current"]:
        return True
    if selectable(assessment["data"]):
        return False
    review_row = db.execute("SELECT rowid FROM tasks WHERE run_id=? AND task_id=?", (repo.run_id, assessment["task_id"])).fetchone()
    for row in db.execute("SELECT p.data FROM packages p JOIN tasks t ON p.run_id=t.run_id AND p.task_id=t.task_id "
                          "JOIN commits c ON c.run_id=t.run_id AND c.task_id=t.task_id WHERE p.run_id=? AND t.rowid>? "
                          "AND json_extract(t.data,'$.work_kind')='acquire' AND json_extract(c.data,'$.status')='recorded'",
                          (repo.run_id, review_row[0])):
        if any(assessment["artifact_id"] in g.get("original_review_ids", ()) for g in json.loads(row[0]).get("gaps", ())):
            return True
    return False


def record_screenings(repo, db, task, package, screenings, reads):
    if not package.material_coverage or task.work_kind not in {"acquire", "extract"}:
        raise FrameworkError("unauthorized", "Author screening requires an explicit material-coverage task")
    known = {d.source_id: d for d in repo._target_documents(db, task.target_id)}
    authorized = set(package.source_ids) | set(repo._source_ids(db, task))
    read_index = {r.span_id: r for r in reads}
    if len({s.source_id for s in screenings}) != len(screenings):
        raise FrameworkError("material_coverage", "Each source has at most one author screening per submission")
    for screening in screenings:
        document = known.get(screening.source_id)
        if screening.source_id not in authorized or document is None:
            raise FrameworkError("unauthorized", "Author screening must identify an authorized parsed source")
        if not screening.reason.strip():
            raise FrameworkError("material_coverage", "Author screening requires an explicit relevance reason")
        relevant_reads = [read_index[key] for key in screening.span_ids if key in read_index]
        if len(relevant_reads) != len(screening.span_ids) or any(r.document_id != document.document_id for r in relevant_reads):
            raise FrameworkError("unread_source", "Author source screening cites an unread or different source")
        if (screening.judgment == "relevant" or screening.basis == "read_spans") and not relevant_reads:
            raise FrameworkError("unread_source", "A relevant/read-based screening requires actual source text")
        if screening.judgment == "relevant" and screening.basis != "read_spans":
            raise FrameworkError("unread_source", "Catalogue metadata cannot establish scientific relevance")
        data = screening.model_dump(mode="json") | {"document_id": document.document_id,
            "status": "author_reading_choice", "scientific_approval": False}
        repo._put_artifact(db, task, "source_screening", data, tuple(relevant_reads))
