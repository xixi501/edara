"""Repository-only source/design coverage and current implementation binding."""
import ast
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_current_completeness_binding_and_destinations():
    manifest = json.loads((ROOT / "evaluation/manifests/agent-migration-completeness-v1.json").read_text(encoding="utf8"))
    report_path = ROOT / "evaluation/manifests/t2-completeness-acceptance-v1.json"
    report = json.loads(report_path.read_text(encoding="utf8")) if report_path.exists() else None
    historical = {}

    def recorded_bytes(relative):
        # Before acceptance validate the working input; afterwards validate its
        # immutable commit. Future development must not equal migration bytes.
        if report is None:
            return (ROOT / relative).read_bytes()
        if relative not in historical:
            historical[relative] = subprocess.check_output(["git", "show", f"{report['bound_commit']}:{relative}"], cwd=ROOT)
        return historical[relative]

    assert manifest["unexplained_dependencies"] == []
    assert len({row["id"] for row in manifest["items"]}) == len(manifest["items"])
    if report is None:
        assert {p.relative_to(ROOT).as_posix() for p in (ROOT / "src").rglob("*.py")} <= set(manifest["current_files"])
    for relative, expected in manifest["current_files"].items():
        assert hashlib.sha256(recorded_bytes(relative)).hexdigest() == expected, relative
    for row in manifest["items"]:
        assert row["disposition_reason"] and row["verification"] and row["integration"]
        assert not Path(row["source_path"]).is_absolute()
        for target in row["targets"]:
            assert hashlib.sha256(recorded_bytes(target["path"])).hexdigest() == target["sha256"]
        for test in row["tests"]:
            assert recorded_bytes(test)
    skills = json.loads(recorded_bytes("evaluation/manifests/agent-skill-inventory-v1.json"))
    capabilities = {row["capability_id"] for row in skills["skills"]}
    for row in manifest["items"]:
        assert set(row.get("capability_mapping", [])) <= capabilities, row["id"]


def test_coordinator_and_material_checkers_do_not_execute_or_persist():
    for name in ("proposal_capability_routing.py", "proposal_kernel.py", "completion_checks.py"):
        path = ROOT / "src/edara/agent" / name
        tree = ast.parse(path.read_text(encoding="utf8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {"execute", "commit", "write_json", "write_object", "put_object", "chat_with_prompt"}, (name, node.lineno)
        assert "source_snapshot_sha256" not in path.read_text(encoding="utf8")


def test_design_authorities_and_method_attribution_are_local_and_complete():
    docset = json.loads((ROOT / "docs/docset.json").read_text(encoding="utf8"))
    authorities = {row["change_kind"]: row["document"] for row in docset["change_authorities"]}
    assert authorities["future_agent_evolution_plan"] == "docs/plan.md"
    architecture = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf8")
    for expected in ("Coordinator", "context capsule v4", "唯一权威", "StateRef", "完整审计", "联合评审"):
        assert expected in architecture
    plan = (ROOT / "docs/plan.md").read_text(encoding="utf8")
    stages = [plan.index('| ' + name) for name in ('S0', 'S1', 'S2a', 'S2b', 'S3', 'S4', 'S5', 'S6')]
    assert stages == sorted(stages)
    for marker in ("P24-X13", "P24-X14", "P24-X17", "最近兼容点", "连续两次检查无新增",
                   "原始材料和未选段落继续保留", "科学 Gate"):
        assert marker in plan
    methods = json.loads((ROOT / "evaluation/manifests/p24-external-skill-sources-v1.json").read_text(encoding="utf8"))
    assert all(row["adoption_mode"] == "method_only" and row["excluded_methods"] and row["license"] for row in methods["sources"])
    notices = (ROOT / "THIRD_PARTY_NOTICES").read_text(encoding="utf8")
    assert "p24-external-skill-sources-v1.json" in notices
