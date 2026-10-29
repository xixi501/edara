"""P4b: compare P3 Proposal against strong one-shot, brief-only and no-evidence baselines."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path

from ..policy.entrypoints import execute_stage, start_job, finish_job, raise_if_control, client_configs

from ..domain.contracts import FrameworkError
from ..p1a.client import BudgetExceeded
from ..p1a.db import Database, now
from ..p3.db import ensure_schema as ensure_p3
from .db import ensure_schema
from .models import PairJudgment


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "/")


def _has_falsifier(values) -> bool:
    text = " ".join(str(item) for item in values).lower()
    return any(token in text for token in ("反证", "falsif", "若 ", "如果", "otherwise", "else"))


def _prospective(values) -> bool:
    text = " ".join(str(item) for item in values).lower()
    return any(token in text for token in ("未运行", "尚未", "没有实验", "prospective", "not run", "not executed"))


def structure(payload: dict, available_ids=None) -> dict:
    claims = payload.get("claims") or []
    evidence = payload.get("evidence") or []
    available = set(available_ids) if available_ids is not None else {
        item.get("evidence_id") for item in evidence if item.get("evidence_id")}
    cited = {evidence_id for claim in claims for evidence_id in claim.get("evidence_ids", [])}
    return {
        "claims": len(claims),
        "claims_with_evidence": sum(1 for claim in claims if claim.get("evidence_ids")),
        "evidence_cited": len(cited),
        "evidence_available": len(available),
        "evidence_coverage": round(len(cited & available) / len(available), 3) if available else 0.0,
        "unknowns": len(payload.get("unknowns") or []),
        "falsifier": _has_falsifier(payload.get("validation") or []),
        "prospective": _prospective((payload.get("unknowns") or []) + (payload.get("risks") or [])),
    }


def brief_structure(text: str) -> dict:
    ids = set(re.findall(r"ev-[0-9a-f]{8,}", text))
    return {"claims": 0, "claims_with_evidence": 0, "evidence_cited": len(ids), "evidence_available": 0,
            "evidence_coverage": 0.0, "unknowns": text.count("未知"), "falsifier": _has_falsifier([text]),
            "prospective": _prospective([text])}


B1_SYSTEM = """你是 baseline writer。根据提供的 evidence、gap、idea 和 method，写一份中文 Proposal。
只输出 JSON：
{"title":"...", "problem":"...", "gap":"...", "idea":"...", "method":["..."], "validation":["..."],
 "risks":["..."], "unknowns":["..."],
 "claims":[{"section":"problem|gap|idea|method|validation","text":"...","evidence_ids":["..."]}]}
每个 claim 必须使用提供的 evidence ID；没有证据的判断放入 unknowns。不要声称实验已完成。"""

B3_SYSTEM = """你是 baseline writer。只能根据问题、gap、idea 和 method 写 Proposal，不能使用任何 evidence ID。
只输出 JSON：
{"title":"...", "problem":"...", "gap":"...", "idea":"...", "method":["..."], "validation":["..."],
 "risks":["..."], "unknowns":["..."],
 "claims":[{"section":"problem|gap|idea|method|validation","text":"...","evidence_ids":[]}]}
没有证据时不要编造引用。"""

JUDGE_SYSTEM = """你是 P4b blind judge。比较 A/B 两份 Proposal，不推断来源。
只按以下维度评分并选择更好的：
- evidence traceability（来源绑定）
- gap specificity（缺口是否具体）
- method executability（方法是否可执行）
- falsifiability（验证/反证条件）
- readability（可读性）
输出 JSON：{"winner":"A|B|tie","scores":{"A":1-5,"B":1-5},"reason":"..."}
不能因为篇幅长就给高分；证据不足/过度声称应降分。"""


class P4bExperiment:
    def __init__(self, workspace: str | Path, *, generator_client, judge_client,
                 budget_microusd: int = 1_000_000, repeats: int = 3, seed: str = "p4b-20261020"):
        self.workspace = Path(workspace)
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)
        self.generator_client = generator_client
        self.judge_client = judge_client
        self.budget_microusd = int(budget_microusd)
        self.repeats = int(repeats)
        self.seed = str(seed)
        proposal_path = self.workspace / "proposal.json"
        brief_path = self.workspace / "p2_decision_brief.md"
        if not proposal_path.exists():
            raise FrameworkError("proposal_missing", "P4b needs P3 proposal.json")
        if not brief_path.exists():
            raise FrameworkError("brief_missing", "P4b needs P2 decision brief")
        self.candidate = json.loads(proposal_path.read_text(encoding="utf-8"))
        self.brief = brief_path.read_text(encoding="utf-8")
        self.evidence = self.candidate.get("evidence") or []
        if not self.evidence:
            raise FrameworkError("evidence_missing", "P3 proposal has no evidence rows")

    def _start(self, kind: str, payload=None) -> str:
        return start_job(self.db, kind=kind, phase="p4b", payload=payload or {}, paper_id="p4b",
                         reuse_terminal=True)

    def _finish(self, job_id: str, status: str = "done"):
        finish_job(self.db, job_id, status=status)

    def _generate(self, label: str, system: str, payload: dict) -> dict:
        job = self._start("p4b_generate", {"label": label, "system": system, "input": payload})
        try:
            result = self.generator_client.complete_json(system, _canonical(payload), job_id=job, kind="p4b_generate")
            if not isinstance(result, dict):
                raise FrameworkError("invalid_baseline", f"{label} did not return a JSON object")
            self._finish(job)
            return result
        except BudgetExceeded:
            self._finish(job, "blocked")
            raise
        except Exception as error:
            raise_if_control(error)
            self._finish(job, "blocked" if getattr(error, "code", None) == "output_contract_blocked" else "failed")
            raise

    def _judge(self, pair_key: str, repeat: int, a: dict, b: dict) -> dict:
        job = self._start("p4b_judge", {"pair": pair_key, "repeat": repeat, "A": a, "B": b})
        prompt = _canonical({"pair": pair_key, "repeat": repeat, "A": a, "B": b})
        try:
            raw = self.judge_client.complete_json(JUDGE_SYSTEM, prompt, job_id=job, kind="p4b_judge")
            if isinstance(raw, dict) and isinstance(raw.get("scores"), dict):
                raw["scores"] = {str(key): int(value) for key, value in raw["scores"].items()}
            judgment = PairJudgment.model_validate(raw)
            candidate_is_a = a.get("label") == "EDARA"
            mapped = "EDARA" if (judgment.winner == "A" and candidate_is_a) or (
                judgment.winner == "B" and not candidate_is_a) else (
                "baseline" if judgment.winner in {"A", "B"} else "tie")
            judgment_id = "p4bj-" + _sha(_canonical({"pair": pair_key, "repeat": repeat,
                                                      "winner": judgment.winner, "mapped": mapped}))[:24]
            position = "candidate_A" if candidate_is_a else "candidate_B"
            self.db.execute("INSERT OR IGNORE INTO p4b_judgments(judgment_id,pair_key,repeat,judge,winner,"
                            "mapped_winner,candidate_position,scores_json,reason,created_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (judgment_id, pair_key, repeat, "blind-judge/v1", judgment.winner, mapped,
                             position, _canonical(judgment.scores), judgment.reason, now()))
            self.db.conn.commit()
            self._finish(job)
            return {"pair": pair_key, "repeat": repeat, "winner": judgment.winner, "mapped": mapped,
                    "scores": judgment.scores}
        except BudgetExceeded:
            self._finish(job, "blocked")
            raise
        except Exception as error:
            raise_if_control(error)
            if isinstance(error, ValueError):
                from ..execution.output_catalog import semantic_failure
                error = semantic_failure(self.db, self.judge_client, error, "p4b-judge/v1")
            self._finish(job, "blocked" if getattr(error, "code", None) == "output_contract_blocked" else "failed")
            raise error

    def _store(self, proposal_id: str, label: str, kind: str, payload: dict, md: str = ""):
        self.db.execute("INSERT OR REPLACE INTO p4b_proposals(proposal_id,label,kind,content_json,content_md,created_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (proposal_id, label, kind, _canonical(payload), md, now()))
        self.db.conn.commit()

    def run(self) -> dict:
        origin = getattr(self.db, "research_execution_context", {})
        return execute_stage(self.db, kind="p4b", budget_microusd=self.budget_microusd,
            config={"profiles": client_configs(generator=self.generator_client, judge=self.judge_client),
                    "repeats": self.repeats, "seed": self.seed, "proposal": self.candidate, "brief": self.brief},
            source=origin.get("source", "system"), actor=origin.get("actor", "p4b"),
            execution_id=origin.get("execution_id"), run=self._run)

    def _run(self) -> dict:
        if self.repeats < 1:
            raise FrameworkError("invalid_repeats", "repeats must be >= 1")
        # A rerun replaces the judgment set; proposals/reports remain auditable
        # through their ids and the new report.
        self.db.execute("DELETE FROM p4b_judgments")
        self.db.conn.commit()
        context = {"evidence": self.evidence, "gap": self.candidate.get("gap"),
                   "idea": self.candidate.get("idea"), "method": self.candidate.get("method"),
                   "validation": self.candidate.get("validation")}
        b1 = self._generate("B1", B1_SYSTEM, context)
        # Fairness: B1 was given the same evidence; attach the same evidence
        # rows so the judge can inspect quotes, not only claim IDs.
        b1["evidence"] = self.evidence
        b3 = self._generate("B3", B3_SYSTEM, {key: context[key] for key in ("gap", "idea", "method")})
        candidate = {key: self.candidate.get(key) for key in
                     ("title", "problem", "gap", "idea", "method", "validation", "risks", "unknowns", "claims", "evidence")}
        candidate["label"] = "EDARA"
        b1["label"] = "B1"
        b3["label"] = "B3"
        b2 = {"label": "B2", "title": "P2 Decision Brief", "text": self.brief}
        for label, payload, kind, md in (
            ("EDARA", candidate, "graph", ""), ("B1", b1, "one_shot", ""),
            ("B2", b2, "brief_only", self.brief), ("B3", b3, "no_evidence", "")):
            self._store(label, label, kind, payload, md)
        available = {item["evidence_id"] for item in self.evidence}
        structures = {"EDARA": structure(candidate, available), "B1": structure(b1, available),
                      "B2": brief_structure(self.brief), "B3": structure(b3, set())}
        judgments = []
        for label, baseline in (("B1", b1), ("B2", b2), ("B3", b3)):
            for repeat in range(self.repeats):
                # Deterministic pseudo-random order from the seed; balanced
                # across repeats without relying on model-side position bias.
                candidate_first = int(_sha(f"{label}:{repeat}:{self.seed}")[:2], 16) % 2 == 0
                a = candidate if candidate_first else baseline
                b = baseline if candidate_first else candidate
                judgments.append(self._judge(label, repeat, a, b))
        summary = {}
        for label in ("B1", "B2", "B3"):
            items = [item for item in judgments if item["pair"] == label]
            wins = sum(1 for item in items if item["mapped"] == "EDARA")
            losses = sum(1 for item in items if item["mapped"] == "baseline")
            ties = sum(1 for item in judgments if item["pair"] == label and item["mapped"] == "tie")
            summary[label] = {"n": len(items), "wins": wins, "losses": losses, "ties": ties,
                              "preference": round((wins + 0.5 * ties) / len(items), 3) if items else None}
        verdict = "inconclusive"
        if summary["B1"]["wins"] > summary["B1"]["losses"] and summary["B2"]["wins"] >= summary["B2"]["losses"]:
            verdict = "provisional_positive"
        elif summary["B1"]["losses"] > summary["B1"]["wins"]:
            verdict = "provisional_negative"
        report = {
            "status": "evaluated", "verdict": verdict, "repeats": self.repeats,
            "structures": structures, "judgments": judgments, "summary": summary,
            "candidate": "P3 Proposal", "baselines": {"B1": "one-shot with same evidence",
                                                      "B2": "P2 Decision Brief only",
                                                      "B3": "one-shot without evidence"},
            "human_eval": "deferred", "cost_microusd": self.cost(),
            "calls": self.db.fetchone("SELECT COUNT(*) n FROM calls c JOIN jobs j ON j.job_id=c.job_id "
                                      "WHERE j.phase='p4b'")["n"],
        }
        self._write_report(report)
        return report

    def recompute(self) -> dict:
        proposals = {row["label"]: json.loads(row["content_json"]) for row in self.db.fetchall(
            "SELECT label,content_json FROM p4b_proposals")}
        if not {"EDARA", "B1", "B2", "B3"} <= set(proposals):
            raise FrameworkError("proposal_missing", "P4b proposals are incomplete")
        available = {item["evidence_id"] for item in self.evidence}
        structures = {"EDARA": structure(proposals["EDARA"], available),
                      "B1": structure(proposals["B1"], available),
                      "B2": brief_structure(self.brief), "B3": structure(proposals["B3"], set())}
        rows = [dict(row) for row in self.db.fetchall("SELECT * FROM p4b_judgments ORDER BY rowid")]
        judgments = [{"pair": row["pair_key"], "repeat": row["repeat"], "winner": row["winner"],
                      "mapped": row["mapped_winner"], "position": row.get("candidate_position"),
                      "scores": json.loads(row["scores_json"])}
                     for row in rows]
        summary = {}
        for label in ("B1", "B2", "B3"):
            items = [item for item in judgments if item["pair"] == label]
            wins = sum(1 for item in items if item["mapped"] == "EDARA")
            losses = sum(1 for item in items if item["mapped"] == "baseline")
            ties = sum(1 for item in items if item["mapped"] == "tie")
            summary[label] = {"n": len(items), "wins": wins, "losses": losses, "ties": ties,
                              "preference": round((wins + 0.5 * ties) / len(items), 3) if items else None}
        verdict = "inconclusive"
        if summary["B1"]["wins"] > summary["B1"]["losses"] and summary["B2"]["wins"] >= summary["B2"]["losses"]:
            verdict = "provisional_positive"
        elif summary["B1"]["losses"] > summary["B1"]["wins"]:
            verdict = "provisional_negative"
        report = {"status": "evaluated", "verdict": verdict, "repeats": self.repeats,
                  "structures": structures, "judgments": judgments, "summary": summary,
                  "candidate": "P3 Proposal", "baselines": {"B1": "one-shot with same evidence",
                                                            "B2": "P2 Decision Brief only",
                                                            "B3": "one-shot without evidence"},
                  "human_eval": "deferred", "cost_microusd": self.cost(),
                  "calls": self.db.fetchone("SELECT COUNT(*) n FROM calls c JOIN jobs j ON j.job_id=c.job_id "
                                            "WHERE j.phase='p4b'")["n"]}
        return self._write_report(report)

    def _write_report(self, report: dict):
        lines = ["# P4b Baseline Value Validation", "",
                 f"- status: `{report['status']}`",
                 f"- verdict: `{report['verdict']}`",
                 f"- human eval: **{report['human_eval']}**",
                 f"- repeats: {report['repeats']}",
                 f"- calls: {report['calls']}",
                 f"- cost: {report['cost_microusd']} microUSD",
                 "", "## Structural metrics", "",
                 "| proposal | claims | with evidence | evidence coverage | unknowns | falsifier | prospective |",
                 "|---|---|---|---|---|---|---|"]
        for label, item in report["structures"].items():
            lines.append(f"| {label} | {item['claims']} | {item['claims_with_evidence']} | "
                         f"{item['evidence_coverage']:.3f} | {item['unknowns']} | {item['falsifier']} | {item['prospective']} |")
        lines += ["", "## Blind pairwise vs baselines", "",
                  "| baseline | n | wins | losses | ties | preference |", "|---|---|---|---|---|---|"]
        for label, item in report["summary"].items():
            lines.append(f"| {label} | {item['n']} | {item['wins']} | {item['losses']} | {item['ties']} | {item['preference']} |")
        lines += ["", "## Limits", "",
                  "- This is a model judge, not human blind review.",
                  "- One topic/corpus; no multi-topic generalization.",
                  "- A strong one-shot baseline can write a good proposal; a win is not proof of scientific validity.",
                  "- B2 has no structured claims, so its structural metrics are approximate.",
                  "- No experiment was run."]
        content = "\n".join(lines) + "\n"
        report_id = "p4breport-" + _sha(_canonical(report))[:20]
        (self.workspace / "p4b_baseline_report.md").write_text(content, encoding="utf-8")
        (self.workspace / "p4b_baseline_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.db.execute("INSERT OR REPLACE INTO p4b_reports(report_id,content_json,created_at) VALUES(?,?,?)",
                        (report_id, _canonical(report), now()))
        self.db.conn.commit()
        self.db.event("p4b", "baseline_report_written", report_id, report)
        report["path"] = str(self.workspace / "p4b_baseline_report.md")
        report["report_id"] = report_id
        return report

    def cost(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase='p4b'")
        return int(row["total"] or 0) if row else 0

    def close(self):
        self.db.close()
