"""Finish publication of one already committed, source-frozen engineering repair.

Run separately from preview/apply so the complete preview is not resident during
audit. This consumes the original claim and existing event; it creates neither.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from edara.agent import runtime
from edara.agent.campaign_budget import CampaignLedger
from edara.agent.engineering_repair import _config
from edara.agent.store_v2 import AgentStateStoreV2, StateRef, StateStoreError, _checked_path
from edara.artifacts import atomic_write_json


def finish(source_dir, staging_dir, *, expected_source, expected_head,
           expected_preview_sha256, audit_cache_dir=None, audit_progress=None, audit_changes=None):
    """Audit and publish the exact pending claim, retaining all scientific history."""
    source_dir = _checked_path(Path(source_dir)).resolve()
    staging_dir = _checked_path(Path(staging_dir)).resolve()
    expected_source = StateRef.parse(expected_source)
    expected_head = StateRef.parse(expected_head)
    if (expected_head.run_id != expected_source.run_id
            or expected_head.sequence != expected_source.sequence + 1):
        raise StateStoreError('Publication requires exactly one committed repair event.')
    with AgentStateStoreV2.open(source_dir, codecs=runtime.CODECS, validators=runtime.VALIDATORS,
            writable=False, audit_on_open=False, allow_codec_superset=True) as source:
        source._lock_writer()
        if source.head() != expected_source:
            raise StateStoreError('Repair publication source head changed.')
        config = _config(source.view())
        with CampaignLedger(config['campaign'], scope_id=source.run_id,
                response_model_exception=config.get('response_model_exception')) as ledger:
            matches = [claim for claim in ledger.repair_claims()
                       if claim['source_head'] == expected_source.as_dict()
                       and claim['preview_sha256'] == expected_preview_sha256]
            if len(matches) != 1:
                raise StateStoreError('Repair publication lacks its unique original claim.')
            claim = matches[0]
            target = _checked_path(Path(claim['destination'])).resolve()
            suffix = staging_dir.name.removeprefix(target.name + '.repair-building-')
            if (staging_dir.parent != target.parent or not suffix.isdigit()
                    or staging_dir == target or target == source_dir
                    or source_dir in target.parents):
                raise StateStoreError('Staging path differs from the original repair destination.')
            ledger.assert_repair_owner(claim['successor_scope'], directory=target)
            published = target.exists()
            actual = target if published else staging_dir
            receipt_before = ledger.receipt()
            with AgentStateStoreV2.open(actual, codecs=runtime.CODECS, validators=runtime.VALIDATORS,
                    writable=False, audit_on_open=False, allow_codec_superset=True) as child:
                child._lock_writer()
                if child.head() != expected_head or child.state_ref_at(expected_source.sequence) != expected_source:
                    raise StateStoreError('Committed repair head or retained prefix differs.')
                view = child.view()
                ref = view.reference('checkpoint_continuations', claim['successor_scope'])
                if ref is None or view.version_sequence('checkpoint_continuations', claim['successor_scope']) != expected_head.sequence:
                    raise StateStoreError('Publication lacks the claimed continuation event.')
                row = json.loads(view.read_blob(ref))
                if (row['campaign_claim'] != claim or row['source_head'] != expected_source.as_dict()
                        or row['preview_sha256'] != expected_preview_sha256):
                    raise StateStoreError('Repair publication claim or frozen implementation differs.')
                if row['new_sources'] != runtime.package_sources():
                    from edara.agent.stage_checkpoints import check_changes
                    if audit_changes is None or check_changes(audit_changes, row['new_sources'],
                            runtime.package_sources(), 'design_ready'):
                        raise StateStoreError('Publication frozen implementation needs an explicit compatible source declaration.')
                # In particular, do not retain the large seed while validators recompute it.
                del row
                control = view.get('run_control', 'current')
                if control['status'] != 'paused' or control['reason_code'] != 'engineering_repair_restored':
                    raise StateStoreError('Only an unstarted paused repair can be published.')
                for collection in ('model_calls', 'subject_calls'):
                    if view.references(collection) != source.view().references(collection):
                        raise StateStoreError('Repair publication cannot include new model or Subject calls.')
                marker = actual / 'control' / 'checkpoint-building.json'
                completed = actual / 'control' / 'engineering-repair-restored.json'
                if published:
                    if marker.exists() or not completed.is_file():
                        raise StateStoreError('Published destination lacks its completion record.')
                elif marker.is_file():
                    if json.loads(marker.read_bytes()) != expected_source.as_dict():
                        raise StateStoreError('Repair building marker has another source.')
                elif not completed.is_file():
                    raise StateStoreError('Staging lacks a building or audited publication record.')
                audit = child.verify(expected_head=expected_head, audit_cache_dir=audit_cache_dir,
                                     audit_progress=audit_progress)
                if completed.is_file():
                    result = json.loads(completed.read_bytes())
                    if result['campaign_claim'] != claim or result['state_ref'] != expected_head.as_dict():
                        raise StateStoreError('Existing repair publication record differs.')
                else:
                    result = dict(schema_version='edara.engineering-repair-result/v1',
                        branch_id=claim['successor_scope'], source_head=expected_source.as_dict(),
                        state_ref=expected_head.as_dict(), status='paused', destination=str(target),
                        campaign_claim=claim,
                        prefix_audit=dict(verdict='passed', head=expected_source.as_dict(),
                            coverage='included_in_complete_successful_audit', audit_head=audit['head']),
                        audit=audit, new_model_calls=0, capacity_reauthorization_required=True)
                    atomic_write_json(completed, result)
                    atomic_write_json(actual / 'control' / 'checkpoint-restored.json', result)
                if ledger.receipt() != receipt_before:
                    raise StateStoreError('Campaign charges changed during repair publication.')
            if not published:
                if marker.exists():
                    marker.unlink()
                # Both resolved paths were checked against the original claim above.
                staging_dir.rename(target)
            if audit_cache_dir is not None:
                child.publish_audit_cache(audit_cache_dir, run_dir=target)
            return dict(result, publication_recovered=True, idempotent_reuse=published,
                        publication_audit=audit,
                        **({'publication_audit_changes':audit_changes,
                            'execution_source_repair_required':True} if audit_changes is not None else {}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, required=True)
    parser.add_argument('--staging-dir', type=Path, required=True)
    parser.add_argument('--expected-source', type=json.loads, required=True)
    parser.add_argument('--expected-head', type=json.loads, required=True)
    parser.add_argument('--expected-preview-sha256', required=True)
    parser.add_argument('--audit-cache-dir', type=Path)
    parser.add_argument('--audit-changes', type=Path)
    args = vars(parser.parse_args())
    if args['audit_changes'] is not None:
        args['audit_changes'] = json.loads(args['audit_changes'].read_bytes())
    print(json.dumps(finish(**args), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
