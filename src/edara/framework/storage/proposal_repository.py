"""Candidate-scoped authorization over the existing independent task host."""
from __future__ import annotations

import json
from ..domain.contracts import FrameworkError, ResourceScope
from ..domain.proposal import PROPOSAL_KINDS, ProblemAnchor
from ..domain.workspace import Assignment, Decision, DecisionDraft, Receipt, ScopedBlob, Task
from .run_repository import dump
from .science_repository import ScienceRepository, create_science_run
from .science_sources import digest
from .proposal_context import ProposalContext
from .proposal_facts import ProposalFacts
from .proposal_submission import ProposalSubmission
from .evaluation_repository import EvaluationMixin
from .research_progress import progress_view, revision_history, revision_allowed, reserve


class ProposalRepository(EvaluationMixin, ProposalContext, ProposalFacts, ProposalSubmission, ScienceRepository):
    proposal = True

    def _unknown_subject_operations(self, db, target_id):
        """Keep unresolved sends scoped to their original lineage and subject.

        Continuation retains subject identities. A new run, task or corrected
        implementation must not silently resample an unknown candidate.
        """
        from .research_progress import lineage_for
        lineage = lineage_for(self, db, target_id)
        runs = [row[0] for row in db.execute(
            "SELECT run_id FROM research_run_bindings WHERE lineage_id=?", (lineage,))] if lineage else [self.run_id]
        result = []
        for run_id in runs:
            for row in db.execute("SELECT o.operation_id,o.task_id,o.phase,o.hold,t.data FROM operations o "
                    "JOIN tasks t ON t.run_id=o.run_id AND t.task_id=o.task_id "
                    "WHERE o.run_id=? AND o.phase='outcome_unknown'", (run_id,)):
                task = json.loads(row["data"])
                if task.get("target_id") == target_id and task.get("work_kind") in PROPOSAL_KINDS:
                    result.append({"run_id": run_id, "operation_id": row["operation_id"],
                        "task_id": row["task_id"], "subject_id": task["subject_id"],
                        "work_kind": task["work_kind"], "phase": row["phase"], "held_microusd": row["hold"]})
        return result

    def _head_records(self, db, target_id):
        return [self._any_artifact(db, r[0]) for r in db.execute(
            "SELECT h.artifact_id FROM proposal_heads h JOIN proposal_artifacts a ON h.run_id=a.run_id AND h.artifact_id=a.artifact_id "
            "WHERE h.run_id=? AND json_extract(a.data,'$.target_id')=? ORDER BY a.rowid", (self.run_id, target_id))]

    def _view(self, db, row):
        from ..design.rules import rubric_context
        view = super()._view(db, row)
        goal = self._goal(db, row["target_id"])
        records = self._head_records(db, row["target_id"])
        current = [r for r in records if r["current"]]
        from .review_pairs import REVIEW_KINDS, pair, state
        review_states = {r["artifact_id"]: state(self, db, r)
            for r in current if r["kind"] in REVIEW_KINDS.values()}
        subjects = []
        failures = {r[0] for r in db.execute("SELECT task_id FROM failures WHERE run_id=?", (self.run_id,))}
        from .review_corrections import enabled, states
        loop = enabled(self, db, row["target_id"])
        corrections = states(self, db, row["target_id"]) if loop else []
        unknown = self._unknown_subject_operations(db, row["target_id"])
        failures -= {r["original_task_id"] for r in corrections if r["status"] in {"handled", "superseded"}}
        for subject in goal["subjects"]:
            own = [a for a in current if a["subject_id"] == subject["subject_id"]]
            candidates = [a for a in own if a["kind"] == "candidate"]
            candidate = candidates[-1] if candidates else None
            assessments = [a for a in own if a["kind"] == "assessment" and candidate
                           and a["data"]["candidate_id"] == candidate["artifact_id"]]
            blocked = (any(t.task_id in failures and t.subject_id == subject["subject_id"] for t in self._tasks(db))
                       or any(item["subject_id"] == subject["subject_id"] for item in unknown))
            previous = [a for a in records if a["subject_id"] == subject["subject_id"] and a["kind"] == "candidate"]
            if view.get("material_coverage") and assessments:
                from .material_coverage import reassessment_due
                if any(reassessment_due(self, db, r) for r in pair(self, db, assessments[-1])):
                    assessments = []
            subjects.append(dict(subject, candidate_id=candidate["artifact_id"] if candidate else None,
                assessment_id=assessments[-1]["artifact_id"] if assessments else None, blocked=blocked,
                stale_candidate_id=previous[-1]["artifact_id"] if candidate is None and previous else None))
            if view.get("material_coverage") and assessments:
                from .material_coverage import scoped_source_state
                subjects[-1]["material_scope"] = scoped_source_state(self, db, assessments[-1])
        used = {r["kind"] for r in revision_history(self, db, goal["lineage_id"])}
        selections = [r for r in current if r["kind"] == "selection"]
        manifests = [r for r in current if r["kind"] == "manifest"]
        evidence_view = self._evidence_view(db, row["target_id"])
        view["proposal"] = {"problem": goal["problem"], "anchor_id": goal["anchor_id"],
            "rubrics": rubric_context("review_proposal"),
            "evidence_view": evidence_view.model_dump(mode="json"),
            "subjects": subjects, "artifacts": records, "candidate_revision_used": "candidate" in used,
            "proposal_revision_used": "proposal" in used, "selection": selections[-1] if selections else None,
            "manifest": manifests[-1]["data"] if manifests else None,
            "no_progress": goal.get("no_progress", 0), "review_pairs": review_states,
            "unresolved_operations": unknown,
            "revision_progress": progress_view(self, db, row["target_id"], evidence_view)}
        from .scientific_validation import candidate_admissions
        if view.get("scientific_validation"):
            view["proposal"]["validation_candidate_admissions"] = candidate_admissions(self, db, row["target_id"])
        from .contribution_review import required as coverage_required, validate_final
        if coverage_required(self, db, row["target_id"]):
            from .review_pairs import require_selection
            qualified = False
            if manifests:
                manifest = manifests[-1]["data"]
                try:
                    require_selection(self, db, self._any_artifact(db, manifest["comparison_id"]), manifest["candidate_id"])
                    final = self._any_artifact(db, manifest["review_id"]) if manifest["review_id"] else None
                    if final:
                        for item in pair(self, db, final):
                            validate_final(self, db, item)
                        qualified = True
                except FrameworkError:
                    qualified = False
            view["proposal"].update(scientific_coverage_contract="edara.scientific-coverage/v1",
                                    scientific_coverage_ready=qualified)
        if loop:
            from .review_workflow import resources
            view["proposal"].update(review_loop_contract="edara.proposal-review-loop/v1",
                resources=resources(self, db),
                review_submission_feedback=corrections,
                work_status={"submission_failures":corrections,
                    "scientific_blockers":[r["artifact_id"] for r in current if r["kind"] in REVIEW_KINDS.values()
                        and review_states[r["artifact_id"]]["ready"] and not review_states[r["artifact_id"]]["passed"]],
                    "pending_challenges":[r["artifact_id"] for r in current if r["kind"] in REVIEW_KINDS.values()
                        and not review_states[r["artifact_id"]]["ready"]],
                    "pending_source_reviews":[{"artifact_id":key,"kind":self._artifact(db,key)["kind"]} for key in view["review_pending"]]})
        return view

    def _tasks(self, db):
        return [self._task(db, r[0]) for r in db.execute("SELECT task_id FROM tasks WHERE run_id=? ORDER BY rowid", (self.run_id,))]

    def _science_failure_ids(self, observation, target_id=None):
        failed = super()._science_failure_ids(observation, target_id)
        return {t.task_id for t in observation.tasks if t.task_id in failed and t.work_kind not in PROPOSAL_KINDS}

    def legal_actions(self, observation):
        if observation.paused or observation.stopped: return []
        from ..design.rules import assessment_selectable
        actions = []
        busy = {(t.target_id, t.subject_id, t.work_kind) for t in observation.tasks if t.task_id in observation.pending_task_ids}
        handled_reviews = {r["original_task_id"] for v in observation.research
            for r in v.get("proposal", {}).get("review_submission_feedback", ()) if r["status"] in {"handled", "superseded"}}
        failed = {(t.target_id,t.subject_id,t.work_kind) for t in observation.tasks
                  if t.task_id in observation.blocked_task_ids and t.task_id not in handled_reviews}

        def offer(target, subject, kind, inputs=(), challenge_of=None):
            if (target, subject, kind) in busy | failed: return
            if any(item["subject_id"] == subject and item["work_kind"] == kind
                   and item["status"] not in {"handled", "superseded"}
                   for item in p.get("review_submission_feedback", ())): return
            if any(item["subject_id"] == subject and (item["work_kind"] == kind
                   or {item["work_kind"], kind} <= {"candidate", "revise_candidate"})
                   for item in p.get("unresolved_operations", ())): return
            if kind == "candidate" and any(item["subject_id"] == subject and
                    item["evidence_fingerprint"] == p["evidence_view"]["fingerprint"]
                    for item in p.get("validation_candidate_admissions", ())): return
            if kind in {"revise_candidate", "revise_proposal"} and not revision_allowed(p, kind, inputs): return
            if challenge_of and any(t.challenge_of == challenge_of for t in observation.tasks): return
            role = "reviewer" if kind in {"check_candidate", "compare_candidates", "review_proposal"} else "design"
            assignment = Assignment(target_id=target, subject_id=subject, role=role, work_kind=kind,
                                    input_ids=tuple(inputs), challenge_of=challenge_of)
            actions.append({"action": "dispatch", "assignments": [assignment.model_dump(mode="json")]})

        for view in observation.research:
            p = view["proposal"]
            target = view["target_id"]
            for correction in p.get("review_submission_feedback", ()):
                if correction["status"] != "available" or (target,correction["subject_id"],correction["work_kind"]) in busy:
                    continue
                if any(item["subject_id"] == correction["subject_id"]
                       and item["work_kind"] == correction["work_kind"] for item in p.get("unresolved_operations", ())):
                    continue
                assignment = Assignment(target_id=target,subject_id=correction["subject_id"],role="reviewer",
                    work_kind=correction["work_kind"],input_ids=tuple(correction["input_ids"]),
                    challenge_of=correction["challenge_of"],correction_of=correction["original_task_id"])
                actions.append({"action":"dispatch","assignments":[assignment.model_dump(mode="json")]})
            science_failures = tuple(self._science_failure_ids(observation))
            science_observation = observation.model_copy(update={"blocked_task_ids": science_failures})
            literature_actions = [a for a in super().legal_actions(science_observation)
                                  if a.get("action") == "dispatch" and target in a.get("targets", ())]
            if view.get("scientific_validation") and not view["scientific_validation"]["search_completed"]:
                actions.extend(literature_actions)
                continue
            if not view["synthesis_current"] and not any(a["kind"] == "candidate" for a in p["artifacts"]):
                actions.extend(literature_actions)
                continue
            if view.get("material_coverage"):
                # General supplementation remains available after synthesis or
                # early candidates, bound to a concrete unaddressed gap.
                actions.extend(a for a in literature_actions if a.get("work_kind") in {"acquire", "resolve_gap"})
            # New material continues through source-faithfulness review before
            # scientific design review; existing candidates are retained.
            if view["review_pending"] or view["unextracted_document_ids"] or view.get("pending_extract_span_ids"):
                actions.extend(a for a in literature_actions if a.get("work_kind") in {"review", "extract"})
                continue
            records = {r["artifact_id"]: r for r in p["artifacts"] if r["current"]}
            def reviewed(record):
                return [records[key] for key in p["review_pairs"][record["artifact_id"]]["review_ids"]]

            def needs_challenge(record):
                if p["review_pairs"][record["artifact_id"]]["ready"]:
                    return False
                original = next(t for t in observation.tasks if t.task_id == record["task_id"])
                offer(target, original.subject_id, original.work_kind, original.input_artifact_ids,
                      challenge_of=record["artifact_id"])
                return True
            candidates, assessments = [], []
            initial = []
            for subject in p["subjects"]:
                sid = subject["subject_id"]
                candidate = records.get(subject["candidate_id"])
                assessment = records.get(subject["assessment_id"])
                if candidate is None:
                    # Existing stale content cannot be replaced by free regeneration.
                    if not any(r["kind"] == "candidate" and r["subject_id"] == sid for r in p["artifacts"]):
                        before = len(actions)
                        offer(target, sid, "candidate", (p["anchor_id"],))
                        if len(actions) > before: initial.append(actions.pop())
                    elif subject.get("stale_candidate_id"):
                        original = subject["stale_candidate_id"]
                        feedback = [a["artifact_id"] for a in p["artifacts"] if (
                            a["kind"] in {"assessment", "assessment_challenge", "proposal_review", "proposal_review_challenge"}
                            and a["data"]["candidate_id"] == original or
                            a["kind"] in {"comparison", "comparison_challenge"} and original in a["data"]["candidate_ids"])]
                        offer(target, sid, "revise_candidate", (original, *feedback))
                    continue
                candidates.append(candidate)
                if assessment is None:
                    offer(target, sid, "check_candidate", (candidate["artifact_id"],))
                elif not needs_challenge(assessment):
                    assessments.append(assessment)
                    if p.get("review_loop_contract"):
                        pair = reviewed(assessment)
                        findings = [f for review in pair for f in review["data"]["findings"] if f["blocking"]]
                        if any(f.get("required_action", "revise") == "revise" for f in findings):
                            offer(target, sid, "revise_candidate", (candidate["artifact_id"], *(r["artifact_id"] for r in pair)))
            if initial:
                # A single batch authorizes two independent tasks, without a graph Send barrier.
                actions.append({"action": "dispatch", "assignments": [a for item in initial for a in item["assignments"]]})
            if len(candidates) != 2 or len(assessments) != 2: continue
            candidate_ids = tuple(c["artifact_id"] for c in candidates)
            assessment_ids = tuple(a["artifact_id"] for a in assessments)
            comparisons = [r for r in records.values() if r["kind"] == "comparison"
                           and set(r["data"]["candidate_ids"]) == set(candidate_ids)
                           and set(r["data"]["assessment_ids"]) == set(assessment_ids)]
            if not comparisons:
                offer(target, target + ":comparison", "compare_candidates", (*candidate_ids, *assessment_ids))
                continue
            comparison = comparisons[-1]
            if needs_challenge(comparison): continue
            comparison_pair = reviewed(comparison)
            comparison = next((r for r in comparison_pair if r["data"]["recommendation"] != "select"), comparison)
            recommendation = comparison["data"]["recommendation"]
            if recommendation == "revise":
                affected = {f["artifact_id"] for review in comparison_pair for f in review["data"]["findings"] if f["blocking"]}
                if not affected:
                    affected = {comparison["data"].get("preferred_candidate_id")}
                for candidate in candidates:
                    chosen = candidate["artifact_id"]
                    if chosen not in affected: continue
                    assessment = next(a for a in assessments if a["data"]["candidate_id"] == chosen)
                    offer(target, candidate["subject_id"], "revise_candidate", (chosen, assessment["artifact_id"],
                          *(review["artifact_id"] for review in comparison_pair)))
                continue
            if recommendation == "supplement":
                if (p.get("review_loop_contract") and view.get("source_work_available",{}).get("acquire") or not p.get("review_loop_contract") and view["no_progress"] < 2) and (target, None, "acquire") not in busy | failed and (not view.get("material_coverage") or view["supplement_gap_ids"]):
                    actions.extend([a for a in literature_actions if a.get("work_kind") == "acquire"] if view.get("evidence_work_contract") else
                        [{"action": "dispatch", "role": "evidence", "work_kind": "acquire", "targets": [target]}])
                continue
            selection = p["selection"]
            if selection is None and recommendation == "select":
                permitted_candidates = []
                for candidate, assessment in zip(candidates, assessments):
                    blocked_by_comparison = any(f["blocking"] and f["artifact_id"] == candidate["artifact_id"]
                                                for review in comparison_pair for f in review["data"]["findings"])
                    from .material_coverage import selectable
                    scope = next(s.get("material_scope", {}) for s in p["subjects"] if s["subject_id"] == candidate["subject_id"])
                    material_ready = not view.get("material_coverage") or (selectable(assessment["data"]) and scope.get("selectable", False))
                    if material_ready and p["review_pairs"][assessment["artifact_id"]]["passed"] and not blocked_by_comparison:
                        permitted_candidates.append(candidate["artifact_id"])
                        actions.append({"action": "select", "comparison_id": comparison["artifact_id"],
                                        "selected_candidate_id": candidate["artifact_id"]})
                if not permitted_candidates:
                    for candidate, assessment in zip(candidates, assessments):
                        if any(f["blocking"] and f["artifact_id"] == candidate["artifact_id"]
                               for review in comparison_pair for f in review["data"]["findings"]):
                            offer(target, candidate["subject_id"], "revise_candidate", (candidate["artifact_id"],
                                  assessment["artifact_id"], *(r["artifact_id"] for r in comparison_pair)))
                continue
            if selection is None: continue
            chosen = selection["data"]["candidate_id"]
            selected_assessment = next(a for a in assessments if a["data"]["candidate_id"] == chosen)
            methods = [r for r in records.values() if r["kind"] == "method" and r["data"]["candidate_id"] == chosen]
            base = (chosen, selected_assessment["artifact_id"], selection["artifact_id"])
            if not methods:
                offer(target, target + ":proposal", "method", base)
                continue
            method = methods[-1]
            plans = [r for r in records.values() if r["kind"] == "plan" and r["data"]["method_id"] == method["artifact_id"]]
            if not plans:
                offer(target, target + ":proposal", "plan", (*base, method["artifact_id"]))
                continue
            plan = plans[-1]
            reviews = [r for r in records.values() if r["kind"] == "proposal_review" and r["data"]["method_id"] == method["artifact_id"] and r["data"]["plan_id"] == plan["artifact_id"]]
            if not reviews:
                offer(target, target + ":proposal", "review_proposal", (*base, method["artifact_id"], plan["artifact_id"]))
            else:
                if needs_challenge(reviews[-1]): continue
                final_pair = reviewed(reviews[-1])
                feedback = next((r for r in final_pair if any(f["blocking"] for f in r["data"]["findings"])), reviews[-1])
                blocking = [f for r in final_pair for f in r["data"]["findings"] if f["blocking"]]
                supplement = any(f.get("required_action") == "supplement" for f in blocking)
                if supplement and (p.get("review_loop_contract") and view.get("source_work_available",{}).get("acquire") or not p.get("review_loop_contract") and view["no_progress"] < 2) and (target, None, "acquire") not in busy | failed and (not view.get("material_coverage") or view["supplement_gap_ids"]):
                    actions.extend([a for a in literature_actions if a.get("work_kind") == "acquire"] if view.get("evidence_work_contract") else
                        [{"action": "dispatch", "role": "evidence", "work_kind": "acquire", "targets": [target]}])
                affects_candidate = any(f["artifact_id"] == chosen or any(loc.startswith("candidate.") for loc in f["locations"]) for f in blocking)
                if affects_candidate and not supplement:
                    candidate = records[chosen]
                    offer(target, candidate["subject_id"], "revise_candidate",
                          (chosen, selected_assessment["artifact_id"], comparison["artifact_id"], feedback["artifact_id"]))
                elif blocking and not supplement:
                    offer(target, target + ":proposal", "revise_proposal", (*base, method["artifact_id"], plan["artifact_id"], feedback["artifact_id"]))
        if observation.pending_task_ids:
            actions.extend(({"action": "wait"}, {"action": "cancel", "task_ids": list(observation.pending_task_ids)}))
        else: actions.append({"action": "stop"})
        closure = self._gap_closure_action(observation)
        if closure:
            actions.append(closure)
        actions = list({json.dumps(a, sort_keys=True): a for a in actions}.values())
        if any(v["proposal"].get("review_loop_contract") for v in observation.research):
            from .review_workflow import filter_actions
            actions = filter_actions(observation, actions)
        return actions

    def decide(self, round_index, draft, observation, call_id):
        if draft.action == "dispatch" and not draft.assignments:
            try:
                return super().decide(round_index, draft, observation, call_id)
            except FrameworkError as error:
                original = self.legal_actions(observation)
                was_legal = all(any(a.get("action") == "dispatch" and a.get("role") == draft.role
                    and a.get("work_kind") == draft.work_kind and target in a.get("targets", ()) for a in original)
                    for target in draft.targets)
                if error.code not in {"stale_dependency", "illegal_action"} or not was_legal:
                    raise
                # The inherited science admission transaction has rolled back.
                # Record its refusal as an explicit decision, then let the next
                # graph round observe fresh facts under a fresh operation ID.
                with self.workspace.transaction() as db:
                    root = self._task(db, self.run_id + ":policy")
                    self._bind_response(db, root.task_id, (call_id,), draft)
                    decision = Decision(decision_id=f"{self.run_id}:decision:{round_index}", round_index=round_index,
                        draft=draft, observation=observation, task_ids=(), admission_status="stale", admission_reason=str(error))
                    self._save_decision(db, root, decision, call_id)
                    self._event(db, root.task_id, "control", decision.decision_id + ":stale")
                    return decision
        draft = DecisionDraft.model_validate(draft.model_dump(mode="json"))
        identity = f"{self.run_id}:decision:{round_index}"
        with self.workspace.transaction() as db:
            old = db.execute("SELECT data FROM decisions WHERE run_id=? AND decision_id=?", (self.run_id, identity)).fetchone()
            if old:
                decision = Decision.model_validate_json(old[0])
                if decision.draft != draft or decision.observation != observation:
                    raise FrameworkError("identity_conflict", "Policy decision identity changed")
                return decision
            root = self._task(db, self.run_id + ":policy")
            response = self._bind_response(db, root.task_id, (call_id,), draft)
            request = self.blobs.get(ScopedBlob.model_validate_json(response["request_ref"]))
            from .format_repair import original_request
            request = original_request(self, db, call_id, request)
            from .policy_context import validate_observation
            if not validate_observation(self, db, root, request, round_index, observation, call_id):
                decision = Decision(decision_id=identity, round_index=round_index, draft=draft,
                    observation=observation, task_ids=(), admission_status="stale",
                    admission_reason="Scientific facts changed after the frozen Policy observation")
                self._save_decision(db, root, decision, call_id)
                self._event(db, root.task_id, "control", identity + ":stale")
                return decision
            actual = self._observe(db)
            legal = self.legal_actions(actual)
            task_ids = []
            original_legal = self.legal_actions(observation)
            def permitted(actions):
                if draft.action == "dispatch":
                    return all(any(a.model_dump(mode="json") in item.get("assignments", ()) for item in actions) for a in draft.assignments)
                if draft.action == "select":
                    return {"action": "select", "comparison_id": draft.comparison_id,
                            "selected_candidate_id": draft.selected_candidate_id} in actions
                if draft.action == "cancel":
                    return any(a["action"] == "cancel" and set(draft.cancel_task_ids) <= set(a.get("task_ids", a.get("cancel_task_ids", ()))) for a in actions)
                if draft.action == "close_gaps":
                    return any(a["action"] == "close_gaps" and set(draft.resolve_gap_ids) <= set(a["resolve_gap_ids"]) for a in actions)
                return any(a["action"] == draft.action for a in actions)
            if not permitted(original_legal):
                raise FrameworkError("illegal_action", "Policy chose outside its actually observed legal actions")
            changed = not permitted(legal)
            if draft.action == "close_gaps":
                changed |= self._gap_closure_bindings(observation, draft.resolve_gap_ids) != self._gap_closure_bindings(actual, draft.resolve_gap_ids)
            for assignment in draft.assignments:
                if assignment.work_kind == "candidate":
                    prior_view = next(v for v in observation.research if v["target_id"] == assignment.target_id)
                    changed |= prior_view["proposal"]["evidence_view"]["fingerprint"] != self._evidence_view(db, assignment.target_id).fingerprint
            if changed:
                decision = Decision(decision_id=identity, round_index=round_index, draft=draft,
                    observation=observation, task_ids=(), admission_status="stale",
                    admission_reason="Relevant facts changed between the recorded Policy observation and admission")
                self._save_decision(db, root, decision, call_id)
                self._event(db, root.task_id, "control", identity + ":stale")
                return decision
            if draft.action == "dispatch":
                for assignment in draft.assignments:
                    value = assignment.model_dump(mode="json")
                    if not any(value in a.get("assignments", ()) for a in legal):
                        raise FrameworkError("illegal_action", "Candidate-scoped assignment is not currently legal")
                    goal = self._goal(db, assignment.target_id)
                    task_id = identity + ":" + digest(value)[:16]
                    from ..domain.memory import augment_capabilities
                    capabilities = self._assignment_capabilities(assignment)
                    if assignment.work_kind in PROPOSAL_KINDS:
                        capabilities = augment_capabilities(self.runtime_settings(), capabilities)
                    task = Task(task_id=task_id, run_id=self.run_id, parent_task_id=root.task_id,
                        target_id=assignment.target_id, goal=goal["problem"]["question"], role=assignment.role,
                        work_kind=assignment.work_kind, subject_id=assignment.subject_id,
                        input_artifact_ids=assignment.input_ids, goal_lineage_id=goal["lineage_id"], package_id=task_id + ":package",
                        challenge_of=assignment.challenge_of,
                        correction_of=assignment.correction_of,
                        allowed_capabilities=capabilities, materials=(),
                        budget_scope_id=self.run_id + ":target:" + assignment.target_id, account_id=root.account_id,
                        rate_group=root.rate_group, resources=self._assignment_resources(assignment))
                    if self.workspace.identity["mode"] == "live":
                        from .live_binding import config_for
                        config = config_for(self, db)
                        profile = config.models[task.role]
                        task = task.model_copy(update={"account_id": profile.account_id, "rate_group": profile.rate_group,
                            "resources": ResourceScope(max_model_calls=None, max_tool_calls=None, provider_mode="live",
                                budget_usd=config.generation_limit_microusd / 1_000_000)})
                    correction_package = None
                    if assignment.correction_of:
                        from .review_corrections import admit
                        view = next(v for v in actual.research if v["target_id"] == assignment.target_id)
                        offered = next(r for r in view["proposal"]["review_submission_feedback"]
                                     if r["original_task_id"] == assignment.correction_of and r["status"] == "available")
                        task, correction_package = admit(self, db, task, offered)
                    db.execute("INSERT INTO tasks(run_id,task_id,data) VALUES (?,?,?)", (self.run_id, task_id, dump(task)))
                    historical = []
                    if assignment.work_kind in {"revise_candidate", "revise_proposal"}:
                        current_view = next(v for v in actual.research if v["target_id"] == assignment.target_id)
                        reserve(self, db, task, current_view["proposal"])
                    if assignment.work_kind in {"check_candidate", "review_proposal"} and not assignment.challenge_of:
                        kinds = ("assessment", "comparison", "proposal_review", "assessment_challenge", "comparison_challenge", "proposal_review_challenge") if assignment.work_kind == "check_candidate" else ("proposal_review", "proposal_review_challenge")
                        rows = db.execute("SELECT data FROM proposal_artifacts WHERE run_id=? AND kind IN (" + ",".join("?" for _ in kinds) + ") ORDER BY rowid", (self.run_id, *kinds)).fetchall()
                        historical = [json.loads(r[0])["artifact_id"] for r in rows if any(f["artifact_id"] in assignment.input_ids or f["artifact_id"] in self._ancestor_versions(db, assignment.input_ids)
                                      for f in json.loads(r[0])["data"].get("findings", ()))]
                        if assignment.work_kind == "check_candidate":
                            historical.extend(json.loads(r[0])["artifact_id"] for r in db.execute(
                                "SELECT data FROM proposal_artifacts WHERE run_id=? AND kind='revision'", (self.run_id,))
                                if set(json.loads(r[0])["data"].get("new_ids", ())) & set(assignment.input_ids))
                    package = correction_package or self._make_proposal_package(db, task, historical_ids=historical)
                    # Admission compares just this subject's actual frozen inputs.
                    old_view = next(v for v in observation.research if v["target_id"] == assignment.target_id)
                    old_records = {r["artifact_id"]: r for r in old_view["proposal"]["artifacts"]}
                    if any(k not in old_records or (not old_records[k]["current"] and k not in package.historical_artifact_ids) for k in assignment.input_ids):
                        raise FrameworkError("stale_dependency", "Assignment input was not current in the Policy observation")
                    if assignment.work_kind == "candidate" and old_view["proposal"]["evidence_view"]["fingerprint"] != package.evidence_view.fingerprint:
                        raise FrameworkError("stale_dependency", "Initial design evidence changed before admission")
                    from .scientific_validation import reserve_candidate
                    reserve_candidate(self, db, task, package.evidence_view.fingerprint)
                    db.execute("INSERT INTO packages VALUES (?,?,?,?)", (self.run_id, task.package_id, task_id, dump(package)))
                    task_ids.append(task_id)
            elif draft.action == "select":
                value = {"action": "select", "comparison_id": draft.comparison_id, "selected_candidate_id": draft.selected_candidate_id}
                if value not in legal: raise FrameworkError("illegal_selection", "Selection lacks a current complete comparison and eligible candidate")
                comparison = self._any_artifact(db, draft.comparison_id)
                from .review_pairs import require_selection, challenge
                require_selection(self, db, comparison, draft.selected_candidate_id)
                candidate = self._any_artifact(db, draft.selected_candidate_id)
                selected_task = root.model_copy(update={"target_id": candidate["target_id"], "subject_id": candidate["target_id"] + ":proposal"})
                selection_id = self._put_proposal(db, selected_task, "selection", {"comparison_id": draft.comparison_id,
                    "candidate_id": draft.selected_candidate_id, "reason": draft.reason},
                    dependencies=(draft.comparison_id, draft.selected_candidate_id, challenge(self, db, comparison)["artifact_id"]))
                self._save_manifest(db, root, candidate["target_id"])
                self._event(db, root.task_id, "control", selection_id)
            elif draft.action == "close_gaps":
                self._continue_after_gap_closure(db, draft.resolve_gap_ids, observation, actual)
                self._event(db, root.task_id, "control", identity + ":gaps-closed")
            elif draft.action == "stop":
                if actual.pending_task_ids: raise FrameworkError("illegal_action", "Pending tasks must finish or be cancelled before stopping")
                self._close_reviewed_gaps(db, draft.resolve_gap_ids, actual)
                for view in actual.research: self._save_manifest(db, root, view["target_id"])
                db.execute("UPDATE runs SET stopped=1,stop_reason=? WHERE run_id=?", (draft.reason, self.run_id))
            elif draft.action == "cancel":
                if not set(draft.cancel_task_ids) <= set(actual.pending_task_ids):
                    raise FrameworkError("illegal_action", "Only pending tasks may be cancelled")
                for task_id in draft.cancel_task_ids:
                    db.execute("UPDATE tasks SET cancelled=1 WHERE run_id=? AND task_id=?", (self.run_id, task_id))
            elif not actual.pending_task_ids:
                raise FrameworkError("illegal_action", "Wait requires pending work")
            decision = Decision(decision_id=identity, round_index=round_index, draft=draft, observation=observation, task_ids=tuple(task_ids))
            self._save_decision(db, root, decision, call_id)
            return decision

    def _save_decision(self, db, root, decision, call_id):
        db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (self.run_id, decision.decision_id, decision.round_index, dump(decision)))
        self._consume(db, root.task_id, (call_id,), decision.decision_id)
        for event in decision.observation.events:
            db.execute("UPDATE events SET consumed_by=? WHERE run_id=? AND event_id=? AND consumed_by IS NULL", (decision.decision_id, self.run_id, event.event_id))

    def _assignment_capabilities(self, assignment):
        return ("read_artifact", "locate", "read_span", "artifacts")

    def _assignment_resources(self, assignment):
        return ResourceScope(max_model_calls=16, max_tool_calls=12)

    def _ancestor_versions(self, db, identities):
        families = {self._proposal_record(db, key)["family_id"] for key in identities if self._is_proposal(db, key)}
        return {r[0] for family in families for r in db.execute("SELECT artifact_id FROM proposal_artifacts WHERE run_id=? AND family_id=?", (self.run_id, family))}

    def report_failure(self, task_id, code, message):
        task = self.task(task_id)
        from ..domain.study import STUDY_KINDS
        if code != "stale_dependency" or task.work_kind not in PROPOSAL_KINDS | STUDY_KINDS:
            return super().report_failure(task_id, code, message)
        # A graph interrupted before its next model send may only have partial
        # responses. Preserve those as a stale execution receipt, without
        # pretending that the author completed a scientific draft.
        with self.workspace.transaction() as db:
            if self._receipt(db, task_id) is not None: return
            received = tuple(r[0] for r in db.execute(
                "SELECT operation_id FROM operations WHERE run_id=? AND task_id=? AND response_ref IS NOT NULL AND phase IN ('received','received_unsettled') ORDER BY rowid",
                (self.run_id, task_id)))
            body = {"kind": "stale_execution", "reason": message, "partial_response_ids": list(received)}
            content = self.blobs.put(body)
            receipt = Receipt(commit_id=task_id + ":result", run_id=self.run_id, task_id=task_id,
                target_id=task.target_id, status="stale", content=content, dependencies=(), reason=message)
            db.execute("INSERT INTO commits VALUES (?,?,?,?,?,?)", (self.run_id, receipt.commit_id, task_id, task.target_id, digest(body), dump(receipt)))
            if received: self._consume(db, task_id, received, receipt.commit_id)
            goal = self._goal(db, task.target_id)
            goal["no_progress"] = goal.get("no_progress", 0) + 1
            db.execute("UPDATE proposal_goals SET data=? WHERE run_id=? AND target_id=?", (dump(goal), self.run_id, task.target_id))
            self._event(db, task_id, "stale", receipt.commit_id)

    def inspect(self, kind, identity=None):
        mapping = {"candidate": "candidate", "comparison": "comparison", "selection": "selection",
                   "proposal": None, "revision": "revision", "dependency": None, "invalidation": None}
        if kind not in mapping: return super().inspect(kind, identity)
        with self.workspace.connection() as db:
            if kind in {"dependency", "invalidation"}:
                if identity: self._proposal_record(db, identity)
                table = "proposal_dependencies" if kind == "dependency" else "proposal_invalidations"
                return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE run_id=?" + (" AND artifact_id=?" if identity else "") + " ORDER BY rowid", (self.run_id, identity) if identity else (self.run_id,))]
            if identity:
                record = self._any_artifact(db, identity)
                if mapping[kind] and record["kind"] != mapping[kind]: raise FrameworkError("invalid_inspection", "Record kind differs")
                return record
            return [self._any_artifact(db, r[0]) for r in db.execute("SELECT artifact_id FROM proposal_artifacts WHERE run_id=?" + (" AND kind=?" if mapping[kind] else "") + " ORDER BY rowid", (self.run_id, mapping[kind]) if mapping[kind] else (self.run_id,))]

    def snapshot(self):
        result = super().snapshot()
        result.update(proposals=self.inspect("proposal"), invalidations=self.inspect("invalidation"),
                      dependencies=self.inspect("dependency"), experiment_status="not_run")
        return result


def create_proposal_run(workspace, profile_name, campaign_id, account_id="fake", scope_limit=None, rate_group="default", *,
                        settings=None, predecessor_run_id=None, handoff_paused_predecessor=False, initialize=None,
                        expected_predecessor_eligibility=None):
    from ..profiles.proposal import profile
    settings = profile(profile_name) if settings is None else settings
    if scope_limit is None and settings.get("scope_limit_microusd") is not None:
        with workspace.connection() as db:
            campaign = db.execute("SELECT limit_microusd FROM campaigns WHERE campaign_id=?", (campaign_id,)).fetchone()
            if campaign is None: raise FrameworkError("invalid_budget", "Proposal requires an existing campaign")
            scope_limit = min(settings["scope_limit_microusd"], campaign[0])
    def initialize_proposal(initial, db):
        repo = ProposalRepository(workspace, initial.run_id, verify=False)
        root = repo._task(db, repo.run_id + ":policy")
        problem = ProblemAnchor.model_validate(settings["problem"])
        lineage = repo.run_id + ":goal:method"
        goal = {"lineage_id": lineage, "problem": problem.model_dump(mode="json"), "no_progress": 0,
                "subjects": [{"subject_id": repo.run_id + f":candidate:{i}", "brief": brief} for i, brief in enumerate(settings["design_briefs"])]}
        if len(goal["subjects"]) != 2:
            raise FrameworkError("invalid_profile", "Stage 4 requires exactly two independent initial design briefs")
        db.execute("INSERT INTO proposal_goals VALUES (?,?,?,?)", (repo.run_id, "method", lineage, dump(goal)))
        scoped_root = root.model_copy(update={"target_id": "method", "subject_id": "method:problem"})
        goal["anchor_id"] = repo._put_proposal(db, scoped_root, "problem_anchor", goal["problem"])
        db.execute("UPDATE proposal_goals SET data=? WHERE run_id=? AND target_id='method'", (dump(goal), repo.run_id))
        config = json.loads(repo._question(db, "method")["data"])
        config.update({k: v for k, v in settings.items() if k not in {"fixtures", "problem", "design_briefs"}})
        # Source-faithfulness continues to address the actual literature question.
        db.execute("UPDATE questions SET data=? WHERE run_id=? AND target_id='method'", (dump(config), repo.run_id))
        db.execute("UPDATE runs SET profile=?,goal=? WHERE run_id=?", (profile_name, settings["goal"], repo.run_id))
        from ..domain.memory import augment_capabilities
        root = root.model_copy(update={"goal": settings["goal"], "allowed_capabilities": augment_capabilities(
            settings, ("dispatch", "select", "wait", "cancel", "stop"), policy=True)})
        db.execute("UPDATE tasks SET data=? WHERE run_id=? AND task_id=?", (dump(root), repo.run_id, root.task_id))
        from .research_progress import bind
        bind(repo, db, "method", goal["problem"], predecessor_run_id=predecessor_run_id,
             handoff_paused_predecessor=handoff_paused_predecessor,
             expected_predecessor_eligibility=expected_predecessor_eligibility)
        if initialize is not None:
            initialize(repo, db)
        from .scientific_validation import verify_creation
        verify_creation(repo, db, predecessor_run_id)

    initial = create_science_run(workspace, settings.get("literature_profile", "literature_supported"), campaign_id,
        account_id, scope_limit, rate_group, settings=settings, initialize=initialize_proposal)
    return ProposalRepository(workspace, initial.run_id)
