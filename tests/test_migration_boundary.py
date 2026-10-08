"""Independent migration boundaries; no complete scientific acceptance."""
import ast
import hashlib
import importlib
import importlib.util
import json
import pkgutil
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEGACY = {"state_store", "persistent_loop", "legacy_import", "loop", "policy_loop", "research_loop", "live_policy", "live_research", "live_research_evidence", "classification", "task_kernel", "proposal_loop", "stage_projection"}


def test_imports_do_not_load_legacy_modules():
    code = "import edara,pkgutil,importlib,json,sys; [importlib.import_module(m.name) for m in pkgutil.walk_packages(edara.__path__, edara.__name__+'.')]; print(json.dumps(sorted(sys.modules)))"
    loaded = json.loads(subprocess.check_output([sys.executable, "-B", "-c", code], cwd=ROOT, text=True))
    assert not [m for m in loaded if m.startswith("edara.agent.") and m.rsplit(".", 1)[-1] in LEGACY]
    assert not any(m.startswith(("edara.stages", "edara.pipeline", "edara.legacy", "edara.memory", "edara.bdsi")) for m in loaded)
    assert not any(m.split(".")[0] in {"torch", "transformers", "docling"} for m in loaded)


def test_static_agent_imports_have_no_legacy_dependency():
    for path in (ROOT / "src/edara").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert not (module.startswith("edara.agent.") and module.rsplit(".",1)[-1] in LEGACY), (path, node.lineno)
                assert not (node.level and module in LEGACY), (path, node.lineno)
            elif isinstance(node, ast.Import):
                assert not any(a.name.startswith(("edara.pipeline", "edara.stages", "edara.legacy")) for a in node.names)
    for name in LEGACY:
        assert importlib.util.find_spec("edara.agent." + name) is None


def test_native_skill_and_policy_reject_snapshot_requests(tmp_path):
    from edara.agent.skill_contracts import validate_skill_invocation
    from edara.agent.policy import validate_agent_policy_view
    from edara.errors import ArtifactValidationError
    from test_agent_execution_state import fixture, invocation
    from test_agent_policy_adapter import _native_view

    store, skill, _ = fixture(tmp_path)
    try:
        call = invocation(store, skill)
        call.pop("source_state_ref")
        call["source_snapshot_sha256"] = "a" * 64
        call["schema_version"] = "edara.skill-invocation/v1"
        with pytest.raises(ArtifactValidationError):
            validate_skill_invocation(call, skill_spec=skill.skill_spec)
    finally:
        store.close()
    view = _native_view()
    view.pop("source_state_ref")
    view["source_snapshot_sha256"] = "a" * 64
    view["schema_version"] = "edara.agent-policy-view/v2"
    with pytest.raises(ArtifactValidationError):
        validate_agent_policy_view(view)


def test_proposal_scientific_payload_matches_t1():
    from proposal_fixture import _legacy_base_artifacts
    baseline = json.loads((ROOT / "tests/fixtures/t1-proposal-semantics.json").read_text(encoding="utf-8"))
    assert baseline["fixture_only"] is True
    assert _legacy_base_artifacts() == baseline["expected"]


def test_migration_source_map_matches_current_files():
    """Keep the historical test ID; migration hashes bind its accepted commit."""
    manifest = json.loads((ROOT / "evaluation/manifests/migration-origin-v1.json").read_text(encoding="utf-8"))
    report = json.loads((ROOT / "evaluation/manifests/t2-migration-acceptance-v1.json").read_text(encoding="utf-8"))
    commit = report["bound_commit"]
    for item in manifest["files"]:
        historical = subprocess.check_output(["git", "show", f"{commit}:{item['target_path']}"], cwd=ROOT)
        assert hashlib.sha256(historical).hexdigest() == item["target_sha256"], item["target_path"]
        assert not Path(item["source_path"]).is_absolute()
        assert len(item["source_sha256"]) == 64


def test_registry_and_catalog_references_are_valid():
    from evaluation.feature_registry import load_feature_registry
    from evaluation.test_catalog import build_test_catalog
    registry = load_feature_registry(ROOT / "evaluation/manifests/feature-registry-v1.json", repo_root=ROOT)
    path = ROOT / "evaluation/manifests/test-catalog-v1.json"
    previous = json.loads(path.read_text(encoding="utf-8"))
    actual = build_test_catalog(repo_root=ROOT, registry_path=ROOT / "evaluation/manifests/feature-registry-v1.json", previous_catalog_path=path)
    assert actual == previous


def test_public_documents_have_valid_local_links():
    docset = json.loads((ROOT / "docs/docset.json").read_text(encoding="utf-8"))
    for row in docset["documents"]:
        path = ROOT / row["path"]
        assert path.is_file()
        for target in re.findall(r'\[[^\]]*\]\(([^)]+)\)', path.read_text(encoding="utf-8")):
            if target.startswith(("https:", "http:", "mailto:", "#")):
                continue
            assert (path.parent / target.split("#",1)[0]).exists(), (path, target)


def test_distribution_metadata_has_no_legacy_entrypoints():
    import tomllib
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["name"] == "e-dara-autoresearch"
    assert project.get("scripts") == {"edara-agent":"edara.agent.cli:main"}
    assert {d.split("==")[0] for d in project["dependencies"]} == {"numpy", "PyYAML"}


def test_external_baseline_cannot_silently_change():
    from copy import deepcopy
    from evaluation.feature_registry import _verify_repository_references, FeatureRegistryError
    registry = json.loads((ROOT / "evaluation/manifests/feature-registry-v1.json").read_text(encoding="utf-8"))
    changed = deepcopy(registry)
    source_feature = next(f for f in changed["features"] if f["feature_id"] == "P24-P2-W1")
    source_feature["baseline"]["commit"] = "0" * 40
    with pytest.raises(FeatureRegistryError, match="external baseline mismatch"):
        _verify_repository_references(changed, ROOT)


def test_docs_describe_components_and_unfinished_integration():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    architecture = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "论文不是强制终点" in readme
    assert "源码或消费者修复记录为新的消费来源" in readme
    assert "完整历史检查使用独立的 `research audit`" in readme
    assert "陈述提取完成" in readme
    assert "关系图构建完成" in readme
    assert "检查点 restore 本身不自动发起模型调用" in readme
    assert "不支持任意旧实验导入、训练实验或存储 Schema 迁移" in readme
    assert "唯一权威" in architecture
    assert "完整审计" in architecture
    assert "Policy" in architecture and "Kernel" in architecture and "Coordinator" in architecture
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "本地研究 CLI" in security
    assert "canonical controller" not in security
    assert "127.0.0.1:5000" not in security


def test_repository_payload_has_no_runtime_or_private_assets():
    # Check the publication set, including staged additions. User-owned,
    # untracked reports are not repository assets and must remain untouched.
    import subprocess
    tracked = subprocess.check_output(['git','ls-files','--cached','-z'],cwd=ROOT).decode('utf-8').split('\0')
    for name in filter(None,tracked):
        relative = Path(name)
        path = ROOT / relative
        if not path.is_file():
            continue
        assert path.suffix.lower() not in {".pdf", ".db", ".sqlite", ".bin", ".pt", ".log", ".pyc", ".zip"}, relative
        if path.suffix in {".json", ".md", ".toml"}:
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"[CD]:[\\/]E-DARA", text), relative
