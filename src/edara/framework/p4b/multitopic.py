"""P4b multi-topic orchestration.

Each topic is an independent P3 workspace with its own proposal.json and
p2_decision_brief.md. The runner applies the same B1/B2/B3 comparison and
aggregates per-topic and overall results. It does not invent topics: the
manifest must point to real workspaces.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..domain.contracts import FrameworkError
from .experiment import P4bExperiment


def load_topics(path: str | Path) -> list[dict]:
    manifest_path = Path(path)
    value = json.loads(manifest_path.read_text(encoding="utf-8"))
    topics = value.get("topics")
    if not isinstance(topics, list) or not topics:
        raise FrameworkError("topics_missing", "Topic manifest needs a non-empty topics list")
    result = []
    for item in topics:
        name = str(item.get("name", "")).strip()
        workspace = item.get("workspace")
        if not name or not workspace:
            raise FrameworkError("topic_invalid", "Each topic needs name and workspace")
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            workspace_path = (manifest_path.parent / workspace_path).resolve()
        result.append({"name": name, "workspace": workspace_path})
    return result


class MultiTopicRunner:
    def __init__(self, topics: list[dict], *, client_factory, repeats: int = 3,
                 budget_microusd: int = 1_000_000, output_dir: str | Path | None = None):
        if not topics:
            raise FrameworkError("topics_missing", "At least one topic is required")
        self.topics = topics
        self.client_factory = client_factory
        self.repeats = int(repeats)
        self.budget_microusd = int(budget_microusd)
        self.output_dir = Path(output_dir) if output_dir else Path(topics[0]["workspace"]).parent

    def run(self) -> dict:
        results = []
        for index, topic in enumerate(self.topics):
            generator, judge = self.client_factory(topic["workspace"])
            experiment = P4bExperiment(
                topic["workspace"], generator_client=generator, judge_client=judge,
                budget_microusd=self.budget_microusd, repeats=self.repeats,
                seed=f"p4b-multitopic:{topic['name']}:{index}")
            try:
                report = experiment.run()
            finally:
                experiment.close()
            results.append({"name": topic["name"], "workspace": str(topic["workspace"]),
                            "verdict": report["verdict"], "summary": report["summary"],
                            "structures": report["structures"], "cost_microusd": report["cost_microusd"],
                            "human_eval": report["human_eval"]})
        totals = {}
        for label in ("B1", "B2", "B3"):
            wins = sum(item["summary"][label]["wins"] for item in results)
            losses = sum(item["summary"][label]["losses"] for item in results)
            ties = sum(item["summary"][label]["ties"] for item in results)
            n = wins + losses + ties
            totals[label] = {"wins": wins, "losses": losses, "ties": ties, "n": n,
                             "preference": round((wins + 0.5 * ties) / n, 3) if n else None}
        positive = sum(1 for item in results if item["verdict"] == "provisional_positive")
        negative = sum(1 for item in results if item["verdict"] == "provisional_negative")
        overall = {"topics": len(results), "positive": positive, "negative": negative,
                   "inconclusive": len(results) - positive - negative, "by_baseline": totals,
                   "cost_microusd": sum(item["cost_microusd"] for item in results),
                   "human_eval": "deferred"}
        report = {"status": "evaluated", "topics": results, "overall": overall}
        return self._write(report)

    def _write(self, report: dict):
        lines = ["# P4b Multi-Topic Baseline Report", "",
                 f"- topics: {report['overall']['topics']}",
                 f"- positive/negative/inconclusive: {report['overall']['positive']}/"
                 f"{report['overall']['negative']}/{report['overall']['inconclusive']}",
                 f"- cost: {report['overall']['cost_microusd']} microUSD",
                 f"- human eval: **{report['overall']['human_eval']}**", "",
                 "## Per topic", "",
                 "| topic | verdict | B1 | B2 | B3 |", "|---|---|---|---|---|"]
        for item in report["topics"]:
            cells = []
            for label in ("B1", "B2", "B3"):
                value = item["summary"][label]
                cells.append(f"{value['wins']}/{value['n']}")
            lines.append(f"| {item['name']} | {item['verdict']} | " + " | ".join(cells) + " |")
        lines += ["", "## Overall pairwise", "",
                  "| baseline | wins | losses | ties | n | preference |", "|---|---|---|---|---|---|"]
        for label, value in report["overall"]["by_baseline"].items():
            lines.append(f"| {label} | {value['wins']} | {value['losses']} | {value['ties']} | "
                         f"{value['n']} | {value['preference']} |")
        lines += ["", "## Limits", "",
                  "- Topic manifest must point to real P3 workspaces; no synthetic topics are invented.",
                  "- Automatic judge is not human blind review.",
                  "- A topic can be inconclusive or negative; aggregate reporting must not hide it.",
                  "- No experiment was run."]
        self.output_dir.mkdir(parents=True, exist_ok=True)
        (self.output_dir / "p4b_multitopic_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (self.output_dir / "p4b_multitopic_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        report["path"] = str(self.output_dir / "p4b_multitopic_report.md")
        return report
