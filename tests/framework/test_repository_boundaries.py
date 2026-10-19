"""Current distribution and documentation boundaries after runtime retirement."""
import ast
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib


ROOT = Path(__file__).resolve().parents[2]


def test_current_distribution_has_one_supported_runtime():
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']
    assert project['scripts'] == {'edara-framework': 'edara.framework.cli:main'}
    assert 'agent-memory' not in project['optional-dependencies']
    for name in ('agent', 'llm', 'search'):
        assert not (ROOT / 'src/edara' / name).exists()
    for path in (ROOT / 'src/edara').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            modules = ([node.module or ''] if isinstance(node, ast.ImportFrom)
                       else [n.name for n in node.names] if isinstance(node, ast.Import) else [])
            assert not any(m == 'edara.' + old or m.startswith('edara.' + old + '.')
                           for m in modules for old in ('agent', 'llm', 'search')), path


def test_package_imports_do_not_load_retired_runtime_or_heavy_parser():
    code = """import importlib,json,pkgutil,sys,edara
for m in pkgutil.walk_packages(edara.__path__, edara.__name__+'.'):
    # This module is an executable inside the Linux experiment container.
    if not m.name.endswith('.__main__') and m.name != 'edara.framework.experiments.runner':
        importlib.import_module(m.name)
print(json.dumps(sorted(sys.modules)))
"""
    loaded = json.loads(subprocess.check_output([sys.executable, '-B', '-c', code], cwd=ROOT, text=True))
    assert not any(m.startswith(('edara.agent', 'edara.llm', 'edara.search')) for m in loaded)
    assert not any(m.split('.')[0] in {'torch', 'transformers', 'docling'} for m in loaded)


def test_current_documents_resolve_and_have_one_plan_authority():
    docset = json.loads((ROOT / 'docs/docset.json').read_text(encoding='utf-8'))
    authority = {r['change_kind']: r['document'] for r in docset['change_authorities']}
    assert authority['future_agent_evolution_plan'] == 'docs/plan.md'
    historical = next(r for r in docset['documents'] if r['path'] == 'plan222.md')
    assert historical['lifecycle'] == 'historical'
    for row in docset['documents']:
        path = ROOT / row['path']
        assert path.is_file(), path
        if row['lifecycle'] != 'active':
            continue
        for target in re.findall(r'\[[^\]]*\]\(([^)]+)\)', path.read_text(encoding='utf-8')):
            if target.startswith(('https:', 'http:', 'mailto:', '#')):
                continue
            target = target.split('#', 1)[0].strip('<>')
            assert (path.parent / target).exists(), (path, target)


def test_source_inventory_matches_current_version_file_set():
    from edara.framework.storage.continuation_compatibility import current_source_manifest
    from edara.framework.storage.execution_maintenance import inventory
    package = ROOT / 'src/edara'
    rows = inventory(package)
    assert {'edara/' + path: digest for path, digest in rows.items()} == current_source_manifest()
    assert 'framework/providers/recovery_policy.py' in rows
    assert not any(p.startswith(('agent/', 'llm/', 'search/')) for p in rows)


def test_distribution_sources_do_not_contain_runtime_payloads():
    # Scope this check to the current distributable tree, not user research files.
    prohibited = {'.pdf', '.db', '.sqlite', '.bin', '.pt', '.log', '.zip'}
    for path in (ROOT / 'src/edara').rglob('*'):
        if path.is_file() and '__pycache__' not in path.parts:
            assert path.suffix.lower() not in prohibited, path


def test_catalog_uses_current_feature_scope_without_resurrecting_old_tests(tmp_path):
    from evaluation.test_catalog import _registry_references
    registry = tmp_path / 'registry.json'
    registry.write_text(json.dumps({'validation_scope': {'current_feature_prefix': 'P333-'},
        'features': [
            {'feature_id': 'P24-X1', 'status': 'accepted',
             'acceptance': {'fixed_tests': ['tests/test_retired.py::test_old']}},
            {'feature_id': 'P333-X1', 'status': 'accepted',
             'acceptance': {'fixed_tests': ['tests/framework/test_current.py::test_current']}}]}))
    refs, _ = _registry_references(registry)
    assert refs == {'tests/framework/test_current.py::test_current': {'P333-X1'}}
