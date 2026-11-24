"""Role-level dispatch from a validated PolicyDecision to existing runners."""
from __future__ import annotations

from pathlib import Path
import hashlib

from ..domain.contracts import FrameworkError
from ..p1a.db import Database, now
from ..p2.db import ensure_schema as ensure_p2
from ..p2.runner import P2Runner, PaperSpec
from ..p2.supplement import run_request
from ..p3.runner import P3Runner
from ..p4b.experiment import P4bExperiment
from ..scout.admission import AdmissionRunner
from ..scout.coverage import CoverageJudge
from ..scout.db import ensure_schema as ensure_scout
from ..scout.runner import ScoutRunner
from ..topic.planner import TopicPlanner
from ..topic.service import ingest_uploads, read as read_topic
from .models import PolicyDecision
from .observation import target_detail


class Dispatcher:
    def __init__(self, workspace: str | Path, *, mode: str = "fake",
                 p3_editor=None, p3_reviewer=None, p4b_generator=None, p4b_judge=None,
                 p2_clients: dict | None = None, p2_parser_config: dict | None = None,
                 supplement_search=None, scout_search=None, admission_mode: str = "fake",
                 admission_model_config: str | Path | None = None,
                 parser_config: dict | None = None, supplement_document=None,
                 topic_planner=None, coverage_judge=None, min_papers: int = 3, max_papers: int = 12,
                 reviewers=None, arbiter=None, standby_reviewers=None, evidence_assessor=None, portfolio_reviewer=None,
                 portfolio_reviewer_descriptor=None, experiment_clients=None,
                 experiment_backend=None, experiment_transport=None):
        self.scout_search = scout_search
        self.topic_planner = topic_planner or TopicPlanner(min_papers=min_papers, max_papers=max_papers)
        self.coverage_judge = coverage_judge or CoverageJudge(min_papers=min_papers, max_papers=max_papers)
        self.min_papers = int(min_papers)
        self.max_papers = int(max_papers)
        self.workspace = Path(workspace)
        self.mode = mode
        self.p3_editor = p3_editor
        self.p3_reviewer = p3_reviewer
        self.p4b_generator = p4b_generator
        self.p4b_judge = p4b_judge
        self.p2_clients = p2_clients or {}
        self.reviewers, self.arbiter = reviewers, arbiter
        self.standby_reviewers = list(standby_reviewers or [])
        self.evidence_assessor = evidence_assessor
        self.portfolio_reviewer = portfolio_reviewer
        self.portfolio_reviewer_descriptor = portfolio_reviewer_descriptor
        self.experiment_clients = experiment_clients or {}
        self.experiment_backend = experiment_backend
        self.experiment_transport = experiment_transport
        self.p2_parser_config = p2_parser_config
        self.supplement_search = supplement_search
        self.admission_mode = admission_mode
        self.admission_model_config = admission_model_config
        self.parser_config = parser_config
        self.supplement_document = supplement_document
        self.execution_context = {"source": "system"}
        self.requirements = []
        self.review_output_duties = False

    def set_execution_context(self, context: dict, decision: PolicyDecision, audit: dict | None = None):
        self.execution_context = dict(context)
        kind = getattr(decision, "artifact_kind", None)
        from ..research.models import TRANSITIONS
        transition = getattr(decision, "transition", None) or TRANSITIONS.get(kind)
        if transition is None and not getattr(decision, "mandate_version", None):
            transition = {"p2": "idea_to_method", "supplement": "idea_to_method",
                          "p3": "proposal_to_plan_design"}.get(decision.role)
        source_ref = "policy-step:" + str(context.get("policy_step_id"))
        supplied = [*(audit or {}).get("output_requirements", []), *(audit or {}).get("carried_limits", [])]
        self.requirements = []
        self.review_output_duties = (decision.action in {"review_version", "review_result"}
            and (any(item.get("target_type") == "review_output" for item in supplied)
                 or ((audit or {}).get("compilation") or {}).get("version") == "semantic-policy-audit/v7"
                 and bool((audit or {}).get("required_changes"))))
        for index, item in enumerate(supplied):
            if item.get("target_type") in {"problem", "conclusion", "review_output"}:
                continue
            if transition is None and not item.get("required_by"):
                from ..domain.contracts import FrameworkError
                raise FrameworkError("audit_requirement_target_invalid", "Nonartifact actions cannot acquire an implicit artifact deadline")
            required_by = item.get("required_by") or transition
            valid_transitions = set(TRANSITIONS.values())
            if required_by not in valid_transitions:
                from ..domain.contracts import FrameworkError
                raise FrameworkError("audit_deadline_invalid", "Audit deadline is outside the explicit research transition contract")
            text = item["text"]
            delivery = item.get("delivery_deadline")
            if delivery is not None and (delivery != "action_completion" or decision.action != "author_artifact"
                    or index >= len((audit or {}).get("output_requirements", []))
                    or required_by != TRANSITIONS.get(kind)):
                from ..domain.contracts import FrameworkError
                raise FrameworkError("audit_deadline_invalid", "Output delivery applies only to the author's current artifact and current Review gate")
            self.requirements.append({"requirement_id": "audit-" + hashlib.sha256((source_ref + str(index) + text).encode()).hexdigest()[:24],
                                      "text": text, "required_by": required_by, "source_ref": source_ref,
                                      **({"delivery_deadline": delivery} if delivery is not None else {})})

    def _assess(self, candidates: list[dict]):
        db = Database(self.workspace / "research.db")
        ensure_p2(db)
        ensure_scout(db)
        try:
            brief = TopicPlanner.latest(db)
            if brief is None:
                return None
            result = self.coverage_judge.assess(self.workspace, brief, candidates)
            CoverageJudge.save(db, brief.topic, result)
            return result.model_dump(mode="json")
        finally:
            db.close()

    def dispatch(self, decision: PolicyDecision) -> dict:
        from .actions import ACTIONS, ResearchActions
        from ..execution.context import current_context
        from ..execution.service import RuntimeService
        db = Database(self.workspace / "research.db")
        try:
            context = current_context(db.conn)
            execution = RuntimeService(db.conn).get_execution(context["execution_id"]) if context else None
            protocol = (execution or {}).get("config", {}).get("policy_protocol")
            old_policy = bool(context and db.fetchone("SELECT 1 FROM sqlite_master WHERE name='policy_runs'") and
                              db.fetchone("SELECT 1 FROM policy_runs WHERE execution_id=?", (context["execution_id"],)))
        finally:
            db.close()
        if getattr(decision, "mandate_version", None) or protocol == "research/v1":
            if decision.action not in ACTIONS:
                raise FrameworkError("legacy_policy_action", "Research Policy cannot dispatch an implicit stage pipeline")
            db = Database(self.workspace / "research.db")
            try:
                return ResearchActions(self, db).dispatch(decision)
            finally:
                db.close()
        if self.mode == "live" and not (old_policy and protocol in {None, "stage-policy/v1"}):
            raise FrameworkError("legacy_policy_action", "Only an existing frozen legacy execution may resume the stage dispatcher")
        if decision.action in ACTIONS - {"inspect"}:
            raise FrameworkError("mandate_required", "Scientific actions require an active research mandate")
        if decision.action == "inspect":
            return target_detail(self.workspace, decision.target or "")
        if decision.action == "stop":
            return {"status": "stopped"}
        if decision.action != "dispatch":
            raise FrameworkError("invalid_policy_action", "Unknown action")
        if decision.role == "plan_topic":
            topic = read_topic(self.workspace).get("topic")
            if not topic:
                raise FrameworkError("topic_missing", "plan_topic needs a topic workspace")
            brief = self.topic_planner.plan(topic)
            db = Database(self.workspace / "research.db")
            try:
                brief_id = TopicPlanner.save(db, brief)
            finally:
                db.close()
            return {"status": "done", "brief_id": brief_id, "brief": brief.model_dump(mode="json")}
        if decision.role == "p2":
            db = Database(self.workspace / "research.db")
            try:
                rows = db.fetchall("SELECT reference_id,title,source_path FROM p2_corpus ORDER BY rowid")
            finally:
                db.close()
            if not rows:
                raise FrameworkError("p2_corpus_empty", "P2 dispatch needs a nonempty corpus")
            papers = [PaperSpec(reference_id=row["reference_id"], title=row["title"],
                                path=Path(row["source_path"])) for row in rows]
            runner = P2Runner(self.workspace, papers, mode=self.mode,
                              budget_microusd=max(0, decision.budget_microusd),
                              parser_config=self.p2_parser_config,
                              atomize_client=self.p2_clients.get("atomize"),
                              canonical_client=self.p2_clients.get("canonical"),
                              cross_client=self.p2_clients.get("cross"),
                              gap_client=self.p2_clients.get("gap"),
                              idea_client=self.p2_clients.get("idea"),
                              critic_client=self.p2_clients.get("critic"),
                              method_client=self.p2_clients.get("method"),
                              reviewers=self.reviewers, arbiter=self.arbiter,
                              execution_context=self.execution_context, requirements=self.requirements)
            try:
                result = runner.run()
                if result.get("status") != "done":
                    raise FrameworkError("dispatch_failed", f"P2 dispatch failed: {result.get('status')}: {result.get('error')}")
                return result
            finally:
                runner.close()
        if decision.role == "intake":
            result = ingest_uploads(self.workspace, parser_config=self.parser_config, mode=self.mode)
            if result.get("status") not in {"ingested", "no_uploads"}:
                raise FrameworkError("dispatch_failed", f"intake failed: {result}")
            return {**result, "coverage": self._assess([])}
        if decision.role == "scout":
            if self.scout_search is None:
                raise FrameworkError("dispatch_not_configured", "scout requires a search client")
            db = Database(self.workspace / "research.db")
            try:
                brief = TopicPlanner.latest(db)
            finally:
                db.close()
            if brief is None:
                raise FrameworkError("topic_brief_missing", "scout requires a topic brief")
            queries = [query for direction in brief.query_directions for query in direction.queries][:6]
            if decision.target:
                queries.insert(0, decision.target)
            scout = ScoutRunner(self.workspace, self.scout_search, mode=self.mode, max_results=6, max_queries=6)
            try:
                scout.run(read_topic(self.workspace).get("topic") or brief.topic, queries)
                hits = [dict(row) for row in scout.db.fetchall(
                    "SELECT hit_id,title,abstract,relevance,status FROM scout_hits WHERE admission_status IS NULL "
                    "ORDER BY relevance DESC, rowid LIMIT 12")]
            finally:
                scout.close()
            return {"status": "done", "queries": queries, "hits": hits, "coverage": self._assess(hits)}
        if decision.role == "admit":
            if not decision.target:
                raise FrameworkError("invalid_policy_decision", "admit requires a hit id")
            admission = AdmissionRunner(self.workspace)
            try:
                result = admission.run(decision.target, mode=self.admission_mode,
                                       model_config=self.admission_model_config,
                                       parser_config=self.parser_config,
                                       budget_microusd=max(0, decision.budget_microusd))
            finally:
                admission.close()
            if result.get("status") != "admitted":
                detail = (result.get("slice") or {}).get("error") or result.get("error") or ""
                raise FrameworkError("dispatch_failed", f"admission failed: {result.get('status')}: {detail}")
            db = Database(self.workspace / "research.db")
            ensure_p2(db)
            hit = db.fetchone("SELECT title,external_id FROM scout_hits WHERE hit_id=?", (decision.target,))
            try:
                db.execute("INSERT OR REPLACE INTO p2_corpus(reference_id,paper_id,title,raw_sha256,source_path,"
                           "status,created_at) VALUES(?,?,?,?,?,?,?)",
                           ("scout-" + decision.target, result["paper_id"], hit["title"] if hit else result["paper_id"],
                            hit["external_id"] if hit else decision.target, result["pdf"], "admitted", now()))
                db.conn.commit()
                candidates = [dict(row) for row in db.fetchall(
                    "SELECT hit_id,title,abstract,relevance,status FROM scout_hits "
                    "WHERE admission_status IS NULL ORDER BY relevance DESC, rowid LIMIT 12")]
            finally:
                db.close()
            return {**result, "coverage": self._assess(candidates)}
        if decision.role == "supplement":
            if self.supplement_search is None:
                raise FrameworkError("dispatch_not_configured", "supplement requires a search client")
            db = Database(self.workspace / "research.db")
            try:
                request = db.fetchone("SELECT request_id FROM p2_supplement_requests "
                                      "WHERE status IN ('proposed','running') ORDER BY rowid LIMIT 1")
            finally:
                db.close()
            if request is None:
                raise FrameworkError("supplement_request_missing", "no pending supplement request")
            result = run_request(self.workspace, request["request_id"], search_client=self.supplement_search,
                                 admission_mode=self.admission_mode,
                                 document=self.supplement_document,
                                 admission_model_config=self.admission_model_config,
                                 parser_config=self.parser_config,
                                 critic_client=self.p2_clients.get("critic"),
                                 method_client=self.p2_clients.get("method"),
                                 reviewers=self.reviewers, arbiter=self.arbiter, review_mode=self.mode,
                                 execution_context=self.execution_context, requirements=self.requirements)
            if result.get("status") not in {"done", "no_affected_ideas"}:
                raise FrameworkError("dispatch_failed", f"supplement failed: {result.get('status')}")
            return result
        if decision.role == "p3":
            runner = P3Runner(self.workspace, mode=self.mode,
                              budget_microusd=max(0, decision.budget_microusd),
                              reviewers=self.reviewers, arbiter=self.arbiter,
                              execution_context=self.execution_context, requirements=self.requirements)
            try:
                runner.editor_client = self.p3_editor
                runner.reviewer_client = self.p3_reviewer
                result = runner.run(force_new=decision.new_version)
                if result.get("status") != "done":
                    raise FrameworkError("dispatch_failed", f"P3 dispatch failed: {result.get('status')}: {result.get('error')}")
                return result
            finally:
                runner.close()
        if decision.role == "p4b":
            runner = P4bExperiment(self.workspace, generator_client=self.p4b_generator,
                                   judge_client=self.p4b_judge,
                                   budget_microusd=max(0, decision.budget_microusd), repeats=3)
            try:
                result = runner.run()
                if result.get("status") not in {"evaluated"}:
                    raise FrameworkError("dispatch_failed", f"P4b dispatch failed: {result.get('status')}")
                return result
            finally:
                runner.close()
        raise FrameworkError("role_not_enabled", f"Role {decision.role} is not enabled in v1")
