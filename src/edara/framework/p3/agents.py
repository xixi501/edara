"""P3 Editor, Final Reviewer and Proposal writer."""
from __future__ import annotations

from ..execution.output_catalog import semantic_failure, require_live_contract

import hashlib
import json
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.client import ModelOutputError
from ..p1a.db import Database, now
from .models import ClaimDraft, FinalReview, ProposalDraft
from .rubrics import RubricRegistry
from ..p2.state import (service as research_service, selected_idea, selected_method,
                        freeze_artifact, review_stage, record_review_summary)
from ..p2.state import requirements, author_contract, require_author_job
from ..research.service import ResearchService
from ..research.reviews import evaluate_bundle


def _sha(value: str | bytes) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(raw).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def filter_rubric_ratings(raw, criteria):
    """Drop provider placeholders while preserving every active criterion."""
    if not isinstance(raw, dict) or not isinstance(raw.get("rubric_ratings"), list):
        return raw
    allowed = {item["criterion_id"] for item in criteria}
    return {**raw, "rubric_ratings": [
        item for item in raw["rubric_ratings"]
        if isinstance(item, dict) and item.get("criterion_id") in allowed
    ]}


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "/")


def _evidence_rows(db: Database, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return [dict(row) for row in db.fetchall(
        f"SELECT evidence_id,paper_id,kind,claim,payload,quote FROM evidence "
        f"WHERE evidence_id IN ({marks}) ORDER BY rowid", tuple(ids))]


EDITOR_SYSTEM = """你是 E-DARA 的 Editor。请把已有的跨论文证据、gap、idea 和 Method 组装成一份中文 Proposal。
只输出一个 JSON 对象：
{"title":"...", "problem":"...", "gap":"...", "idea":"...",
 "method":["..."], "validation":["..."], "risks":["..."], "unknowns":["..."],
 "rq_coverage":{"rq-1":"direct|partial|missing"},
 "claims":[{"section":"problem|gap|idea|method|validation","text":"...","evidence_ids":["..."]}]}
规则：
1. 必须用中文；技术术语可保留英文。
2. claims 中每个 evidence_ids 必须来自提供的 evidence，不得编造引用。
3. 没有证据支持的判断放入 unknowns，不要写成已证明事实。
4. validation 至少包含比较对象、指标或可反证条件。
5. 不要声称实验已经完成。
6. 如果提供 topic_contract，rq_coverage 必须覆盖全部 rq_ids，不得虚构 RQ。
"""

FINAL_SYSTEM = """你是 P3 Final Reviewer，只审查 Proposal 的可读性和可追溯性，不宣称科学有效性。
请输出一个 JSON 对象：
{"verdict":"accepted|accepted_with_limits|incomplete|rejected",
 "scores":{"readability":1-5,"traceability":1-5,"grounding":1-5,"falsifiability":1-5},
 "rubric_version":"...",
 "rubric_ratings":[{"criterion_id":"...","level":"not_met|major_gap|stage_adequate|well_supported|pending|not_applicable","note":"...","evidence_ids":["..."]}],
 "findings":[{"code":"...","message":"..."}], "reason":"..."}
必须对 rubric 中每一个 criterion_id 给出一条 rating，不能缺、不能重复；没有证据支持的条目用 pending 或 not_applicable 并说明理由。
检查：
- 每个 claim 是否有 evidence ID，且是否真的对应；
- 是否明确 unknowns 和没有验证的地方；
- Method 是否可执行、validation 是否可反证；
- 若证据不足，必须给 incomplete，不能假装 accepted。
"""


class Editor:
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client

    def _context(self) -> dict:
        idea_version = selected_idea(self.db)
        method_version = selected_method(self.db)
        idea = {"idea_id": idea_version["artifact_id"], **idea_version["payload"]}
        method = {"method_id": method_version["artifact_id"], **method_version["payload"]}
        gap = next((item["payload"] for item in idea_version["materials"] if item["kind"] == "gap"), None)
        evidence = method_version["evidence"]
        papers = {row["paper_id"]: dict(row) for row in self.db.fetchall("SELECT paper_id,title FROM papers")}
        branch = self.db.fetchone("SELECT branch_id FROM p2_branches WHERE artifact_kind='idea' AND artifact_id=?",
                                  (idea_version["artifact_id"],))
        contract = author_contract(self.db)
        return {"promoted": {"branch_id": branch["branch_id"] if branch else idea_version["artifact_id"]},
                "idea": idea, "gap": gap, "method": method, "evidence": evidence, "papers": papers,
                "idea_version_id": idea_version["version_id"], "method_version_id": method_version["version_id"],
                "mechanisms": [], "edges": [], "critic": [],
                "required_changes": [*method_version["requirements"], *requirements(self.db)],
                "topic_contract": contract}

    def run(self, job_id: str, findings: list[dict] | None = None) -> dict:
        require_author_job(self.db, job_id, "p3")
        context = self._context()
        artifact_id = "p3prop-" + _sha(_canonical({"idea": context["idea"]["idea_id"],
                                                  "method": context["method"]["method_id"]}))[:24]
        expected_head = research_service(self.db).head(artifact_id)
        expected_contract = context["topic_contract"]["contract_id"]
        if findings:
            context = {**context, "review_findings": findings,
                       "revision_instruction": "只修订 findings 指向的问题；保留已绑定的 evidence ID，不得新增未提供证据。"}
        prompt = _canonical(context)
        raw = self.client.complete_json(EDITOR_SYSTEM, prompt, job_id=job_id, kind="p3_editor")
        try:
            draft = ProposalDraft.model_validate(raw)
        except Exception as error:
            raise semantic_failure(self.db, self.client, ModelOutputError("P3 Editor JSON violates its contract: " + str(error)), "p3-consumer/v1") from error
        valid_ids = {row["evidence_id"] for row in context["evidence"]}
        require_live_contract(self.db, self.client,
            all(set(claim.evidence_ids) <= valid_ids for claim in draft.claims),
            "Proposal cites evidence outside its frozen input", "p3-editor/v1")
        claims, dropped = [], 0
        for claim in draft.claims:
            links = [evidence_id for evidence_id in claim.evidence_ids if evidence_id in valid_ids]
            if not claim.evidence_ids or not links:
                dropped += 1
                continue
            claims.append(ClaimDraft(section=claim.section, text=claim.text, evidence_ids=tuple(links)))
        if len(claims) < 3:
            dropped += max(0, 3 - len(claims))
        missing = []
        for name in ("problem", "gap", "idea"):
            if not getattr(draft, name).strip():
                missing.append(name)
        if not draft.method:
            missing.append("method")
        if not draft.validation:
            missing.append("validation")
        contract = context["topic_contract"]
        if not set(contract["required_rq_ids_by_stage"]["proposal"]) <= {
                key for key, level in draft.rq_coverage.items() if level in {"direct", "partial"}}:
            missing.append("rq_coverage")
        status = "incomplete" if missing or len(claims) < 3 else "draft"
        scientific = {**draft.model_dump(mode="json"),
                      "claims": [claim.model_dump(mode="json") for claim in claims]}
        version = freeze_artifact(self.db, artifact_id=artifact_id, kind="proposal", payload=scientific,
            job_id=job_id, actor="p3-editor", dependencies=(context["method_version_id"],),
            reason="Revise Proposal from review findings" if findings else "Assemble a bound Proposal",
            changed_locations=("proposal",) if findings else (),
            expected_head=expected_head["version_id"] if expected_head else None,
            expected_contract=expected_contract)
        proposal_id = "p3prop-" + _sha(version["version_id"])[:24]

        payload = {
            "proposal_id": proposal_id, "research_artifact_id": artifact_id,
            "research_version_id": version["version_id"],
            "idea_version_id": context["idea_version_id"], "method_version_id": context["method_version_id"],
            "promoted_branch_id": context["promoted"]["branch_id"],
            "method_id": context["method"]["method_id"], "status": status,
            "title": draft.title, "problem": draft.problem, "gap": draft.gap, "idea": draft.idea,
            "method": list(draft.method), "validation": list(draft.validation),
            "risks": list(draft.risks), "unknowns": list(draft.unknowns),
            "rq_coverage": dict(draft.rq_coverage),
            "claims": [claim.model_dump(mode="json") for claim in claims],
            "missing": missing, "dropped_claims": dropped,
            "evidence": context["evidence"], "papers": context["papers"],
            "mechanisms": context["mechanisms"], "edges": context["edges"],
        }
        self.db.execute("INSERT INTO p3_proposals(proposal_id,promoted_branch_id,method_id,status,title,"
                        "content_md,content_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(proposal_id) DO NOTHING",
                        (proposal_id, context["promoted"]["branch_id"], context["method"]["method_id"], status,
                         draft.title, "", _canonical(payload), now(), now()))
        for claim in claims:
            claim_id = "p3claim-" + _sha(_canonical({"proposal": proposal_id, "section": claim.section,
                                                       "text": claim.text}))[:20]
            self.db.execute("INSERT OR IGNORE INTO p3_claims(claim_id,proposal_id,section,text,evidence_ids,"
                            "created_at) VALUES(?,?,?,?,?,?)",
                            (claim_id, proposal_id, claim.section, claim.text,
                             _canonical(list(claim.evidence_ids)), now()))
        self.db.conn.commit()
        self.db.meta_set("p3_proposal", proposal_id)
        self.db.event("p3", "proposal_drafted", proposal_id, {"status": status, "claims": len(claims)})
        return {"proposal_id": proposal_id, "status": status, "claims": len(claims), "dropped": dropped,
                "missing": missing}


class FinalReviewer:
    """Three stage reviews; legacy Proposal review rows are derived display summaries."""
    def __init__(self, db: Database, client=None, *, reviewers=None, arbiter=None, mode=None):
        self.db, self.client = db, client
        self.reviewers, self.arbiter = reviewers, arbiter
        self.mode = mode or db.meta_get("p3_mode") or "live"
        self.rubrics = RubricRegistry(db)

    def run(self, job_id: str, proposal_id: str | None = None) -> dict:
        row = (self.db.fetchone("SELECT * FROM p3_proposals WHERE proposal_id=?", (proposal_id,))
               if proposal_id else self.db.fetchone("SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1"))
        if row is None:
            raise FrameworkError("proposal_missing", "No P3 proposal to review")
        payload = json.loads(row["content_json"])
        version = research_service(self.db).get_version(payload.get("research_version_id"))
        if version is None:
            raise FrameworkError("legacy_revalidation_required", "Historical Proposal has no bound R1 revision")
        fixture = None
        if self.mode == "fake" and self.client is not None:
            fixture = self.client.complete_json(FINAL_SYSTEM, _canonical({"proposal": payload}),
                                                job_id=job_id, kind="p3_final_review")
        fixture_verdict = (fixture or {}).get("verdict")
        if payload.get("missing") or len(payload.get("claims", [])) < 3:
            fixture_verdict = "incomplete" if self.mode == "fake" else fixture_verdict
        result = review_stage(self.db, version, reviewers=self.reviewers, arbiter=self.arbiter,
                              mode=self.mode, fixture_verdict=fixture_verdict, job_id=job_id)
        summary = record_review_summary(self.db, version, result, scores=(fixture or {}).get("scores"),
                                        target_id=row["proposal_id"],
                                        failure_verdict="rejected" if fixture_verdict == "rejected" else "incomplete")
        verdict = summary["verdict"]
        if verdict != "accepted_with_limits":
            verdict = "rejected" if fixture_verdict == "rejected" else "incomplete"
        self.db.execute("UPDATE p3_proposals SET status=?,updated_at=? WHERE proposal_id=?",
                        (verdict, now(), row["proposal_id"]))
        self.db.conn.commit()
        # Offline fixtures may retain their declared rubric outputs for legacy rubric tests.
        # Live stage review never invents a second 14-criterion assessment.
        ratings = filter_rubric_ratings(fixture or {}, self.rubrics.criteria(self.rubrics.active()["version"]))
        if ratings.get("rubric_ratings"):
            review = FinalReview.model_validate(ratings)
            self.rubrics.evaluate(row["proposal_id"], review.rubric_version, "r1-fixture-summary/v1", verdict,
                                  [item.model_dump(mode="json") for item in review.rubric_ratings])
        self.db.event("p3", "proposal_reviewed", row["proposal_id"],
                      {"version_id": version["version_id"], "bundle_id": result["bundle_id"], "verdict": verdict})
        return {"proposal_id": row["proposal_id"], "verdict": verdict, "review_id": summary["review_id"],
                "bundle_id": result["bundle_id"], "eligibility": result["eligibility"]}


def bound_proposal(db: Database, row, *, require_review=False):
    payload = json.loads(row["content_json"])
    svc = ResearchService(db.conn)
    version = svc.get_version(payload.get("research_version_id"))
    if version is None:
        raise FrameworkError("legacy_unbound", "Historical Proposal is read-only; create and review an R1 revision before publishing")
    if (svc.head(version["artifact_id"]) or {}).get("version_id") != version["version_id"]:
        raise FrameworkError("stale_proposal", "The exported Proposal is not the current scientific revision")
    eligibility = svc.eligibility(version["version_id"])
    if eligibility["qualification"] == "stale":
        raise FrameworkError("stale_proposal", "The Proposal has stale scientific dependencies")
    status = (evaluate_bundle(db.conn, eligibility["review_bundle_id"])["status"]
              if eligibility.get("review_bundle_id") else "pending")
    if require_review and status in {"pending", "unavailable"}:
        raise FrameworkError("review_unavailable", "Unsettled review cannot publish a scientific status")
    return version, eligibility, status


def write_proposal(db: Database, workspace: Path, *, proposal_id: str | None = None) -> dict:
    row = (db.fetchone("SELECT * FROM p3_proposals WHERE proposal_id=?", (proposal_id,)) if proposal_id else
           db.fetchone("SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1"))
    if row is None:
        raise FrameworkError("proposal_missing", "No P3 proposal")
    version, eligibility, review_status = bound_proposal(db, row, require_review=True)
    row = dict(row)
    row["status"] = "accepted_with_limits" if eligibility["qualification"] == "eligible" else (
        "rejected" if review_status == "blocked" else "incomplete")
    payload = json.loads(row["content_json"])
    payload.update(version["payload"])
    payload["evidence"] = version["evidence"]
    review = db.fetchone("SELECT * FROM reviews WHERE target_kind='p3_proposal' AND target_id=? "
                         "ORDER BY rowid DESC LIMIT 1", (row["proposal_id"],))
    rubric_eval = db.fetchone("SELECT * FROM rubric_evaluations WHERE proposal_id=? "
                              "ORDER BY rowid DESC LIMIT 1", (row["proposal_id"],))
    papers = payload.get("papers", {})
    evidence = payload.get("evidence", [])
    by_id = {item["evidence_id"]: item for item in evidence}
    lines = [
        f"# {payload['title']}",
        "",
        f"> 状态：`{row['status']}`",
        f"> P2 promoted branch：`{payload['promoted_branch_id']}`",
        f"> P2 method：`{payload['method_id']}`",
        "> 这是 P3 可读性/可追溯性产物，不是实验证明或同行评审结论。",
        "",
        "## 1. 问题",
        "",
        payload["problem"],
        "",
        "## 2. 证据缺口",
        "",
        payload["gap"],
        "",
        "## 3. 研究方向",
        "",
        payload["idea"],
        "",
        "## 4. 方法",
        "",
    ]
    lines += [f"- {step}" for step in payload["method"]]
    lines += ["", "## 5. 验证计划", ""] + [f"- {step}" for step in payload["validation"]]
    if payload.get("risks"):
        lines += ["", "## 6. 风险", ""] + [f"- {item}" for item in payload["risks"]]
    if payload.get("unknowns"):
        lines += ["", "## 7. 未知与未验证", ""] + [f"- {item}" for item in payload["unknowns"]]
    lines += ["", "## 8. Claim–证据追溯", "", "| claim | section | evidence | quote |", "|---|---|---|---|"]
    for claim in payload.get("claims", []):
        ids = claim.get("evidence_ids", [])
        quote = " / ".join((by_id.get(evidence_id, {}).get("quote", ""))[:240] for evidence_id in ids)
        lines.append(f"| {_cell(claim.get('text', ''))} | {claim.get('section', '')} | "
                     f"{_cell(', '.join(ids))} | {_cell(quote)} |")
    lines += ["", "## 9. 证据来源", "", "| evidence | paper | claim | quote |", "|---|---|---|---|"]
    for item in evidence:
        paper = papers.get(item["paper_id"], {}).get("title", item["paper_id"])
        lines.append(f"| `{item['evidence_id']}` | {_cell(paper)} | {_cell(item['claim'])} | "
                     f"{_cell(item['quote'])} |")
    if review:
        findings = json.loads(review["findings"])
        lines += ["", "## 10. Final Review", "",
                  f"- verdict: `{review['verdict']}`",
                  f"- scores: `{review['scores']}`"]
        lines += [f"- `{item.get('code','')}`: {item.get('message','')}" for item in findings]
    if rubric_eval:
        ratings = json.loads(rubric_eval["ratings_json"])
        lines += ["", "## 11. 14-Rubric Review", "",
                  f"- version: `{rubric_eval['rubric_version']}`",
                  f"- reviewer: `{rubric_eval['reviewer']}`",
                  "", "| criterion | level | note |", "|---|---|---|"]
        for item in ratings:
            lines.append(f"| {item['criterion_id']} | {item['level']} | {_cell(item['note'])} |")
    lines += ["", "## 12. 限制", "",
              "- P3 只验证可读性与可追溯性，不验证科学有效性。",
              f"- 本提案引用 {len({item['paper_id'] for item in evidence})} 篇材料，不是系统综述。",
              "- Method/Validation 是 prospective，没有运行实验。"]
    content = "\n".join(lines) + "\n"
    proposal_path = Path(workspace) / "proposal.md"
    proposal_path.write_text(content, encoding="utf-8")
    content_sha = _sha(proposal_path.read_bytes())
    json_value = {**payload, "status": row["status"], "proposal_sha256": content_sha,
                  "review": {"verdict": review["verdict"], "scores": review["scores"],
                             "findings": json.loads(review["findings"])} if review else None,
                  "rubric_evaluation": {"version": rubric_eval["rubric_version"],
                                        "reviewer": rubric_eval["reviewer"],
                                        "ratings": json.loads(rubric_eval["ratings_json"])} if rubric_eval else None}
    (Path(workspace) / "proposal.json").write_text(
        json.dumps(json_value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    db.execute("UPDATE p3_proposals SET content_md=?, content_json=?, content_sha256=?, status=?, updated_at=? "
               "WHERE proposal_id=?",
               (content, json.dumps(json_value, ensure_ascii=False, sort_keys=True), content_sha, row["status"], now(),
                row["proposal_id"]))
    db.meta_set("p3_proposal_file", str(Path(workspace) / "proposal.md"))
    db.event("p3", "proposal_written", row["proposal_id"], {"status": row["status"]})
    return {"proposal_id": row["proposal_id"], "status": row["status"],
            "path": str(Path(workspace) / "proposal.md"), "claims": len(payload.get("claims", [])),
            "evidence": len(evidence), "review": review["verdict"] if review else None,
            "sha256": content_sha}
