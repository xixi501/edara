"""Maintenance must authenticate frozen source bytes before allowing execution changes."""
import hashlib
import json
from pathlib import Path

import pytest

from edara.framework.domain.contracts import FrameworkError
from edara.framework.storage import execution_maintenance as maintenance
from test_execution_maintenance import exhausted, specification


def frozen_specification(repo, calls, tmp_path, *, changed='framework/runtime/host.py', legacy=False):
    current = Path(maintenance.__file__).parents[2]
    root = tmp_path / 'frozen' / 'edara'
    current_inventory = maintenance.inventory(current)
    paths = list(current_inventory)
    for name in paths:
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((current / name).read_bytes())
    altered = root / changed
    altered.parent.mkdir(parents=True, exist_ok=True)
    altered.write_bytes((altered.read_bytes() if altered.exists() else b'') + b'\n# Original frozen implementation.\n')
    if changed not in paths:
        paths.append(changed)
    if legacy:
        for name in ('agent/model_recovery.py', 'llm/transfer_diagnostics.py'):
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b'raise RuntimeError("Frozen source must never be executed")\n')
            paths.append(name)
    spec = specification(repo, [calls.rows()[0]['operation_id']])
    # Independently reproduce the two existing source_version byte layouts.
    digest = hashlib.sha256(json.dumps(spec['original_runtime'], sort_keys=True).encode('utf-8'))
    original = {}
    for path in sorted(root / name for name in paths):
        name = path.relative_to(root).as_posix()
        raw = path.read_bytes()
        encoded = name.encode('utf-8')
        digest.update(len(encoded).to_bytes(8, 'big'))
        digest.update(encoded)
        digest.update(len(raw).to_bytes(8, 'big'))
        digest.update(raw)
        original[name] = hashlib.sha256(raw).hexdigest()
    spec.update(from_source=digest.hexdigest(), original_source_root=str(root), original_inventory=original,
        compatible_changes={name: 'Explicit frozen execution migration.' for name in paths
                            if original[name] != current_inventory.get(name)})
    with repo.workspace.transaction() as db:
        db.execute('UPDATE runs SET source_version=? WHERE run_id=?', (spec['from_source'], repo.run_id))
    return spec


def test_current_inventory_cannot_hide_scientific_source_change(tmp_path, monkeypatch):
    repo, calls, sent, _ = exhausted(tmp_path, monkeypatch)
    spec = frozen_specification(repo, calls, tmp_path, changed='framework/domain/science.py')
    before = calls.rows()
    spec['original_inventory'] = maintenance.inventory(Path(maintenance.__file__).parents[2])
    spec['compatible_changes'] = {}
    with pytest.raises(FrameworkError, match='authenticated source bytes') as error:
        maintenance.preview(repo, spec)
    assert error.value.code == 'source_version_mismatch'
    assert calls.rows() == before and len(sent) == 4


@pytest.mark.parametrize('changed', ['framework/domain/science.py', 'framework/domain/new_science.py'])
def test_authenticated_scientific_changes_still_require_full_compatibility(tmp_path, monkeypatch, changed):
    repo, calls, _, _ = exhausted(tmp_path, monkeypatch)
    spec = frozen_specification(repo, calls, tmp_path, changed=changed)
    with pytest.raises(FrameworkError, match='scientific changes are excluded'):
        maintenance.preview(repo, spec)


def test_cross_source_requires_explicit_frozen_package(tmp_path, monkeypatch):
    repo, calls, _, _ = exhausted(tmp_path, monkeypatch)
    spec = frozen_specification(repo, calls, tmp_path)
    del spec['original_source_root']
    with pytest.raises(FrameworkError, match='requires original_source_root'):
        maintenance.preview(repo, spec)


@pytest.mark.parametrize('after_apply', [False, True])
@pytest.mark.parametrize('damage', ['changed', 'missing'])
def test_apply_revalidates_original_source_even_for_existing_receipt(tmp_path, monkeypatch, after_apply, damage):
    repo, calls, sent, _ = exhausted(tmp_path, monkeypatch)
    spec = frozen_specification(repo, calls, tmp_path)
    plan = maintenance.preview(repo, spec)
    if after_apply:
        maintenance.apply(repo, plan)
    original = Path(spec['original_source_root']) / 'framework/runtime/host.py'
    if damage == 'changed':
        original.write_bytes(original.read_bytes() + b'\n# Changed after preview.\n')
    else:
        original.unlink()
    before = calls.rows()
    with pytest.raises(FrameworkError) as error:
        maintenance.apply(repo, plan)
    assert error.value.code == 'source_version_mismatch'
    assert calls.rows() == before and len(sent) == 4
    with repo.workspace.connection() as db:
        assert repo._info(db)['source_version'] == (plan['to_source'] if after_apply else plan['from_source'])


@pytest.mark.parametrize('damage', ['source', 'runtime'])
def test_invalid_original_identity_is_rejected_explicitly(tmp_path, monkeypatch, damage):
    repo, calls, _, _ = exhausted(tmp_path, monkeypatch)
    spec = specification(repo, [calls.rows()[0]['operation_id']])
    if damage == 'source':
        spec['from_source'] = 'unbound-source'
        with repo.workspace.transaction() as db:
            db.execute('UPDATE runs SET source_version=? WHERE run_id=?', (spec['from_source'], repo.run_id))
    else:
        spec['original_runtime']['dependencies'] = {}
    with pytest.raises(FrameworkError) as error:
        maintenance.preview(repo, spec)
    assert error.value.code == ('source_version_mismatch' if damage == 'source' else 'maintenance_ineligible')


def test_source_proof_rejects_file_link_outside_frozen_package(tmp_path, monkeypatch):
    repo, calls, _, _ = exhausted(tmp_path, monkeypatch)
    spec = frozen_specification(repo, calls, tmp_path)
    original = Path(spec['original_source_root']) / 'framework/runtime/host.py'
    outside = tmp_path / 'outside.py'
    outside.write_bytes(original.read_bytes())
    original.unlink()
    try:
        original.symlink_to(outside)
    except OSError as error:
        pytest.skip(f'Filesystem file links are unavailable: {error}')
    with pytest.raises(FrameworkError) as error:
        maintenance.preview(repo, spec)
    assert error.value.code == 'unsafe_path'
