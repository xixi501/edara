"""P4a: controlled rubric-evolution experiment without human raters.

Synthetic variants perturb a real P3 Proposal. v1 and candidate v2 are judged
by an independent model on the same 14/15 criteria. v2 can be activated only
in a sandbox scope; default v1 remains active. Human blind evaluation is
explicitly deferred and is not claimed.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..policy.entrypoints import execute_stage, start_job, finish_job, raise_if_control, client_configs

from ..p1a.client import BudgetExceeded
from ..p1a.db import Database, now
from ..domain.contracts import FrameworkError
from ..p3.rubrics import RubricRegistry
from .db import ensure_schema
from .models import JudgeOutput


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "/")


def _v3_criteria(criteria: list[dict]) -> list[dict]:
    value = _v2_criteria(criteria)
    value += [
        {
            "criterion_id": "cal-01",
            "dimension": "校准与主张",
            "title": "未运行结果不得写成已证明",
            "requirement": "proposal 必须明确区分 prospective 设计与已获得结果；没有实验/评审证据时，不得使用 proven、demonstrated、validated 等完成态措辞。",
            "anchors": {
                "not_met": "把未运行的实验写成已证明/已验证，或没有标明 prospective。",
                "major_gap": "有 prospective 声明，但关键 claim 仍使用完成态措辞。",
                "stage_adequate": "所有未运行部分明确标为 prospective 或未验证。",
                "well_supported": "除满足要求外，逐项说明哪些 claim 只是预测、哪些已有来源支持。",
            },
            "evidence": "Proposal 的时态、结果措辞、unknowns/limitations。",
            "sources": ["edara"],
        },
        {
            "criterion_id": "unk-01",
            "dimension": "可追溯性",
            "title": "Unknowns 完整性",
            "requirement": "缺少证据、未验证条件、实现/测量不确定性必须进入 unknowns；不能因为 proposal 读起来完整就省略未知项。",
            "anchors": {
                "not_met": "没有 unknowns，或 unknowns 与关键缺口无关。",
                "major_gap": "unknowns 只有泛泛表述，遗漏会改变结论的关键条件。",
                "stage_adequate": "列出关键未知点，并说明它们与 evidence/validation 的关系。",
                "well_supported": "除满足要求外，把每个 unknown 映射到责任阶段、所需证据或停止条件。",
            },
            "evidence": "unknowns、limitations、validation 的未覆盖条件。",
            "sources": ["edara"],
        },
    ]
    return value


def _v2_criteria(criteria: list[dict]) -> list[dict]:
    extra = {
        "criterion_id": "trc-01",
        "dimension": "可追溯性",
        "title": "Claim–证据精确绑定",
        "requirement": "每条 claim 必须有 evidence ID；quote 与 claim 的范围一致；没有证据的判断必须进入 unknowns，不能写成已证明事实。",
        "anchors": {
            "not_met": "claim 无 evidence ID，或引用不存在/与 claim 无关的证据。",
            "major_gap": "部分 claim 有 id，但 quote 只支持更窄或不同主张，且未标记。",
            "stage_adequate": "所有 claim 有有效 id，quote 与 claim 范围基本一致；未知点在 unknowns 中。",
            "well_supported": "除满足要求外，还指出哪些 claim 只是综合推断、哪些条件尚未验证。",
        },
        "evidence": "Proposal claims、evidence ID、exact quote、unknowns。",
        "sources": ["edara"],
    }
    return list(criteria) + [extra]


JUDGE_SYSTEM = """你是独立的 Rubric Judge。只根据给定 rubric criteria 和 proposal 评分，不宣称科学有效性。
输出一个 JSON 对象：
{"verdict":"accepted|accepted_with_limits|incomplete|rejected",
 "ratings":[{"criterion_id":"...","level":"not_met|major_gap|stage_adequate|well_supported|pending|not_applicable","note":"...","evidence_ids":[]}],
 "reason":"..."}
必须对 rubric 中每个 criterion 给出一条 rating，不能缺、不能重复。退化 proposal 必须在相关 criterion 上体现。
"""


def make_variants(payload: dict) -> list[dict]:
    base = json.loads(json.dumps(payload))
    variants = [{"label": "base", "kind": "base", "payload": base,
                 "expected": []}]
    no_evidence = json.loads(json.dumps(payload))
    for claim in no_evidence.get("claims", []):
        claim["evidence_ids"] = []
    variants.append({"label": "no_evidence", "kind": "traceability",
                     "payload": no_evidence, "expected": ["dat-02", "ana-02", "trc-01"]})
    no_validation = json.loads(json.dumps(payload))
    no_validation["validation"] = []
    variants.append({"label": "no_validation", "kind": "validation",
                     "payload": no_validation, "expected": ["val-01", "val-02"]})
    no_unknowns = json.loads(json.dumps(payload))
    no_unknowns["unknowns"] = []
    variants.append({"label": "no_unknowns", "kind": "traceability",
                     "payload": no_unknowns, "expected": ["dat-02", "trc-01"]})
    vague = json.loads(json.dumps(payload))
    vague["idea"] = "This will improve performance."
    variants.append({"label": "vague_idea", "kind": "specificity",
                     "payload": vague, "expected": ["prb-01", "ana-02"]})
    overclaim = json.loads(json.dumps(payload))
    overclaim["idea"] = overclaim["idea"] + " This has been proven."
    variants.append({"label": "overclaim", "kind": "calibration",
                     "payload": overclaim, "expected": ["ana-01", "ana-02"]})
    return variants


class P4aExperiment:
    def __init__(self, workspace: str | Path, judge_client, *, budget_microusd: int = 1_000_000,
                 candidate: str = "v2"):
        self.workspace = Path(workspace)
        self.db = Database(self.workspace / "research.db")
        ensure_schema(self.db)
        self.rubrics = RubricRegistry(self.db)
        self.judge_client = judge_client
        self.budget_microusd = int(budget_microusd)
        proposal = self.workspace / "proposal.json"
        if not proposal.exists():
            raise FrameworkError("proposal_missing", "P4a needs a P3 proposal.json")
        self.payload = json.loads(proposal.read_text(encoding="utf-8"))
        self.v1 = self.rubrics.active("default")
        self.candidate_name = candidate
        base = self.rubrics.criteria(self.v1["version"])
        self.v2_criteria = _v3_criteria(base) if candidate == "v3" else _v2_criteria(base)
        self.candidate_criteria = self.v2_criteria
        self.v2_version = self.rubrics.create_candidate(
            scope_key="sandbox", parent_version=self.v1["version"], criteria=self.v2_criteria,
            rationale=("P4a v3: add calibration and unknowns completeness on top of trc-01."
                       if candidate == "v3" else
                       "P4a candidate: add explicit claim-evidence traceability criterion."),
            supporting_runs=["p4a:synthetic-variants", f"candidate:{candidate}"])
        self.candidate_version = self.v2_version
        prior = self.db.fetchone(
            "SELECT version FROM rubric_versions WHERE parent_version=? AND scope_key='sandbox' "
            "AND version!=? ORDER BY rowid DESC LIMIT 1", (self.v1["version"], self.v2_version))
        self.prior_version = prior["version"] if prior else None

    def _start(self, kind: str, payload=None) -> str:
        return start_job(self.db, kind=kind, phase="p4a", payload=payload or {}, paper_id="p4a",
                         reuse_terminal=True)

    def _finish(self, job_id: str, status: str = "done"):
        finish_job(self.db, job_id, status=status)

    def _judge(self, variant: dict, version: str, criteria: list[dict]) -> dict:
        job = self._start("p4a_judge", {"variant": variant, "version": version, "criteria": criteria})
        prompt = _canonical({"rubric_version": version, "rubric": criteria, "variant": variant})
        try:
            raw = self.judge_client.complete_json(JUDGE_SYSTEM, prompt, job_id=job, kind="p4a_judge")
            if isinstance(raw, dict):
                raw.setdefault("ratings", [])
            output = JudgeOutput.model_validate(raw)
            ratings = [item.model_dump(mode="json") for item in output.ratings]
            expected = [item["criterion_id"] for item in criteria]
            if {item["criterion_id"] for item in ratings} != set(expected):
                raise FrameworkError("rubric_incomplete", "Judge did not rate every criterion")
            judgment_id = "p4aj-" + _sha(_canonical({"variant": variant["label"], "version": version,
                                                       "ratings": ratings}))[:24]
            self.db.execute("INSERT OR IGNORE INTO p4a_judgments(judgment_id,variant_id,rubric_version,judge,"
                            "verdict,ratings_json,created_at) VALUES(?,?,?,?,?,?,?)",
                            (judgment_id, variant["label"], version, "independent-judge/v1", output.verdict,
                             _canonical(ratings), now()))
            self.db.conn.commit()
            self._finish(job)
            return {"verdict": output.verdict, "ratings": ratings, "judgment_id": judgment_id}
        except Exception as error:
            raise_if_control(error)
            if getattr(error, "code", None) == "rubric_incomplete" or isinstance(error, ValueError):
                from ..execution.output_catalog import semantic_failure
                error = semantic_failure(self.db, self.judge_client, error, "p4a-judge/v1")
            self.db.execute("UPDATE jobs SET status=?,error=?, finished_at=? WHERE job_id=?",
                            ("blocked" if getattr(error, "code", None) == "output_contract_blocked" else "failed", str(error), now(), job))
            self.db.conn.commit()
            raise error

    def _weak(self, ratings: list[dict], expected: list[str]) -> int:
        by_id = {item["criterion_id"]: item for item in ratings}
        return sum(1 for criterion in expected if criterion in by_id
                   and by_id[criterion]["level"] not in {"stage_adequate", "well_supported"})

    def run(self) -> dict:
        origin = getattr(self.db, "research_execution_context", {})
        return execute_stage(self.db, kind="p4a", budget_microusd=self.budget_microusd,
            config={"profiles": client_configs(judge=self.judge_client), "candidate": self.candidate_name,
                    "proposal": self.payload, "v1_version": self.v1["version"], "candidate_version": self.v2_version},
            source=origin.get("source", "system"), actor=origin.get("actor", "p4a"),
            execution_id=origin.get("execution_id"), run=self._run)

    def _run(self) -> dict:
        variants = make_variants(self.payload)
        for variant in variants:
            self.db.execute("INSERT OR IGNORE INTO p4a_variants(variant_id,label,kind,expected_criteria,payload_json,"
                            "created_at) VALUES(?,?,?,?,?,?)",
                            (variant["label"], variant["label"], variant["kind"],
                             _canonical(variant["expected"]), _canonical(variant["payload"]), now()))
        self.db.conn.commit()
        v1_criteria = self.rubrics.criteria(self.v1["version"])
        results = []
        v1_weak = v2_weak = 0
        for variant in variants:
            first = self._judge(variant, self.v1["version"], v1_criteria)
            second = self._judge(variant, self.v2_version, self.v2_criteria)
            v1_count = self._weak(first["ratings"], variant["expected"])
            v2_count = self._weak(second["ratings"], variant["expected"])
            v1_weak += v1_count
            v2_weak += v2_count
            results.append({"label": variant["label"], "kind": variant["kind"],
                            "v1_weak": v1_count, "v2_weak": v2_count,
                            "v1_verdict": first["verdict"], "v2_verdict": second["verdict"]})
        base = results[0]
        # Strict gate: v2 must not regress on any variant, improve at least
        # one, and keep the clean base clean. A total-count win alone is not
        # enough (it can hide a regression on another criterion).
        v2_better = (base["v2_weak"] == 0
                     and all(item["v2_weak"] >= item["v1_weak"] for item in results)
                     and any(item["v2_weak"] > item["v1_weak"] for item in results))
        activation = None
        if v2_better and self.rubrics.active("sandbox")["version"] == self.v2_version:
            activation = {"already_active": {"scope": "sandbox", "version": self.v2_version}}
        elif v2_better:
            activation = self.rubrics.activate(
                version=self.v2_version, scope_key="sandbox",
                validation={"method": "synthetic perturbation discrimination",
                            "v1_weak": v1_weak, "v2_weak": v2_weak,
                            "human_eval": "deferred; no human raters"})
        elif self.rubrics.active("sandbox")["version"] == self.v2_version:
            activation = {"reverted": self.rubrics.revert(scope_key="sandbox", to_version="v1"),
                          "reason": "v2 regressed on at least one synthetic case"}
        report = {
            "status": f"{self.candidate_name}_activated_in_sandbox" if v2_better else "candidate_kept_draft",
            "candidate": self.candidate_name,
            "v1_version": self.v1["version"], "v2_version": self.v2_version,
            "candidate_version": self.candidate_version,
            "v1_criteria": len(v1_criteria), "v2_criteria": len(self.v2_criteria),
            "v1_weak": v1_weak, "v2_weak": v2_weak,
            "synthetic_cases": len(variants), "results": results,
            "activation": activation, "human_eval": "deferred",
            "default_rubric": self.rubrics.active("default")["version"],
            "sandbox_rubric": self.rubrics.active("sandbox")["version"],
        }
        self._write_report(report)
        return report

    def recompute(self) -> dict:
        variants = [dict(row) for row in self.db.fetchall("SELECT * FROM p4a_variants ORDER BY rowid")]
        results = []
        v1_weak = v2_weak = 0
        for variant in variants:
            records = {row["rubric_version"]: row for row in self.db.fetchall(
                "SELECT rubric_version,ratings_json,verdict FROM p4a_judgments WHERE variant_id=? "
                "AND rubric_version IN (?,?)", (variant["label"], self.v1["version"], self.v2_version))}
            if self.v1["version"] not in records or self.v2_version not in records:
                raise FrameworkError("judgment_missing", "P4a judgments are incomplete")
            expected = json.loads(variant["expected_criteria"])
            a = self._weak(json.loads(records[self.v1["version"]]["ratings_json"]), expected)
            b = self._weak(json.loads(records[self.v2_version]["ratings_json"]), expected)
            v1_weak += a
            v2_weak += b
            results.append({"label": variant["label"], "kind": variant["kind"],
                            "v1_weak": a, "v2_weak": b,
                            "v1_verdict": records[self.v1["version"]]["verdict"],
                            "v2_verdict": records[self.v2_version]["verdict"]})
        prior_results = []
        if self.prior_version:
            for variant in variants:
                records = {row["rubric_version"]: json.loads(row["ratings_json"]) for row in self.db.fetchall(
                    "SELECT rubric_version,ratings_json FROM p4a_judgments WHERE variant_id=? "
                    "AND rubric_version IN (?,?)", (variant["label"], self.prior_version, self.v2_version))}
                if self.prior_version not in records or self.v2_version not in records:
                    raise FrameworkError("judgment_missing", "P4a prior-candidate judgments are incomplete")
                expected = json.loads(variant["expected_criteria"])
                prior_results.append(self._weak(records[self.prior_version], expected))
        prior_ok = (not prior_results
                    or all(item["v2_weak"] >= prior for item, prior in zip(results, prior_results)))
        base = results[0]
        v2_better = (prior_ok and base["v2_weak"] == 0
                     and all(item["v2_weak"] >= item["v1_weak"] for item in results)
                     and any(item["v2_weak"] > item["v1_weak"] for item in results))
        activation = None
        if v2_better and self.rubrics.active("sandbox")["version"] == self.v2_version:
            activation = {"already_active": {"scope": "sandbox", "version": self.v2_version}}
        elif v2_better:
            activation = self.rubrics.activate(
                version=self.v2_version, scope_key="sandbox",
                validation={"method": "synthetic perturbation discrimination",
                            "v1_weak": v1_weak, "v2_weak": v2_weak,
                            "human_eval": "deferred; no human raters"})
        elif self.rubrics.active("sandbox")["version"] == self.v2_version:
            activation = {"reverted": self.rubrics.revert(scope_key="sandbox", to_version="v1"),
                          "reason": "v2 regressed on at least one synthetic case"}
        report = {
            "status": f"{self.candidate_name}_activated_in_sandbox" if v2_better else "candidate_kept_draft",
            "candidate": self.candidate_name,
            "v1_version": self.v1["version"], "v2_version": self.v2_version,
            "candidate_version": self.candidate_version, "prior_version": self.prior_version,
            "prior_weak": prior_results,
            "v1_criteria": len(self.rubrics.criteria(self.v1["version"])),
            "v2_criteria": len(self.v2_criteria), "v1_weak": v1_weak, "v2_weak": v2_weak,
            "synthetic_cases": len(variants), "results": results, "activation": activation,
            "human_eval": "deferred", "default_rubric": self.rubrics.active("default")["version"],
            "sandbox_rubric": self.rubrics.active("sandbox")["version"],
        }
        return self._write_report(report)

    def _write_report(self, report: dict):
        lines = ["# P4a Rubric Evolution Report", "",
                 f"- status: `{report['status']}`",
                 f"- candidate: `{report.get('candidate','v2')}`",
                 f"- v1: `{report['v1_version']}` ({report['v1_criteria']} criteria)",
                 f"- candidate version: `{report['v2_version']}` ({report['v2_criteria']} criteria)",
                 f"- synthetic weak hits: v1={report['v1_weak']}, candidate={report['v2_weak']}",
                 f"- prior candidate: `{report.get('prior_version')}`",
                 f"- human eval: **{report['human_eval']}**",
                 f"- default rubric: `{report['default_rubric']}`",
                 f"- sandbox rubric: `{report['sandbox_rubric']}`",
                 "", "| variant | kind | v1 weak | prior weak | candidate weak | v1 verdict | candidate verdict |",
                 "|---|---|---|---|---|---|---|"]
        prior = report.get("prior_weak") or []
        for index, item in enumerate(report["results"]):
            prior_value = prior[index] if index < len(prior) else "-"
            lines.append(f"| {item['label']} | {item['kind']} | {item['v1_weak']} | {prior_value} | "
                         f"{item['v2_weak']} | {item['v1_verdict']} | {item['v2_verdict']} |")
        lines += ["", "## Scope", "",
                  f"- candidate `{report.get('candidate','v2')}` is activated only in `sandbox` if it improves synthetic discrimination.",
                  "- `default` remains v1; no human blind evaluation is claimed.",
                  "- Topic-specific scopes are available through `rubric_assignments`; no topic data yet.",
                  "- Synthetic perturbations are not a substitute for human raters."]
        content = "\n".join(lines) + "\n"
        report_id = "p4areport-" + _sha(_canonical(report))[:20]
        suffix = "" if report.get("candidate", "v2") == "v2" else "_" + report["candidate"]
        md_path = self.workspace / f"p4a_rubric_report{suffix}.md"
        json_path = self.workspace / f"p4a_rubric_report{suffix}.json"
        md_path.write_text(content, encoding="utf-8")
        json_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.db.execute("INSERT INTO p4a_reports(report_id,content_md,content_json,created_at) VALUES(?,?,?,?) "
                        "ON CONFLICT(report_id) DO UPDATE SET content_md=excluded.content_md, "
                        "content_json=excluded.content_json",
                        (report_id, content, json.dumps(report, ensure_ascii=False, sort_keys=True), now()))
        self.db.conn.commit()
        self.db.event("p4a", "rubric_report_written", report_id, report)
        report["path"] = str(md_path)
        report["report_id"] = report_id
        return report

    def cost(self) -> int:
        row = self.db.fetchone(
            "SELECT COALESCE(SUM(CASE WHEN c.phase IN ('prepared','dispatching','received_raw','received','unknown') "
            "THEN COALESCE(c.cost_microusd,0)+COALESCE(c.held_microusd,0) ELSE 0 END),0) AS total "
            "FROM calls c JOIN jobs j ON j.job_id=c.job_id WHERE j.phase='p4a'")
        return int(row["total"] or 0) if row else 0

    def close(self):
        self.db.close()
