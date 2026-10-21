"""P3 Editor, Final Reviewer and Proposal writer."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..domain.contracts import FrameworkError
from ..p1a.client import ModelOutputError
from ..p1a.db import Database, now
from ..topic.contract import active as active_contract, coverage_complete
from .models import ClaimDraft, FinalReview, ProposalDraft
from .rubrics import RubricRegistry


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
        promoted = self.db.fetchone("SELECT * FROM p2_branches WHERE status='promoted' AND artifact_kind='idea'")
        if promoted is None:
            raise FrameworkError("promoted_branch_missing", "P3 needs a promoted P2 idea")
        idea = self.db.fetchone("SELECT * FROM p2_ideas WHERE idea_id=?", (promoted["artifact_id"],))
        gap = self.db.fetchone("SELECT * FROM p2_gaps WHERE gap_id=?", (idea["gap_id"],))
        method = self.db.fetchone("SELECT * FROM p2_methods WHERE idea_id=? ORDER BY rowid DESC LIMIT 1",
                                  (idea["idea_id"],))
        if method is None:
            raise FrameworkError("method_missing", "P3 needs a P2 Method/Plan")
        ids = []
        for value in (json.loads(idea["evidence_ids"]), json.loads(method["required_evidence"])):
            ids.extend(value)
        if gap:
            ids.extend(json.loads(gap["evidence_ids"]))
        ids = list(dict.fromkeys(ids))[:12]
        evidence = _evidence_rows(self.db, ids)
        papers = {row["paper_id"]: dict(row) for row in self.db.fetchall(
            "SELECT paper_id,title FROM papers")}
        mechanisms = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_mechanisms")]
        edges = [dict(row) for row in self.db.fetchall("SELECT * FROM p2_cross_edges WHERE status='admitted'")]
        reviews = [dict(row) for row in self.db.fetchall(
            "SELECT target_id,verdict,scores,findings FROM reviews WHERE target_kind='p2_idea'")]
        contract = active_contract(self.db)
        return {"promoted": dict(promoted), "idea": dict(idea), "gap": dict(gap) if gap else None,
                "method": dict(method), "evidence": evidence, "papers": papers,
                "mechanisms": mechanisms, "edges": edges, "critic": reviews,
                "topic_contract": contract.model_dump(mode="json") if contract else None}

    def run(self, job_id: str, findings: list[dict] | None = None) -> dict:
        context = self._context()
        if findings:
            context = {**context, "review_findings": findings,
                       "revision_instruction": "只修订 findings 指向的问题；保留已绑定的 evidence ID，不得新增未提供证据。"}
        prompt = _canonical(context)
        raw = self.client.complete_json(EDITOR_SYSTEM, prompt, job_id=job_id, kind="p3_editor")
        try:
            draft = ProposalDraft.model_validate(raw)
        except Exception as error:
            raise ModelOutputError("P3 Editor JSON violates its contract: " + str(error)) from error
        valid_ids = {row["evidence_id"] for row in context["evidence"]}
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
        contract = active_contract(self.db)
        if not coverage_complete(contract, dict(draft.rq_coverage)):
            missing.append("rq_coverage")
        status = "incomplete" if missing or len(claims) < 3 else "draft"
        proposal_id = "p3prop-" + _sha(_canonical({"branch": context["promoted"]["branch_id"],
                                                    "method": context["method"]["method_id"],
                                                    "title": draft.title}))[:24]
        payload = {
            "proposal_id": proposal_id, "promoted_branch_id": context["promoted"]["branch_id"],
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
                        "ON CONFLICT(proposal_id) DO UPDATE SET status=excluded.status,title=excluded.title,"
                        "content_json=excluded.content_json,updated_at=excluded.updated_at",
                        (proposal_id, context["promoted"]["branch_id"], context["method"]["method_id"], status,
                         draft.title, "", _canonical(payload), now(), now()))
        self.db.execute("DELETE FROM p3_claims WHERE proposal_id=?", (proposal_id,))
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
    def __init__(self, db: Database, client):
        self.db = db
        self.client = client
        self.reviewer = "p3-final-reviewer/v1"
        self.rubrics = RubricRegistry(db)

    def run(self, job_id: str) -> dict:
        row = self.db.fetchone("SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
        if row is None:
            raise FrameworkError("proposal_missing", "No P3 proposal to review")
        payload = json.loads(row["content_json"])
        rubric = self.rubrics.active()
        criteria = self.rubrics.criteria(rubric["version"])
        prompt = _canonical({"proposal": payload, "rubric_version": rubric["version"], "rubric": criteria})
        raw = self.client.complete_json(FINAL_SYSTEM, prompt, job_id=job_id, kind="p3_final_review")
        if isinstance(raw, dict) and isinstance(raw.get("findings"), list):
            raw = {**raw, "findings": [
                ({"code": str(item.get("code", "finding")), "message": _cell(item.get("message", ""))}
                 if isinstance(item, dict) else {"code": "finding", "message": _cell(item)})
                for item in raw["findings"]
            ]}
        if isinstance(raw, dict):
            raw.setdefault("rubric_version", rubric["version"])
            raw = filter_rubric_ratings(raw, criteria)
        try:
            review = FinalReview.model_validate(raw)
        except Exception as error:
            raise ModelOutputError("P3 Final Reviewer JSON violates its contract: " + str(error)) from error
        if len(review.rubric_ratings) != len(criteria):
            raise ModelOutputError("P3 Final Reviewer must rate every active rubric criterion")
        try:
            rubric_eval = self.rubrics.evaluate(
                row["proposal_id"], rubric["version"], self.reviewer, review.verdict,
                [item.model_dump(mode="json") for item in review.rubric_ratings])
        except ValueError as error:
            raise ModelOutputError("P3 rubric ratings are invalid: " + str(error)) from error
        observation_id = self.rubrics.record_observation(
            evaluation_id=rubric_eval["evaluation_id"], proposal_id=row["proposal_id"],
            scope_key="default", rubric_version=rubric["version"], outcome=review.verdict,
            outcome_source="p3_final_review")
        findings = [item.model_dump(mode="json") for item in review.findings]
        self.rubrics.analyze_outcomes(scope_key="default", min_observations=2)
        findings.append({"code": "rubric_evaluated",
                         "message": f"{rubric_eval['ratings']} criteria under {rubric['version']} ({observation_id})"})
        scores = {str(key): int(value) for key, value in review.scores.items()}
        effective_verdict = review.verdict
        if row["status"] == "incomplete" and effective_verdict in {"accepted", "accepted_with_limits"}:
            effective_verdict = "incomplete"
            findings.append({"code": "editor_incomplete", "message": "Editor marked the draft incomplete; it cannot be accepted as a complete Proposal."})
        target_sha = _sha(_canonical(payload))
        review_id = "rev-" + _sha(_canonical({"proposal": row["proposal_id"], "sha": target_sha,
                                               "verdict": effective_verdict, "scores": scores}))[:24]
        self.db.execute("INSERT OR IGNORE INTO reviews(review_id,paper_id,target_kind,target_id,target_sha256,"
                        "verdict,findings,reviewer,scores,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (review_id, "p3", "p3_proposal", row["proposal_id"], target_sha, effective_verdict,
                         _canonical(findings), self.reviewer, _canonical(scores), now()))
        status = {"accepted": "accepted", "accepted_with_limits": "accepted_with_limits",
                  "incomplete": "incomplete", "rejected": "rejected"}[effective_verdict]
        self.db.execute("UPDATE p3_proposals SET status=?, updated_at=? WHERE proposal_id=?",
                        (status, now(), row["proposal_id"]))
        self.db.conn.commit()
        self.db.event("p3", "proposal_reviewed", row["proposal_id"],
                      {"verdict": effective_verdict, "scores": scores, "rubric": rubric["version"]})
        return {"proposal_id": row["proposal_id"], "verdict": effective_verdict, "review_id": review_id,
                "rubric_version": rubric["version"], "rubric_ratings": len(review.rubric_ratings)}


def write_proposal(db: Database, workspace: Path) -> dict:
    row = db.fetchone("SELECT * FROM p3_proposals ORDER BY rowid DESC LIMIT 1")
    if row is None:
        raise FrameworkError("proposal_missing", "No P3 proposal")
    payload = json.loads(row["content_json"])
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
              "- 证据来自 5 篇本地论文、每篇 3 个 section，不是系统综述。",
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
    db.execute("UPDATE p3_proposals SET content_md=?, content_json=?, content_sha256=?, updated_at=? "
               "WHERE proposal_id=?",
               (content, json.dumps(json_value, ensure_ascii=False, sort_keys=True), content_sha, now(),
                row["proposal_id"]))
    db.meta_set("p3_proposal_file", str(Path(workspace) / "proposal.md"))
    db.event("p3", "proposal_written", row["proposal_id"], {"status": row["status"]})
    return {"proposal_id": row["proposal_id"], "status": row["status"],
            "path": str(Path(workspace) / "proposal.md"), "claims": len(payload.get("claims", [])),
            "evidence": len(evidence), "review": review["verdict"] if review else None,
            "sha256": content_sha}
