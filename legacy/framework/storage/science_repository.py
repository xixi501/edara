"""Scientific authorization and observation over the shared v3 workspace."""
from __future__ import annotations

import json
import uuid

from ..domain.contracts import FrameworkError, ResourceScope
from ..domain.workspace import Task, Observation, Target, Event, Receipt, Decision, DecisionDraft, ScopedBlob
from ..domain.science import TaskPackage, EvidenceGap, DocumentRevision, SelectionCandidate
from ..domain.memory import MEMORY_CAPABILITIES, augment_capabilities
from ..domain.coverage import SCIENTIFIC_COVERAGE_CONTRACT
from ..version import source_version
from .run_repository import RunRepository, dump
from .science_sources import ScienceSources, digest
from .science_submission import ScienceSubmission, extraction_modules, extraction_requirements, reviewer_extraction_modules
from .binary import BinaryBlobs


CAPABILITIES = {
    "acquire": ("catalog", "search", "acquire", "locate", "read_span", "artifacts"),
    "extract": ("catalog", "locate", "read_span", "artifacts"),
    "review": ("catalog", "locate", "read_span", "artifacts", "rank_evidence"),
    "synthesize": ("catalog", "locate", "read_span", "artifacts"),
    "resolve_gap": ("catalog", "locate", "read_span", "artifacts"),
}


def _bounded_review_selection(selected, limit):
    """Bound one review task without dropping the remaining pending objects."""

    if not (isinstance(limit, int) and not isinstance(limit, bool) and limit > 0):
        return selected
    return sorted(selected, key=lambda item: item["artifact_id"])[:limit]


class ScienceRepository(ScienceSources, ScienceSubmission, RunRepository):
    scientific = True

    def __init__(self, workspace, run_id, verify=True):
        super().__init__(workspace, run_id, verify)
        self.binary = BinaryBlobs(self.root / "blobs", run_id)

    def profile_name(self):
        with self.workspace.connection() as db:
            return self._info(db)["profile"]

    def runtime_settings(self):
        with self.workspace.connection() as db:
            return json.loads(self._question(db, "method")["data"])

    def configure_local_input(self, raw, title, parser_config, question=None):
        """Operator-only, explicit CLI import before any graph or provider activity."""
        from ..providers.literature import LocalImportTransport
        LocalImportTransport.from_bytes(raw, title)
        if not isinstance(parser_config, dict) or not {"python", "resources", "resources_sha256"} <= parser_config.keys() or set(parser_config) - {"python", "resources", "resources_sha256", "timeout"}:
            raise FrameworkError("invalid_parser_config", "Explicit parser environment and resource identity are required")
        ref = self.binary.put(raw, "application/pdf")
        with self.workspace.transaction() as db:
            if self._info(db)["profile"] != "literature_local" or db.execute("SELECT 1 FROM operations WHERE run_id=?", (self.run_id,)).fetchone() or db.execute("SELECT COUNT(*) FROM tasks WHERE run_id=?", (self.run_id,)).fetchone()[0] != 1:
                raise FrameworkError("unauthorized", "Local import is only allowed before a new local run starts")
            config = json.loads(self._question(db, "method")["data"])
            binding = {"raw": ref.model_dump(mode="json"), "title": title, "parser": parser_config}
            if "local_input" in config and config["local_input"] != binding:
                raise FrameworkError("identity_conflict", "An imported original cannot be replaced")
            config["local_input"] = binding
            if question:
                config["question"] = question
                for gap in self._gaps(db, "method"):
                    updated = gap.model_copy(update={"needed_fact": question})
                    db.execute("UPDATE science_gaps SET data=? WHERE run_id=? AND gap_id=?", (dump(updated), self.run_id, gap.gap_id))
            db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id='method'", (dump(config), self.run_id))

    def _question(self, db, target_id):
        row = db.execute("SELECT * FROM questions WHERE run_id=? AND target_id=?", (self.run_id, target_id)).fetchone()
        if row is None:
            raise FrameworkError("unauthorized", "Question does not belong to this run")
        return row

    def _target_documents(self, db, target_id):
        return tuple(DocumentRevision.model_validate_json(r[0]) for r in db.execute(
            "SELECT d.data FROM documents d JOIN document_heads h ON d.run_id=h.run_id AND d.document_id=h.document_id "
            "JOIN source_targets t ON t.run_id=h.run_id AND t.source_id=h.source_id WHERE t.run_id=? AND t.target_id=? ORDER BY d.document_id", (self.run_id, target_id)))

    def _gaps(self, db, target_id):
        return tuple(EvidenceGap.model_validate_json(r[0]) for r in db.execute("SELECT data FROM science_gaps WHERE run_id=? AND target_id=? ORDER BY gap_id", (self.run_id, target_id)))

    def _view(self, db, row):
        target_id = row["target_id"]
        question = json.loads(row["data"])
        docs = self._target_documents(db, target_id)
        extracted = {r[0] for r in db.execute("SELECT document_id FROM extraction_documents WHERE run_id=? AND target_id=?", (self.run_id, target_id))}
        artifacts = self._target_artifacts(db, target_id)
        pending = [a["artifact_id"] for a in artifacts if a["kind"] in {"atom", "statement", "relation", "gap_resolution"} and a["review_status"] == "not_reviewed" and self._artifact_current(db, a)]
        from .evidence_work import enabled as evidence_enabled, outcomes, reviewable
        work_contract = evidence_enabled(self, db, target_id)
        blocked_objects = []
        if work_contract:
            admissible = {a["artifact_id"] for a in reviewable(self, db, target_id, [a for a in artifacts if a["artifact_id"] in pending])}
            blocked_objects = sorted(set(pending) - admissible)
            pending = [key for key in pending if key in admissible]
        relations = [dict(artifact_id=a["artifact_id"], **a["data"]) for a in artifacts
                     if a["kind"] == "relation" and a["review_status"] == "accepted"
                     and a["data"]["question_revision"] == row["revision"] and self._artifact_usable(db, a)]
        anchors = [a for a in artifacts if a["kind"] == "anchor" and self._artifact_current(db, a)]
        latest = anchors[-1] if anchors else None
        sources = [r[0] for r in db.execute("SELECT source_id FROM source_targets WHERE run_id=? AND target_id=?", (self.run_id, target_id))]
        statuses = [json.loads(r[0]).get("status") for r in db.execute("SELECT s.data FROM searches s JOIN tasks t ON s.run_id=t.run_id AND s.task_id=t.task_id WHERE s.run_id=? AND json_extract(t.data,'$.target_id')=? ORDER BY s.rowid", (self.run_id, target_id))]
        result = {"target_id": target_id, "question": question["question"], "question_revision": row["revision"],
                "evidence_revision": row["evidence_revision"], "gaps": [g.model_dump(mode="json") for g in self._gaps(db, target_id)],
                "sources_count": len(sources), "documents_count": len(docs),
                "unextracted_document_ids": [d.document_id for d in docs if d.document_id not in extracted],
                "review_pending": pending, "accepted_relations": relations, "synthesis_current": latest is not None,
                "conclusion": latest["data"]["conclusion"] if latest else "unknown", "no_progress": row["no_progress"],
                "pending_materials": [s for s in sources if s not in {d.source_id for d in docs}],
                "last_search_status": statuses[-1] if statuses else None,
                "accepted_resolutions": [{"artifact_id": a["artifact_id"], "gap_ids": a["data"]["gap_ids"], "conclusion": a["data"]["conclusion"]} for a in artifacts if a["kind"] == "gap_resolution" and a["review_status"] == "accepted" and a["data"]["resolved"] and self._artifact_current(db, a)]}
        if work_contract:
            result.update(evidence_work_contract="edara.evidence-work/v1", acquisition_outcomes=outcomes(self, db, target_id),
                unavailable_review_object_ids=blocked_objects)
        if question.get("review_loop_contract") or work_contract:
            from .review_workflow import source_available
            result["source_work_available"] = {kind:source_available(self,db,target_id,kind) for kind in ("acquire","resolve_gap")}
            result["review_pending_objects"] = [{"artifact_id":a["artifact_id"],"kind":a["kind"],
                "purpose":"Independently review this newly submitted object; it has no committed verdict."} for a in artifacts if a["artifact_id"] in pending]

        from .material_coverage import material_state, supplement_gaps
        from .source_review_feedback import states
        feedback = states(self, db, target_id)
        if feedback:
            result["source_review_feedback"] = feedback
        from .synthesis_feedback import states as synthesis_states
        synthesis = synthesis_states(self, db, target_id)
        if synthesis:
            result["author_feedback"] = synthesis
        from .execution_maintenance import failure_state
        current_failures = [state for item in db.execute(
            "SELECT f.task_id FROM failures f JOIN tasks t USING(run_id,task_id) "
            "WHERE f.run_id=? AND json_extract(t.data,'$.target_id')=? "
            "AND json_extract(t.data,'$.work_kind')!='external_evaluation' ORDER BY f.rowid",
            (self.run_id, target_id))
            if (state := failure_state(db, self.run_id, item["task_id"])) is not None
            and state["current_failure"] is not None]
        if current_failures:
            result["current_execution_failures"] = current_failures
        coverage = material_state(self, db, target_id)
        if coverage is not None:
            result["material_coverage"] = coverage
            excluded = {s["document_id"] for s in coverage["sources"] if s["screening"] and s["screening"]["judgment"] == "excluded"}
            result["unextracted_document_ids"] = [key for key in result["unextracted_document_ids"] if key not in excluded]
            result["supplement_gap_ids"] = [g.gap_id for g in supplement_gaps(self, db, target_id)]
            result["supplemental_search"] = question.get("material_protocol", {}).get("supplemental_search", True)
            from .reread_evidence import pending_extractions, excluded_initial_supplement_due
            rereads = pending_extractions(self, db, target_id)
            result["pending_extract_span_ids"] = sorted({key for item in rereads for key in item["span_ids"]})
            result["excluded_initial_supplement_due"] = excluded_initial_supplement_due(self, db, target_id, coverage)
        if question.get("scientific_coverage_contract") == SCIENTIFIC_COVERAGE_CONTRACT:
            from .reread_evidence import pending_extractions
            modules = extraction_modules(self, db, target_id)
            requirements = extraction_requirements(self, db, target_id, modules=modules,
                                                  rereads=pending_extractions(self, db, target_id))
            result.update(scientific_coverage_contract=SCIENTIFIC_COVERAGE_CONTRACT,
                extraction_modules=modules, pending_extraction_modules=requirements,
                unresolved_extraction_modules=[item for item in modules if item["status"] in {"pending", "parsing_limited"}],
                unextracted_document_ids=sorted({item["document_id"] for item in requirements}))
        from .extraction_scope import blocked_documents
        blocked_docs, unresolved = blocked_documents(self, db, target_id)
        result['unresolved_extraction_operations'] = unresolved
        result['available_extraction_document_ids'] = [key for key in result['unextracted_document_ids'] if key not in blocked_docs]
        result['available_extraction_span_ids'] = [key for key in result.get('pending_extract_span_ids', ()) if key.split(':', 1)[0] not in blocked_docs]
        from .scientific_validation import state as validation_state
        validation = validation_state(self, db, target_id)
        if validation is not None:
            result["scientific_validation"] = validation
            if not validation["search_completed"]:
                result["supplement_gap_ids"] = [validation["exploration_gap_id"]]
                from .review_workflow import acquisition_scopes
                result.setdefault("source_work_available", {})["acquire"] = bool(acquisition_scopes(self, db, result))
        return result

    def _observe(self, db):
        info = self._info(db)
        tasks = tuple(self._task(db, r[0]) for r in db.execute("SELECT task_id FROM tasks WHERE run_id=? AND json_extract(data,'$.work_kind')!='external_evaluation' ORDER BY rowid", (self.run_id,)))
        finished = {r[0] for r in db.execute("SELECT task_id FROM commits WHERE run_id=?", (self.run_id,))}
        from .execution_maintenance import recovered_task
        blocked = tuple(r[0] for r in db.execute("SELECT task_id FROM failures WHERE run_id=?", (self.run_id,)) if not recovered_task(db, r[0]))
        cancelled = {r[0] for r in db.execute("SELECT task_id FROM tasks WHERE run_id=? AND cancelled=1", (self.run_id,))}
        pending = tuple(t.task_id for t in tasks if t.role != "policy" and t.task_id not in finished | set(blocked) | cancelled)
        views = tuple(self._view(db, r) for r in db.execute("SELECT * FROM questions WHERE run_id=? ORDER BY target_id", (self.run_id,)))
        targets = tuple(Target(target_id=v["target_id"], condition=v["conclusion"], materials=(),
                               no_progress=v["no_progress"], task_ids=tuple(t.task_id for t in tasks if t.target_id == v["target_id"])) for v in views)
        events = tuple(Event(event_id=r["event_id"], run_id=self.run_id, task_id=r["task_id"], kind=r["kind"], reference=r["reference"])
                       for r in db.execute("SELECT * FROM events WHERE run_id=? AND consumed_by IS NULL ORDER BY rowid", (self.run_id,)))
        return Observation(run_id=self.run_id, goal=info["goal"], targets=targets, events=events, tasks=tasks,
                           pending_task_ids=pending, blocked_task_ids=blocked, paused=bool(info["paused"]), stopped=bool(info["stopped"]), research=views)

    def _science_failure_ids(self, observation, target_id=None):
        return {t.task_id for t in observation.tasks if t.task_id in observation.blocked_task_ids
                and (target_id is None or t.target_id == target_id)}

    def legal_actions(self, observation):
        if observation.paused or observation.stopped:
            return []
        actions = []
        busy = {(t.target_id, t.work_kind) for t in observation.tasks if t.task_id in observation.pending_task_ids}
        from .source_review_feedback import available
        for view in observation.research:
            target = view["target_id"]
            failures = self._science_failure_ids(observation, target)
            handled = {r["original_task_id"] for name in ("source_review_feedback", "author_feedback", "synthesis_feedback")
                       for r in view.get(name, ()) if r["status"] == "handled"}
            if failures - handled:
                if available(view, failures) and (target, "review") not in busy:
                    actions.append({"action": "dispatch", "role": "reviewer", "work_kind": "review", "targets": [target]})
                from .synthesis_feedback import available as synthesis_available
                author_rework = synthesis_available(view, failures)
                if author_rework and (target, author_rework["feedback"]["work_kind"]) not in busy:
                    actions.append({"action": "dispatch", "role": "evidence", "work_kind": author_rework["feedback"]["work_kind"], "targets": [target]})
                scoped = view.get("evidence_work_contract") and failures - handled <= {
                    r["original_task_id"] for r in view.get("source_review_feedback", ())}
                if not scoped:
                    # A blocked review, synthesis or gap resolution needs its bound
                    # correction before that kind is offered again. Extraction and
                    # acquisition keep their own independent admission and budget:
                    # withdrawing the whole target here collapsed the menu to stop
                    # while unextracted documents and open gaps were still workable.
                    failed_kinds = {task.work_kind for task in observation.tasks
                                    if task.task_id in failures - handled}
                    if not failed_kinds or failed_kinds & {"review", "synthesize", "resolve_gap"}:
                        continue
            kinds = []
            if view["review_pending"] and (target, "review") not in busy: kinds.append("review")
            if (view.get('available_extraction_document_ids', view["unextracted_document_ids"]) or view.get('available_extraction_span_ids', view.get("pending_extract_span_ids"))) and (target, "extract") not in busy: kinds.append("extract")
            if (target, "synthesize") not in busy and view["accepted_relations"] and not view["synthesis_current"] and not view["review_pending"] and not view["unextracted_document_ids"] and not view.get("pending_extract_span_ids"):
                kinds.append("synthesize")
            assessed = {key for result in view["accepted_resolutions"] for key in result["gap_ids"]}
            if ((target, "resolve_gap") not in busy and (view["synthesis_current"] or view["accepted_relations"])
                    and not view["review_pending"]
                    and not view["unextracted_document_ids"] and not view.get("pending_extract_span_ids")
                    and view.get("source_work_available",{}).get("resolve_gap",True)
                    and any(g["status"] == "open" and g["gap_id"] not in assessed for g in view["gaps"])):
                kinds.append("resolve_gap")
            # Several explicit approvals may supplement one gap concurrently.
            # Fake Policy waits for existing work; the storage protocol has no one-pending restriction.
            acquire = not view["synthesis_current"] and any(g["status"] == "open" for g in view["gaps"])
            if view.get("material_coverage"):
                # Provided fulltexts prioritize downstream reading. Later explicit
                # scientific gaps can reopen acquisition at any research stage.
                acquire = bool(view["supplement_gap_ids"]) or view.get("excluded_initial_supplement_due", False) or (acquire and not any(
                    s["origin"] == "user_import" for s in view["material_coverage"]["sources"]))
                acquire |= bool(view.get("unavailable_review_object_ids"))
                acquire &= (view["supplemental_search"] or bool(view.get("evidence_work_contract"))) and not view["unextracted_document_ids"] and not view.get("pending_extract_span_ids")
                if not view.get("evidence_work_contract"):
                    acquire &= not view["review_pending"]
            validation = view.get("scientific_validation")
            if validation and not validation["search_completed"]:
                kinds = []
                acquire = (target, "acquire") not in busy
            if view.get("source_work_available",{}).get("acquire",view["no_progress"] < 2) and acquire and (not view.get("material_coverage") or (target, "acquire") not in busy):
                kinds.append("acquire")
            for kind in kinds:
                action = {"action": "dispatch", "role": "reviewer" if kind == "review" else "evidence", "work_kind": kind, "targets": [target]}
                if kind == "acquire" and view.get("evidence_work_contract"):
                    from .review_workflow import acquisition_scopes
                    with self.workspace.connection() as db:
                        actions.extend({**action, "acquisition_scope": grant} for grant in acquisition_scopes(self, db, view))
                elif action not in actions:
                    actions.append(action)
        if observation.pending_task_ids:
            actions.append({"action": "wait"})
            actions.append({"action": "cancel", "task_ids": list(observation.pending_task_ids)})
        else:
            actions.append({"action": "stop"})
        closure = self._gap_closure_action(observation)
        if closure:
            actions.append(closure)
        return actions

    def _gap_closure_action(self, observation):
        if observation.paused or observation.stopped or observation.pending_task_ids:
            return None
        gaps = sorted({gap["gap_id"] for view in observation.research for gap in view.get("gaps", ())
                       if gap["status"] == "open" and any(gap["gap_id"] in result["gap_ids"]
                       for result in view.get("accepted_resolutions", ()))})
        return {"action": "close_gaps", "resolve_gap_ids": gaps} if gaps else None

    def _gap_closure_bindings(self, observation, gap_ids):
        return {gap: tuple(sorted(result["artifact_id"] for view in observation.research
                for result in view.get("accepted_resolutions", ()) if gap in result["gap_ids"])) for gap in gap_ids}

    def _make_package(self, db, task, question):
        settings = json.loads(question["data"])
        if task.work_kind != "acquire":
            from .scientific_validation import require_search
            require_search(self, db, task.target_id)
        scientific_coverage = settings.get("scientific_coverage_contract") == SCIENTIFIC_COVERAGE_CONTRACT
        role_limits = settings.get("role_limits", {}).get(task.role, {})
        docs = self._target_documents(db, task.target_id)
        blocked_extraction_docs = set()
        if task.work_kind == 'extract':
            from .extraction_scope import blocked_documents
            blocked_extraction_docs, _ = blocked_documents(self, db, task.target_id)
            docs = tuple(d for d in docs if d.document_id not in blocked_extraction_docs)
            if blocked_extraction_docs and not docs:
                raise FrameworkError('unresolved_extraction', 'No independent extraction scope remains outside unresolved requests')
        artifacts = self._target_artifacts(db, task.target_id)
        from .evidence_work import outcomes
        if task.work_kind == "review":
            selected = [a for a in artifacts if a["review_status"] == "not_reviewed" and a["kind"] in {"atom", "statement", "relation", "gap_resolution"} and self._artifact_current(db, a)]
            from .evidence_work import reviewable
            selected = reviewable(self, db, task.target_id, selected)
            selected = _bounded_review_selection(
                selected, settings.get("review_batch_objects", 4)
            )
        else:
            selected = [a for a in artifacts if self._artifact_usable(db, a)]
            if scientific_coverage and task.work_kind == "extract":
                # Existing source objects remain reusable without re-authoring;
                # the new task must read their actual citations before mapping.
                selected = [a for a in artifacts if a["kind"] in {"atom", "statement", "relation"}
                            and self._artifact_current(db, a)]
        counter = [a for a in artifacts if a["kind"] == "relation" and a["data"]["relation"] in {"contradicts", "bounds"} and self._artifact_current(db, a)]
        gaps = self._gaps(db, task.target_id)
        from .material_coverage import material_state, supplement_gaps
        coverage = material_state(self, db, task.target_id)
        if coverage is not None and task.work_kind == "acquire":
            scoped = supplement_gaps(self, db, task.target_id)
            if scoped:
                gaps = tuple(scoped)
        rereads = []
        context_ids = ()
        if coverage is not None:
            if task.work_kind == "acquire":
                coverage = {**coverage, "rules": "Address only the frozen acquisition_intent gaps and method. Existing fulltext does not prove gap sufficiency. Report per-gap actual evidence and unresolved limitations; do not repeat global screening or claim rereading reparsed/OCR-corrected text."}
            elif task.work_kind == "review":
                coverage = {**coverage, "rules": "This is source-faithfulness review of exact review_artifact_ids. Use the per-object source_review_checklist, complete necessary citations and known quality constraints. Do not substitute catalogue screening or a six-dimension design assessment for these item-level judgments."}
            elif task.work_kind == "extract":
                coverage = {**coverage, "rules": "Screen unprocessed sources as relevant or excluded with exact read citations or a specific catalogue exclusion reason. Extract source-bound objects against assigned gaps and explicit evidence maps. Source screening does not approve scientific quality; the independent design coverage review comes later."}
            from .reread_evidence import evidence_fingerprint, pending_extractions
            coverage = {**coverage, "reread_evidence_fingerprint": evidence_fingerprint(self, db, task.target_id)}
            if task.work_kind == "extract":
                rereads = pending_extractions(self, db, task.target_id)
                rereads = [item for item in rereads if not any(key.split(':', 1)[0] in blocked_extraction_docs for key in item['span_ids'])]
                if rereads:
                    gaps = tuple(EvidenceGap.model_validate(value) for value in {
                        item["gap"]["gap_id"]: item["gap"] for item in rereads}.values())
                    context_ids = tuple(sorted({key for item in rereads for key in item["context_artifact_ids"]}))
                    coverage["reread_extractions"] = rereads
        module_requirements = None
        reviewer_modules = []
        if scientific_coverage:
            modules = extraction_modules(self, db, task.target_id)
            coverage = {**(coverage or {}), "extraction_modules": modules,
                "module_coverage_meaning": "Author declarations do not establish independent coverage sufficiency. "
                    "Declare concrete relevant mechanisms/experiments and explicit exclusions or unresolved reading/parsing limits; "
                    "do not replace a module with a paper-wide abstract or require a fixed number of atoms."}
            if task.work_kind == "extract":
                module_requirements = tuple(extraction_requirements(self, db, task.target_id,
                    modules=modules, rereads=rereads))
                module_requirements = tuple(item for item in module_requirements if item['document_id'] not in blocked_extraction_docs)
                wanted = {(item["source_id"], item["document_id"], module)
                          for item in module_requirements for module in item["module_ids"]}
                reviewer_modules = [item for item in reviewer_extraction_modules(self, db, task.target_id)
                    if (item["source_id"], item["document_id"], item["module_id"]) in wanted]
                coverage["reviewer_module_requirements"] = reviewer_modules
        affected = {key for gap in gaps if gap.status == "open" for key in gap.affected_ids}
        objections = [a for a in artifacts if a["artifact_id"] in affected]
        mandatory = {key for item in rereads for key in item["span_ids"]}
        mandatory.update(key for item in reviewer_modules for key in item["span_ids"])
        for a in [*selected, *counter, *(a for a in objections if self._artifact_current(db, a))]:
            mandatory.update(self._artifact_spans(db, a["artifact_id"]))
        required = set(mandatory)
        if any(key.split(':', 1)[0] in blocked_extraction_docs for key in mandatory):
            raise FrameworkError('unresolved_extraction', 'Required evidence depends on an unresolved extraction scope; it cannot be silently removed')
        for doc in docs:
            by_key = {s.key: s for s in doc.spans}
            selected_spans = [s for s in doc.spans if s.span_id in mandatory]
            for span in selected_spans:
                for key in span.context_keys:
                    neighbor = by_key[key]
                    if neighbor.span_id not in required:
                        required.add(neighbor.span_id)
        # Reviewer sees the source objects behind the relationship, never author messages.
        allowed_ids = {a["artifact_id"] for a in [*selected, *counter, *objections]}
        for a in [*selected, *counter, *objections]:
            if a["kind"] == "relation":
                allowed_ids.update((a["data"]["atom_id"], a["data"]["statement_id"]))
            if a["kind"] == "gap_resolution":
                allowed_ids.update(a["data"]["evidence_artifact_ids"])
        for key in tuple(allowed_ids):
            item = self._artifact(db, key)
            if item["kind"] == "relation":
                allowed_ids.update((item["data"]["atom_id"], item["data"]["statement_id"]))
        return TaskPackage(package_id=task.package_id, run_id=self.run_id, task_id=task.task_id,
            validation_scope=(settings.get("scientific_validation") or {}).get("validation_scope"),
            target_id=task.target_id, question=settings["question"], question_revision=question["revision"],
            evidence_revision=question["evidence_revision"], obligations=(task.work_kind, "preserve conditions and counterevidence") + (
                ("Rebuild this validation's scientific objects from original literature; prior generated outcomes are not answers.",
                 "Synthesis must identify the concrete research object/task, inspected nearest work, unresolved mechanism, testable distinction and limits with exact source evidence; topic membership is not the contribution.")
                if settings.get("scientific_validation") else ()),
            conditions=tuple(settings.get("conditions", ())),
            counterevidence=tuple(f"[{a['review_status']}] {a['data'].get('reason', '')}" for a in counter),
            gaps=gaps, material_coverage=coverage, context_artifact_ids=context_ids, source_ids=tuple(sorted({d.source_id for d in docs})),
            scientific_coverage_contract=SCIENTIFIC_COVERAGE_CONTRACT if scientific_coverage else None,
            extraction_requirements=module_requirements,
            acquisition_outcomes=tuple(outcomes(self, db, task.target_id)),
            document_ids=tuple(d.document_id for d in docs), required_span_ids=tuple(sorted(required)),
            artifact_ids=tuple(sorted(allowed_ids)), review_artifact_ids=tuple(a["artifact_id"] for a in selected) if task.work_kind == "review" else (),
            eligible_evidence_ids=tuple(sorted(a["artifact_id"] for a in artifacts if a["artifact_id"] in allowed_ids
                and self._artifact_usable(db, a))) if task.work_kind in {"synthesize", "resolve_gap"} else None,
            allowed_providers=tuple(settings.get("providers", ("arxiv",))),
            query_terms=tuple(settings.get("query_terms", ("method M",))), query_scope=settings.get("query_scope", "exact"),
            max_query_chars=settings.get("max_query_chars", 2048),
            max_searches=settings.get("max_searches", 2), max_sources=settings.get("max_sources", 4),
            selector=settings.get("selector", "lexical"),
            input_token_limit=role_limits.get("input_token_limit", settings.get("input_token_limit", 30000)),
            output_token_limit=role_limits.get("output_token_limit", settings.get("output_token_limit", 2000)))

    def decide(self, round_index, draft, observation, call_id):
        draft = DecisionDraft.model_validate(draft.model_dump(mode="json"))
        decision_id = f"{self.run_id}:decision:{round_index}"
        with self.workspace.transaction() as db:
            old = db.execute("SELECT data FROM decisions WHERE run_id=? AND decision_id=?", (self.run_id, decision_id)).fetchone()
            if old:
                result = Decision.model_validate_json(old[0])
                if result.draft != draft or result.observation != observation:
                    raise FrameworkError("identity_conflict", "Decision identity changed")
                return result
            root = self._task(db, self.run_id + ":policy")
            response = self._bind_response(db, root.task_id, (call_id,), draft)
            request = self.blobs.get(ScopedBlob.model_validate_json(response["request_ref"]))
            from .format_repair import original_request
            request = original_request(self, db, call_id, request)
            from .policy_context import validate_observation
            snapshot_current = validate_observation(self, db, root, request, round_index, observation, call_id)
            if observation.run_id != self.run_id:
                raise FrameworkError("unauthorized", "Observation belongs to another run")
            if not snapshot_current:
                decision = Decision(decision_id=decision_id, round_index=round_index,
                    draft=draft, observation=observation, task_ids=(), admission_status="stale",
                    admission_reason="Scientific facts changed during the recorded Policy memory turn")
                db.execute("INSERT INTO decisions VALUES (?,?,?,?)",
                           (self.run_id, decision_id, round_index, dump(decision)))
                for event in observation.events:
                    db.execute("UPDATE events SET consumed_by=? WHERE run_id=? AND event_id=? AND consumed_by IS NULL",
                               (decision_id, self.run_id, event.event_id))
                self._consume(db, root.task_id, (call_id,), decision_id)
                self._event(db, root.task_id, "control", decision_id + ":stale")
                return decision
            actual = self._observe(db)
            legal = self.legal_actions(actual)
            task_ids = []
            if draft.action == "dispatch":
                for target_id in draft.targets:
                    if not any(a.get("action") == "dispatch" and a.get("role") == draft.role and a.get("work_kind") == draft.work_kind and target_id in a["targets"] for a in legal):
                        raise FrameworkError("illegal_action", "Scientific task is not currently legal")
                    before = next((v for v in observation.research if v["target_id"] == target_id), None)
                    current = next(v for v in actual.research if v["target_id"] == target_id)
                    # Paying for this Policy response changes the available
                    # money, not the scientific snapshot. Admission and send
                    # still check the current resource limits independently.
                    def scientific_view(value):
                        if value is None or not value.get("proposal", {}).get("review_loop_contract"):
                            return value
                        return {**value, "proposal": {k:v for k,v in value["proposal"].items() if k != "resources"}}
                    if scientific_view(before) != scientific_view(current):
                        raise FrameworkError("stale_dependency", "Question changed before task admission")
                    task_id = f"{decision_id}:{target_id}:{draft.work_kind}"
                    config = self._live_retrieval(db)
                    account_id, rate_group = root.account_id, root.rate_group
                    resources = ResourceScope(max_model_calls=24, max_tool_calls=24)
                    if config is not None:
                        profile = config.models.get(draft.role)
                        if profile is None:
                            raise FrameworkError("live_not_ready", "Scientific role has no explicitly frozen model account")
                        account_id, rate_group = profile.account_id, profile.rate_group
                        resources = ResourceScope(max_model_calls=None, max_tool_calls=None, provider_mode="live",
                            budget_usd=config.generation_limit_microusd / 1_000_000)
                    task = Task(task_id=task_id, run_id=self.run_id, parent_task_id=root.task_id, target_id=target_id,
                        goal=current["question"], role=draft.role, work_kind=draft.work_kind, package_id=task_id + ":package",
                        allowed_capabilities=augment_capabilities(json.loads(self._question(db, target_id)["data"]),
                            CAPABILITIES[draft.work_kind]), materials=(), budget_scope_id=self.run_id + ":target:" + target_id,
                        account_id=account_id, rate_group=rate_group, resources=resources)
                    from .source_review_feedback import available, admit
                    failures = self._science_failure_ids(actual, target_id)
                    rework = available(current, failures) if draft.work_kind == "review" else None
                    handled = {r["original_task_id"] for name in ("source_review_feedback", "author_feedback", "synthesis_feedback")
                               for r in current.get(name, ()) if r["status"] == "handled"}
                    from .evidence_work import enabled as evidence_enabled
                    scoped = evidence_enabled(self, db, target_id)
                    if draft.work_kind == "review" and failures - handled and rework is None and not scoped:
                        raise FrameworkError("illegal_action", "A blocked source review requires its exact authorized rework binding")
                    package = None
                    if rework:
                        task, package = admit(self, db, task, rework)
                    from .synthesis_feedback import available as synthesis_available, admit as admit_synthesis, record_admission
                    synthesis_rework = synthesis_available(current, failures) if draft.work_kind in {"synthesize", "extract"} else None
                    if draft.work_kind in {"synthesize", "extract"} and failures - handled and synthesis_rework is None and not scoped:
                        raise FrameworkError("illegal_action", "A blocked author task requires its exact correction binding")
                    if synthesis_rework:
                        task, package = admit_synthesis(self, db, task, synthesis_rework)
                    db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (self.run_id, task_id, dump(task)))
                    if package is None:
                        package = self._make_package(db, task, self._question(db, target_id))
                    from .extraction_scope import require_disjoint
                    require_disjoint(self, db, task, package)
                    from .evidence_work import bind
                    package = bind(self, db, task, package, draft, decision_id)
                    if package.acquisition_intent and package.acquisition_intent["request"]["method"] != "external_search":
                        task = task.model_copy(update={"allowed_capabilities": tuple(key for key in task.allowed_capabilities
                            if key not in {"search", "acquire"})})
                        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(task),self.run_id,task.task_id))
                    if draft.work_kind == "review" and rework is None and not package.review_artifact_ids:
                        raise FrameworkError("illegal_action", "No new source-review scope is admissible")
                    from .review_workflow import reserve_source
                    reserve_source(self, db, task, package)
                    db.execute("INSERT INTO packages VALUES (?,?,?,?)", (self.run_id, task.package_id, task_id, dump(package)))
                    record_admission(self, db, task, package)
                    task_ids.append(task_id)
            elif draft.action == "close_gaps":
                self._continue_after_gap_closure(db, draft.resolve_gap_ids, observation, actual)
                self._event(db, root.task_id, "control", decision_id + ":gaps-closed")
            elif draft.action == "stop":
                if actual.pending_task_ids:
                    raise FrameworkError("illegal_action", "In-flight tasks must complete or be cancelled before stopping")
                self._close_reviewed_gaps(db, draft.resolve_gap_ids, actual)
                db.execute("UPDATE runs SET stopped=1,stop_reason=? WHERE run_id=?", (draft.reason, self.run_id))
            elif draft.action == "cancel":
                for task_id in draft.cancel_task_ids:
                    self._task(db, task_id)
                    db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?", (self.run_id, task_id))
            elif not actual.pending_task_ids:
                raise FrameworkError("illegal_action", "Waiting requires pending work")
            decision = Decision(decision_id=decision_id, round_index=round_index, draft=draft, observation=observation, task_ids=tuple(task_ids))
            db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (self.run_id, decision_id, round_index, dump(decision)))
            for event in observation.events:
                db.execute("UPDATE events SET consumed_by=? WHERE run_id=? AND event_id=? AND consumed_by IS NULL", (decision_id, self.run_id, event.event_id))
            self._consume(db, root.task_id, (call_id,), decision_id)
            return decision

    def _continue_after_gap_closure(self, db, gap_ids, original, current):
        offered = self._gap_closure_action(original)
        if not offered or not gap_ids or not set(gap_ids) <= set(offered["resolve_gap_ids"]):
            raise FrameworkError("illegal_action", "Gap closure is outside the recorded Policy offer")
        offer = self._gap_closure_action(current)
        if not offer or not set(gap_ids) <= set(offer["resolve_gap_ids"]):
            raise FrameworkError("unreviewed_resolution", "Continuing gap closure requires current reviewed open gaps")
        if self._gap_closure_bindings(original, gap_ids) != self._gap_closure_bindings(current, gap_ids):
            raise FrameworkError("stale_dependency", "The independently reviewed resolution changed before closure")
        self._close_reviewed_gaps(db, gap_ids, current)

    def _close_reviewed_gaps(self, db, gap_ids, observation):
        for gap_id in gap_ids:
            resolutions = [r for view in observation.research for r in view.get("accepted_resolutions", ()) if gap_id in r["gap_ids"]]
            row = db.execute("SELECT data FROM science_gaps WHERE run_id=? AND gap_id=?", (self.run_id, gap_id)).fetchone()
            if not resolutions or row is None:
                raise FrameworkError("unreviewed_resolution", "Gap closure requires a current independent resolution review")
            gap = EvidenceGap.model_validate_json(row[0]).model_copy(update={"status": "resolved", "resolution_id": resolutions[-1]["artifact_id"]})
            db.execute("UPDATE science_gaps SET data=? WHERE run_id=? AND gap_id=?", (dump(gap), self.run_id, gap_id))

    def authorize_operation(self, task, kind, request, db=None):
        if task.role == "policy":
            if kind == "summary":
                if db is None:
                    with self.workspace.connection() as connection:
                        return self.authorize_operation(task, kind, request, connection)
                from .research_memory import authorize_summary_request
                return authorize_summary_request(self, db, task, request)
            if kind != "model": raise FrameworkError("unauthorized", "Policy does not fetch source data directly")
            return
        if db is None:
            with self.workspace.connection() as connection:
                return self.authorize_operation(task, kind, request, connection)
        package = self._package(db, task)
        from .extraction_scope import require_disjoint
        require_disjoint(self, db, task, package)
        from .source_review_feedback import require_current
        require_current(self, db, task, package)
        from .synthesis_feedback import require_current as require_synthesis_current
        require_synthesis_current(self, db, task, package)
        body = request.get("request", request)
        if kind == "search":
            if "search" not in task.allowed_capabilities:
                raise FrameworkError("scope_violation", "Search provider is not authorized")
            from ..literature.authorization import authorize_query
            authorize_query(package, body.get("provider"), body.get("query"))
            if db.execute("SELECT COUNT(*) FROM operations WHERE run_id=? AND task_id=? AND kind='search'", (self.run_id, task.task_id)).fetchone()[0] >= package.max_searches:
                raise FrameworkError("resource_limit", "Search allowance is exhausted before sending")
            self._check_live_operation_limit(db, "search", including_current=False)
        if kind == "fetch":
            allowed_sources = self._source_ids(db, task)
            row = db.execute("SELECT data FROM sources WHERE run_id=? AND source_id=?", (self.run_id, body.get("source_id"))).fetchone()
            source = json.loads(row[0]) if row and body.get("source_id") in allowed_sources else None
            if "acquire" not in task.allowed_capabilities or source is None or body.get("url", body.get("requested_url")) not in {c["pdf_url"] for c in source["candidates"]}:
                raise FrameworkError("scope_violation", "Fetch source and location are not authorized")
            self._check_live_operation_limit(db, "fetch", including_current=False)

    def check_dispatch_dependencies(self, db, task):
        from .research_progress import require_current_execution
        require_current_execution(self, db)
        if task.role != "policy":
            package = self._package(db, task)
            from .extraction_scope import require_disjoint
            require_disjoint(self, db, task, package)
            from .source_review_feedback import require_current
            require_current(self, db, task, package)
            from .synthesis_feedback import require_current as require_synthesis_current
            require_synthesis_current(self, db, task, package)
            row = self._question(db, task.target_id)
            if row["revision"] != package.question_revision:
                raise FrameworkError("stale_dependency", "Question semantics changed")

    def record_readonly_batch(self, task, calls):
        from .readonly_tools import admit_batch
        admit_batch(self, task, calls)

    def record_tool_use(self, task, operation_id, name, arguments):
        if name not in task.allowed_capabilities:
            raise FrameworkError("unauthorized", "Tool is outside task authorization")
        with self.workspace.transaction() as db:
            if task.role == "policy" and name in MEMORY_CAPABILITIES[:2]:
                self._check_task(db, task)
            else:
                self._package(db, task)
            value = (task.task_id, name, dump(arguments))
            old = db.execute("SELECT task_id,name,args FROM tools WHERE run_id=? AND operation_id=?", (self.run_id, operation_id)).fetchone()
            if old:
                if tuple(old) != value: raise FrameworkError("identity_conflict", "Tool identity changed")
                return
            count = db.execute("SELECT COUNT(*) FROM tools WHERE run_id=? AND task_id=?", (self.run_id, task.task_id)).fetchone()[0]
            if task.resources.max_tool_calls is not None and count >= task.resources.max_tool_calls:
                raise FrameworkError("resource_limit", "Tool allowance exhausted")
            db.execute("INSERT INTO tools VALUES (?,?,?,?,?)", (self.run_id, operation_id, *value))

    def selection_candidates(self, task):
        package = self.package(task)
        result = []
        for doc in self.documents(task):
            text = self.blobs.get(doc.text)
            result.extend(SelectionCandidate(candidate_id=s.span_id, text=text[s.start:s.end], required=s.span_id in package.required_span_ids) for s in doc.spans)
        return tuple(result)

    def locate(self, task, query):
        from ..literature.directory import span_metadata
        if "locate" not in task.allowed_capabilities:
            raise FrameworkError("unauthorized", "Task cannot locate source passages")
        terms = set(query.casefold().split())
        values = {c.candidate_id: sum(t in c.text.casefold() for t in terms) for c in self.selection_candidates(task)}
        return sorted([dict(**span_metadata(s), score=values[s.span_id]) for d in self.documents(task) for s in d.spans], key=lambda s: (-s["score"], s["span_id"]))

    def inspect(self, kind, identity=None):
        if kind == "focus":
            with self.workspace.connection() as db:
                targets = [identity] if identity else [r[0] for r in db.execute("SELECT target_id FROM questions WHERE run_id=? ORDER BY target_id", (self.run_id,))]
                views = []
                for target in targets:
                    question = self._question(db, target)
                    artifacts = self._target_artifacts(db, target)
                    groups = {"support": [], "counterevidence": [], "context": [], "pending": []}
                    for artifact in artifacts:
                        relation = artifact["data"].get("relation")
                        key = "pending" if artifact["review_status"] == "not_reviewed" else "counterevidence" if relation in {"contradicts", "bounds"} else "support" if relation == "supports" else "context"
                        groups[key].append({"artifact_id": artifact["artifact_id"], "review_status": artifact["review_status"],
                                            "current": self._artifact_current(db, artifact), "reason": artifact["data"].get("reason", artifact["kind"])})
                    views.append({"target_id": target, "evidence_revision": question["evidence_revision"], "groups": groups,
                                  "document_ids": [d.document_id for d in self._target_documents(db, target)]})
                return views[0] if identity else views
        tables = {"source": ("sources", "source_id"), "document": ("documents", "document_id"),
                  "artifact": ("science_artifacts", "artifact_id"), "review": ("science_reviews", "review_id"),
                  "context": ("packages", "package_id"), "gap": ("science_gaps", "gap_id"), "search": ("searches", "search_id")}
        if kind == "span":
            with self.workspace.connection() as db:
                for row in db.execute("SELECT data FROM documents WHERE run_id=?", (self.run_id,)):
                    doc = DocumentRevision.model_validate_json(row[0])
                    for span in doc.spans:
                        if span.span_id == identity:
                            return {"ref": span.model_dump(mode="json"), "text": self.blobs.get(doc.text)[span.start:span.end]}
            raise FrameworkError("unauthorized", "Span does not belong to this run")
        if kind not in tables: raise FrameworkError("invalid_inspection", "Unknown scientific record kind")
        table, key = tables[kind]
        with self.workspace.connection() as db:
            rows = db.execute(f"SELECT data FROM {table} WHERE run_id=?" + (f" AND {key}=?" if identity else "") + " ORDER BY rowid", (self.run_id, identity) if identity else (self.run_id,)).fetchall()
            if identity and not rows: raise FrameworkError("unauthorized", "Record does not belong to this run")
            return json.loads(rows[0][0]) if identity else [json.loads(r[0]) for r in rows]

    def snapshot(self):
        from .resources import ResourceLedger
        with self.workspace.connection() as db:
            info = self._info(db)
            result = {"run_id": self.run_id, "profile": info["profile"], "source_version": info["source_version"],
                "observation": self._observe(db).model_dump(mode="json"), "stop_reason": info["stop_reason"],
                "receipts": [json.loads(r[0]) for r in db.execute("SELECT data FROM commits WHERE run_id=? ORDER BY rowid", (self.run_id,))],
                "decisions": [json.loads(r[0]) for r in db.execute("SELECT data FROM decisions WHERE run_id=? ORDER BY rowid", (self.run_id,))],
                "failures": [dict(r) for r in db.execute("SELECT task_id,code,message FROM failures WHERE run_id=?", (self.run_id,))]}
        result.update(calls=ResourceLedger(self).rows(), resources=ResourceLedger(self).summary(),
                      sources=self.inspect("source"), artifacts=self.inspect("artifact"), reviews=self.inspect("review"),
                      open_issues=[g for g in self.inspect("gap") if g["status"] == "open"],
                      model_mode="live" if self.workspace.identity["mode"] == "live" else "fake",
                      actual_paid_cost_microusd=None if self.workspace.identity["mode"] == "live" else 0,
                      scientific_quality_validated=False)
        return result


def create_science_run(workspace, profile_name, campaign_id, account_id="fake", scope_limit=None, rate_group="default", *, settings=None, initialize=None):
    from ..profiles.literature import profile
    settings = profile(profile_name) if settings is None else settings
    run_id = uuid.uuid4().hex
    with workspace.transaction() as db:
        campaign = db.execute("SELECT * FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
        if campaign is None: raise FrameworkError("invalid_budget", "Run requires an existing campaign")
        if rate_group == "*" or not db.execute("SELECT 1 FROM accounts WHERE account_id=? AND rate_group=?", (account_id, rate_group)).fetchone():
            raise FrameworkError("invalid_account", "Run requires a configured account")
        limit = campaign["limit_microusd"] if scope_limit is None else scope_limit
        if type(limit) is not int or not 0 <= limit <= campaign["limit_microusd"]:
            raise FrameworkError("invalid_budget", "Run sublimit exceeds its campaign")
        root = workspace.root / "runs" / run_id
        root.mkdir(); (root / "blobs").mkdir()
        goal = settings["goal"]
        db.execute("INSERT INTO runs(run_id,campaign_id,account_id,profile,source_version,goal,experiment_requested) VALUES (?,?,?,?,?,?,0)", (run_id, campaign_id, account_id, profile_name, source_version(), goal))
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,256)", (run_id, campaign_id, "campaign:" + campaign_id, limit))
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,32)", (run_id + ":policy", campaign_id, run_id, limit))
        db.execute("INSERT INTO scopes VALUES (?,?,?,?,224)", (run_id + ":target:method", campaign_id, run_id, limit))
        task = Task(task_id=run_id + ":policy", run_id=run_id, parent_task_id=None, target_id="root", goal=goal, role="policy",
                    allowed_capabilities=augment_capabilities(settings, ("dispatch", "wait", "cancel", "stop"), policy=True),
                    materials=(), budget_scope_id=run_id + ":policy",
                    account_id=account_id, rate_group=rate_group, resources=ResourceScope(max_model_calls=32))
        db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (run_id, task.task_id, dump(task)))
        config = {k: v for k, v in settings.items() if k not in {"fixtures"}}
        config["eligible_evidence_contract"] = "edara.eligible-evidence/v1"
        db.execute("INSERT INTO questions(run_id,target_id,data) VALUES (?,?,?)", (run_id, "method", dump(config)))
        if settings.get("scientific_coverage_contract") == "edara.scientific-coverage/v1":
            gap = EvidenceGap(gap_id=run_id + ":gap:method", target_id="method",
                description="Source-material coverage for candidate design has not yet been independently established",
                needed_fact="Identify source-bound mechanisms, experiments, results, conditions, limitations and relevant baselines, "
                    "then independently assess their coverage for candidate design. Available source files and a public topic "
                    "do not establish scientific adequacy; candidate-specific claims require their own evidence after proposal.")
        else:
            gap = EvidenceGap(gap_id=run_id + ":gap:method", target_id="method", description="Applicability requires source-bound evidence and independent review", needed_fact=settings["question"])
        db.execute("INSERT INTO science_gaps VALUES (?,?,?,?)", (run_id, gap.gap_id, "method", dump(gap)))
        if initialize is not None:
            initialize(ScienceRepository(workspace, run_id, verify=False), db)
    return ScienceRepository(workspace, run_id)
