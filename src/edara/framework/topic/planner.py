"""Model-assisted topic decomposition with a deterministic fallback."""
from __future__ import annotations

import json
import uuid

from ..p1a.db import Database, has_table, now
from ..scout.query import plan_queries
from .models import QueryDirection, STARTUP_CONTRACT, STARTUP_CONTRACTS, LEGACY_STARTUP_CONTRACT, StartupBriefV2, TopicBrief
from ..policy.entrypoints import amodel_json, model_json, raise_if_control


VALIDATION_DUTIES = """validation_requirements are 1-6 generic duties any eventual solution must satisfy, such as matched comparison,
  valid measurement, falsification, and matched ablation for any claimed component. Do not prescribe a dataset,
  baseline, metric value, implementation or numeric budget; those are Method/Plan duties."""

SYSTEM_V2 = f"""You are the E-DARA startup planner. Turn the user's topic into a problem-and-validation contract,
not a preselected solution.
Return one JSON object only:
{{"topic":"...","problem_scope":"...","problem_questions":["..."],
 "validation_requirements":["..."],"optional_extensions":["..."],
 "query_directions":[{{"name":"...","queries":["..."]}}],
 "inclusion":["..."],"exclusion":["..."],"min_papers":3,"max_papers":12}}
Rules:
- problem_scope states the research problem, objects/data, outcome measures, boundaries and explicit non-goals.
  Do not name a preferred mechanism, candidate component, kernel, architecture, or a specific ablation list.
- Distinguish research design from execution authorization: a request not to run experiments in this current round
  does not prohibit designing a future empirical experiment. Do not turn that execution boundary into literature-only
  research unless the user explicitly limits the research method to literature review or synthesis.
- Treat literature as the basis for grounding and comparison by default, not as the only permitted research method.
  Preserve an explicit user literature-only constraint exactly when one is given.
- problem_questions are 1-3 open, uncertainty-reducing questions. Use which/how/under what conditions/to what extent.
  Do not write "does our proposed X..." and do not enumerate candidate mechanisms. The first question is primary.
- {VALIDATION_DUTIES}
- Propose the smallest coherent problem; one primary question is valid. Do not promote every background task
  into a required research task. Preserve explicit user multi-objective requirements.
- Also return required_question_indices_by_stage with idea/method/proposal lists of one-based positions,
  each including primary question 1; and question_requirement_reasons mapping each required secondary index
  (as a string) to why it is necessary for the user's request. Unneeded questions stay optional.
- optional_extensions are explicitly non-binding.
- Keep the problem questions answerable by more than one plausible design.
- Use bounded, distinct search directions with short search queries appropriate to the topic.
- Never invent a citation or a paper.
"""

SYSTEM = """You are the E-DARA topic planner. Decompose the user's research topic into a bounded search brief.
Return one JSON object only:
{"topic":"...","scope":"...","research_questions":["..."],
 "scope_question_indices":[1],
 "required_question_indices_by_stage":{"idea":[1],"method":[1],"proposal":[1]},
 "query_directions":[{"name":"...","queries":["..."]}],
 "inclusion":["..."],"exclusion":["..."],"min_papers":3,"max_papers":12}
Rules:
- Use the supplied min_papers and max_papers bounds; these describe later evidence collection, not required seed files.
- Propose the smallest coherent research scope; one research question is valid.
- scope_question_indices and each stage's required_question_indices_by_stage use one-based research_questions positions.
- Choose each stage's required set deliberately. Do not copy the whole scope to every stage by default.
- Keep early stages focused; later stages may require more coverage when the research goal calls for it.
- Preserve the user's constraints and remain neutral about outcomes that have not been observed.
- inclusion and exclusion are advisory source-literature screening suggestions, not new user commands about the research design.
- Do not turn properties used to find relevant papers into mandatory properties of the proposed study.
- Use bounded, distinct search directions with short search queries appropriate to the topic.
- Queries are search strings, not paper titles.
- Never invent a citation or a paper.
"""


class TopicPlanner:
    def __init__(self, client=None, *, min_papers: int = 3, max_papers: int = 12,
                 scope_guidance_version=None, startup_contract_version=LEGACY_STARTUP_CONTRACT):
        from ..policy.guidance import SCOPE_VERSIONS
        if scope_guidance_version not in (None, *SCOPE_VERSIONS):
            raise ValueError('Unsupported scope guidance')
        if startup_contract_version not in STARTUP_CONTRACTS:
            raise ValueError('Unsupported startup contract')
        if startup_contract_version == STARTUP_CONTRACT and scope_guidance_version is not None:
            raise ValueError('startup-contract/v2 owns its scope prompt; scope_guidance_version must be None')
        self.startup_contract_version = startup_contract_version
        self.scope_guidance_version = scope_guidance_version
        self.client = client
        self.min_papers = int(min_papers)
        self.max_papers = int(max_papers)

    def _fallback(self, topic: str):
        queries = plan_queries(topic, max_queries=4) or [topic]
        directions = (QueryDirection(name="general", queries=tuple(queries)),)
        if self.startup_contract_version == STARTUP_CONTRACT:
            return StartupBriefV2(topic=topic, problem_scope=topic,
                                  problem_questions=(topic,),
                                  validation_requirements=(
                                      "Any comparative claim must use matched baselines and disclose its measurement conditions.",),
                                  query_directions=directions,
                                  min_papers=self.min_papers, max_papers=self.max_papers)
        return TopicBrief(topic=topic, scope="", research_questions=(),
                          query_directions=directions,
                          min_papers=self.min_papers, max_papers=self.max_papers)

    def plan(self, topic: str, *, job_id: str | None = None, context=None):
        if self.client is None:
            return self._fallback(topic)
        from pydantic import ValidationError
        system, user = self.request(topic, context=context)
        raw = model_json(self.client, system, user,
                                        job_id=job_id, kind="topic_plan", phase="topic")
        try:
            return self.parse(raw)
        except ValidationError as exc:
            repair_user = (
                user
                + "\n\nPrevious JSON failed strict contract validation with: "
                + str(exc)[:600]
                + "\nReturn ONLY a corrected JSON object satisfying all schema constraints."
            )
            repaired = model_json(self.client, system, repair_user,
                                  job_id=job_id, kind="topic_plan_repair", phase="topic")
            return self.parse(repaired)

    async def aplan(self, topic: str, *, job_id: str | None = None, context=None):
        if self.client is None:
            return self._fallback(topic)
        from pydantic import ValidationError
        system, user = self.request(topic, context=context)
        raw = await amodel_json(self.client, system, user,
                                job_id=job_id, kind="topic_plan", phase="topic")
        try:
            return self.parse(raw)
        except ValidationError as exc:
            repair_user = (
                user
                + "\n\nPrevious JSON failed strict contract validation with: "
                + str(exc)[:600]
                + "\nReturn ONLY a corrected JSON object satisfying all schema constraints."
            )
            repaired = await amodel_json(self.client, system, repair_user,
                                         job_id=job_id, kind="topic_plan_repair", phase="topic")
            return self.parse(repaired)

    def request(self, topic: str, *, context=None):
        from ..policy.guidance import scope_prompt
        if self.startup_contract_version == STARTUP_CONTRACT:
            system = SYSTEM_V2
            from .scope_audit import CLAIM_BOUND_PROTOCOL, CLAIM_BOUND_PLANNER_GUIDANCE
            if (context or {}).get('scope_audit_protocol') == CLAIM_BOUND_PROTOCOL:
                system = system.replace(VALIDATION_DUTIES, 'validation_requirements are 1-6 non-binding design suggestions.')
                system += CLAIM_BOUND_PLANNER_GUIDANCE
        else:
            system = SYSTEM + scope_prompt(self.scope_guidance_version)
        if (context or {}).get('requirement_basis_protocol') == 'requirement-basis/v1':
            from .requirement_basis import GUIDANCE
            system += GUIDANCE
        return system, json.dumps({"topic": topic, "min_papers": self.min_papers,
                                   "max_papers": self.max_papers, "context": context or {}},
                                  ensure_ascii=False, sort_keys=True)

    def parse(self, raw):
        normalized = dict(raw) if isinstance(raw, dict) else raw
        if isinstance(normalized, dict) and self.startup_contract_version != STARTUP_CONTRACT:
            rqs = normalized.get("research_questions")
            req_map = normalized.get("required_question_indices_by_stage")
            scope_idx = normalized.get("scope_question_indices")
            if isinstance(rqs, (list, tuple)) and len(rqs) > 0 and isinstance(req_map, dict):
                allowed = set(range(1, len(rqs) + 1))
                # Deterministically include any valid stage-referenced RQ index into scope_question_indices
                # so a valid multi-RQ plan does not abort merely because a later stage references an existing RQ.
                cleaned_req: dict[str, list[int]] = {}
                all_stage_idx: set[int] = set()
                for stg in ("idea", "method", "proposal"):
                    vals = req_map.get(stg)
                    if isinstance(vals, (list, tuple)):
                        valid_vals = list(dict.fromkeys(v for v in vals if isinstance(v, int) and not isinstance(v, bool) and v in allowed))
                        if valid_vals:
                            cleaned_req[stg] = valid_vals
                            all_stage_idx.update(valid_vals)
                if cleaned_req and len(cleaned_req) == 3:
                    valid_scope = (
                        [v for v in scope_idx if isinstance(v, int) and not isinstance(v, bool) and v in allowed]
                        if isinstance(scope_idx, (list, tuple))
                        else []
                    )
                    normalized["scope_question_indices"] = sorted(set(valid_scope) | all_stage_idx)
                    normalized["required_question_indices_by_stage"] = cleaned_req
        brief = (StartupBriefV2 if self.startup_contract_version == STARTUP_CONTRACT else TopicBrief).model_validate(normalized)
        return brief.model_copy(update={
            "min_papers": max(self.min_papers, brief.min_papers),
            "max_papers": max(self.min_papers, min(self.max_papers, brief.max_papers)),
            "query_directions": brief.query_directions[:6],
        })

    @staticmethod
    def save(db: Database, brief, *, model: str = "topic-planner", identity: str | None = None) -> str:
        from ..research.store import canonical, digest, ensure_schema as ensure_r1
        ensure_r1(db.conn)
        brief_id = identity or "tbrief-" + uuid.uuid4().hex[:16]
        idem_key = f"topic-brief:{brief_id}"
        previous_content = None
        previous_model = None
        cmd = db.fetchone(
            "SELECT result_json FROM research_commands WHERE idempotency_key=? AND kind='topic_brief'",
            (idem_key,),
        )
        if cmd:
            parsed = json.loads(cmd["result_json"])
            previous_content = parsed.get("content", parsed)
            previous_model = parsed.get("model")
        elif has_table(db.conn, "topic_briefs"):
            legacy = db.fetchone("SELECT content_json,model FROM topic_briefs WHERE topic_brief_id=?", (brief_id,))
            if legacy:
                previous_content = json.loads(legacy["content_json"])
                previous_model = legacy["model"]
        if previous_content is not None:
            if type(brief).model_validate(previous_content) != brief or previous_model != model:
                from ..domain.contracts import FrameworkError
                raise FrameworkError("topic_brief_conflict", "Saved planning identity cannot be replaced")
            return brief_id
        stamp = now()
        payload = {
            "topic_brief_id": brief_id,
            "topic": brief.topic,
            "content": brief.model_dump(mode="json"),
            "model": model,
            "created_at": stamp,
        }
        db.execute(
            "INSERT INTO research_commands(idempotency_key,request_hash,kind,job_id,result_json,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (idem_key, digest(payload), "topic_brief", brief_id, canonical(payload), stamp),
        )
        db.conn.commit()
        return brief_id

    @staticmethod
    def latest(db: Database):
        raw = None
        if has_table(db.conn, "research_commands"):
            cmd = db.fetchone(
                "SELECT result_json FROM research_commands WHERE kind='topic_brief' ORDER BY rowid DESC LIMIT 1"
            )
            if cmd:
                parsed = json.loads(cmd["result_json"])
                raw = parsed.get("content", parsed)
        if raw is None and has_table(db.conn, "topic_briefs"):
            row = db.fetchone("SELECT content_json FROM topic_briefs ORDER BY rowid DESC LIMIT 1")
            if row:
                raw = json.loads(row["content_json"])
        if raw is None:
            return None
        model = StartupBriefV2 if "problem_scope" in raw else TopicBrief
        return model.model_validate(raw)
