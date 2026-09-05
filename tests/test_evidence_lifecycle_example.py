"""Reviewable T3 fixture, driven through the uniform runner (no product CLI)."""
import hashlib
import html
import json
import os
from pathlib import Path

import pytest
from edara.agent.evidence_state import read_evidence
from edara.agent.plan_state import read_plan
from edara.agent.store_v2 import ObjectRef
from evidence_fixture import (
    open_store, setup, until_review, execute, second_branch, retire_first_branch,
    resume_in_new_process, execute_node,
)


def test_complete_evidence_lifecycle_example(tmp_path):
    run = tmp_path / "synthetic-run"
    with open_store(run, create=True) as store:
        registry, reviewer, transport = setup(store, initialize=True)
        pending = until_review(store, registry, reviewer)
        transport.interrupt = True
        with pytest.raises(InterruptedError):
            execute(store, *pending, reviewer)
        assert not read_evidence(store.view())
    recovery = resume_in_new_process(run)
    assert recovery["sends"] == 0 and recovery["budget_before"] == recovery["budget_after"]
    with open_store(run) as store:
        registry, reviewer, _ = setup(store)
        first = read_evidence(store.view())
        source_node = store.read_object(ObjectRef.parse(first[0]["source_attempt"]))["plan_node_id"]
        all_evidence = read_evidence(store.view())
        graph_node = next(n for n in read_plan(store.view())["nodes"]
                          if n["capability_id"] == "evidence.graph.build" and n["dependencies"] == [source_node])
        execute_node(store, registry, reviewer, graph_node["node_id"])
        coverage_node = next(n for n in read_plan(store.view())["nodes"]
                             if n["capability_id"] == "evidence.coverage.inspect" and n["dependencies"] == [graph_node["node_id"]])
        result, _ = execute_node(store, registry, reviewer, coverage_node["node_id"])
        assert result["outputs"]["open_gap_count"] > 0
        assert read_evidence(store.view()) == all_evidence
        second_branch(store, registry, reviewer)
        all_evidence = read_evidence(store.view())
        before = store.head()
        sources = []
        for item in all_evidence:
            relation = store.read_object(ObjectRef.parse(item["artifact"]))
            statement = store.read_object(ObjectRef.parse(item["bindings"]["statement"]))
            sources.append(dict(evidence_id=item["evidence_id"], relation=relation["relation"],
                target_atom_id=item["target_atom_id"], quote=statement["exact_quote"], qualifiers=statement["qualifiers"],
                source_objects=item["bindings"]["source_objects"], source_attempt=item["source_attempt"]))
        retire_first_branch(store, registry, reviewer)
        after = read_evidence(store.view(), include_invalidated=True)
        assert read_evidence(store.view(before)) == all_evidence
        invalidated = {e["evidence_id"] for e in after if e["status"] == "invalidated"}
        assert invalidated == {e["evidence_id"] for e in first}
        assert read_evidence(store.view())
        report = dict(schema_version="edara.evidence-lifecycle-example/v1", verdict="passed",
            boundary="Synthetic fixed-plan Skills; no live model, autonomous W11 or Stage 3 acceptance",
            checks=dict(source_binding=True, support_and_conflict_coexist=True, gap_preserves_evidence=True,
                        exact_invalidation=True, unrelated_prefix_preserved=True, historical_read=True,
                        new_process_resume=True, repeated_provider_sends=recovery["sends"], budget_preserved=True),
            source_chain=sources, before_state=before.as_dict(), after_state=store.head().as_dict(),
            before_evidence=all_evidence, after_evidence=after, recovery=recovery, audit=store.verify())
        assert report["audit"]["verdict"] == "passed"
    root = Path(__file__).resolve().parents[1]
    files = [*sorted((root / "src/edara/agent").glob("*.py")), Path(__file__), root / "tests/evidence_fixture.py"]
    report["source_hashes"] = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    output = Path(os.environ.get("EDARA_T3_REPORT_DIR", str(tmp_path / "report"))).resolve()
    if "EDARA_T3_REPORT_DIR" in os.environ:
        assert output.drive.upper() == "D:" and not output.is_relative_to(root)
    output.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    (output / "evidence-lifecycle.json").write_text(raw, encoding="utf-8")
    rows = []
    states = {e["evidence_id"]: e for e in after}
    for source in sources:
        state = states[source["evidence_id"]]
        rows.append("<tr>" + "".join("<td>" + html.escape(str(value)) + "</td>" for value in (
            source["evidence_id"], source["relation"], source["quote"], state["status"], state["reason_code"] or "前缀保留")) + "</tr>")
    page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>T3 证据生命周期离线验收</title>
<style>body{font:16px system-ui;max-width:1200px;margin:40px auto;padding:0 24px;color:#172536}table{border-collapse:collapse;width:100%}td,th{padding:12px;border:1px solid #ccc;overflow-wrap:anywhere}pre{white-space:pre-wrap;background:#f1f5f9;padding:20px}h1{color:#134e4a}</style>
<h1>T3：证据生成、回溯与新进程恢复</h1><p>本报告来自实际 Skills 与原生事务的离线合成案例。分支由固定计划驱动，不代表完整自主 Agent 或真实科研验收。</p>
<p>结果：通过。支持与反例共存；覆盖缺口保留证据；第一来源分支失效，独立分支保留；旧视图不变；恢复进程新增模型请求为 0，累计额度不变。</p>
<table><tr><th>证据</th><th>关系</th><th>原始片段</th><th>回溯后</th><th>原因</th></tr>'''
    page += "".join(rows) + "</table><details><summary>完整来源、前后状态及恢复记录</summary><pre>" + html.escape(raw) + "</pre></details></html>"
    (output / "evidence-lifecycle.html").write_text(page, encoding="utf-8")
    assert json.loads((output / "evidence-lifecycle.json").read_text(encoding="utf-8"))["checks"] == report["checks"]
